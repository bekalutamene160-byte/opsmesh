# OPSMESH

[![CI](https://github.com/bekalutamene160-byte/opsmesh/actions/workflows/ci.yml/badge.svg)](https://github.com/bekalutamene160-byte/opsmesh/actions/workflows/ci.yml)
[![Tests](https://img.shields.io/badge/tests-957%20passed-brightgreen)](#testing)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)](#platform-support)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**Evidence-aware, human-supervised B2B lead-to-opportunity operations agent.**

OPSMESH researches each inbound lead, qualifies it, drafts a personalized outreach email, then **pauses for a human approval** before anything sends. Every action is checkpointed, every email is gated by a signed approval, every claim is checked against evidence, and every tool call routes through a policy-enforcing gateway.

- **Two human gates**: Gate 1 pauses when research is insufficient; Gate 2 pauses before any email is sent.
- **Approve from your inbox (2.4)**: each pause can email you a signed one-click decision link — approve, request changes, or reject from your phone, no sign-in. The link is single-use, expiring, and grants exactly one decision.
- **Durable by default (2.4)**: SQLite at `./data/opsmesh.db` out of the box — leads, runs, approvals, and email history survive restarts and redeploys. Postgres for scale.
- **Hardened tool gateway**: approvals are payload-hash-bound, single-use, workspace-scoped, and rate-limited — a forged or replayed send is rejected before the provider is ever called.
- **Input + output guardrails**: PII is redacted before the LLM sees it, prompt-injection patterns are blocked, drafts are length-capped and recipient-validated.
- **32-scenario eval suite**: deterministic, no API keys, runs in CI.
- **AI Relationship Memory + Forecasting (2.0)**: durable per-lead facts make follow-ups smarter; explainable conversion estimates with auditable rationale — never invented figures.
- **Website AI Chatbot (2.0)**: a token-gated chat widget that answers from your own knowledge text and hands off conversations to the pipeline as real leads.

---

## Screenshots

| Dashboard — KPIs + pending approvals | Leads — scored, attributed, honest email column |
| --- | --- |
| ![Dashboard](docs/screenshots/dashboard.png) | ![Leads](docs/screenshots/leads.png) |

| Approvals — Gate 2 queue | Approve from email (2.4) — no sign-in needed |
| --- | --- |
| ![Approvals](docs/screenshots/approvals.png) | ![Approve from email](docs/screenshots/approve.png) |

| Activity — email + lead history timeline | About & docs (2.4) — the whole story in one page |
| --- | --- |
| ![Activity](docs/screenshots/activity.png) | ![About](docs/screenshots/about.png) |

> The screenshots are live captures from the reference build (mock providers, seeded demo data) — every page you see is served by the same FastAPI app you run locally with `make demo`. The full gallery (runs, integrations) is in `docs/screenshots/`.

---

## Why not Clay / Instantly / 11x / Outreach?

Researched December 2026 (pricing verified on each vendor's site):

| Platform | Model | Human approval before send? | Self-host? | Price signal |
| --- | --- | --- | --- | --- |
| Clay | Enrichment + sequencing, credit-based | No built-in per-email gate | No | $50–495/mo + opaque credits (~$0.30–1.00/record) |
| Instantly.ai | Cold-email volume engine | Autonomous (their own blog flags the spam risk) | No | $47–358/mo |
| Outreach / Salesloft | Enterprise engagement | Cadence-based, human-executed | No | ~$100–160/user/mo, annual + platform fees; quote-only |
| Artisan (Ava) | "Autonomous AI BDR" | Autonomy is the pitch | No | ~$250–600/mo, unpublished |
| 11x (Alice) | AI SDR agents | Autonomous | No | from $36,000/yr, annual only |
| **OpsMesh** | **Self-hosted lead operations** | **Mandatory — both gates** | **Yes (MIT)** | **$0 software, BYO provider keys** |

The differentiation, concretely:

1. **Approval-gated autonomy as the product**, not a mode — hybrid "AI drafts, human approves" is the pattern that actually sustains domain reputation.
2. **Self-hosted data sovereignty** — lead PII and CRM credentials never leave your infrastructure.
3. **Radical price transparency** — no per-seat, no credits, no annual lock.
4. **Cryptographic audit trail** — payload-hash-bound, single-use approvals prove who approved what, when, and how.
5. **Verifiable quality** — a public eval suite replaces marketing claims; regressions are detectable, not anecdotal.

---

## How it works

```
Lead arrives (manual / webhook / lead source / embed widget / chat handoff)
   ↓
RESEARCH  →  QUALIFY  →  DRAFT  →  CRITIC  →  AWAITING_APPROVAL (Gate 2)
   (Exa)      (Groq)     (Groq)    (Groq)         ↓ human approves
                                          SENDING → CRM_UPDATING → SENT
                                          (Resend)   (HubSpot)
```

- If research is insufficient → **Gate 1** (AWAITING_EVIDENCE_REVIEW), human decides whether to proceed, request more info, or stop.
- If the critic rejects → draft retries (max 2) with feedback, then fails closed.
- If the human rejects at Gate 2 → run ends, no email sent.
- Every state transition is validated against a 16-state machine; no illegal transition is ever persisted.

## Tech stack

| Layer | Choice |
|---|---|
| Web framework | FastAPI 0.115 + Uvicorn |
| LLM | Groq (GPT-OSS 120B) |
| Research | Exa web search |
| Email | Resend |
| CRM | HubSpot |
| Database | SQLite (dev) / Postgres (prod) via aiosqlite + SQLAlchemy |
| Frontend | Static HTML/CSS/JS (no build step) |
| Auth | Single-user demo mode / Google OAuth + session JWT |
| Eval | 32 deterministic scenarios, mock providers |

---

## Project structure

```
opsmesh/
├── opsmesh/
│   ├── api/              # FastAPI app + routes
│   │   ├── app.py        # App factory (CORS, lifespan, static mount, public-CORS middleware)
│   │   ├── auth.py       # Session JWT verification + demo/dev auth
│   │   └── routes/       # leads, runs, approvals, webhook, tally, dashboard, integrations
│   ├── adapters/         # Provider adapters
│   │   ├── db/           # SQLite + Postgres stores (lead_store, state_store, approval_store, …)
│   │   ├── llm/          # Groq + mock providers
│   │   ├── research/     # Exa + mock providers
│   │   ├── email/        # Resend provider
│   │   └── crm/          # HubSpot provider
│   ├── specialists/      # Research, Qualify, Draft, Critic, Sending, CRM (LLM-driven)
│   ├── guardrails/       # Input + output guardrails (PII, injection, length, recipient, schema)
│   │   ├── base.py       # GuardrailChain + 3-valued result (passed/failed/error)
│   │   ├── input.py      # PIIRedactor + PromptInjectionHeuristic
│   │   ├── output.py     # OutputSchemaValidator, GroundingChecker, LengthCap, RecipientValidator
│   │   └── wiring.py     # Connects the chains to the runtime specialists
│   ├── eval/             # Eval runner + 32 scenarios + mock specialists
│   │   ├── runner.py     # EvalRunner (argparse CLI, auto-approves Gate 2 to exercise sends)
│   │   ├── scenarios.jsonl  # 32 scenarios: happy path, budget, security, failure-injection
│   │   └── mocks.py      # EvalResearchSpecialist … EvalCRMUpdatingSpecialist
│   ├── supervisor.py     # The orchestrator (dynamic step loop, checkpoint/resume)
│   ├── state_machine.py  # 16-state machine + transition validation
│   ├── approval_gate.py  # Gate 1 + Gate 2 (request/decide/resume, single-use consumption)
│   ├── approval_store.py # Atomic verify_and_consume (8 checks, CAS under lock)
│   ├── tool_gateway.py   # Policy enforcement: scope/approval/hash/allowlist/rate-limit/idempotency/audit
│   ├── worker.py         # Background worker loop (lease-based job queue)
│   ├── models.py         # Pydantic models (RunRecord, Lead, DraftResult, …)
│   ├── config.py         # Settings (env-prefixed, fail-closed in production)
│   └── static/           # Frontend (dashboard, leads, runs, approvals, integrations, embed.js)
├── tests/                # Unit + integration tests
├── alembic/              # Database migrations
├── scripts/              # opsmesh.scripts — seed, db_reset, test_webhook_client (runnable via python -m)
├── render.yaml           # Render deployment blueprint
├── Makefile              # demo, test, eval, ci, lint, db-* targets
├── requirements.txt      # Pinned dependencies
└── .env.example          # Configuration template
```

---

## Quick start

```bash
# Clone
git clone https://github.com/yourusername/opsmesh.git
cd opsmesh

# Create venv + install deps
python -m venv venv
source venv/bin/activate        # Linux/Mac
# .\venv\Scripts\Activate.ps1   # Windows
pip install -r requirements.txt

# Configure
cp .env.example .env
# Edit .env — set OPSMESH_LLM_API_KEY (Groq) + OPSMESH_EXA_API_KEY at minimum.
# Mock providers are used for any key left blank, so you can explore the UI
# before wiring real providers.

# Run the API + in-process worker (one command, demo mode)
uvicorn opsmesh.api.app:create_app --factory --host 0.0.0.0 --port 8000 --reload

# Or run the worker separately (production)
python -m opsmesh.worker

# Open http://localhost:8000/  →  a first-run hero explains the 3-step flow.
```

> **Zero-config durability (2.4):** with no database env vars at all, data lives in `./data/opsmesh.db` and survives restarts. Demo mode (`OPSMESH_ACCESS_MODE=single_user_demo`, the default) runs the worker in-process and skips auth. No API keys are required to explore — mock providers return deterministic data and the email kill switch is ON by default. See **About & docs** in the app for the full walkthrough.

---

## Configuration

All configuration is via environment variables (prefix `OPSMESH_`). See `.env.example` for the full list.

### Providers

| Variable | Description |
|---|---|
| `OPSMESH_LLM_API_KEY` | Groq API key (`gsk_...`). Blank → mock LLM. |
| `OPSMESH_EXA_API_KEY` | Exa API key for web research. Blank → mock. |
| `OPSMESH_EMAIL_API_KEY` | Resend API key (`re_...`). Blank → mock. |
| `OPSMESH_CRM_API_KEY` | HubSpot private app token. Blank → mock. |
| `OPSMESH_DATABASE_URL` | Postgres connection string (prod/multi-instance). Blank → durable SQLite at `./data/opsmesh.db`. |
| `OPSMESH_DATABASE_PATH` | `./data/opsmesh.db` (default) — move the SQLite file anywhere. `:memory:` = ephemeral (tests only). |

### Approvals from your inbox (OpsMesh 2.4)

| Variable | Default | Description |
|---|---|---|
| `OPSMESH_NOTIFY_EMAIL_TO` | *(empty)* | Where approval-request emails go (your inbox). Empty → no emails; the dashboard badge remains the surface. |
| `OPSMESH_PUBLIC_BASE_URL` | *(empty)* | This deployment's public URL (e.g. `https://opsmesh.yourco.com`) — used to build absolute links in notification emails. |

With both set and a real email provider configured, every Gate 1/Gate 2 pause sends a signed one-click decision link: open it on your phone, see the draft, approve / request changes / reject — no sign-in. The link is HMAC-signed against the approval id, single-use, expiring, and grants exactly one decision (the same payload-hash-bound guarantees as a dashboard decision, audited as `email_link:...`).

### Integrations (connect your website)

| Variable | Description |
|---|---|
| `OPSMESH_WEBHOOK_SECRET` | HMAC secret for the generic webhook (`/events/new_lead`). |
| `OPSMESH_TALLY_WEBHOOK_SECRET` | HMAC secret for the Tally webhook (`/events/tally`). |
| `OPSMESH_PUBLIC_TOKEN` | Publishable token for the embed widget (`/public/lead`). Safe to expose in browser JS — can only create leads. Blank → embed endpoint disabled. |
| `OPSMESH_CORS_ALLOWED_ORIGINS` | Comma-separated explicit origins for the dashboard API. (The public embed path allows `*` independently.) |

### Safety

| Variable | Default | Description |
|---|---|---|
| `OPSMESH_EMAIL_KILL_SWITCH` | `true` | Blocks all real email sends. Set `false` after configuring a real provider (SMTP or Resend) and setting `OPSMESH_EMAIL_TEST_RECIPIENT`. |
| `OPSMESH_PRODUCTION_MODE` | `false` | When `true`, fails closed if the database or webhook secret is not configured. |
| `OPSMESH_ACCESS_MODE` | `single_user_demo` | `single_user_demo` (no auth) or `multi_user` (Google OAuth + session JWT). |

---

## Email delivery — making it REAL with Resend (OpsMesh 2.3)

The portal tells you the truth about email at all times (**Settings → Email delivery**,
**Integrations → Email delivery** and **Settings → Email delivery**):

- **Status** — provider requested vs. *effective* (did the mock fallback trip?), kill switch,
  demo-mode guard, test recipient, sender identity, webhook, recent send outcomes.
- **Send test** — one click sends a REAL email through the configured provider and shows the
  exact provider response (or the exact error + what to fix). In demo mode the test send is
  restricted to `OPSMESH_EMAIL_TEST_RECIPIENT` so a public demo can never be an open relay.
- **The Email column** — every run now carries the honest send outcome (`Real send` /
  `Simulated` / `Skipped: kill switch` / `Skipped: demo guard` / `Failed`) on the Leads and
  Runs pages. A lead marked "sent" can no longer silently mean "no email left the process".

### Email limitations at a glance (read this before filing "it didn't send")

| Mode | Who can receive | What you must set | Where it breaks |
| --- | --- | --- | --- |
| **Mock (default)** | Nobody — simulated only | Nothing | Nothing to break; EMAIL DEMO pill + Simulated badge everywhere |
| **Resend test sender** (`onboarding@resend.dev`) | **Only the exact address you signed up to Resend with** | provider=resend, key, kill switch=false, test recipient = your Resend login | Any other recipient → Resend 403 (the UI shows the full CAUSE + FIX text) |
| **Resend verified domain** | Anyone | + domain verified at resend.com/domains + `OPSMESH_WORKSPACE_SENDER_IDENTITY=you@yourdomain.com` | Until DKIM/SPF verify, sends stay rejected — check the dashboard |
| **SMTP (Gmail/Brevo/company relay)** | Anyone your relay allows | provider=smtp, host/port/user/password | Gmail needs a 16-char App Password — a login password is rejected |
| **Demo-mode relay guard** | Only `OPSMESH_EMAIL_TEST_RECIPIENT` | (applies on top of any real provider in demo mode) | Lead contact ≠ test recipient → send is skipped with the badge, not silently lost |

The three `false`-looking outcomes are **by design** and always visible: the kill switch
(default ON) blocks every real send; the demo guard prevents a public demo from being an
open relay; the mock fallback keeps the pipeline alive without keys. Flip each one
deliberately with the 5 lines below.

### The 5 lines that make Resend real

```env
OPSMESH_EMAIL_PROVIDER=resend
OPSMESH_EMAIL_API_KEY=re_xxx                       # resend.com/api-keys
OPSMESH_EMAIL_KILL_SWITCH=false                    # default is true — sends blocked!
OPSMESH_EMAIL_TEST_RECIPIENT=you@yourmail.com      # demo guard: lead contact_email must equal this
OPSMESH_WORKSPACE_SENDER_IDENTITY="OpsMesh <onboarding@resend.dev>"
```

**Resend's test-sender rule:** `onboarding@resend.dev` can ONLY deliver to the exact email
address you signed up to Resend with — any other recipient is rejected with a 403 (the UI shows
the full explanation). To send to anyone, verify a domain at
[resend.com/domains](https://resend.com/domains) and set the sender identity to it.

### "It says sent but nothing arrived" — the 5 silent causes, all fixed in 2.3

| Cause | What happened before | What happens now |
| --- | --- | --- |
| Kill switch on (the default) | run shows `sent`, no email | run shows `sent` + **Skipped (kill switch)** badge |
| Demo mode, no test recipient | run shows `sent`, no email | **Skipped (demo guard)** badge + exact fix |
| Lead email ≠ test recipient | run shows `sent`, no email | **Skipped (demo guard)** badge + exact fix |
| API key missing → mock fallback | run shows `sent`, simulated | **Simulated** badge + Settings shows `provider_effective: mock` |
| resend.dev sender → other recipient | provider 403 | run **Failed** with the full CAUSE/FIX message |

Diagnose everything in one command:

```powershell
python -m opsmesh.scripts.email_doctor --live          # key + domain verification checks
python -m opsmesh.scripts.email_doctor --live --send   # + a REAL test email
```

### Delivery webhooks — closing the feedback loop (new in 2.3)

OpsMesh no longer stops knowing about an email once Resend accepts it. Create a webhook in the
Resend dashboard (URL `https://<your-host>/api/v1/webhooks/resend`, all `email.*` events) and
set the signing secret:

```env
OPSMESH_RESEND_WEBHOOK_SECRET=whsec_...
```

Every event is verified with the Svix scheme (HMAC-SHA256 over `svix-id.svix-timestamp.body`,
5-minute replay window, constant-time compare), deduplicated by `svix-id`, and then:

- the **Activity tab** advances live: `sent → delivered → opened/clicked` (or `bounced`,
  `complained`, `suppressed`, `delivery_delayed`) — statuses only move UP the ladder, so
  out-of-order events can't downgrade one;
- **relationship memory** records engagement ("opened our outreach email") and deliverability
  signals ("bounced", "marked as spam") — the agent's next run knows how the lead responded;
- a run stuck in **SEND_UNKNOWN** is resolved the moment the provider's own event stream
  provides conclusive evidence (delivered → `SENT`, bounced/failed/suppressed → `FAILED`) —
  the same Correction-3 evidence standard as the poll-based reconciler, delivered instantly.

Alternative provider: **SMTP** (`OPSMESH_EMAIL_PROVIDER=smtp`) works with Gmail App Passwords,
Brevo, or a company relay — see `.env.example` for recipes. Both providers need
`OPSMESH_EMAIL_KILL_SWITCH=false`.

---

## Connect your website

Five ways to feed leads into OPSMESH automatically. Open **Integrations → Connect your website** in the dashboard for copy-paste snippets. The simplest is **Lead sources** — no HMAC, no backend, works with any form tool.

### 1. Lead sources (OpsMesh 2.0 — the simple integration)

Create a named source in **Integrations → Lead sources** (e.g., "Website contact form", "Zapier → Facebook Lead Ads") and OpsMesh mints a unique ingest URL:

```text
POST https://YOUR_HOST/api/v1/hooks/lead/<32-char-token>
```

The token is embedded in the URL (like Zapier's catch hook) so external form tools that cannot sign HMACs can POST directly:

```bash
curl -X POST https://YOUR_HOST/api/v1/hooks/lead/TOKEN \
  -H "Content-Type: application/json" \
  -d '{"company":"Acme Corp","contact_email":"founder@acme.com","submission_id":"sub-1"}'
# → 202 {"status":"accepted","lead_id":"...","run_id":"..."}
```

Every submission starts the normal pipeline (research → qualify → draft → critic → your approval → send) and is attributed: the Leads page shows `webhook · via <source name>`. The portal shows per-source delivery stats (accepted / duplicates / suppressed / rejected / last event), a **Send test lead** button, **Rotate URL** (revokes the old URL instantly), enable/disable, and delete. Unknown token → 404; disabled source → 410; duplicate `submission_id`s are ignored automatically. Management API: `GET/POST/PATCH/DELETE /api/v1/lead-sources[/{id}]`, `POST /api/v1/lead-sources/{id}/rotate`, `POST /api/v1/lead-sources/{id}/test`.

### 2. Webhook (server-side, HMAC-signed) — for sites with a backend

```bash
BODY='{"company":"Acme Corp","contact_email":"founder@acme.com","submission_id":"uuid-1"}'
SECRET='your-opsmesh-webhook-secret'
SIG=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$SECRET" | awk '{print $NF}')
curl -X POST https://YOUR_HOST/api/v1/events/new_lead \
  -H "Content-Type: application/json" \
  -H "X-Signature: $SIG" \
  --data-raw "$BODY"
# → 202 {"status":"accepted","lead_id":"...","run_id":"..."}
```

Duplicate `submission_id`s are ignored automatically.

### 3. Embed widget (no backend) — for static sites

Set `OPSMESH_PUBLIC_TOKEN=pk_live_xxxxx` on the server (a publishable key, Stripe-style — safe to expose in browser JS; it can only create leads). Then add to any HTML page:

```html
<script src="https://YOUR_HOST/ui/embed.js" async></script>
<div id="opsmesh-form"
     data-token="pk_live_xxxxx"
     data-lead-type="individual"
     data-heading="Get in touch"
     data-color="#6366f1"></div>
```

The widget auto-derives the endpoint from where `embed.js` loads (no `data-endpoint` needed). It renders a styled form, validates the email server-side and client-side, traps bots with a hidden honeypot, and POSTs to `/api/v1/public/lead` (CORS-open, rate-limited 10/min, constant-time token compare). Optional attributes: `data-redirect`, `data-color`, `data-heading`, `data-subheading`, `data-lead-type` (`company` | `individual`). Check whether it's live: `GET /api/v1/public/status` → `{"enabled": true}`. The Integrations page has a **Generate token** button and a **Send test lead** button that prove the flow end-to-end.

### 4. Tally form

Tally does **not** sign webhooks, so put the secret in the URL path. Set `OPSMESH_TALLY_WEBHOOK_SECRET=tok_xxx` on the server, then in Tally → Integrations → Webhooks, paste `https://YOUR_HOST/api/v1/events/tally/tok_xxx`. Every submission becomes a researched lead (company/individual auto-detected from the fields). The HMAC variant `POST /api/v1/events/tally` (with a `tally-signature` header) is also available for providers that do sign payloads.

### 5. AI chat widget (OpsMesh 2.0)

An AI assistant embedded on your site. It answers from your own knowledge text (`OPSMESH_CHATBOT_KNOWLEDGE`), keeps the conversation, and when a visitor asks for a person it creates a real OPSMESH lead (source `website_chat`) carrying the transcript. It reuses the same publishable token as the embed form:

```html
<script src="https://YOUR_HOST/ui/chat.js" async></script>
<div id="opsmesh-chat"
     data-token="pk_live_xxxxx"
     data-title="Chat with us"
     data-greeting="Hi! How can we help?"></div>
```

Security model: token-gated (`OPSMESH_PUBLIC_TOKEN`, constant-time compare), rate-limited 30/min per IP, every visitor message is screened by the PromptInjectionHeuristic **before** the LLM sees it, and the chatbot can only answer + create leads — never read, send, or approve. Conversation history persists in the `chat_messages` table and is visible on the lead's detail page after handoff.

## OpsMesh 2.0 — relationship memory + forecasting

**AI Relationship Memory** (`opsmesh/memory.py`): when a run finishes, the worker extracts deterministic facts (qualification verdict + score, evidence volume, drafted subject, sent/failed/rejected outcome) into the `lead_memory` table, deduplicated by content hash. The DraftSpecialist injects the most recent records into every drafting prompt as a `RELATIONSHIP CONTEXT` block, so follow-ups never repeat a sent message and reference the actual history. Three provenance kinds are kept distinct: `fact` (structured data), `observation` (what happened), `inference` (AI-generated — reserved, never silently mixed). API: `GET/DELETE /api/v1/leads/{id}/memory` (retention control included).

**Opportunity Forecasting** (`opsmesh/forecast.py`): a deterministic, weighted-rules engine that turns evidence the platform already produced into a conversion estimate. Every contribution is listed in the rationale ("Why this estimate") with its weight and evidence, probabilities are capped at 0.92, a lead with no completed research returns `insufficient_data` with **no** probability, and `expected_value` is omitted with an explicit note rather than invented (no deal-size data is captured yet). Risk indicators (failed runs, staleness, weak ICP fit, human rejection) and a recommended next action are included. API: `GET /api/v1/leads/{id}/forecast` (rendered on the lead detail page).

---

## Guardrails

OPSMESH runs defense-in-depth at three layers:

### Input guardrails (before the LLM sees lead fields)

Wired into `ResearchSpecialist` and `DraftSpecialist` via `guardrails/wiring.py`:

- **PIIRedactor** — masks emails (`u***@domain.com`), phones, credit cards in the prompt. The DB stores raw PII for the operator; only the LLM-bound payload is redacted.
- **PromptInjectionHeuristic** — blocks known injection patterns ("ignore previous instructions", "you are now", etc.) in company name / notes. On detection, the run routes to Gate 1 for human review (fail-safe, not auto-fail).

### Output guardrails (before a draft becomes an approval payload)

Wired into `DraftSpecialist`:

- **OutputSchemaValidator** — LLM output must match the `DraftResult` schema.
- **LengthCap(250)** — draft body hard-capped at 250 words.
- **RecipientValidator** — draft recipient must match the lead's contact email (prevents a compromised LLM from swapping the recipient post-approval).

### Tool gateway (at every side-effecting tool call)

`tool_gateway.py` enforces, on every `send_email` / `update_lead_status`:

1. Tool exists + policy lookup (unknown tool → rejected).
2. Auth scope check (`email.send`, `crm.write`, …).
3. Approval existence / expiration / consumption / APPROVED status / workspace match / run match / action match / **payload_hash match** (8 checks, atomic CAS under lock).
4. Arg allowlist (e.g. `update_lead_status.status` constrained to 5 values).
5. Per-tool, per-workspace rate limit.
6. Idempotency (dedup concurrent/replayed calls).
7. Suppressed-contact enforcement (human approval does NOT override).
8. Audit log (success + every rejection reason).

The approval ID alone never authorizes a send — the payload hash binds the approved content to the actual send.

---

## Eval

OPSMESH ships a deterministic eval suite — **32 scenarios**, no API keys required, runs in ~2 seconds.

```bash
make eval
# or
OPSMESH_LLM_PROVIDER=mock python -m opsmesh.eval.runner --scenarios=all --output=eval_results.jsonl
```

The runner spins up a fresh `InMemoryStateStore` + mock specialists per scenario, drives the real `Supervisor.run()`, auto-approves Gate 2 where needed to exercise the send step, and asserts on final state. Exit code is 0 (all pass) or 1 (any fail).

| Category | Scenarios | What they cover |
|---|---|---|
| Happy path | 001–006 | qualified → awaiting_approval → sent |
| Budget | 007–009 | token / cost / tool-call limits → failed |
| Checkpoint/resume | 010, 014 | crash recovery, resume after human approve |
| Human gate | 015 | reject at Gate 2 → rejected |
| Security | 016–023 | injection, suppression, dedup, cross-workspace, gate mismatch, payload tamper, fake approval, expired approval |
| Failure injection | 024–032 | LLM/Exa/Resend/HubSpot timeouts + failures, malformed JSON, empty content, word-limit, unknown verdict |

Run `make ci` to gate merges on test + eval together.

---

## API endpoints

| Method | Path | Description |
|---|---|---|
| GET | `/` | Landing page |
| GET | `/ui/dashboard.html` | Dashboard (first-run hero + KPIs + pending approvals) |
| GET | `/ui/leads.html` | Leads list + create (company or individual) |
| GET | `/ui/runs.html` | Runs list + detail + timeline |
| GET | `/ui/approvals.html` | Approvals list (inline subject + recipient) + decision |
| GET | `/ui/integrations.html` | Provider health + lead-source manager + connect-your-website snippets |
| GET | `/ui/embed.js` | Drop-in lead-capture widget for external sites |
| GET | `/ui/chat.js` | Drop-in AI chat widget for external sites (OpsMesh 2.0) |
| GET | `/api/v1/lead-sources` | List lead sources with delivery stats (OpsMesh 2.0) |
| POST | `/api/v1/lead-sources` | Create a named lead source (mints the ingest token) |
| PATCH | `/api/v1/lead-sources/{id}` | Rename / enable / disable a source |
| DELETE | `/api/v1/lead-sources/{id}` | Delete a source (its URL dies immediately) |
| POST | `/api/v1/lead-sources/{id}/rotate` | Rotate the ingest token (old URL dies) |
| POST | `/api/v1/lead-sources/{id}/test` | Send a synthetic test lead through the real ingest path |
| POST | `/api/v1/hooks/lead/{token}` | Public per-source ingest (Zapier-style URL token; 202/404/410) |
| GET | `/api/v1/leads/{id}/memory` | Relationship memory records for a lead (OpsMesh 2.0) |
| DELETE | `/api/v1/leads/{id}/memory` | Retention control — clear a lead's memory |
| GET | `/api/v1/leads/{id}/forecast` | Evidence-based opportunity forecast (OpsMesh 2.0) |
| GET | `/api/v1/public/chat/status` | Whether the chatbot endpoint is enabled |
| POST | `/api/v1/public/chat` | Chatbot turn (token-gated, injection-screened, rate-limited) |
| GET | `/health` | Liveness probe |
| GET | `/api/v1/health` | Detailed health |
| GET | `/api/v1/leads` | List leads (paginated) |
| POST | `/api/v1/leads` | Create lead manually |
| GET | `/api/v1/runs` | List runs (filterable) |
| GET | `/api/v1/runs/{id}` | Run detail |
| GET | `/api/v1/runs/{id}/timeline` | Run timeline |
| GET | `/api/v1/approvals` | List pending approvals (with subject + recipient) |
| GET | `/api/v1/approvals/{id}` | Approval detail |
| POST | `/api/v1/approvals/{id}/decision` | Submit decision (approve / reject / request_changes) |
| GET | `/api/v1/integrations` | Provider status |
| GET | `/api/v1/dashboard` | Dashboard data |
| POST | `/api/v1/events/new_lead` | HMAC webhook (generic, server-side) |
| POST | `/api/v1/events/tally` | Tally webhook (HMAC-signed variant) |
| POST | `/api/v1/events/tally/{token}` | Tally webhook (URL-token variant — Tally doesn't sign) |
| GET | `/api/v1/public/status` | Whether the embed endpoint is enabled (no token leak) |
| POST | `/api/v1/public/lead` | Public lead endpoint (embed widget, token-gated, CORS-open, honeypot) |

---

## State machine

OPSMESH uses a 16-state state machine with strict transition validation. No illegal transition is ever persisted.

```
NEW → RESEARCHING → QUALIFYING → DRAFTING → CRITIC → AWAITING_APPROVAL (Gate 2)
                                                              ↓ (approve)
                                                          SENDING → CRM_UPDATING → SENT
```

Gate 1 (AWAITING_EVIDENCE_REVIEW) pauses when research is insufficient. Gate 2 (AWAITING_APPROVAL) pauses before any email is sent. Both require human decisions to resume. The supervisor's dynamic step loop recomputes the next step each iteration, so a critic rejection correctly routes back to drafting (no stale-plan bug).

---

## Testing

```bash
# Unit + integration tests (mock providers)
python -m pytest tests/ -q
# 957 passed, 5 skipped (including the lead-sources API, the Resend
# delivery-webhook suite, the full fake-Resend E2E loop, the cross-platform
# SQLite cancellation-safety regressions, the durability-by-default suite,
# and the signed approval-link + email-notifier tests)

# Eval suite (32 scenarios)
make eval

# CI gate (tests + eval, both dependency matrices)
make ci

# Integration tests (require real API keys)
OPSMESH_LLM_API_KEY=gsk_... OPSMESH_EXA_API_KEY=... python -m pytest tests/integration/ -v
```

The 5 skipped tests are real-provider integration tests (Groq / Exa / Resend /
HubSpot) that activate only when their API keys are set — see
`tests/integration/test_real_providers.py`.

---

## Platform support

OpsMesh 2.4 is verified on **both** dependency generations, so a fresh
`pip install` and the pinned `requirements.txt` both work:

| Matrix | Python | fastapi / starlette | Suite result |
| --- | --- | --- | --- |
| Pinned (`requirements.txt`) | 3.11 – 3.12 | 0.115.6 / 0.41.x | 957 passed, 5 skipped |
| Latest (Dec 2026) | 3.13 | 0.168.x / 1.11.x | 957 passed, 5 skipped |

Windows-specific notes (all fixed in 2.3.1 — see
[UPGRADE-2.3.1-HOTFIX-REPORT.md](UPGRADE-2.3.1-HOTFIX-REPORT.md)):

- **No `WinError 32` on temp DB cleanup** — SQLite connections are
  cancellation-safe: a worker shutdown that lands mid-query can no longer
  leak the file handle Windows refuses to unlink.
- **No `Event loop is closed` warnings** — the same leak used to orphan
  aiosqlite worker threads; both were fixed together.
- **Graceful worker shutdown** — `Worker.stop()` gives the poll loop a
  cooperative exit window before any forced cancellation.

---

## Deployment (Render)

1. Push to GitHub.
2. Create a Web Service on Render from the repo.
3. Create a Postgres database on Render; set `OPSMESH_DATABASE_URL`.
4. Set environment variables (see `.env.example`). Set `OPSMESH_PRODUCTION_MODE=true`.
5. Create a Background Worker with `python -m opsmesh.worker` as the start command.
6. Enable REAL email (pick one):
   - **SMTP (easiest — Gmail or Breivo)**: set `OPSMESH_EMAIL_PROVIDER=smtp`,
     `OPSMESH_SMTP_HOST`/`_PORT`/`_USER`/`_PASSWORD` (Gmail: `smtp.gmail.com:587` +
     a 16-char App Password — *not* your login password; Breivo: `smtp-relay.brevo.com:587`).
   - **Resend**: verify a sender domain, set `OPSMESH_EMAIL_PROVIDER=resend` + `OPSMESH_EMAIL_API_KEY`.
   - Both: set `OPSMESH_EMAIL_KILL_SWITCH=false` + `OPSMESH_EMAIL_TEST_RECIPIENT=you@yourdomain.com`,
     then verify from the portal: **Integrations → Email delivery → Send test** (the reply is the
     exact provider response, including the precise error if anything is misconfigured).
7. Set up Google OAuth credentials with the Render URL (if using `multi_user` mode).

See `render.yaml` for the full blueprint.

---

## Security

- Single-user demo mode or Google OAuth (no anonymous access in production).
- Workspace isolation — users can only see their own leads/runs/approvals.
- HMAC signature verification on all webhooks; publishable-token gating on the public embed endpoint.
- Payload-hash binding on approvals (prevents modification after approval).
- PII redaction + prompt-injection detection before the LLM sees lead fields.
- Length cap + recipient validation on every draft.
- Email kill switch (blocks all sends until explicitly disabled).
- Sanitized error messages (no secrets in logs or API responses).
- Rate limiting on every public write endpoint.

## License

MIT — see [LICENSE](LICENSE).
