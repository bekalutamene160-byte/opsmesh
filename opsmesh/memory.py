"""OPSMESH Relationship Memory — persistent, per-lead contextual memory.

Why this exists (product):
  Follow-up emails written with zero context feel like a different person
  emailing the same customer twice. Every completed run already produces
  structured facts (qualification verdict + reasons, research evidence,
  sent subject lines, rejection reasons). This module turns those facts
  into durable, per-lead memory records and injects the recent ones into
  the drafting prompt so each new message is written *with the history of
  the relationship*, not in spite of it.

Design decisions (ADRs, see docs/UPGRADE-2.0-REPORT.md):
  1. Three record kinds, clearly distinguished (the directive: "distinguish
     verified facts, historical observations and AI-generated inferences"):
       FACT        — extracted from structured run data (deterministic).
       OBSERVATION — what happened and when (run outcome, rejections).
       INFERENCE   — AI-generated summary (reserved for future use; not
                     produced by the deterministic extractor).
  2. Extraction is DETERMINISTIC (no LLM). Memory of what we *did* must be
     exact; LLM summarization of our own database is unnecessary cost.
  3. Dedup by (workspace, lead, sha256(content)) at the DB level
     (UNIQUE index, INSERT OR IGNORE) — the same fact recorded twice is
     skipped, not duplicated.
  4. Workspace-scoped everywhere: memories never cross workspaces.
  5. Retention: DELETE endpoints let an operator clear a lead's memory
     (GDPR-style data controls) — records are derived data, the source of
     truth is the run history.

Wiring:
  - Worker._process_one_job(): after the supervisor finishes a run,
    MemoryService.extract_from_run(...) persists the facts.
  - DraftSpecialist: recent memories are appended to the drafting prompt
    as a RELATIONSHIP CONTEXT block.
  - API: GET /api/v1/leads/{id}/memory + DELETE /api/v1/leads/{id}/memory.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from enum import Enum
from typing import Optional, Protocol
from uuid import uuid4

from pydantic import BaseModel, Field

from opsmesh.models import Lead, RunRecord, utcnow


class MemoryKind(str, Enum):
    """The provenance of a memory record (directive: provenance must be
    distinguishable at read time)."""

    FACT = "fact"                # verified — extracted from structured data
    OBSERVATION = "observation"  # historical — what happened, when
    INFERENCE = "inference"      # AI-generated — always lower confidence


class MemoryRecord(BaseModel):
    """One durable memory entry about a lead relationship."""

    id: str = Field(default_factory=lambda: f"mem_{uuid4().hex[:12]}")
    workspace_id: str
    lead_id: str
    run_id: Optional[str] = None
    kind: MemoryKind = MemoryKind.OBSERVATION
    source: str = "agent"  # qualification | research | sending | critic | human | chatbot
    content: str = Field(min_length=1, max_length=500)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    created_at: datetime = Field(default_factory=utcnow)

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.content.encode("utf-8")).hexdigest()


class MemoryStore(Protocol):
    """Storage protocol for memory records (in-memory + SQLite impls)."""

    async def save(self, record: MemoryRecord) -> bool:
        """Persist a record. Returns False when deduplicated (identical
        content already stored for this lead). Never raises on duplicates."""
        ...

    async def list_for_lead(
        self, workspace_id: str, lead_id: str, limit: int = 20
    ) -> list[MemoryRecord]:
        """Newest-first records for one lead. Cross-workspace -> empty."""
        ...

    async def delete_for_lead(
        self, workspace_id: str, lead_id: str, record_id: Optional[str] = None
    ) -> int:
        """Delete one record (record_id) or all (None). Returns count deleted."""
        ...


class InMemoryMemoryStore:
    """Dev/test store. DB-backed deployments use SQLiteMemoryStore."""

    def __init__(self) -> None:
        self._records: dict[str, MemoryRecord] = {}

    async def save(self, record: MemoryRecord) -> bool:
        for existing in self._records.values():
            if (
                existing.workspace_id == record.workspace_id
                and existing.lead_id == record.lead_id
                and existing.content_hash == record.content_hash
            ):
                return False  # duplicate content — skip
        self._records[record.id] = record
        return True

    async def list_for_lead(
        self, workspace_id: str, lead_id: str, limit: int = 20
    ) -> list[MemoryRecord]:
        rows = [
            r
            for r in self._records.values()
            if r.workspace_id == workspace_id and r.lead_id == lead_id
        ]
        rows.sort(key=lambda r: r.created_at, reverse=True)
        return rows[:limit]

    async def delete_for_lead(
        self, workspace_id: str, lead_id: str, record_id: Optional[str] = None
    ) -> int:
        if record_id is not None:
            rec = self._records.get(record_id)
            if rec is None or rec.workspace_id != workspace_id or rec.lead_id != lead_id:
                return 0
            del self._records[record_id]
            return 1
        doomed = [
            rid
            for rid, r in self._records.items()
            if r.workspace_id == workspace_id and r.lead_id == lead_id
        ]
        for rid in doomed:
            del self._records[rid]
        return len(doomed)


def create_memory_store():
    """Factory: SQLite-backed when a DB is configured, in-memory otherwise."""
    from opsmesh.adapters.db.connection import get_db_backend

    backend = get_db_backend()
    if backend in ("sqlite", "postgres"):
        from opsmesh.adapters.db.sqlite_memory_store import SQLiteMemoryStore

        return SQLiteMemoryStore()
    return InMemoryMemoryStore()


class MemoryService:
    """Deterministic extraction + retrieval of relationship memory."""

    def __init__(self, store: MemoryStore) -> None:
        self.store = store

    # ------------------------------------------------------------------
    # Extraction — deterministic facts from a finished (or paused) run
    # ------------------------------------------------------------------

    async def extract_from_run(self, run: RunRecord) -> list[MemoryRecord]:
        """Extract memory records from a run's structured data.

        Safe to call repeatedly (idempotent via content dedupe) and at any
        run state — only the sections that exist are extracted.
        """
        records: list[MemoryRecord] = []
        ws, lead_id = run.workspace_id, run.lead_id

        def _add(content: str, kind: MemoryKind, source: str) -> None:
            records.append(
                MemoryRecord(
                    workspace_id=ws,
                    lead_id=lead_id,
                    run_id=run.run_id,
                    kind=kind,
                    source=source,
                    content=content[:500],
                )
            )

        # --- Qualification (FACT) ---
        q = run.qualification
        if q is not None:
            status = getattr(q, "status", "")  # QUALIFIED | NEEDS_REVIEW | DISQUALIFIED
            score = getattr(q, "score", None)
            score_pct = (
                f" (score {int(round(float(score) * 100))}/100)" if score is not None else ""
            )
            matched = getattr(q, "matched_criteria", []) or []
            top = f" — matched: {', '.join(matched[:3])}" if matched else ""
            if status == "QUALIFIED":
                _add(f"Qualification: passed{score_pct}{top}", MemoryKind.FACT, "qualification")
            elif status == "DISQUALIFIED":
                reasoning = (getattr(q, "reasoning", "") or "")[:120]
                _add(
                    f"Qualification: rejected{score_pct} — {reasoning}" if reasoning
                    else f"Qualification: rejected{score_pct}",
                    MemoryKind.FACT,
                    "qualification",
                )
            else:  # NEEDS_REVIEW
                _add(f"Qualification: needs review{score_pct}", MemoryKind.FACT, "qualification")

        # --- Research (OBSERVATION) ---
        research = run.research
        if research is not None:
            evidence = getattr(research, "evidence", None) or []
            n = len(evidence) if isinstance(evidence, list) else 0
            if n:
                _add(
                    f"Research: {n} evidence sources gathered",
                    MemoryKind.OBSERVATION,
                    "research",
                )

        # --- Draft (OBSERVATION) ---
        draft = getattr(run, "draft", None)
        if draft is not None:
            subject = getattr(draft, "subject", "") or ""
            if subject:
                _add(
                    f"Outreach drafted: \"{subject[:100]}\"",
                    MemoryKind.OBSERVATION,
                    "drafting",
                )

        # --- Terminal outcome (FACT for SENT/OBSERVATION otherwise) ---
        state = run.state
        state_name = state.value if hasattr(state, "value") else str(state)
        if state_name == "sent":
            subject = getattr(draft, "subject", "") if draft else ""
            subj = f" (\"{subject[:80]}\")" if subject else ""
            _add(f"Outreach email sent{subj}", MemoryKind.FACT, "sending")
        elif state_name == "rejected":
            _add(
                "Outreach rejected by human reviewer at approval gate",
                MemoryKind.OBSERVATION,
                "approval",
            )
        elif state_name == "failed":
            err = (run.last_error or "unknown error")[:120]
            _add(f"Run failed: {err}", MemoryKind.OBSERVATION, "supervisor")
        elif state_name == "stopped_by_user":
            _add("Run stopped by user", MemoryKind.OBSERVATION, "supervisor")
        elif state_name == "approval_expired":
            _add("Approval expired before a decision was made", MemoryKind.OBSERVATION, "approval")

        # Persist (dedupe happens in the store).
        for r in records:
            await self.store.save(r)
        return records

    # ------------------------------------------------------------------
    # Retrieval — context block for prompts + API listing
    # ------------------------------------------------------------------

    async def build_context_block(
        self, workspace_id: str, lead_id: str, limit: int = 8
    ) -> str:
        """Render recent memory as a prompt-ready block.

        Returns "" when there is nothing yet (fresh lead) — the drafting
        prompt then behaves exactly as before.
        """
        records = await self.store.list_for_lead(workspace_id, lead_id, limit=limit)
        if not records:
            return ""
        lines = ["RELATIONSHIP CONTEXT (what we already know / did with this lead, most recent first):"]
        for r in reversed(records):  # oldest -> newest for readability
            lines.append(f"- [{r.kind.value}] {r.content}")
        lines.append(
            "Use this history: do not repeat a message we already sent, and "
            "reference the relationship where natural."
        )
        return "\n".join(lines)

    async def list_for_lead(self, workspace_id: str, lead_id: str, limit: int = 50):
        return await self.store.list_for_lead(workspace_id, lead_id, limit=limit)

    async def delete_for_lead(
        self, workspace_id: str, lead_id: str, record_id: Optional[str] = None
    ) -> int:
        return await self.store.delete_for_lead(workspace_id, lead_id, record_id)


__all__ = [
    "MemoryKind",
    "MemoryRecord",
    "MemoryStore",
    "InMemoryMemoryStore",
    "MemoryService",
    "create_memory_store",
]
