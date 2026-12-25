# OpsMesh 2.3.1 Hotfix Report — Cross-Platform Test Reliability

**Scope:** the three anomalies in the Windows full-suite run
(`1 failed, 935 passed, 5 skipped, 1 error, 2 warnings`) — reproduced,
root-caused, fixed, and pinned with regression tests.

**Result after the fix:** `939 passed, 5 skipped` — verified on **two
environment matrices**:

| Matrix | Python | fastapi / starlette | Result |
| --- | --- | --- | --- |
| Pinned (requirements.txt) | 3.12 | 0.115.6 / 0.41.3 | 939 passed, 5 skipped |
| Latest (2026-12) | 3.13 | 0.168.4 / 1.11.2 | 939 passed, 5 skipped |

The user's machine (Python 3.13, Windows, freshly resolved deps) matched the
second matrix; CI and the pinned install match the first. 2.3.1 passes both.

---

## 1. FAILED: `test_repeated_create_app_no_duplicate_routes`

**Symptom** — `AssertionError: expected exactly one ingest route, found []`

**Root cause** — not an app bug. starlette 1.x changed `include_router`:
included routers are no longer flattened into `app.routes`; each is wrapped
in an `_IncludedRouter` object (no `.path` attribute) that keeps the original
`APIRouter` on `.original_router`. The route **exists and works** — all 19
functional lead-source tests (including real POSTs to `/api/v1/hooks/lead/{token}`)
passed on the same starlette build — only the test's introspection
(`[r.path for r in app.routes if r.path.startswith(...)]`) went blind.

**Fix** — `tests/api/test_lead_sources_api.py::_iter_app_paths()` now walks
both shapes: direct `.path` on flattened routes (starlette ≤ 0.4x) and
`.original_router.routes` inside `_IncludedRouter` wrappers (starlette 1.x).
The duplicate-detection assertion itself is unchanged and still meaningful.

## 2. ERROR at teardown: `PermissionError: [WinError 32]`

**Symptom** — the `sqlite_db` fixture's `os.unlink(db_path)` failed because
"the process cannot access the file because it is being used by another
process" — Windows-only (POSIX allows unlinking open files, so Linux CI
never saw it).

**Root cause** — a cancellation leak in
`opsmesh/adapters/db/connection.py::_SqliteConnectionContextManager`:

1. `Worker.stop()` (lifespan shutdown) hard-cancelled the worker task.
2. If the cancellation landed while the poll loop was inside
   `queue.claim()` — i.e. between `aiosqlite.connect()` completing and the
   `async with` block exiting — the async context-manager protocol never
   ran `__aexit__`, so the connection was never closed.
3. The leaked sqlite handle held the temp `.db` file open → `WinError 32`.

**Fixes (two layers, defense in depth):**

- `connection.py` — `__aenter__` now shields the pragma setup and closes the
  just-opened connection on ANY failure before propagating; `__aexit__`
  shields `conn.close()` and, if cancelled mid-close, re-queues a
  deterministic close via aiosqlite's `conn.stop()` (which closes the sqlite
  handle synchronously on the worker thread — no awaiting required).
- `worker.py` — `Worker.stop()` is now graceful: it signals
  `_shutting_down`, waits up to 2.5 s for the poll loop to exit
  cooperatively (one POLL_INTERVAL plus slack), and only cancels as a last
  resort. The connection-layer guard remains the backstop for a forced cancel.

## 3. WARNING: `RuntimeError: Event loop is closed` (aiosqlite thread)

**Symptom** — `PytestUnhandledThreadExceptionWarning` from
`aiosqlite.core._connection_worker_thread`.

**Root cause** — the same leaked connection as (2): its orphaned worker
thread later tried to post a result back into the already-closed event loop.
Fixing the leak fixes the warning; both disappeared together.

## Regression tests added

`tests/unit/test_sqlite_cancel_safety.py` (3 tests, run on every platform):

1. `test_cancel_during_query_releases_file` — cancel a task holding an open
   `get_connection()` block; the `.db` file must be deletable immediately
   (the exact operation that raised WinError 32).
2. `test_cancel_during_enter_releases_file` — cancel during `__aenter__`
   (connect/pragma phase); the connection opened by `aiosqlite.connect()`
   must still be closed.
3. `test_graceful_worker_stop_releases_db` — the end-to-end scenario from
   the failing Windows run: create a lead via the API, stop the app
   (lifespan shutdown stops the worker), and delete the database file.

## Verification beyond the suites

The email pipeline was re-verified end-to-end with a wire-level fake Resend
API (`scripts/e2e_email_check.py` pattern, mirrored in
`tests/integration/`): lead created → pipeline runs → Gate-2 approval
consumed → `POST /emails` received on the fake provider with correct
`Authorization`, `from`, `to`, and `Idempotency-Key` headers → sent-email
activity row written with the provider message id. **One assertion worth
calling out:** the idempotency key is bound to the run id, so a retried or
replayed send can never double-deliver.

## Files changed

| File | Change |
| --- | --- |
| `opsmesh/adapters/db/connection.py` | cancellation-safe SQLite connection open/close (`asyncio.shield` + deterministic `conn.stop()` fallback); `import asyncio` |
| `opsmesh/worker.py` | graceful `Worker.stop()` (cooperative exit window before forced cancel) |
| `tests/api/test_lead_sources_api.py` | version-robust route introspection (`_iter_app_paths`) |
| `tests/unit/test_sqlite_cancel_safety.py` | NEW — 3 regression tests for the Windows failures |
| `opsmesh/api/app.py` | version bump 2.3.0 → 2.3.1 |
| `README.md` | screenshots, updated counts, platform-support notes |
