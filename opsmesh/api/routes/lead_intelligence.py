"""OPSMESH Lead Intelligence Routes — relationship memory + opportunity forecast.

Endpoints (all workspace-scoped):
  GET    /api/v1/leads/{lead_id}/memory        — list memory records (newest first)
  DELETE /api/v1/leads/{lead_id}/memory        — retention control (all or ?record_id=)
  GET    /api/v1/leads/{lead_id}/forecast      — evidence-based conversion forecast

The forecast is computed by the deterministic engine in ``opsmesh/forecast.py``
and never fabricates values (see that module's docstring).
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from opsmesh.api.auth import get_current_user
from opsmesh.state_machine import State

router = APIRouter(prefix="/api/v1", tags=["lead-intelligence"])

# Module-level state — set by configure_intelligence_routes() (Phase 4 pattern)
_store = None
_lead_store = None
_memory_service = None


def configure_intelligence_routes(store, lead_store, memory_service) -> None:
    """Wire the intelligence routes with the shared stores + memory service.

    store: the StateStore (to enumerate runs for forecasting).
    lead_store: the LeadStore (to fetch the lead).
    memory_service: opsmesh.memory.MemoryService.
    """
    global _store, _lead_store, _memory_service
    _store = store
    _lead_store = lead_store
    _memory_service = memory_service


async def _get_lead_or_404(workspace_id: str, lead_id: str):
    if _lead_store is None:
        raise HTTPException(503, "Lead store not configured")
    lead = await _lead_store.get(workspace_id, lead_id)
    if lead is None:
        raise HTTPException(404, "Lead not found")
    return lead


async def _runs_for_lead(workspace_id: str, lead_id: str, limit: int = 100):
    """All runs for a lead. Uses list_in_state per state (the existing store
    API — no schema change needed), then filters by lead_id."""
    if _store is None:
        raise HTTPException(503, "Store not configured")
    found = []
    for s in State:
        state_runs = await _store.list_in_state(workspace_id, s.value, limit=500)
        found.extend(r for r in state_runs if r.lead_id == lead_id)
    found.sort(key=lambda r: r.updated_at, reverse=True)
    return found[:limit]


@router.get("/leads/{lead_id}/memory")
async def get_lead_memory(
    lead_id: str,
    limit: int = Query(50, ge=1, le=200),
    user: dict = Depends(get_current_user),
):
    """List the relationship memory records for a lead (newest first)."""
    if _memory_service is None:
        raise HTTPException(503, "Memory service not configured")
    workspace_id = user["workspace_id"]
    await _get_lead_or_404(workspace_id, lead_id)
    records = await _memory_service.list_for_lead(workspace_id, lead_id, limit=limit)
    return {
        "lead_id": lead_id,
        "records": [
            {
                "id": r.id,
                "kind": r.kind.value,
                "source": r.source,
                "content": r.content,
                "confidence": r.confidence,
                "run_id": r.run_id,
                "created_at": r.created_at.isoformat(),
            }
            for r in records
        ],
        "total": len(records),
    }


@router.delete("/leads/{lead_id}/memory")
async def delete_lead_memory(
    lead_id: str,
    record_id: Optional[str] = Query(None, description="Delete one record; omit to clear all"),
    user: dict = Depends(get_current_user),
):
    """Data-retention control: clear all memory for a lead, or one record."""
    if _memory_service is None:
        raise HTTPException(503, "Memory service not configured")
    workspace_id = user["workspace_id"]
    await _get_lead_or_404(workspace_id, lead_id)
    deleted = await _memory_service.delete_for_lead(workspace_id, lead_id, record_id)
    return {"status": "deleted", "lead_id": lead_id, "deleted": deleted}


@router.get("/leads/{lead_id}/forecast")
async def get_lead_forecast(lead_id: str, user: dict = Depends(get_current_user)):
    """Evidence-based opportunity forecast for a lead.

    The engine refuses to invent numbers: a lead with no runs returns
    status=insufficient_data with probability=null.
    """
    from opsmesh.forecast import forecast_opportunity

    workspace_id = user["workspace_id"]
    lead = await _get_lead_or_404(workspace_id, lead_id)
    runs = await _runs_for_lead(workspace_id, lead_id)
    return forecast_opportunity(lead, runs)


__all__ = ["router", "configure_intelligence_routes"]
