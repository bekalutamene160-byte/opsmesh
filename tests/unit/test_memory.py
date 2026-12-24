"""OpsMesh 2.0 — Relationship Memory tests.

Covers: record model, in-memory store CRUD, content dedupe, workspace
isolation, deterministic extraction from runs, context-block rendering for
the drafting prompt, and the SQLite store against a temp DB.
"""

from __future__ import annotations

import pytest

from opsmesh.memory import (
    InMemoryMemoryStore,
    MemoryKind,
    MemoryRecord,
    MemoryService,
)
from opsmesh.models import (
    DraftResult,
    EvidenceItem,
    Lead,
    QualificationResult,
    ResearchResult,
    RunRecord,
)
from opsmesh.state_machine import State


WS = "ws_test"
OTHER_WS = "ws_other"
LEAD_ID = "lead_1"


def _rec(content: str, kind: MemoryKind = MemoryKind.OBSERVATION, **kw) -> MemoryRecord:
    return MemoryRecord(
        workspace_id=kw.pop("workspace_id", WS),
        lead_id=kw.pop("lead_id", LEAD_ID),
        kind=kind,
        content=content,
        **kw,
    )


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_save_and_list_newest_first():
    store = InMemoryMemoryStore()
    assert await store.save(_rec("first"))
    assert await store.save(_rec("second"))
    records = await store.list_for_lead(WS, LEAD_ID)
    assert len(records) == 2
    assert records[0].content == "second"  # newest first


@pytest.mark.asyncio
async def test_duplicate_content_is_deduped():
    store = InMemoryMemoryStore()
    assert await store.save(_rec("Qualification: passed"))
    assert await store.save(_rec("Qualification: passed")) is False  # skipped
    records = await store.list_for_lead(WS, LEAD_ID)
    assert len(records) == 1


@pytest.mark.asyncio
async def test_workspace_isolation():
    store = InMemoryMemoryStore()
    await store.save(_rec("secret fact", workspace_id=WS))
    assert await store.list_for_lead(OTHER_WS, LEAD_ID) == []
    # and delete in another workspace does not touch ours
    assert await store.delete_for_lead(OTHER_WS, LEAD_ID) == 0


@pytest.mark.asyncio
async def test_delete_single_and_all():
    store = InMemoryMemoryStore()
    a = _rec("a")
    b = _rec("b")
    await store.save(a)
    await store.save(b)
    assert await store.delete_for_lead(WS, LEAD_ID, record_id=a.id) == 1
    remaining = await store.list_for_lead(WS, LEAD_ID)
    assert [r.content for r in remaining] == ["b"]
    assert await store.delete_for_lead(WS, LEAD_ID) == 1
    assert await store.list_for_lead(WS, LEAD_ID) == []


@pytest.mark.asyncio
async def test_delete_other_leads_record_rejected():
    store = InMemoryMemoryStore()
    a = _rec("a")
    await store.save(a)
    # record belongs to lead_1; attempt delete under another lead id
    assert await store.delete_for_lead(WS, "lead_other", record_id=a.id) == 0


# ---------------------------------------------------------------------------
# Deterministic extraction
# ---------------------------------------------------------------------------


def _run(state=State.SENT, **kw) -> RunRecord:
    run = RunRecord(workspace_id=WS, lead_id=LEAD_ID)
    run.state = state
    run.research = ResearchResult(
        summary="Acme is a B2B SaaS company",
        sufficient_for_qualification=True,
        evidence=[
            EvidenceItem(id=f"ev{i}", source="web", content="Acme", title="t")
            for i in range(3)
        ],
    )
    run.qualification = QualificationResult(
        status="QUALIFIED", score=0.8, reasoning="Strong ICP fit",
        matched_criteria=["industry", "size"],
    )
    run.draft = DraftResult(subject="Quick question", body="Hi!", recipient="founder@acme.com")
    for k, v in kw.items():
        setattr(run, k, v)
    return run


@pytest.mark.asyncio
async def test_extraction_from_completed_run():
    service = MemoryService(InMemoryMemoryStore())
    records = await service.extract_from_run(_run())
    contents = [r.content for r in records]
    assert any(c.startswith("Qualification: passed (score 80/100") for c in contents)
    assert any(c == "Research: 3 evidence sources gathered" for c in contents)
    assert any(c.startswith('Outreach drafted: "Quick question"') for c in contents)
    assert any(c == "Outreach email sent (\"Quick question\")" for c in contents)
    # provenance: qualification is a FACT, the rest OBSERVATION
    kinds = {r.source: r.kind for r in records}
    assert kinds["qualification"] == MemoryKind.FACT
    assert kinds["sending"] == MemoryKind.FACT


@pytest.mark.asyncio
async def test_extraction_is_idempotent():
    service = MemoryService(InMemoryMemoryStore())
    first = await service.extract_from_run(_run())
    stored_after_first = await service.store.list_for_lead(WS, LEAD_ID)
    assert len(stored_after_first) == len(first)

    # Re-extract the same run: the store dedupes every record (content hash).
    await service.extract_from_run(_run())
    stored_after_second = await service.store.list_for_lead(WS, LEAD_ID)
    assert len(stored_after_second) == len(stored_after_first)


@pytest.mark.asyncio
async def test_extraction_from_failed_run():
    service = MemoryService(InMemoryMemoryStore())
    run = _run(state=State.FAILED)
    run.last_error = "LLM timeout"
    records = await service.extract_from_run(run)
    assert any(r.content == "Run failed: LLM timeout" for r in records)


@pytest.mark.asyncio
async def test_extraction_empty_run_produces_nothing():
    service = MemoryService(InMemoryMemoryStore())
    run = RunRecord(workspace_id=WS, lead_id=LEAD_ID)  # nothing executed yet
    assert await service.extract_from_run(run) == []


@pytest.mark.asyncio
async def test_disqualified_extraction():
    service = MemoryService(InMemoryMemoryStore())
    run = _run(state=State.FAILED)
    run.qualification = QualificationResult(
        status="DISQUALIFIED", score=0.1, reasoning="Too small"
    )
    records = await service.extract_from_run(run)
    assert any(r.content.startswith("Qualification: rejected (score 10/100)") for r in records)


# ---------------------------------------------------------------------------
# Context block for the drafting prompt
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_context_block_empty_for_new_lead():
    service = MemoryService(InMemoryMemoryStore())
    assert await service.build_context_block(WS, "lead_new") == ""


@pytest.mark.asyncio
async def test_context_block_lists_history():
    service = MemoryService(InMemoryMemoryStore())
    await service.extract_from_run(_run())
    block = await service.build_context_block(WS, LEAD_ID)
    assert "RELATIONSHIP CONTEXT" in block
    assert "[fact] Qualification: passed" in block
    assert "do not repeat a message we already sent" in block


@pytest.mark.asyncio
async def test_context_block_workspace_isolated():
    service = MemoryService(InMemoryMemoryStore())
    await service.extract_from_run(_run())
    assert await service.build_context_block(OTHER_WS, LEAD_ID) == ""


# ---------------------------------------------------------------------------
# SQLite store (real DB round-trip)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sqlite_memory_store_roundtrip(tmp_path):
    from opsmesh.adapters.db.connection import configure_backend, init_db, reset_db_state

    reset_db_state()
    db_path = str(tmp_path / "mem.db")
    configure_backend(database_path=db_path)
    await init_db(database_path=db_path)

    from opsmesh.adapters.db.sqlite_memory_store import SQLiteMemoryStore

    store = SQLiteMemoryStore()
    assert await store.save(_rec("first fact"))
    assert await store.save(_rec("first fact")) is False  # UNIQUE index dedupe
    assert await store.save(_rec("second fact"))
    rows = await store.list_for_lead(WS, LEAD_ID)
    assert len(rows) == 2
    assert rows[0].content == "second fact"  # newest first
    assert rows[0].kind == MemoryKind.OBSERVATION

    # cross-workspace invisible
    assert await store.list_for_lead(OTHER_WS, LEAD_ID) == []

    deleted = await store.delete_for_lead(WS, LEAD_ID)
    assert deleted == 2
    reset_db_state()
