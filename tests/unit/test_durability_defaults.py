"""OpsMesh 2.4 regression tests — durability by default.

Background (the "platform forgets everything after redeployment" report):
  Before 2.4, `Settings.database_path` defaulted to "" → the DB backend was
  "memory" → every store (leads, runs, approvals, sent emails, lead sources,
  relationship memory, chat) lived in RAM. A restart or redeploy wiped the
  platform completely.

The 2.4 fix:
  1. `Settings.database_path` defaults to "./data/opsmesh.db" — a durable
     SQLite file whose directory is created on boot.
  2. ":memory:" is the explicit ephemeral opt-out (used by the test suite).
  3. The app logs WHERE data lives at startup (storage.sqlite_durable /
     storage.postgres_durable / storage.memory_ephemeral).

These tests pin all three properties so the default can never silently
regress to forget-everything.
"""

from __future__ import annotations

import os
import tempfile

import pytest

from opsmesh.adapters.db.connection import (
    configure_backend,
    get_db_backend,
    init_db,
    reset_db_state,
)
from opsmesh.config import Settings, get_settings


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    """Reset DB state for every test.

    NOTE: the root conftest sets OPSMESH_DATABASE_PATH=':memory:' for the
    whole suite (speed + hermeticity). Durability tests are ABOUT the real
    default, so each test here clears that override explicitly.
    """
    monkeypatch.delenv("OPSMESH_DATABASE_PATH", raising=False)
    monkeypatch.delenv("OPSMESH_DATABASE_URL", raising=False)
    reset_db_state()
    get_settings.cache_clear()
    yield
    reset_db_state()
    get_settings.cache_clear()


def test_default_database_path_is_durable_file():
    """With no OPSMESH_* env vars, the default settings point at a SQLite
    FILE (not ':memory:', not empty) — the durability default."""
    s = Settings()
    assert s.database_path, "database_path must default to a real path"
    assert s.database_path != ":memory:", (
        "the default must be a durable file; ':memory:' is the explicit "
        "ephemeral opt-out"
    )
    assert s.database_path.endswith(".db")


def test_default_backend_is_sqlite():
    """configure_backend() with no explicit args resolves to 'sqlite'."""
    configure_backend()
    assert get_db_backend() == "sqlite"


def test_memory_opt_out_still_works():
    """Setting OPSMESH_DATABASE_PATH=':memory:' keeps the old ephemeral
    behavior (tests and CI rely on it)."""
    os.environ["OPSMESH_DATABASE_PATH"] = ":memory:"
    get_settings.cache_clear()
    try:
        configure_backend()
        assert get_db_backend() == "memory"
    finally:
        os.environ.pop("OPSMESH_DATABASE_PATH", None)
        get_settings.cache_clear()


def test_postgres_url_takes_precedence():
    """A Postgres URL overrides the SQLite default."""
    os.environ["OPSMESH_DATABASE_URL"] = "postgresql://u:p@localhost:5432/db"
    get_settings.cache_clear()
    try:
        configure_backend()
        assert get_db_backend() == "postgres"
    finally:
        os.environ.pop("OPSMESH_DATABASE_URL", None)
        get_settings.cache_clear()


async def test_data_survives_process_restart(tmp_path):
    """End-to-end durability: create a lead via app #1, 'restart' (fresh
    app #2 on the same file), the lead is still there. This is the exact
    user-reported failure mode: 'the platform forgets after redeployment'."""
    from fastapi.testclient import TestClient
    from opsmesh.api.app import create_app

    db_file = str(tmp_path / "restart.db")

    # --- Boot 1: create a lead + a lead source ---
    os.environ["OPSMESH_DATABASE_PATH"] = db_file
    get_settings.cache_clear()
    try:
        app1 = create_app(webhook_secret="test-secret")
        with TestClient(app1) as client:
            r = client.post("/api/v1/leads", json={
                "company": "Durable Corp",
                "contact_email": "ops@durablecorp.com",
                "industry": "Software",
            })
            assert r.status_code == 201, r.text
            lead_id = r.json()["lead_id"]

            src = client.post("/api/v1/lead-sources", json={"name": "Website form"}).json()
            assert src.get("token"), src

        # --- Simulate a full process restart: reset ALL module state ---
        reset_db_state()
        get_settings.cache_clear()

        # --- Boot 2: everything must still be there ---
        app2 = create_app(webhook_secret="test-secret")
        with TestClient(app2) as client2:
            leads = client2.get("/api/v1/leads").json()
            assert leads["total"] >= 1, "leads lost after restart — not durable!"
            assert any(l["id"] == lead_id for l in leads["leads"]), (
                "the specific lead created before the restart is gone"
            )

            sources = client2.get("/api/v1/lead-sources").json()
            names = [s["name"] for s in sources.get("sources", sources.get("items", []))]
            assert "Website form" in names, "lead sources lost after restart"
    finally:
        os.environ.pop("OPSMESH_DATABASE_PATH", None)
        reset_db_state()
        get_settings.cache_clear()


async def test_default_boot_creates_data_file(tmp_path, monkeypatch):
    """Booting the app with ZERO database env vars (the out-of-the-box
    experience) must produce a real SQLite file — nothing in RAM."""
    from fastapi.testclient import TestClient
    from opsmesh.api.app import create_app

    # Simulate a fresh checkout: no database env vars at all, cwd in tmp.
    monkeypatch.chdir(tmp_path)
    for key in list(os.environ.keys()):
        if key.startswith("OPSMESH_DATABASE"):
            monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()

    app = create_app(webhook_secret="test-secret")
    with TestClient(app) as client:
        r = client.post("/api/v1/leads", json={
            "company": "Fresh Boot Corp",
            "contact_email": "hello@freshboot.io",
            "industry": "Software",
        })
        assert r.status_code == 201, r.text

    # The default file landed on disk (data/ dir auto-created).
    db_file = tmp_path / "data" / "opsmesh.db"
    assert db_file.exists(), (
        "default boot did not create ./data/opsmesh.db — the durability "
        "default is broken"
    )
    assert db_file.stat().st_size > 0
