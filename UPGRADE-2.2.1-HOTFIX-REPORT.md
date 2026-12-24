# OpsMesh 2.2.1 Hotfix — Boot Failure on Existing Databases

**Date:** 2026-12-25 · **Base state:** OpsMesh 2.2 applied (uncommitted, on top of `76b64d5`)

## What broke

After applying OpsMesh 2.2, the in-repo test script's boot-smoke phase
failed:

```
sqlite3.OperationalError: no such column: source_ref
ERROR:    Application startup failed. Exiting.
```

Everything else passed: 880 tests + 32/32 evals. Only booting the server
against a **pre-existing** `opsmesh.db` failed — the failing machine's
database was created by an older OPSMESH version.

## Root cause

`_init_sqlite_schema()` ran the guarded column migrations **AFTER**
`executescript(SCHEMA_SQLITE)`. The schema script contains:

```sql
CREATE INDEX IF NOT EXISTS idx_leads_source_ref ON leads(workspace_id, source_ref);
```

`CREATE TABLE IF NOT EXISTS` is a no-op when the table already exists, so an
old `leads` table keeps its old shape — no `source_ref` column. The index
statement then referenced a column that didn't exist and aborted the whole
script before the migration ever ran. (The 2.1 code had the same latent
ordering bug; it only surfaced once the boot smoke started running against
a real database.)

## The fix

`opsmesh/adapters/db/connection.py`:

- The column migrations now run **BEFORE** the schema script (SQLite and
  Postgres paths both).
- Instead of only the three latest columns, the migration now covers every
  version-added `leads` column to date (`workspace_id`, `lead_id`,
  `company_name`, `contact_email`, `contact_name`, `phone`, `website`,
  `lead_type`, `notes`, `score`, `source`, `source_submission_id`,
  `source_ref`, `disposition`, `disposition_reason`, `created_at`,
  `updated_at`), each added with a permissive definition (SQLite
  `ALTER TABLE ADD COLUMN` cannot carry PRIMARY KEY/UNIQUE; NOT NULL needs a
  DEFAULT). A database of ANY vintage now boots and accepts inserts.

Also in this package:

- `pyproject.toml` — package discovery switched to auto-find
  (`include = ["opsmesh*"]`), which removes setuptools' "opsmesh.static is
  absent from the packages configuration" BuildBackendWarnings during
  `pip install -e .`; and `asyncio_default_fixture_loop_scope = "function"`
  pins the pytest-asyncio loop scope, removing its deprecation warning.
- `tests/unit/test_sqlite_migration.py` — regression tests: boot on a
  Stage-B-vintage DB, a 2.1-vintage DB, and a fresh DB; idempotent re-boot;
  and a migrated row stays readable with the new columns.

## Verification (this machine)

| Check | Result |
|---|---|
| Full pytest suite | **885 passed**, 5 skipped (real-provider tests by design) |
| Eval suite | 32/32 (unchanged) |
| Live boot on a Stage-B-vintage DB (missing 7 columns) | `Application startup complete`, `GET /api/v1/health → status ok` |
| Live boot on a fresh DB | same |
| Boot idempotency (second boot after migration) | passes |
| pip packaging warnings | gone |

## Apply / test / push

```powershell
cd "$HOME\Downloads\OpsMesh-2.2.1\OpsMesh-2.2.1-Hotfix"
powershell -ExecutionPolicy Bypass -File .\Apply-OpsMesh.ps1 -ProjectRoot "C:\Users\Muler\Desktop\git repositories\OPSMESH"

cd "C:\Users\Muler\Desktop\git repositories\OPSMESH"
powershell -ExecutionPolicy Bypass -File .\scripts\ps\Test-OpsMesh.ps1 -ProjectRoot "C:\Users\Muler\Desktop\git repositories\OPSMESH"

git add -A
git commit -m "OpsMesh 2.2.1: fix boot failure on databases created by older versions (migrate leads columns before schema script); packaging + pytest-asyncio warning fixes"
git push origin main
```

Expected test output: `885 passed, 5 skipped` + `32/32 evals` + boot smoke
PASS (now including your existing local `opsmesh.db`, migrated in place —
no data loss).

Rollback (only if needed):

```powershell
powershell -ExecutionPolicy Bypass -File .\Rollback-OpsMesh.ps1 -BackupDir "C:\Users\Muler\Desktop\git repositories\OPSMESH\.opsmesh-upgrade-backup-<timestamp>"
```
