# OpsMesh 2.2 — Fix & Polish Report

**Date:** 2026-12-25
**Base:** `76b64d5` (main, as deployed on Render)

> This release fixes the three failures reported from the 2.1 deployment
> (test runner, demo email, live-demo research), makes REAL email delivery
> work with credentials you already have (SMTP), and redesigns the portal
> around real-data charts. Everything below is verified end to end.

---

## 1. The test runner failure (fixed)

**Symptom:** `Test-OpsMesh.ps1` died with
`ModuleNotFoundError: No module named 'opsmesh'`.

**Root cause:** the script ran `python -m pytest` from the **ZIP extraction
folder**, not the project — pytest collected the package's *partial* copy of
`tests/` (the ZIP only contains changed files), where `opsmesh` is not
importable.

**Fixes:**

- In-repo script: **`scripts/ps/Test-OpsMesh.ps1`** — `Push-Location $ProjectRoot`
  before every phase; also now checks `/api/v1/stats` + `/api/v1/email/status`
  in the boot smoke.
- **Root `conftest.py`** — inserts the repo root into `sys.path`, so
  `import opsmesh` works no matter how pytest is invoked.
- **`pyproject.toml`** — real `[build-system]` + package list; the Test script
  now runs `pip install -e .` so the package is importable from anywhere.

Run it:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\ps\Test-OpsMesh.ps1 -ProjectRoot "C:\Users\Muler\Desktop\git repositories\OPSMESH"
```

## 2. The "email sent failed" run (fixed)

**Symptom:** run `run_b7cfacdda453` transitioned to **FAILED** with the
truncated error *"Demo mode requires OPSMESH_EMAIL_TEST_RECIPIENT to…"*.

**Root causes (all fixed):**

1. The demo-mode guard ran **before** the mock-provider check, so even a
   *simulated* send was blocked. The guard now applies **only to real-delivery
   providers** (Resend/SMTP carry `REAL_DELIVERY=True`; mock does not).
2. A tripped guard **hard-failed the whole run**. It now records the send as
   **skipped** with an actionable reason; the run completes to SENT and the
   reason is visible in Activity, stats, and the dashboard banner.
3. The worker service never wired the sent-email/history stores, so
   worker-side sends were invisible in Activity/stats. Fixed.
4. Bonus data-loss fix: the SQL lead store never persisted `notes` or
   `score`, so DB-backed deployments showed `--` for scores and lost the
   lead context. Schema + store + guarded migrations now persist both.

## 3. REAL email to REAL recipients (new)

- **New SMTP provider** (`opsmesh/adapters/email/smtp.py`) — real email over
  **Gmail App Password, Breivo, or any company SMTP** using only the
  standard library. Precise, actionable errors (auth vs. connection vs.
  relay), STARTTLS-before-login, `asyncio.to_thread` (never blocks the loop).
- **`GET /api/v1/email/status`** — the truth about the email subsystem:
  provider, kill switch, demo guard, test recipient (masked), last send,
  send counters, and a **guidance checklist**. Secrets are never returned.
- **`POST /api/v1/email/test`** (rate-limited) — sends a REAL test email
  through the configured provider and returns the **exact** provider
  response or error. In demo mode it is restricted to
  `OPSMESH_EMAIL_TEST_RECIPIENT` (an unauthenticated demo must never become
  an open relay).
- **Fail-soft startup** — `provider=resend` without a key no longer crashes
  the app at boot; it falls back to mock with a loud warning and the
  status endpoint says exactly what's missing.

**Verified with a live SMTP sink** (real message, real MIME, real headers):
from `provider=smtp` + kill switch off, `POST /api/v1/email/test` delivered
an actual RFC-822 message to the recipient — the exact path production
leads use.

## 4. Live-demo research (fixed)

Mock providers outside pytest raised `NoFixtureFound`, so every Render-demo
run died at research. The mock now carries a clearly-marked **demo default
response** (installed only outside pytest, never overriding explicit
fixtures), so the pipeline completes: research → qualify → draft → critic →
Gate 2 → send → disposition. The public chatbot also gets an honest
simulated-mode reply.

## 5. Portal redesign (real data, no placeholders)

- New design system (`css/app.css`) + polished shell with an animated
  **EMAIL DEMO/LIVE pill** (fed by `/api/v1/email/status`).
- **Dependency-free SVG chart engine** (`js/charts.js`): animated area,
  donut, funnel, bars, sparkline, KPI count-up — no CDN, no external lib.
- **Dashboard**: 9 animated KPI tiles, leads-per-day area chart, runs-by-state
  donut, lead funnel, lead-source bars, pending approvals, recent runs
  (full error text on hover), DLQ, and an honest email-mode banner.
- **Integrations**: new **Email delivery** card — live status table,
  one-click REAL test send, and copy-paste env recipes (Gmail / Breivo /
  Resend).
- `GET /api/v1/stats` — one real-data feed for all charts (leads by
  disposition/source/day, runs by state, email outcomes, source counters).

## 6. End-to-end verification

- **880 tests pass** (853 before + 27 new: email admin API, stats API,
  SMTP provider, demo-guard regression, notes/score persistence) and
  **32/32 evals pass**.
- **`python -m opsmesh.scripts.e2e_verify`** — 17 checks across 10
  workflows (health, lead source, public hook ingest, dedup, pipeline,
  HITL approval, send record, disposition, stats attribution, forecast,
  memory, activity feed): **17/17 PASS** against a live server + worker.

## 7. What YOU need to do for real emails on Render

1. Merge this branch, `git pull origin main`, run
   `.\scripts\ps\Test-OpsMesh.ps1 -ProjectRoot <path>`.
2. On Render → Environment, add (Gmail example):

   ```text
   OPSMESH_EMAIL_PROVIDER=smtp
   OPSMESH_SMTP_HOST=smtp.gmail.com
   OPSMESH_SMTP_PORT=587
   OPSMESH_SMTP_USER=you@gmail.com
   OPSMESH_SMTP_PASSWORD=<16-char App Password>
   OPSMESH_EMAIL_KILL_SWITCH=false
   OPSMESH_EMAIL_TEST_RECIPIENT=you@gmail.com
   ```

3. Open **Integrations → Email delivery → Send test** — the reply is the
   exact provider response. Check your Gmail inbox.
