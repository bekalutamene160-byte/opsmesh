# OpsMesh 2.3 Upgrade Report — Honest Email Delivery + Resend Webhooks

**Date:** 2026-12-25
**Baseline:** 2.2.1 (`7aeb224`) — 868 tests passing
**This release:** 936 tests passing (68 new), 32/32 eval scenarios passing, ruff clean on all new code

---

## 1. The incident this release fixes

> "I tested it in the lead workflow — it says **sent**, but nothing arrived in my email."

Root-cause analysis found **five silent paths** where the UI said "sent" while no email left the
process, plus one provider-side trap:

| # | Path | Pre-2.3 behavior | Evidence |
|---|------|------------------|----------|
| 1 | `OPSMESH_EMAIL_KILL_SWITCH=true` (the **default**) | send skipped, run still transitions to `SENT` | `supervisor.py:483` accepted `"skipped"` as success |
| 2 | demo mode + `OPSMESH_EMAIL_TEST_RECIPIENT` empty | send skipped (`skipped_demo`), run → `SENT` | `specialists/__init__.py` demo guard |
| 3 | demo mode + lead email ≠ test recipient | same as #2 | same |
| 4 | `OPSMESH_EMAIL_API_KEY` missing → `create_email_provider_safe` falls back to mock | **simulated** send returns `"sent"`, run → `SENT` | `provider_factory.py` fail-soft fallback |
| 5 | Resend test sender `onboarding@resend.dev` → any recipient except the Resend account owner | Resend 403 at send time — but the error shown was `Resend API error: 403` with no explanation | `resend.py` raw-error surfacing |
| 6 | **Local gotcha:** `OPSMESH_DATABASE_PATH` set (the `.env.example` default) → `worker_in_process=auto` started **no worker** for SQLite | the lead's job sat in the queue forever; nothing ran | `app.py` auto = in-memory only |

None of these are provider bugs — OpsMesh was doing exactly what it was configured to do, but it
was **lying about the outcome**. 2.3 makes every path honest and every fix one command away.

## 2. What changed

### 2.1 Honest email delivery tracking (the core fix)

- `RunRecord.email_delivery` + `email_delivery_detail` (new fields): one of
  `real_sent | simulated | skipped_kill_switch | skipped_demo | skipped_no_approval |
  gateway_blocked | failed | unknown` — recorded by the supervisor's `_apply_result` on every
  send path. The run still completes to `SENT` (the demo pipeline must not die) but the truth
  travels with it.
- `SendingSpecialist` now returns a `delivery` code + `reason` on **every** return path.
- `GET /api/v1/runs` and `/api/v1/runs/{id}` expose the fields.
- **UI:** an "Email" column on Leads → lead detail and the Runs page (`Real send` / `Simulated` /
  `Skipped (kill switch)` / `Skipped (demo guard)` / `Blocked` / `Failed`), and the run detail
  shows the delivery detail + provider message id. Shared badge lives in `ui.emailDeliveryBadge`
  (`static/js/app.js`, cache-bust `?v=9` → `?v=10`).
- Mock-simulation runs now say so **in the reason text** ("SIMULATED. No real email left this
  process. Set PROVIDER=resend + API_KEY + KILL_SWITCH=false for real delivery.").

### 2.2 Resend adapter: errors that explain themselves

- `ResendEmailProvider._explain_send_error` parses Resend's JSON error body and maps the three
  most common rejections to a `CAUSE:` + `FIX:` message: the test-sender restriction
  ("only send testing emails to your own email address"), unverified sender domain, and invalid
  API key.
- Network-level failures are now classified correctly: timeouts raise `asyncio.TimeoutError`
  (→ `SEND_UNKNOWN`, reconciler resolves), connection errors raise `TransientError` (→ retry).
- New optional `base_url` constructor arg + `OPSMESH_RESEND_BASE_URL` setting (integration tests
  and provider proxies).

### 2.3 NEW senior-level feature: Resend delivery webhooks (closing the feedback loop)

Before 2.3, OpsMesh's knowledge of an email ended at "Resend accepted the request." Now:

- **`POST /api/v1/webhooks/resend`** ingests Resend's Svix-signed events. Verification implements
  the Svix scheme exactly: HMAC-SHA256 (base64) over `{svix-id}.{svix-timestamp}.{raw body}` with
  the `whsec_` key, multiple space-separated `v1,` signatures (key rotation), a 5-minute replay
  window, and constant-time comparison. Fail closed: no secret configured → 503; bad signature → 401.
- **Event processing** (`opsmesh/resend_webhooks.py`, dependency-free):
  - `sent_emails.status` advances up a **precedence ladder**
    (`sent < delivery_delayed < delivered < clicked/opened < suppressed < bounced < complained`)
    so out-of-order events can never downgrade a status; each change is timestamped
    (`last_event_at`, new column + guarded-ALTER migration for pre-2.3 databases, SQLite AND
    Postgres).
  - the Activity timeline gets an `email_event` entry per status change;
  - **relationship memory** records engagement ("opened our outreach email", "clicked a link")
    and deliverability signals ("bounced", "marked as spam") — the agent's next run knows how
    the lead responded;
  - **SEND_UNKNOWN resolution with conclusive evidence**: `email.sent`/`email.delivered` → run
    `SENT`; `email.bounced`/`email.failed`/`email.suppressed` → run `FAILED` (the same
    Correction-3 evidence standard as the poll-based reconciler, delivered instantly);
  - **idempotent**: bounded `svix-id` dedupe cache (Resend retries keep the same id) + every
    downstream effect is idempotent on its own.
- Config: `OPSMESH_RESEND_WEBHOOK_SECRET` (documented in `.env.example`, README, and the
  Settings/Integrations pages show `webhook_configured`).
- Store additions: `get_by_message_id` + `update_delivery_status` on both the in-memory and
  SQLite sent-email stores.

### 2.4 NEW: Email Doctor (`python -m opsmesh.scripts.email_doctor`)

One command walks the exact decision tree the SendingSpecialist uses and prints PASS/FAIL/WARN
per check with the precise fix — provider, key format, kill switch, demo guard, sender identity
(including the resend.dev trap), provider construction, and webhook secret. `--live` verifies the
API key and domain-verification status against `GET api.resend.com/domains`; `--live --send`
sends a REAL test email through the app's own provider stack. Exit code 1 on any critical FAIL —
CI-able.

### 2.5 Worker auto-start fix for local dev (silent killer #6)

`OPSMESH_WORKER_IN_PROCESS=auto` now starts the in-process worker for **SQLite** too (both are
single-process local setups). Before, `OPSMESH_DATABASE_PATH=./opsmesh.db` (the `.env.example`
default) meant **no worker at all** and leads sat in the queue forever. Postgres deployments keep
`auto = off` (separate worker service, as in `render.yaml`).

### 2.6 Portal upgrades

- **Settings page**: new "Email delivery" card — provider requested vs effective, kill switch,
  demo guard, test recipient, sender identity, webhook status, send counters — plus a one-click
  **Send real test email** button with the exact provider response/error + guidance.
- **Integrations page**: webhook row + delivered/opened/bounced counters in the send summary.
- Activity tab badges for the full delivery lifecycle (`delivered`, `opened`, `clicked`,
  `bounced`, `complained`, `suppressed`, `delivery_delayed`).

### 2.7 Docs

- README: "Email delivery — making it REAL with Resend" — the 5-line recipe, the test-sender
  trap, the five-silent-causes table, the doctor, and the webhook setup.
- `.env.example`: Resend-first email section + webhook secret + worker-in-process explanation.

## 3. Test evidence

- **936 passed** (868 baseline + 68 new), 5 skipped (real-provider tests needing live keys), 32/32 evals.
- New suites:
  - `tests/unit/test_resend_webhooks.py` — signature verification (valid/tampered/stale/rotated
    keys/plain-secret fallback), processor semantics (precedence, duplicates, memory,
    SEND_UNKNOWN both directions), route auth (503/401/200/duplicate/400).
  - `tests/unit/test_email_delivery_honesty.py` — pins the incident: all four silent paths
    produce honest codes at the specialist level AND through the supervisor; API exposure.
  - `tests/unit/test_resend_provider_errors.py` — every error explanation contract.
  - `tests/integration/test_resend_e2e.py` — **the full loop against a real HTTP fake-Resend**:
    lead → pipeline → Gate 1 → Gate 2 approve → gateway-enforced send → real HTTP POST received
    by fake Resend → run `SENT` with `email_delivery=real_sent` → signed `delivered` webhook →
    Activity status `delivered` → signed `opened` webhook → status `opened` + memory → lead
    `contacted`. This test makes the reported bug impossible to reintroduce silently.
  - SQLite migration test: a 2.2-vintage database gains `last_event_at` and accepts webhook updates.
- `opsmesh/scripts/e2e_verify.py` now also asserts `email_delivery` honesty (step 6) and the
  webhook endpoint's fail-closed behavior (step 11).

## 4. Upgrade path (from 2.2.1)

1. Replace the source tree (or `git pull`). No dependency changes.
2. Existing SQLite/Postgres databases migrate automatically at startup (`last_event_at`).
3. In `.env` (or Render env), set the five lines from the README recipe. Nothing else changes;
   every default that made email silently not-work is now loudly reported instead.

## 5. Files changed

**Modified (24):** `.env.example`, `README.md`, `opsmesh/adapters/db/connection.py`,
`opsmesh/adapters/db/schema.py`, `opsmesh/adapters/db/sqlite_activity_stores.py`,
`opsmesh/adapters/email/resend.py`, `opsmesh/adapters/provider_factory.py`, `opsmesh/api/app.py`,
`opsmesh/api/routes/email_admin.py`, `opsmesh/api/routes/runs.py`, `opsmesh/config.py`,
`opsmesh/models.py`, `opsmesh/scripts/e2e_verify.py`, `opsmesh/sent_email_store.py`,
`opsmesh/specialists/__init__.py`, `opsmesh/supervisor.py`, `opsmesh/worker.py` (unchanged —
factory flows through), `opsmesh/static/{activity,approvals,dashboard,integrations,landing,
leads,login,runs,settings}.html`, `opsmesh/static/js/app.js`,
`tests/unit/test_sqlite_activity_stores.py`

**New (7):** `opsmesh/resend_webhooks.py`, `opsmesh/api/routes/resend_webhook.py`,
`opsmesh/scripts/email_doctor.py`, `tests/unit/test_resend_webhooks.py`,
`tests/unit/test_email_delivery_honesty.py`, `tests/unit/test_resend_provider_errors.py`,
`tests/integration/test_resend_e2e.py`
