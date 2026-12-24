# OpsMesh 2.1 — Delivery Report (supersedes 2.0)

**Date:** 2026-12-25
**Package:** `OpsMesh-2.1-Upgrade.zip`
**Base commit:** `2fa452b` (main, as deployed)
**Scope discipline:** every change is an extension of the existing architecture — no rewrites, no new services, no new dependencies, no Render architecture change.

> **Why this package exists.** The 2.0 ZIP's `Apply-OpsMesh.ps1` failed on your machine with
> `Cannot validate argument on parameter 'Path' ... empty string` (a Windows PowerShell 5.1
> parameter-binding edge case), so only the report file landed — **none of the code was applied**.
> This package rewrites all three PowerShell scripts to be 5.1-bulletproof, and adds everything
> requested since: the simple lead-source integration, and end-to-end verification of the
> research → email → HITL loop.

---

## 1. What's new in 2.1

### 1.1 Lead Sources — the simple lead-source integration (the headline feature)

**The problem it solves:** connecting a lead source required either an HMAC secret (webhook)
or a global publishable token (embed widget) — nothing a non-technical operator could just
*create in the portal and paste into a form tool*. Research across comparable platforms
(HubSpot lead capture + webhooks, Pipedrive Web Forms / LeadBooster, Zapier's "Catch Hook",
Typeform/Tally webhook delivery, Intercom leads API) converged on one UX:

> create a named source → get a unique URL with the token **in the URL** → paste it into any
> tool → see delivery stats → test it with one click.

That is exactly what OpsMesh now has, in **Integrations → Connect your website → "Lead sources
(simplest)"**:

1. **Create** a named source (e.g., "Website contact form", "Zapier → Facebook Lead Ads") —
   one click, no configuration, no new env vars.
2. **Copy the unique ingest URL** — `POST /api/v1/hooks/lead/<32-hex-token>`. Token-in-URL,
   Zapier catch-hook style, because external form tools cannot sign HMACs. 16 bytes of
   entropy; the token can only create leads — never read, send, or approve; workspace
   binding is server-side (the source carries it; requests never supply one).
3. **Point any tool at it** — Tally/Typeform webhook settings, a Zapier webhook step, your
   own `fetch()` handler. Field mapping documented on the page.
4. **Watch per-source delivery stats** — accepted / duplicates / suppressed / rejected /
   last event, updated on every ingest attempt (truthful counters, including failures).
5. **One-click "Send test lead"** — sends a synthetic lead through the *real* ingest path
   (same counters, same pipeline). One-click **Rotate URL** (old URL dies instantly —
   verified by test), enable/disable (disabled → `410 Gone`), rename, delete.

**End-to-end semantics:** every submission starts the normal pipeline — research → qualify →
draft → critic → **your approval (Gate 2)** → send → CRM. Leads are attributed: the Leads
page shows `webhook · via <source name>`; the lead detail shows it too. Duplicate
`submission_id`s are ignored (tested); honeypot field drops bots silently; validation errors
(422) and unknown tokens (404) are counted in source stats so misconfiguration is visible.

**Implementation (new files, following existing patterns):**
- `opsmesh/adapters/db/lead_source_store.py` — store (in-memory + SQLite/Postgres via the
  unified connection), counters, token lookup.
- `opsmesh/api/routes/lead_sources.py` — management API (`GET/POST/PATCH/DELETE
  /api/v1/lead-sources[/{id}]`, `/rotate`, `/test`) + the public hook
  `POST /api/v1/hooks/lead/{token}`. Same module-level-state + route-purge idempotency
  guard as webhook.py; same raw-body validation approach; rate-limited (60/minute ingest,
  30/minute management).
- `LeadSourceConfig` model; `Lead.source_ref` attribution column (SQLite + Postgres schema,
  guarded runtime `ALTER TABLE` for existing DBs, Alembic migration `003`).
- Frontend: new "Lead sources" tab on the Integrations page (create / list / copy / stats /
  test / rotate / disable / delete), plus `via <name>` badges on the Leads page; `app.js`
  gained an `api.patch` helper.
- Tests: `tests/api/test_lead_sources_api.py` (17 tests) +
  `tests/integration/test_lead_sources_e2e.py` (the full pipeline, below).

### 1.2 End-to-end pipeline verification — research, email, HITL (your explicit ask)

`tests/integration/test_lead_sources_e2e.py` proves, in one continuous run with mock
providers: **public hook ingest → job queue → in-process worker → supervisor → research →
qualify → draft → critic → Gate 2 (email_send approval, human approves via the API) →
email SENT → lead disposition CONTACTED → attribution + source stats.** A second test proves
duplicate submissions create exactly one lead.

Two real bugs were found and fixed while making this true:

| # | Bug | Fix |
|---|---|---|
| 1 | **The lead disposition lifecycle was dead code.** `LeadIntakeService.update_lead_disposition` had *zero callers* — leads stayed `new` forever, even after a confirmed send (and forecasting's CONTACTED bonus could never fire). The models' docstring promised "supervisor enforces CONTACTED at SENT" — it never did. | The Supervisor now takes an optional `lead_store` and syncs the disposition from the run state on every exit (terminal, paused at Gate 1/2, resumed). CONTACTED only at SENT (Correction 6 finally enforced); NEEDS_REVIEW at Gate 1; DISQUALIFIED surfaced over generic FAILED; STOPPED/APPROVAL_EXPIRED mapped. Wired in both worker builders. |
| 2 | **The Integrations page's JS was broken — a syntax error.** Multi-line string literals (real newlines inside single-quoted JS strings) in the embed/chat/webhook/Tally snippet `<pre>` blocks threw `SyntaxError` — the whole inline script failed to parse, so the page's connect-your-website UI would not render. | All snippet strings rewritten as proper one-line strings with `\n`; the whole page now passes `node --check`. (Also fixed: the tab-switcher never switched the chat panel — it only iterated 3 of the 4 tabs; now dynamic.) |

**Demo-mode email note (unchanged safety behavior):** in `single_user_demo` mode the email
kill switch defaults to ON, so a fully-mocked local run logs the send as `skipped` — the
run still completes to SENT/CONTACTED. The E2E test turns the kill switch off (with the
mock provider) to exercise the real send path; on Render with Resend configured, real sends
work as before.

### 1.3 PowerShell scripts rewritten (your blocker)

All three scripts were rewritten from scratch to be **Windows PowerShell 5.1-safe**:
no `CmdletBinding`/parameter validation attributes (the failure mode you hit), no
`$PSScriptRoot` assumptions at bind time, `-LiteralPath` for every file operation,
`@()`-wrapped JSON arrays, guarded `Join-Path` inputs (no empty-string args anywhere),
try/catch per stage with an explicit "which step failed" report, SHA-256 fallback to .NET
if `Get-FileHash` hiccups, and dual stdout/stderr logs in the boot smoke.

`Test-OpsMesh.ps1` now runs four clearly-labelled phases — **deps → 853 tests → 32 evals →
boot smoke** — and the boot smoke itself exercises the new integration live (create source →
POST through the public hook → verify the lead appears → portal test button). ASCII-only
scripts (5.1 reads no-BOM UTF-8 as ANSI), so no mojibake possible.

---

## 2. Carried over from 2.0 (unchanged, still included)

- **P0 bug fixes:** POST /leads 422 (slowapi lazy-annotation bug), dead rate limits
  (`/min` → `/minute`), route/limit stacking on repeated `create_app()`; broken Makefile
  targets; missing LICENSE/CI/requirements-dev; docs drift.
- **AI relationship memory** (deterministic extraction, fact/observation/inference
  provenance, DB-level dedup, retention API) — `opsmesh/memory.py` + stores + API.
- **Opportunity forecasting** (explainable, no invented data, `insufficient_data`
  honesty) — `opsmesh/forecast.py`.
- **Website AI chatbot** (injection-screened, deterministic handoff → real lead) —
  `services/chatbot.py`, `public_chat.py`, `chat.js`.
- **Lead detail page** (profile + forecast rationale + memory timeline + run history).
- **CI workflow** (tests + eval on every push/PR).

Deferred (unchanged reasoning): visual automation-builder canvas (the architecture is the
engine; canvas without the rules layer would violate "no dead buttons"); 10-section UI
re-skin (existing 8-page UI extended, not replaced).

---

## 3. Verification (executed in this session; all real runs)

| Check | Result |
|---|---|
| Full test suite (`python -m pytest -q`) | **853 passed, 0 failed** (5 real-provider tests skipped — they need API keys) |
| Eval suite (`python -m opsmesh.eval.runner`) | **32/32 pass, exit 0** |
| New lead-source API tests | 17/17 (CRUD, hook, dedup, 404/410, rotation-revokes, honeypot, counters, attribution, test button, route idempotency) |
| **Full E2E pipeline test** | PASS — hook → research → qualify → draft → critic → **Gate 2 approval** → **email sent** → **disposition contacted** → `via <source>` attribution → source stats |
| Frontend syntax (`node --check`) | integrations.html + leads.html inline scripts + app.js + chat.js + embed.js — all clean |
| Smoke script logic | create source → ingest → listed lead → test button — verified via TestClient (the same flow Test-OpsMesh.ps1 automates) |

**Known limitations (explicit):** mock-provider replies are fallback text locally (real
answers need Groq key); forecasting is rule-based with disclosed weights (no historical
conversion baseline exists); in-memory rate limiting is per-process (single-instance Render
is fine, Redis noted for multi-worker); Groq/Exa/Resend/HubSpot live calls are
mock-verified only (unchanged from before).

---

## 4. ZIP delivery

`OpsMesh-2.1-Upgrade.zip` contains:

```
Apply-OpsMesh.ps1              5.1-bulletproof applier (structure check, SHA-256
                               conflict detection, timestamped backup, applied-manifest,
                               unconditional refresh of this report)
Test-OpsMesh.ps1               deps -> 853 tests -> 32 evals -> live boot smoke
Rollback-OpsMesh.ps1           restores the backup; removes added files
package-manifest.json          every action (22 modify, 26 add, 1 delete + report refresh) + purpose
baseline-hashes.json           SHA-256 of every modified file at base commit
files/…                        the payload in exact repo-relative paths
docs/UPGRADE-2.0-REPORT.md     this report
```

**Installation order:** one package, applied once (Apply → Test → git commit/push).
Rollback available at any point. The Apply script never overwrites a modified file whose
local hash differs from the package baseline (warns + skips; `-Force` overrides, still
backing up first), never deletes unrelated files, and overwrites
`UPGRADE-2.0-REPORT.md` unconditionally (it is this deliverable's own doc — replacing the
stale 2.0 copy in your repo root).
