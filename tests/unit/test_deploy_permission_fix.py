"""OpsMesh 2.4.1 regression tests — the Render deploy crash class.

Incident (2026-12-25, Render deploy of 2.4.0):
    PermissionError: [Errno 13] Permission denied: './data'
    → "Application startup failed. Exiting." (crash loop)

Root cause: the Dockerfile runs as the non-root `opsmesh` user, but
WORKDIR /app is root-owned. The 2.4 durability default (SQLite at
./data/opsmesh.db) called os.makedirs('./data') at startup — as a
non-root user inside a root-owned directory, that raises PermissionError.

Fixes under test:
  1. Dockerfile pre-creates /app/data owned by opsmesh (build-time chown).
  2. init_db() converts any PermissionError into a plain-English
     RuntimeError with three concrete remediation steps (the user asked
     for "easily understandable errors"), instead of a bare traceback.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from opsmesh.adapters.db.connection import (
    configure_backend,
    get_db_backend,
    init_db,
    reset_db_state,
)
from opsmesh.config import get_settings

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    monkeypatch.delenv("OPSMESH_DATABASE_PATH", raising=False)
    monkeypatch.delenv("OPSMESH_DATABASE_URL", raising=False)
    reset_db_state()
    get_settings.cache_clear()
    yield
    reset_db_state()
    get_settings.cache_clear()


async def test_unwritable_db_dir_gives_plain_english_error(tmp_path, monkeypatch):
    """A non-root-style permission failure must raise a RuntimeError whose
    message names the directory, the cause, and three fixes — not a bare
    PermissionError traceback."""
    # Simulate an unusable path the way a container does: a FILE occupies
    # the parent path, so makedirs raises an OSError (NotADirectoryError on
    # POSIX; PermissionError when a root-owned dir blocks a non-root user —
    # the exact Render incident). Both map to the same friendly RuntimeError.
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("occupied")
    db_path = str(blocker / "sub" / "opsmesh.db")

    monkeypatch.setenv("OPSMESH_DATABASE_PATH", db_path)
    get_settings.cache_clear()
    configure_backend()
    assert get_db_backend() == "sqlite"

    with pytest.raises(RuntimeError) as excinfo:
        await init_db()

    msg = str(excinfo.value)
    # The plain-English contract: what, why, how to fix (3 ways).
    assert "Cannot create the database directory" in msg
    assert "Fix one of these ways" in msg
    assert "OPSMESH_DATABASE_PATH" in msg
    assert "Postgres" in msg
    assert msg.count("2.") == 1 and msg.count("3.") == 1, "must list 3 fixes"
    # The original OS error is chained for debugging.
    assert excinfo.value.__cause__ is not None


async def test_writable_dir_still_works(tmp_path):
    """The happy path is unchanged: a writable path creates the directory
    and the schema (no RuntimeError)."""
    db_path = str(tmp_path / "data" / "opsmesh.db")
    os.environ["OPSMESH_DATABASE_PATH"] = db_path
    get_settings.cache_clear()
    try:
        configure_backend()
        await init_db()
        assert Path(db_path).exists()
    finally:
        os.environ.pop("OPSMESH_DATABASE_PATH", None)
        reset_db_state()
        get_settings.cache_clear()


def test_dockerfile_precreates_writable_data_dir():
    """The Dockerfile must pre-create /app/data owned by the non-root user
    BEFORE `USER opsmesh` — the direct fix for the Render crash."""
    dockerfile = (REPO_ROOT / "Dockerfile").read_text()

    # The fix line exists…
    assert "mkdir -p /app/data" in dockerfile, (
        "Dockerfile must pre-create /app/data (the Render "
        "PermissionError: './data' crash)"
    )
    assert "chown opsmesh:opsmesh /app/data" in dockerfile

    # …and it runs AFTER the code copy but BEFORE the user switch.
    copy_idx = dockerfile.index("COPY --chown=opsmesh:opsmesh . .")
    mkdir_idx = dockerfile.index("mkdir -p /app/data")
    user_idx = dockerfile.index("USER opsmesh")
    assert copy_idx < mkdir_idx < user_idx, (
        "/app/data must be created after COPY (so it isn't overwritten) "
        "and before USER opsmesh (so the build step runs as root and can "
        "chown)"
    )


def test_dockerignore_still_excludes_data():
    """Local dev databases must never enter the image."""
    content = (REPO_ROOT / ".dockerignore").read_text()
    assert "data/" in content
