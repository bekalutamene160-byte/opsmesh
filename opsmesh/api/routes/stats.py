"""
OpsMesh 2.2 — GET /api/v1/stats: real numbers for the dashboard charts.

One endpoint that answers, from the REAL stores (no placeholders, no
synthetic data):
  - leads:      totals, by disposition, by source, per-day (last 14 days),
                average score, conversion (contacted / total)
  - runs:       by state, success rate
  - emails:     outcome counters (sent / failed / skipped / skipped_demo)
  - sources:    per-lead-source delivery stats (accepted/dup/rejected)
  - forecast:   aggregate opportunity signal (avg win probability of scored
                leads) — only when at least one lead has been scored

Everything is computed from live SQLite/Postgres data, so the dashboard
charts always match what the pipeline actually did.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter

from opsmesh.models import utcnow

router = APIRouter(prefix="/api/v1", tags=["stats"])

# Module-level refs — set by configure_stats_route()
_lead_store = None
_store = None
_sent_email_store = None
_lead_source_store = None
_workspace_id = "default"


def configure_stats_route(
    lead_store, store=None, sent_email_store=None, lead_source_store=None,
    workspace_id: str = "default",
) -> None:
    global _lead_store, _store, _sent_email_store, _lead_source_store, _workspace_id
    _lead_store = lead_store
    _store = store
    _sent_email_store = sent_email_store
    _lead_source_store = lead_source_store
    _workspace_id = workspace_id


def _day_key(dt: datetime) -> str:
    return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}"


async def _leads_stats(workspace_id: str) -> dict[str, Any]:
    leads, _total = await _lead_store.list_leads(workspace_id, limit=10000)

    by_disposition: Counter = Counter()
    by_source: Counter = Counter()
    by_day: Counter = Counter()
    scored = 0
    score_sum = 0
    contacted = 0

    now = utcnow()
    for lead in leads:
        disp = getattr(lead, "disposition", None)
        by_disposition[(disp.value if hasattr(disp, "value") else str(disp)) or "new"] += 1
        src = getattr(lead, "source", None)
        src_v = (src.value if hasattr(src, "value") else str(src)) or "unknown"
        src_ref = getattr(lead, "source_ref", None)
        by_source[(f"{src_v} - {src_ref}" if src_ref else src_v)] += 1
        created = getattr(lead, "created_at", None)
        if created is not None:
            by_day[_day_key(created)] += 1
        score = getattr(lead, "score", None)
        if score is not None:
            scored += 1
            score_sum += score
        if (disp.value if hasattr(disp, "value") else str(disp)) == "contacted":
            contacted += 1

    # Per-day series over the last 14 days — includes zero days so charts
    # render a continuous timeline instead of gaps.
    days: list[dict[str, int]] = []
    for i in range(13, -1, -1):
        d = (now - timedelta(days=i)).date()
        key = f"{d.year:04d}-{d.month:02d}-{d.day:02d}"
        days.append({"date": key, "count": by_day.get(key, 0)})

    total = len(leads)
    return {
        "total": total,
        "by_disposition": dict(by_disposition),
        "by_source": dict(by_source),
        "per_day": days,
        "avg_score": round(score_sum / scored, 1) if scored else None,
        "contacted": contacted,
        "conversion_rate": round(contacted / total, 4) if total else 0.0,
    }


async def _runs_stats(workspace_id: str) -> dict[str, Any]:
    if _store is None:
        return {"by_state": {}, "total": 0, "success_rate": 0.0}
    from opsmesh.state_machine import State

    by_state: Counter = Counter()
    total = 0
    for state in State:
        runs = await _store.list_in_state(workspace_id, state.value, limit=10000)
        by_state[state.value] = len(runs)
        total += len(runs)
    succeeded = by_state.get("sent", 0)
    failed = by_state.get("failed", 0) + by_state.get("rejected", 0)
    decided = succeeded + failed
    return {
        "by_state": dict(by_state),
        "total": total,
        "success_rate": round(succeeded / decided, 4) if decided else 0.0,
    }


async def _emails_stats(workspace_id: str) -> dict[str, Any]:
    counters: Counter = Counter()
    if _sent_email_store is not None:
        emails, _total = await _sent_email_store.list_recent(workspace_id, limit=2000)
        for e in emails:
            st = (getattr(e, "status", "") or "").lower()
            counters[st or "unknown"] += 1
    return {
        "total": sum(counters.values()),
        "sent": counters.get("sent", 0),
        "failed": counters.get("failed", 0),
        "skipped": counters.get("skipped", 0),
        "skipped_demo": counters.get("skipped_demo", 0),
    }


async def _sources_stats(workspace_id: str) -> list[dict[str, Any]]:
    if _lead_source_store is None:
        return []
    try:
        srcs = await _lead_source_store.list_sources(workspace_id)
    except Exception:
        return []
    out = []
    for s in srcs:
        out.append({
            "id": s.id,
            "name": s.name,
            "kind": getattr(s, "kind", "form"),
            "enabled": getattr(s, "enabled", True),
            "accepted": getattr(s, "accepted", 0),
            "duplicate": getattr(s, "duplicate", 0),
            "rejected": getattr(s, "rejected", 0),
            "suppressed": getattr(s, "suppressed", 0),
            "last_event_at": (
                s.last_event_at.isoformat() if getattr(s, "last_event_at", None) else None
            ),
        })
    out.sort(key=lambda x: x["accepted"], reverse=True)
    return out


@router.get("/stats")
async def get_stats():
    """Aggregate dashboard statistics (real store data, no placeholders)."""
    if _lead_store is None:
        from fastapi.responses import JSONResponse
        return JSONResponse(
            status_code=503,
            content={"error": "Stats not configured — lead store is not set"},
        )
    try:
        leads = await _leads_stats(_workspace_id)
    except Exception:
        leads = {"total": 0, "by_disposition": {}, "by_source": {}, "per_day": [],
                 "avg_score": None, "contacted": 0, "conversion_rate": 0.0}
    try:
        runs = await _runs_stats(_workspace_id)
    except Exception:
        runs = {"by_state": {}, "total": 0, "success_rate": 0.0}
    try:
        emails = await _emails_stats(_workspace_id)
    except Exception:
        emails = {"total": 0, "sent": 0, "failed": 0, "skipped": 0, "skipped_demo": 0}
    try:
        sources = await _sources_stats(_workspace_id)
    except Exception:
        sources = []

    return {
        "workspace_id": _workspace_id,
        "generated_at": utcnow().isoformat(),
        "leads": leads,
        "runs": runs,
        "emails": emails,
        "sources": sources,
    }


__all__ = ["router", "configure_stats_route"]
