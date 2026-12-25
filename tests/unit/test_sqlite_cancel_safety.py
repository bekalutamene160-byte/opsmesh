"""OpsMesh 2.3.1 regression tests — cancellation-safe SQLite connections.

Background (the Windows test-run failure):
  `Worker.stop()` used to hard-cancel the worker task. When the cancellation
  landed while the poll loop was inside `queue.claim()` — i.e. between
  `aiosqlite.connect()` and the connection's close — the async context
  manager's `__aexit__` never ran:

    1. The leaked sqlite handle kept the temp .db file locked, so the test
       fixture's `os.unlink()` failed with `PermissionError: [WinError 32]`
       (Windows refuses to delete a file an open handle points at; POSIX
       silently allows it, which is why Linux CI never saw it).
    2. The orphaned aiosqlite worker thread later posted its result to the
       already-closed event loop -> `RuntimeError: Event loop is closed`
       surfaced as a PytestUnhandledThreadExceptionWarning.

These tests pin both failure modes closed:
  - cancelling a task mid-`get_connection()` block must still release the
    handle (the .db file becomes deletable immediately on Windows), and
  - cancelling during `__aenter__` (connect/pragma phase) must not leak the
    just-opened connection either.

They run identically on Linux and Windows; on Windows they actually exercise
the OS-level file lock, on Linux they assert the connection/thread state.
"""

from __future__ import annotations

import asyncio
import os
import tempfile

import pytest

from opsmesh.adapters.db.connection import (
    _SqliteConnectionContextManager,
    get_connection,
    init_db,
    reset_db_state,
)
from opsmesh.config import get_settings


@pytest.fixture(autouse=True)
def clean_db_state():
    """Reset DB state before and after each test."""
    reset_db_state()
    get_settings.cache_clear()
    yield
    reset_db_state()
    get_settings.cache_clear()


@pytest.fixture
def sqlite_db_path():
    """A temp SQLite file DB, initialized with the schema."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    try:
        yield db_path
    finally:
        # The assertion IS that these deletes succeed: on Windows a leaked
        # handle raises PermissionError here (the bug this file pins).
        for p in (db_path, db_path + "-wal", db_path + "-shm"):
            if os.path.exists(p):
                try:
                    os.unlink(p)
                except PermissionError:
                    # Give any straggler thread a beat to finish its close,
                    # then retry once — CI machines can be slow.
                    import time
                    time.sleep(0.5)
                    os.unlink(p)


async def test_cancel_during_query_releases_file(tmp_path, sqlite_db_path):
    """A task cancelled while holding a get_connection() block must not
    leak the sqlite handle — the .db file must be deletable right after."""
    await init_db(sqlite_db_path)

    async def hold_connection():
        async with get_connection() as conn:
            await conn.execute("SELECT 1")
            # Simulate a long in-flight DB op (like queue.claim()): the
            # cancellation arrives while the connection is open.
            await asyncio.sleep(30)

    task = asyncio.create_task(hold_connection())
    await asyncio.sleep(0.15)  # let it reach the sleep with conn open
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # Deleting the file must succeed immediately — this is the exact
    # operation that raised WinError 32 before the fix.
    os.unlink(sqlite_db_path)
    assert not os.path.exists(sqlite_db_path)


async def test_cancel_during_enter_releases_file(tmp_path, sqlite_db_path):
    """A task cancelled during __aenter__ (connect/pragma phase) must not
    leak the connection opened by aiosqlite.connect()."""
    await init_db(sqlite_db_path)

    started = asyncio.Event()

    # Python 3.10+: C._set_pragmas IS the plain function already (staticmethod
    # descriptor resolves on attribute access), so no __func__ unwrapping.
    real_pragmas = _SqliteConnectionContextManager._set_pragmas

    async def slow_pragmas(*args):
        # __aenter__ calls self._set_pragmas(conn); a plain function stored
        # on the class is bound as an instance method, so args=(self, conn).
        conn = args[-1]
        started.set()
        await asyncio.sleep(30)  # hold in the pragma phase
        await real_pragmas(conn)

    _SqliteConnectionContextManager._set_pragmas = slow_pragmas
    try:
        async def enter_connection():
            async with _SqliteConnectionContextManager(sqlite_db_path):
                await asyncio.sleep(30)

        task = asyncio.create_task(enter_connection())
        await asyncio.wait_for(started.wait(), timeout=5)
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        _SqliteConnectionContextManager._set_pragmas = staticmethod(real_pragmas)
    # The connection opened inside __aenter__ was closed on cancellation.
    os.unlink(sqlite_db_path)
    assert not os.path.exists(sqlite_db_path)


async def test_graceful_worker_stop_releases_db(tmp_path, sqlite_db_path):
    """End-to-end variant: app lifespan shutdown (worker stop) must leave
    the database file deletable — the exact failing scenario from the
    Windows test run (TestAPIWithRealDB.test_leads_survive_app_restart)."""
    from fastapi.testclient import TestClient
    from opsmesh.api.app import create_app
    from opsmesh.adapters.db.connection import reset_db_state as _reset

    get_settings.cache_clear()
    os.environ["OPSMESH_DATABASE_PATH"] = sqlite_db_path
    try:
        app1 = create_app(webhook_secret="test-secret")
        with TestClient(app1) as client:
            r = client.post("/api/v1/leads", json={
                "company": "Shutdown Corp",
                "contact_email": "shutdown@corp.com",
                "industry": "Software",
            })
            assert r.status_code == 201
    finally:
        os.environ.pop("OPSMESH_DATABASE_PATH", None)
        get_settings.cache_clear()
        _reset()

    # The lifespan handler stopped the in-process worker; no leaked handle
    # may keep the file locked.
    os.unlink(sqlite_db_path)
    assert not os.path.exists(sqlite_db_path)
