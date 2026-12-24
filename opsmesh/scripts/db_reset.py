"""OPSMESH database reset — safely delete the SQLite database file.

Usage:
    python -m opsmesh.scripts.db_reset            # interactive confirmation
    python -m opsmesh.scripts.db_reset --yes      # no confirmation

Safety:
  - Only deletes the file configured via OPSMESH_DATABASE_PATH (default
    ./opsmesh.db). NEVER touches Postgres (refuses when OPSMESH_DATABASE_URL
    is set — use your DB admin tooling for that).
  - Requires an explicit --yes (or interactive y) so it can never fire by
    accident inside scripts.
"""

from __future__ import annotations

import argparse
import os
import sys


def main() -> None:
    parser = argparse.ArgumentParser(description="Reset the OPSMESH SQLite database")
    parser.add_argument("--yes", action="store_true", help="Skip confirmation")
    args = parser.parse_args()

    from opsmesh.config import get_settings

    settings = get_settings()

    if settings.database_url:
        print("Postgres is configured (OPSMESH_DATABASE_URL). "
              "This tool only resets SQLite — nothing was deleted.")
        sys.exit(2)

    db_path = settings.database_path or "opsmesh.db"
    db_path = db_path.removeprefix("sqlite:///") if db_path.startswith("sqlite:///") else db_path

    if not os.path.exists(db_path):
        print(f"No database file at {db_path} — nothing to reset.")
        return

    if not args.yes:
        answer = input(f"Delete {os.path.abspath(db_path)}? Type 'yes' to confirm: ")
        if answer.strip().lower() not in ("yes", "y"):
            print("Aborted.")
            return

    os.remove(db_path)
    # WAL/SHM sidecar files from SQLite journal mode.
    for suffix in ("-wal", "-shm"):
        sidecar = db_path + suffix
        if os.path.exists(sidecar):
            os.remove(sidecar)

    print(f"Deleted {os.path.abspath(db_path)}. A fresh schema is created on next start.")


if __name__ == "__main__":
    main()
