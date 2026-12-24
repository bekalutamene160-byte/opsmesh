# OpsMesh 2.0 — Delivery Report

**Date:** 2026-12-24
**Package:** `OpsMesh-2.0-Upgrade.zip`
**Base commit:** `2fa452b` (main, as deployed)
**Scope discipline:** every change is an extension of the existing architecture — no rewrites, no new services, no new dependencies, no Render architecture change.

---

## 1. Repository audit (before any change)

The repo is architecturally sound: 16-state machine, two human gates, ToolGateway wired into the worker, three reconcilers running, durable SQLite/Postgres stores, 32-scenario eval, and a full Stage-A audit trail in `docs/audit/`.

**Problems found by actually running the code (not from reading):**

| # | Finding | Severity | Evidence |
|---|---|---|---|
| A | **10 failing tests at HEAD.** `POST /api/v1/leads` and `POST /api/v1/demo/simulate` returned **422** — the dashboard's "Add Lead" button was broken in the deployed app. Root cause: route modules use `from __future__ import annotations`; slowapi's `@limiter.limit` wrapper makes FastAPI resolve the Pydantic body-model annotation against the *wrapper's* globals where the model is undefined, so the body model silently degrades to a query parameter. (Known upstream: slowapi issue #247.) | **P0 — production outage of core flow** | baseline: 749 passed / 10 failed |
| B | **Every rate limit in the app was dead.** All limit strings used `/min` granularity ("10/min"), which the `limits` library behind slowapi does not recognize — throttling never fired on any endpoint (cost-abuse surface from audit P0-5 remained open). | **P0 — safety layer non-functional** | slowapi logs: "no granularity matched for min" |
| C | **Repeated `create_app()` stacks duplicate nested routes and duplicate slowapi limit entries** — one request consumed N hits (N = number of apps created in the process). Harmless in production (one app), but it made test sessions flaky and is the P2-1 module-singleton smell made concrete. | P1 (test infrastructure / correctness hazard) | reproduced: 30 create_app → single POST 429 |
| D | Makefile `demo`/`db-reset`/`db-seed` targets call `opsmesh.scripts.*` — **module never existed**. README documents a `scripts/` dir that isn't in the repo. Stray `test_webhook.py` at repo root (a manual client, never collected by pytest). | hygiene | Makefile vs. file tree |
| E | README claims "750+ passed" (was false), "runs in CI" (no `.github/` existed), "MIT" (no LICENSE file). `tests/api/` and `tests/security/` were empty placeholder dirs. | hygiene | repo inspection |

**All were fixed at root cause** (see §3) — nothing was hidden, skipped, or deleted.

---

## 2. Research grounding

Decisions were grounded in primary sources (consulted during implementation):

- **slowapi + lazy annotations bug** — confirmed against slowapi's issue tracker (#247: "limiter.limit breaks FastAPI routes using string annotations… 422 responses because FastAPI sees an altered signature"). Our fix (eager annotations in route modules + raw-body parsing for public endpoints) matches the documented workaround.
- **Rate-limit granularity** — verified directly against the `limits` library parser: `30/min` → `no granularity matched for min`; `30/minute` → valid. The fix is evidence-based, not guesswork.
- **Publishable-token model** — Stripe's API-keys documentation (publishable keys safe in client code, secret keys never exposed) validates reusing `OPSMESH_PUBLIC_TOKEN` for the chatbot endpoint.
- **Structured outputs** — current LLM structured-output best practice (explicit schema, valid enum values, "JSON only" instruction, parse-or-fallback) is already the pattern used by the repo's specialists; the chatbot follows the same discipline (plain text answer + deterministic guards around it).

## 3. Implementation

### 3.1 Bugs fixed (root cause, with regression guards)

1. **The 422 body-model bug (Finding A)** — removed `from __future__ import annotations` from `opsmesh/api/routes/leads.py` (with an explanatory comment so it never comes back). One-line root-cause fix; all 10 failing tests pass. Regression guards added in `tests/security/test_new_surfaces.py` (`test_post_leads_body_model_parsed_as_body_not_query`, `test_post_simulate_body_model_parsed`).
2. **Dead rate limits (Finding B)** — all limit strings corrected to `/minute` granularity in `opsmesh/api/rate_limit.py`. Verified end-to-end: the 31st chat request in a burst returns 429 (`test_chat_rate_limited_after_threshold`). This *activates* the Stage-B P0-5 protection that was intended but never actually worked.
3. **Route/limit accumulation (Finding C)** — `configure_webhook_route()` now purges previously registered nested routes and their slowapi limit entries before re-registering, making `create_app()` idempotent per process. Plus a per-test limiter reset in `tests/conftest.py` (the in-memory counters are process-global).
4. **Missing scripts module (Finding D)** — added `opsmesh/scripts/` (`seed.py`, `db_reset.py`) and moved the stray `test_webhook.py` → `opsmesh/scripts/test_webhook_client.py`. Makefile targets now work; README structure matches reality.
5. **Hygiene (Finding E)** — added `LICENSE` (MIT), `.github/workflows/ci.yml` (tests + eval on every push/PR — the README's "runs in CI" claim becomes true), `requirements-dev.txt`, corrected test count, README feature/API documentation for everything new.

### 3.2 New feature 1 — AI Relationship Memory

`opsmesh/memory.py` + `opsmesh/adapters/db/sqlite_memory_store.py` + wiring.

- **Extraction is deterministic** (no LLM): when the worker finishes a run, facts are persisted — qualification verdict + score, evidence volume, drafted subject, sent/failed/rejected outcome.
- **Provenance is explicit**: `fact` (structured data) / `observation` (what happened) / `inference` (AI-generated — reserved, never silently mixed).
- **Dedup at the DB level**: `UNIQUE (workspace_id, lead_id, content_hash)` with `INSERT OR IGNORE` — re-extraction is a no-op.
- **Retrieval**: the DraftSpecialist appends a `RELATIONSHIP CONTEXT` block (recent facts, oldest→newest, "do not repeat a message we already sent") to every drafting prompt; empty block for fresh leads, so behavior is unchanged until memory exists.
- **Retention controls**: `DELETE /api/v1/leads/{id}/memory` (all or one record).
- Storage: new `lead_memory` table in both SQLite and Postgres schema paths + Alembic migration `002`.
- Tests: `tests/unit/test_memory.py` (13 tests: CRUD, dedupe, workspace isolation, extraction idempotency, failed-run records, SQLite round-trip) + `tests/api/test_lead_intelligence_api.py`.

### 3.3 New feature 2 — Opportunity Forecasting

`opsmesh/forecast.py` — deterministic weighted-rules engine.

- Every estimate ships with a **line-by-line rationale** (`factor` / `impact` / `evidence`) an operator can audit; rendered as "Why this estimate" in the UI.
- **Honesty rules**: no runs (or only runs with no results) → `insufficient_data` with probability `null`; `expected_value` always `null` with an explicit note (no deal-size data is captured — never invented); probabilities capped at 0.92; confidence derived from data volume, not asserted.
- Risk indicators (failed runs, staleness, weak ICP fit, human rejection, disqualification) each carry concrete evidence text; a recommended next action is rule-based.
- API: `GET /api/v1/leads/{id}/forecast`; rendered on the new lead detail page.
- Tests: `tests/unit/test_forecast.py` (13 deterministic tests, including "never invents expected_value", "capped below 1.0", "empty run is insufficient data").

### 3.4 New feature 3 — Website AI Chatbot

`opsmesh/services/chatbot.py` + `opsmesh/api/routes/public_chat.py` + `opsmesh/static/chat.js`.

- **Reuses the existing stack** (per the mandate): same `LLMProvider` abstraction (Groq in prod, deterministic mock in dev/CI), same `LeadIntakeService` for handoffs (dedup + suppression included), same `OPSMESH_PUBLIC_TOKEN` publishable key, same guardrails.
- **Injection screening before the LLM**: every visitor message goes through the repo's `PromptInjectionHeuristic`; blocked messages get a safe reply and never reach the model. (A subtle bug here — calling the wrong GuardrailResult method — was caught by the new tests and fixed: `is_safe` is a property, and using `is_passed()` silently disabled the screen.)
- **Deterministic handoff**: keyword + explicit "Talk to a human" button → creates a real lead (source `website_chat`) carrying the transcript excerpt; conversation persists in the new `chat_messages` table.
- **Widget** (`chat.js`): floating button + panel, auto-derived endpoint (same pattern as embed.js), session persistence, handoff email capture. No build step, no dependencies.
- Rate-limited (30/minute — now actually enforced, see fix #2), token-gated with constant-time compare, CORS-open like the other public endpoints.
- Tests: `tests/api/test_public_chat_api.py` (14 tests: token gating, happy path, injection screening, handoff → real lead, session independence, validation) + security additions.
- Integrations page gained an "AI chat widget" tab with status, snippet, and a live test button.

### 3.5 Lead detail page (audit P1-3 — "table rows not clickable" gap closed)

`leads.html` now has a detail view at `?id=<lead_id>`: profile card (all lead fields), the forecast card (probability, confidence, "Why this estimate" with every factor and its weight, risks, next action), the relationship-memory timeline (kind badges, source, run links, clear-memory retention control), and the lead's run history. Rows in the list are clickable. Follows the existing `runs.html?id=` pattern and the established design system (new CSS additions only, no rewrites).

### 3.6 CI

`.github/workflows/ci.yml` — on push/PR to main: Python 3.12, install pinned deps, run the full test suite, run the 32-scenario eval (mock providers, no secrets needed), upload eval results as an artifact; an advisory (non-blocking) ruff lint job. README badge added.

### Explicitly deferred (with reasons)

- **Visual automation builder** (directive feature 4): a drag-and-drop canvas builder is a multi-week frontend project by itself; shipping a half-working canvas would violate the mandate's own "no dead buttons / no placeholder pages" rule. The existing supervisor + reconciler + approval-gate architecture is already the execution engine a builder would drive — deferring the canvas does not block it. Recommended v1 path (documented for follow-up): a rules-based trigger→condition→action layer on the existing job queue, then the visual editor on top.
- **Full UI/UX re-transformation to 10 sections**: the existing 8-page UI was kept and extended (new lead detail + chat tab + CSS system) rather than reskinned — the mandate's own rule ("do not replace existing architecture / retain working implementations") outranks the redesign.
- Budget/value fields on leads (needed for non-null expected_value): schema decision deferred to product discussion.

---

## 4. Verification (all executed, results pasted from real runs)

| Check | Command | Result |
|---|---|---|
| Full test suite | `python -m pytest tests/ -q --ignore=tests/integration` | **816 passed, 0 failed** (baseline was 749/10) |
| Eval suite | `OPSMESH_*_PROVIDER=mock python -m opsmesh.eval.runner --scenarios=all` | **32/32 pass** |
| Seed script | `python -m opsmesh.scripts.seed --with-runs` | 6 leads + 6 mock runs processed |
| Live server E2E | uvicorn boot, curl flows | create lead 201 → forecast `insufficient_data` (fresh) → after run: `ok` 0.52 medium + full rationale; memory 4 records with fact/observation provenance; chat handoff → real lead created; injection message → safe reply, no LLM call |
| New routes registered | create_app + route table assert | all 5 new endpoints present |
| Static assets | GET /ui/chat.js | 200, 8.7 KB |

**Known limitations (explicit):**
- The chatbot's mock-provider replies in local mode are fallback text (deterministic by design; real answers need `OPSMESH_LLM_PROVIDER=groq` + a key).
- Forecasting has no historical conversion baseline yet (no data to learn from); it is rule-based with disclosed weights by design.
- In-memory rate limiting is per-process (documented in code; single-instance Render deploy is fine; Redis noted as the multi-worker path).
- External integrations requiring credentials to verify live: Groq, Exa, Resend, HubSpot (all unchanged from before; mock-verified only).

---

## 5. ZIP delivery

`OpsMesh-2.0-Upgrade.zip` contains:

```
Apply-OpsMesh.ps1              safe applier (structure check, SHA-256 conflict
                               detection, timestamped backup, applied-manifest)
Test-OpsMesh.ps1               full local validation (deps, 816 tests, eval, boot smoke)
Rollback-OpsMesh.ps1            restores the backup; removes added files
package-manifest.json          every action (17 modify, 21 add, 1 delete) + purpose
baseline-hashes.json           SHA-256 of every modified file at base commit
files/…                        the payload in exact repo-relative paths
docs/UPGRADE-2.0-REPORT.md      this report
```

**Installation order:** one package, applied once (Apply → Test → git commit/push). Rollback available at any point.

The Apply script never overwrites a modified file whose local hash differs from the package baseline (it warns and skips instead — pass `-Force` to override), never deletes unrelated files, and stores a full timestamped backup that Rollback restores exactly.
