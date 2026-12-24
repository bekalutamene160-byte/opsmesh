"""
OPSMESH Lead Sources Routes — simple, self-serve lead-source integration.

OpsMesh 2.0 feature (Integrations portal -> "Lead sources"). The design
follows the industry-standard pattern used by Zapier catch-hooks, Typeform /
Tally webhook delivery, Pipedrive web forms, and HubSpot lead capture:

  1. The operator creates a NAMED source in the portal
     (e.g., "Website contact form", "Zapier -> Facebook Lead Ads").
  2. OpsMesh mints a unique ingest token and shows the hook URL:
         POST /api/v1/hooks/lead/{token}
     The token is IN the URL — external form tools cannot sign HMACs, so
     URL-embedded entropy (16 bytes) is the auth. Zapier's catch-hook
     works exactly this way.
  3. The operator points ANY tool at the URL (Tally/Typeform webhook,
     Zapier webhook step, curl, custom form script) and OpsMesh runs the
     normal pipeline: research -> qualify -> draft -> critic -> HITL
     approval -> send -> CRM.
  4. The portal shows per-source delivery stats (accepted / duplicate /
     suppressed / rejected / last event) and a one-click "Send test lead".

Portal endpoints (authenticated via get_current_user, workspace-bound):
  GET    /api/v1/lead-sources                — list (with stats)
  POST   /api/v1/lead-sources                — create {name, kind} -> 201
  GET    /api/v1/lead-sources/{source_id}    — detail (incl. token)
  PATCH  /api/v1/lead-sources/{source_id}   — rename / enable / disable
  DELETE /api/v1/lead-sources/{source_id}   — delete the source
  POST   /api/v1/lead-sources/{source_id}/rotate    — new token (old URL dies)
  POST   /api/v1/lead-sources/{source_id}/test      — send a test lead

Public ingest endpoint (no auth; token in URL; rate-limited):
  POST   /api/v1/hooks/lead/{token}          — 202 Accepted

Security model (deliberate — same as Zapier):
  - The token can ONLY create leads — never read, send, or approve.
  - Workspace binding is server-side: the source config carries the
    workspace_id; the request NEVER supplies one.
  - Unknown token -> 404 (does not leak which tokens exist).
  - Disabled source -> 410 Gone (clear feedback for the integrator).
  - Rate-limited per-IP; payload validated (email format, lead_type enum,
    field caps); honeypot field drops bots; dedup on submission_id.
  - Suppressed emails return a deliberately vague 202 (same policy as
    /events/new_lead) so the endpoint does not leak suppression state.

Architecture: module-level state pattern (same as leads.py / webhook.py).
configure_lead_source_routes() sets module-level variables the handlers
read at request time, and PURGES previously nested routes + slowapi limit
entries so repeated create_app() calls (tests) do not stack duplicates
(the same idempotency guard webhook.py applies).
"""

# NOTE: This module must NOT use `from __future__ import annotations`.
# Same reason as leads.py: FastAPI resolves lazy string annotations for body
# models against module globals at decoration time; eager annotations
# sidestep the resolution entirely.

import json
from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field

from opsmesh.api.auth import get_current_user
from opsmesh.api.rate_limit import (
    LEAD_HOOK_LIMIT,
    LEAD_SOURCE_ADMIN_LIMIT,
    limiter,
)
from opsmesh.adapters.db.lead_source_store import (
    LeadSourceStore,
    create_lead_source_store,
)
from opsmesh.models import LeadSource, LeadSourceConfig
from opsmesh.services.lead_intake import (
    DuplicateSubmission,
    LeadIntakeService,
    SuppressedEmail,
)


router = APIRouter(prefix="/api/v1", tags=["lead-sources"])

# Module-level state — set by configure_lead_source_routes()
_intake_service: Optional[LeadIntakeService] = None
_source_store: Optional[LeadSourceStore] = None
_workspace_id: str = "default"


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class CreateSourceRequest(BaseModel):
    """Create a named lead source. `kind` is a display label only."""
    name: str = Field(min_length=1, max_length=120)
    kind: str = Field(default="webhook", pattern="^(webhook|api|form|chat|automation)$")


class UpdateSourceRequest(BaseModel):
    """Rename and/or enable/disable a source."""
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    enabled: Optional[bool] = None


class SourceResponse(BaseModel):
    """A lead source as shown in the portal (token included — the portal
    needs it to display the hook URL; it is publishable by design)."""
    id: str
    name: str
    kind: str = "webhook"
    token: str
    enabled: bool = True
    accepted: int = 0
    duplicate: int = 0
    suppressed: int = 0
    rejected: int = 0
    last_event_at: Optional[str] = None
    created_at: str
    updated_at: str


class SourceListResponse(BaseModel):
    sources: list[SourceResponse]
    total: int


class HookPayload(BaseModel):
    """Validated payload for the public ingest hook.

    Same validation layer as PublicLeadPayload (webhook.py): a direct API
    caller can bypass any client-side widget, so caps/enums are enforced
    here. The honeypot field (website_hp) is accepted but non-empty values
    cause a silent drop (bot trap).
    """
    contact_email: EmailStr
    contact_name: Optional[str] = Field(default=None, max_length=200)
    company: Optional[str] = Field(default="", max_length=200)
    industry: Optional[str] = Field(default=None, max_length=120)
    website: Optional[str] = Field(default=None, max_length=300)
    notes: Optional[str] = Field(default=None, max_length=2000)
    employees: Optional[int] = Field(default=None, ge=1, le=1_000_000)
    lead_type: str = Field(default="company", pattern="^(company|individual)$")
    submission_id: Optional[str] = Field(default=None, min_length=1, max_length=200)
    website_hp: Optional[str] = Field(default=None, max_length=2000)


class TestSourceResponse(BaseModel):
    """Result of POST /lead-sources/{id}/test."""
    status: str
    source: str
    lead_id: Optional[str] = None
    run_id: Optional[str] = None
    detail: Optional[str] = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _to_response(s: LeadSourceConfig) -> SourceResponse:
    return SourceResponse(
        id=s.id,
        name=s.name,
        kind=s.kind,
        token=s.token,
        enabled=s.enabled,
        accepted=s.accepted,
        duplicate=s.duplicate,
        suppressed=s.suppressed,
        rejected=s.rejected,
        last_event_at=s.last_event_at.isoformat() if s.last_event_at else None,
        created_at=s.created_at.isoformat(),
        updated_at=s.updated_at.isoformat(),
    )


async def _ingest_from_source(
    source: LeadSourceConfig,
    payload: HookPayload,
) -> dict:
    """Shared ingest path used by BOTH the public hook and the portal's
    "Send test lead" button — one code path, one set of counters.

    Returns the JSON response body (dict). Counter outcomes are recorded
    on every attempt so portal stats stay truthful.
    """
    try:
        result = await _intake_service.create_lead(
            workspace_id=source.workspace_id,
            company=payload.company or "",
            contact_email=str(payload.contact_email),
            contact_name=payload.contact_name,
            industry=payload.industry,
            employees=payload.employees,
            website=payload.website,
            notes=payload.notes,
            lead_type=payload.lead_type,
            source=LeadSource.WEBHOOK,
            submission_id=payload.submission_id,
            source_ref=source.name,
        )
    except DuplicateSubmission:
        await _source_store.record_event(
            source.workspace_id, source.id, "duplicate"
        )
        return {
            "status": "duplicate",
            "source": source.name,
            "submission_id": payload.submission_id,
        }
    except SuppressedEmail:
        # Deliberately vague — do not leak suppression-list state.
        await _source_store.record_event(
            source.workspace_id, source.id, "suppressed"
        )
        return {"status": "accepted"}

    await _source_store.record_event(
        source.workspace_id, source.id, "accepted"
    )
    return {
        "status": "accepted",
        "source": source.name,
        "lead_id": result.lead_id,
        "run_id": result.run_id,
    }


# ---------------------------------------------------------------------------
# Configure (called from create_app; idempotent across repeated create_app)
# ---------------------------------------------------------------------------


def configure_lead_source_routes(
    intake_service: LeadIntakeService,
    source_store: Optional[LeadSourceStore] = None,
    workspace_id: str = "default",
) -> None:
    """Wire the lead-source routes with the shared intake service + store.

    Safe to call any number of times (tests create several apps): nested
    routes are purged before re-registering so the module-level router and
    slowapi's limit registry never accumulate duplicates — the same guard
    webhook.py applies (audit P2-1).
    """
    global _intake_service, _source_store, _workspace_id
    _intake_service = intake_service
    _source_store = source_store or create_lead_source_store()
    _workspace_id = workspace_id

    _nested_paths = {
        "/api/v1/lead-sources",
        "/api/v1/lead-sources/{source_id}",
        "/api/v1/lead-sources/{source_id}/rotate",
        "/api/v1/lead-sources/{source_id}/test",
        "/api/v1/hooks/lead/{token}",
    }
    router.routes[:] = [
        r for r in router.routes
        if getattr(r, "path", None) not in _nested_paths
    ]
    for _fname in ("create_source", "get_source", "update_source",
                   "delete_source", "rotate_source", "test_source",
                   "lead_source_hook"):
        limiter._route_limits.pop(f"opsmesh.api.routes.lead_sources.{_fname}", None)

    # ------------------------------------------------------------------
    # Portal management endpoints (authenticated, workspace-bound)
    # ------------------------------------------------------------------

    @router.get("/lead-sources", response_model=SourceListResponse)
    async def list_sources(user: dict = Depends(get_current_user)):
        """List this workspace's lead sources with delivery stats."""
        if _source_store is None:
            raise HTTPException(503, "Lead source store not configured")
        items = await _source_store.list_sources(user["workspace_id"])
        return SourceListResponse(
            sources=[_to_response(s) for s in items], total=len(items)
        )

    @router.post("/lead-sources", status_code=201, response_model=SourceResponse)
    @limiter.limit(LEAD_SOURCE_ADMIN_LIMIT)
    async def create_source(req: CreateSourceRequest, request: Request):
        """Create a named lead source. Returns the source + its ingest token."""
        if _source_store is None:
            raise HTTPException(503, "Lead source store not configured")
        name = (req.name or "").strip()
        if not name:
            raise HTTPException(422, "Source name cannot be blank.")
        source = LeadSourceConfig(
            workspace_id=_workspace_id,
            name=name,
            kind=req.kind,
        )
        await _source_store.save(source)
        return _to_response(source)

    @router.get("/lead-sources/{source_id}", response_model=SourceResponse)
    async def get_source(source_id: str, user: dict = Depends(get_current_user)):
        """Get one lead source (detail + token + stats)."""
        if _source_store is None:
            raise HTTPException(503, "Lead source store not configured")
        s = await _source_store.get(user["workspace_id"], source_id)
        if s is None:
            raise HTTPException(404, "Lead source not found")
        return _to_response(s)

    @router.patch("/lead-sources/{source_id}", response_model=SourceResponse)
    @limiter.limit(LEAD_SOURCE_ADMIN_LIMIT)
    async def update_source(
        req: UpdateSourceRequest, source_id: str, request: Request,
        user: dict = Depends(get_current_user),
    ):
        """Rename and/or enable/disable a source.

        Disabling keeps the row (and its stats) but makes the public hook
        return 410 — for pausing a form without losing history.
        """
        if _source_store is None:
            raise HTTPException(503, "Lead source store not configured")
        s = await _source_store.get(user["workspace_id"], source_id)
        if s is None:
            raise HTTPException(404, "Lead source not found")
        if req.name is not None:
            s.name = req.name.strip()
            if not s.name:
                raise HTTPException(422, "Source name cannot be blank.")
        if req.enabled is not None:
            s.enabled = req.enabled
        await _source_store.save(s)
        return _to_response(s)

    @router.delete("/lead-sources/{source_id}", status_code=200)
    @limiter.limit(LEAD_SOURCE_ADMIN_LIMIT)
    async def delete_source(source_id: str, request: Request,
                            user: dict = Depends(get_current_user)):
        """Delete a source. The hook URL dies immediately.

        Leads already delivered via this source keep their `source_ref`
        attribution (the name string is denormalized onto the lead).
        """
        if _source_store is None:
            raise HTTPException(503, "Lead source store not configured")
        deleted = await _source_store.delete(user["workspace_id"], source_id)
        if not deleted:
            raise HTTPException(404, "Lead source not found")
        return {"status": "deleted", "source_id": source_id}

    @router.post("/lead-sources/{source_id}/rotate", response_model=SourceResponse)
    @limiter.limit(LEAD_SOURCE_ADMIN_LIMIT)
    async def rotate_source(source_id: str, request: Request,
                            user: dict = Depends(get_current_user)):
        """Rotate the ingest token. The old hook URL stops working
        immediately (find_by_token only matches the new token); the portal
        then shows the new URL to copy."""
        if _source_store is None:
            raise HTTPException(503, "Lead source store not configured")
        s = await _source_store.get(user["workspace_id"], source_id)
        if s is None:
            raise HTTPException(404, "Lead source not found")
        from opsmesh.models import utcnow as _utc
        import secrets as _secrets
        s.token = _secrets.token_hex(16)
        s.updated_at = _utc()
        await _source_store.save(s)
        return _to_response(s)

    @router.post(
        "/lead-sources/{source_id}/test",
        status_code=202,
        response_model=TestSourceResponse,
    )
    @limiter.limit(LEAD_SOURCE_ADMIN_LIMIT)
    async def test_source(source_id: str, request: Request,
                          user: dict = Depends(get_current_user)):
        """Send a synthetic test lead through this source's REAL ingest
        path — the same counters, the same LeadIntakeService, the same
        pipeline (research -> ... -> HITL approval). If this returns
        accepted + lead_id, the integration works end to end.
        """
        if _source_store is None or _intake_service is None:
            raise HTTPException(503, "Lead source store not configured")
        s = await _source_store.get(user["workspace_id"], source_id)
        if s is None:
            raise HTTPException(404, "Lead source not found")
        if not s.enabled:
            raise HTTPException(409, "Source is disabled — enable it first.")

        payload = HookPayload(
            contact_email=f"test+{uuid4().hex[:8]}@opsmesh.dev",
            contact_name="OpsMesh Test",
            company=f"Test lead via {s.name}",
            industry="Integration test",
            notes=f"Synthetic test lead sent from the OpsMesh Integrations "
                  f"portal at {s.name}'s 'Send test lead' button.",
            lead_type="company",
            submission_id=f"test_{s.id}_{uuid4().hex[:8]}",
        )
        body = await _ingest_from_source(s, payload)
        return TestSourceResponse(
            status=body.get("status", "error"),
            source=s.name,
            lead_id=body.get("lead_id"),
            run_id=body.get("run_id"),
            detail=(
                "Lead created and queued — watch the Leads tab (and the "
                "Approvals tab once the draft clears the critic)."
                if body.get("status") == "accepted"
                else "No new lead created (duplicate or suppressed)."
            ),
        )

    # ------------------------------------------------------------------
    # PUBLIC ingest hook — token in URL (Zapier catch-hook style)
    # ------------------------------------------------------------------

    @router.post("/hooks/lead/{token}", status_code=202)
    @limiter.limit(LEAD_HOOK_LIMIT)
    async def lead_source_hook(token: str, request: Request):
        """Public lead ingest for a lead source.

        Body: HookPayload JSON (same fields the embed widget sends):
          { "company", "contact_email", "contact_name", "industry",
            "website", "notes", "employees", "lead_type",
            "submission_id", "website_hp" }

        Returns 202 + {status: accepted, lead_id, run_id} on success.
        Returns 202 with status=duplicate on a repeated submission_id.
        Returns 404 for an unknown token (no enumeration).
        Returns 410 if the source exists but is disabled.
        Returns 422 on validation errors (bad email, bad lead_type...).
        Honeypot (website_hp non-empty) -> 202 accepted, no lead created.
        """
        if _source_store is None or _intake_service is None:
            raise HTTPException(503, "Lead ingest not configured")

        source = await _source_store.find_by_token(token)
        if source is None:
            raise HTTPException(404, "Unknown lead source.")
        if not source.enabled:
            raise HTTPException(
                410, "This lead source is disabled. Enable it in OpsMesh."
            )

        raw_body = await request.body()
        try:
            data = json.loads(raw_body) if raw_body else {}
        except json.JSONDecodeError:
            await _source_store.record_event(
                source.workspace_id, source.id, "rejected"
            )
            raise HTTPException(400, "Invalid JSON body.")

        try:
            payload = HookPayload.model_validate(data)
        except Exception as e:
            await _source_store.record_event(
                source.workspace_id, source.id, "rejected"
            )
            raise HTTPException(
                422, detail=f"Validation error: {str(e)[:300]}"
            )

        # Honeypot: bots that auto-fill every hidden field trip it.
        # Same 202 shape as success (minus ids) so the bot can't tell.
        if payload.website_hp:
            await _source_store.record_event(
                source.workspace_id, source.id, "rejected"
            )
            return {"status": "accepted"}

        # Company leads require a company name (the embed widget enforces
        # this client-side too; direct API callers are held to it here).
        if payload.lead_type == "company" and not (payload.company or "").strip():
            await _source_store.record_event(
                source.workspace_id, source.id, "rejected"
            )
            raise HTTPException(
                422,
                detail="company is required for lead_type='company'.",
            )

        return await _ingest_from_source(source, payload)


__all__ = [
    "router",
    "configure_lead_source_routes",
    "CreateSourceRequest",
    "UpdateSourceRequest",
    "SourceResponse",
    "SourceListResponse",
    "HookPayload",
]
