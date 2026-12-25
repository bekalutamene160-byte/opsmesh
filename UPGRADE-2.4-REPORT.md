# OpsMesh 2.4 — Durability, Email-Link Approvals, About & UI Polish

**Theme: production trust.** 2.4 closes the three gaps a real operator hits
in week one: the platform forgetting everything after a restart, approvals
that force you into the dashboard, and first-run orientation.

Verified end to end (see the verification section) — browser-driven, not
just unit-tested.

---

## 1. Durable by default (the "forgets after redeployment" fix)

**Before:** `OPSMESH_DATABASE_PATH` defaulted to empty → in-memory backend
→ every store (leads, runs, approvals, sent emails, lead sources,
relationship memory, chat) lived in RAM. Restart = total amnesia.

**Now:**

- The default backend is a **SQLite file at `./data/opsmesh.db`** (directory
  auto-created). Restarts and redeploys keep everything.
- `:memory:` is the explicit ephemeral opt-out (tests/CI use it via
  `conftest.py`).
- Startup logs state WHERE data lives (`storage.sqlite_durable` /
  `storage.postgres_durable` / a loud `storage.memory_ephemeral` warning).
- `.env.example` and the About page document the storage model; `.gitignore`
  and `.dockerignore` exclude `data/`.
- Pinned by `tests/unit/test_durability_defaults.py` (6 tests): default is
  a file, `:memory:` opt-out works, Postgres precedence works, leads +
  lead sources survive a full app restart, and a zero-env boot creates the
  file on disk.

> **Cloud note:** on ephemeral containers (Render/Heroku free tiers) local
> disk is wiped on redeploy — set `OPSMESH_DATABASE_URL` to a managed
> Postgres. The startup log makes the active storage obvious.

## 2. Approval emails with signed no-sign-in decision links

New: when a run pauses at Gate 1/Gate 2 and a real email provider is
configured, OpsMesh emails the owner a decision link.

- **`opsmesh/adapters/notifier/email.py`** — `EmailNotifier` reuses the
  existing Resend/SMTP provider stack (no new credentials). Fail-soft by
  contract: a notification problem can never break a run.
- **`opsmesh/approval_links.py`** — HMAC-SHA256 signed tokens, 24h TTL,
  constant-time verification, bound to one approval id.
- **`opsmesh/api/routes/public_approval.py`** — token-gated `GET
  /api/v1/public/approval/{id}` (limited view) and rate-limited `POST
  .../decision`. The token is re-verified on the decision itself; the
  approval record enforces single-use/expiry/payload-binding exactly like a
  dashboard decision. Audited as `decided_by="email_link:<prefix>"`.
- **`opsmesh/static/approve.html`** — a self-contained mobile-first
  decision page: draft preview, Approve / Request changes / Reject, friendly
  error states (invalid link, already decided, network).
- Supervisor wiring: `_notify_gate` fires on both gates; `build_notifier()`
  picks EmailNotifier (real provider + recipient) or MockNotifier.

**Config:** `OPSMESH_NOTIFY_EMAIL_TO` (your inbox) +
`OPSMESH_PUBLIC_BASE_URL` (deployment URL) — that's it.

**Security posture:** the link is a one-purpose, one-use, expiring
capability URL (password-reset pattern). It grants exactly one decision —
no session, no lead reading, no API access.

## 3. About & docs page (`/ui/about.html`)

One page a new operator can read top-to-bottom: what OpsMesh is, the
pipeline diagram, exactly how email gets sent (approval → gateway →
provider → delivery webhooks → CRM outbox), how to approve without signing
in, the five integration methods with a comparison table, where data lives,
and the open-source guarantee. In the nav as "About & docs".

## 4. UI/UX cleanup

- **Removed the `EMAIL DEMO/LIVE` pill** and the dashboard email banner —
  email status lives where you act on it: **Integrations → Email delivery**
  (status + one-click test send, unchanged).
- **Sidebar quick action:** `+ New lead` button; `/ui/leads.html?new=1`
  opens the create form focused.
- **Cross-links completed:** run detail now links to the lead detail
  (was the leads list); approvals ↔ runs ↔ leads all interlink.
- Placeholder audit: no TODO/FIXME/lorem/"coming soon" anywhere; remaining
  `placeholder=` attributes are legitimate input hints (e.g.
  `founder@acme.com`).

## 5. Competitor landscape (researched Dec 2026, full data in the README)

Clay, Instantly, Outreach/Salesloft, Artisan, 11x, Reply.io — all
cloud-only, none ship a mandatory human-approval gate, pricing runs
$47/mo → $36k/yr with opaque credits. OpsMesh's open-source differentiators:
approval-gated autonomy, self-hosted data sovereignty, $0 BYO-key pricing,
a cryptographically auditable trail, and a public eval suite.

---

## Verification

| What | How |
| --- | --- |
| 12 new tests | link signing (tamper/wrong-id/empty), public API (full email-link decision, 403/404/409/422 paths), notifier (link in body, fail-soft, no-recipient), supervisor wiring (Gate 2 → exactly one email) |
| 6 durability tests | defaults, opt-out, precedence, restart persistence, zero-env boot |
| Browser E2E | lead created → Gate 2 approval → signed link opened in headless Chrome → Approve clicked → "Decision recorded" → run resumed to `sent` with an honest `skipped_kill_switch` delivery badge |
| Full suite | see the test counts in the README (both dependency matrices) |

## Files changed (new)

- `opsmesh/adapters/notifier/email.py`
- `opsmesh/approval_links.py`
- `opsmesh/api/routes/public_approval.py`
- `opsmesh/static/approve.html`
- `opsmesh/static/about.html`
- `tests/unit/test_approval_links_and_notifier.py`
- `tests/unit/test_durability_defaults.py`

## Files changed (modified)

- `opsmesh/config.py` — durable default, `notify_email_to`, `public_base_url`
- `opsmesh/adapters/db/connection.py` — `:memory:` opt-out handling
- `opsmesh/api/app.py` — storage logging, public-approval wiring, version 2.4.0
- `opsmesh/supervisor.py` — notifier param + `_notify_gate`, logger fix
- `opsmesh/worker.py` — `build_notifier`, wired into both Supervisor builds
- `opsmesh/static/js/shell.js` — pill removed, About nav, `+ New lead` CTA
- `opsmesh/static/dashboard.html` — email banner removed
- `opsmesh/static/leads.html` — `?new=1` deep link
- `opsmesh/static/runs.html` — lead-detail cross-link
- `opsmesh/static/css/app.css` — `.nav-cta`
- `tests/conftest.py` — `:memory:` for the suite
- `.env.example`, `.gitignore`, `.dockerignore`
