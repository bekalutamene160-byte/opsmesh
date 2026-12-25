# OpsMesh 2.4.2 — Integrations Redesign, Readable About, Mobile Fix

Three owner-reported issues, fixed and browser-verified:

1. **"About page notes are not readable — blurred, not professional."**
2. **"Remove the email delivery notes from the Integrations page — only
   the website and other integrations must be shown."**
3. **"After picking API/webhook/… in lead sources, the rest is not clear."**

Plus one issue we found ourselves while verifying: **the app had no
navigation on phones** and several pages overflowed horizontally at
375px. Both fixed.

Everything else from 2.4.1 (the Render deploy fix, durable storage) is
untouched.

---

## 1. About page — readable and professional

**Root cause of the "blurred" look:** the page used inline style
fallbacks for CSS variables that don't exist in the design system
(`--text-dim`, `--bg-2`, `--line`). Browsers fell back to literal
washed-out grays, and the "pipeline" was ASCII box-drawing art in a
`<pre>` that wrapped illegibly at small sizes.

**The 2.4.2 page:**

- Body copy renders through design-system classes (`doc-lead`, `doc-body`)
  — body text is `#47536b` on `#f4f6fb`: **7.15:1 contrast** (WCAG AA
  needs 4.5). Titles are 16.5:1.
- The ASCII pipeline is now styled chips (`pipe-chip`) that wrap cleanly
  on any screen, with the two human gates highlighted.
- "What an approval guarantees" is a numbered list instead of a dense
  paragraph blob; "What OpsMesh is" leads with four feature tiles.
- Six sections total, verified by `tests/unit/test_ui_redesign_242.py`
  (including an assertion that the unknown-variable fallbacks never come
  back).

## 2. Integrations page — connectors only

The email-delivery admin card (status table, SMTP recipes, test-send
button) is **removed from the UI** on both the Integrations page and the
Settings page. What remains, following the Zapier / HubSpot marketplace
pattern:

- **Connector gallery** — five cards (Lead sources, Signed webhook,
  Embed form widget, AI chat widget, Tally forms), each with icon,
  category, one-line description, and a **live status** ("0 active",
  "endpoint live", "not enabled") probed from the real endpoints.
- **Per-connector setup flow** — clicking a card opens numbered steps
  (the Typeform/Tally webhook pattern): set the secret → copy the
  endpoint (read-only bar + Copy button) → paste the payload/curl
  example → run a one-click test.
- **Platform services strip** — a compact status row for LLM, Research,
  Email, CRM, Database, Server (the provider *status* stays visible;
  only the email *administration* UI is gone).
- The email test-send API (`/api/v1/email/test`) still exists for
  programmatic checks and is covered by its own tests — only the page UI
  was removed, per the request.

## 3. Lead sources — a real creation flow

**The reported bug:** the form was one cramped input + a bare
`<select>`, and after picking a type nothing further appeared — no
guidance, no confirmation of what to do next.

**The 2.4.2 flow** (inside the Lead sources connector):

1. **Name field + segmented type picker** — five options (Form, Webhook,
   API client, Automation, Chat), each with a plain-language
   description of what it's for, plus a per-type hint below ("Zapier:
   add a Webhooks by Zapier action, choose POST, paste the URL…").
2. **Create** → the unique hook URL appears immediately in a read-only
   copy bar (step 2 of the flow), and the source list below updates
   live.
3. **Sources list** — HubSpot Connected-Apps style rows: name, type
   label, enabled/paused badge, last-lead time, the URL with Copy,
   per-source stats (accepted / duplicates / suppressed / rejected), and
   actions: Send test lead, Pause, Rotate URL, Delete.

**Browser-verified end to end** (headless Chromium): picked "API
client", named the source, created it (URL appeared, "1 source" in the
header), clicked **Send test lead** → stats went to 1 accepted and a
real lead appeared in the pipeline with correct source attribution; a
direct `curl` POST to the generated hook URL returned
`{status: accepted, lead_id, run_id}`.

## 4. Found while verifying: mobile had no navigation

- The sidebar is `display:none` below 720px — every page had **no way to
  navigate** on a phone. The shell now renders a compact topbar (brand +
  icon nav + quick "+ New") at small widths.
- **Settings was not in the nav at all** — an orphaned page. It's now a
  proper nav entry (professional status page: provider tiles with
  connected/missing states, server health, account).
- Several pages (dashboard, leads, runs, approvals) overflowed
  horizontally to 900–1100px at a 375px viewport. Root cause: flex
  children refuse to shrink below their content width unless
  `min-width: 0` is set down the chain. Fixed; verified **all 10 pages
  at 375px, 768px, and 1280px — zero horizontal overflow** (33/33).

## Verification

| What | Result |
| --- | --- |
| Full suite | **970 passed, 5 skipped** (949 + 21 new UI regression tests) |
| Browser E2E — lead-source flow | create → URL → test lead → lead in pipeline with attribution: works |
| Browser E2E — hook URL | `curl` POST → `accepted` + `lead_id` + `run_id` |
| About page contrast | body 7.15:1, titles 16.5:1 (WCAG AA: 4.5) |
| Responsive | 10 pages × 3 viewports (375/768/1280) — no horizontal overflow |
| No email-admin UI | asserted by tests on both integrations.html and settings.html |
| Syntax | every page's inline JS passes `node --check` |

## Upgrade

Overwrite your repo with the zip contents (or `git pull`), then:

```powershell
python -m pytest tests/ -q     # expect: 970 passed, 5 skipped
uvicorn opsmesh.api.app:create_app --factory --host 0.0.0.0 --port 8000
```

Hard-refresh the browser once (Ctrl+F5) — asset URLs are versioned
(`?v=25`) so the new CSS/JS loads cleanly.
