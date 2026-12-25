# OpsMesh 2.4.1 — Deploy Fix + Feature Removal

Two things happened after 2.4.0 shipped, both from real feedback:

1. **The Render deploy crashed** (`PermissionError: './data'`) — fixed, with
   a regression test and a plain-English error for the whole failure class.
2. **The 2.4 email approval-links feature was removed** at the owner's
   request. Approvals live in the dashboard, as before.

Everything else from 2.4 — durable-by-default storage, the About & docs
page, the UI cleanup, the competitor-verified README — stays.

---

## 1. The Render crash, root-caused

```
File "/app/opsmesh/adapters/db/connection.py", line 84, in init_db
    os.makedirs(db_dir, exist_ok=True)
PermissionError: [Errno 13] Permission denied: './data'
ERROR:    Application startup failed. Exiting.   → crash loop
```

The Dockerfile creates a non-root `opsmesh` user (good practice) and sets
`WORKDIR /app` — but `/app` is owned by **root**. The 2.4 durability default
writes SQLite to `./data/opsmesh.db`, so the very first thing the app does
at startup is create `./data`… as a user that may not write to `/app`.
Boot fails before the server ever binds a port.

**The fix (two layers):**

- **Dockerfile** — pre-create the directory at build time, when the build
  still runs as root, and hand it to the app user:

  ```dockerfile
  COPY --chown=opsmesh:opsmesh . .
  RUN mkdir -p /app/data && chown opsmesh:opsmesh /app/data && chmod 755 /app/data
  USER opsmesh
  ```

- **`init_db()`** — if the database directory can't be created for ANY
  reason (non-root user, read-only volume, a file squatting on the path),
  startup now fails with a message a human can act on:

  ```
  RuntimeError: Cannot create the database directory '/app/data'
  (PermissionError: ...). Fix one of these ways:
    1. Make the directory writable by the app user (chown/chmod).
    2. Point OPSMESH_DATABASE_PATH at a writable path (e.g. a mounted volume).
    3. Set OPSMESH_DATABASE_URL to a Postgres instance (recommended for cloud).
  Current setting: OPSMESH_DATABASE_PATH=./data/opsmesh.db
  ```

**Pinned by `tests/unit/test_deploy_permission_fix.py`** (4 tests): the
friendly error fires on an unusable path, a writable path still works, the
Dockerfile creates `/app/data` after COPY and before `USER opsmesh`, and
`.dockerignore` still excludes local databases.

> **Honest caveat:** a container's filesystem is ephemeral regardless of
> permissions — on Render, data that must survive redeploys needs either a
> persistent Disk mounted at `/app/data` or the Postgres the `render.yaml`
> blueprint already provisions. The README says this explicitly now.

## 2. Email approval-links feature — REMOVED

At the owner's request, the entire 2.4 "approve from your inbox" feature is
gone:

- Deleted: `opsmesh/adapters/notifier/email.py`, `opsmesh/approval_links.py`,
  `opsmesh/api/routes/public_approval.py`, `opsmesh/static/approve.html`,
  its test module, and its screenshot.
- Unwired: supervisor (notifier param, `_notify_gate`, both call sites),
  worker (`build_notifier` + both Supervisor builds), app.py (import,
  configure call, router include), config (`notify_email_to`,
  `public_base_url`), About page section, README sections.
- Verified: `grep` across the repo finds **zero** remaining references.

Approvals work exactly as they did before: the dashboard badge, the
Approvals page, and the audit trail.

**Side effect fixed:** 2.4.0's notifier imported `structlog` at module
level. On machines whose venv predates that dependency, `pytest` failed at
**collection** (`ModuleNotFoundError: No module named 'structlog'`) — every
test "failed" before running. With the import gone, the suite collects and
passes on an unchanged venv.

## 3. Kept from 2.4 (unchanged in 2.4.1)

- **Durable-by-default storage** — SQLite at `./data/opsmesh.db`;
  `:memory:` opt-out; storage location logged at startup;
  `tests/unit/test_durability_defaults.py` (6 tests).
- **About & docs page** (`/ui/about.html`) — minus the removed section.
- **UI cleanup** — no email-status pill/banner, `+ New lead` quick action,
  completed cross-links (run ↔ lead ↔ approval), placeholder audit.
- **README** — competitor comparison (Clay / Instantly / Outreach / Artisan /
  11x), storage model, Render/Docker note.

## Verification

| What | Result |
| --- | --- |
| Full suite (both dependency matrices) | **949 passed, 5 skipped** each (957 − 12 removed approval-link tests + 4 new deploy-fix tests) |
| Eval suite | 32/32 (100%) |
| Boot from the extracted zip, zero env vars | `./data/opsmesh.db` created; `/ui/*` serves; store reports `sqlite` |
| Non-root simulation | unwritable path → friendly RuntimeError (not a bare traceback); Dockerfile ordering asserted by test |
| Fresh venv (no structlog) | suite collects and passes — the collection crash class is gone |

## Upgrade

Overwrite your repo with the zip contents (or `git pull`), then:

```powershell
python -m pytest tests/ -q     # expect: 949 passed, 5 skipped
uvicorn opsmesh.api.app:create_app --factory --host 0.0.0.0 --port 8000
```

On Render: push, and the rebuild picks up the Dockerfile fix automatically.
