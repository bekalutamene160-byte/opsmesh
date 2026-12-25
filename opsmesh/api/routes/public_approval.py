"""OPSMESH public approval links (OpsMesh 2.4).

The endpoints behind the signed one-click links in approval emails:
they let the workspace owner approve / reject / request changes from
their inbox WITHOUT signing in to the platform.

  GET  /api/v1/public/approval/{approval_id}?token=...
       → limited approval view (kind, subject, recipient, body preview,
         expiry, status). No workspace id, no run internals, nothing else.
  POST /api/v1/public/approval/{approval_id}/decision
       → same decision semantics as the dashboard endpoint.

Security model (opsmesh/approval_links.py):
  - HMAC-SHA256(approval_id) signed token, constant-time verified on BOTH
    endpoints (the page load AND the decision — the decision never trusts
    the page).
  - The approval record itself enforces single-use, expiry, and payload
    binding — identical guarantees to a dashboard decision.
  - Decisions are audited with decided_by="email_link:<token prefix>" so
    the trail always shows HOW a decision was made.
  - Rate-limited per-IP like every public write endpoint.

This module deliberately does NOT require get_current_user: the signed
token IS the capability. It grants exactly one decision on exactly one
approval — nothing else (no reading leads, no session, no API access).
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from opsmesh.api.rate_limit import (
    APPROVAL_DECISION_LIMIT,
    limiter,
)
from opsmesh.approval_gate import (
    AlreadyResolvedError,
    ApprovalGate,
    InvalidDecisionError,
)
from opsmesh.approval_links import verify_approval_token
from opsmesh.approval_store import ApprovalNotFoundError
from opsmesh.models import ApprovalStatus

# NOTE: no `from __future__ import annotations`-lazy body-model pitfall —
# the decision body model is defined eagerly below (same pattern as
# approvals.py / lead_sources.py).

router = APIRouter(prefix="/api/v1/public", tags=["public-approval"])

# Module-level state — set by configure_public_approval_route()
_gate: Optional[ApprovalGate] = None
_queue = None
_lead_store = None
_state_store = None


def configure_public_approval_route(gate: ApprovalGate, queue=None, lead_store=None,
                                    state_store=None) -> None:
    """Wire the ApprovalGate (and optional queue + stores)."""
    global _gate, _queue, _lead_store, _state_store
    _gate = gate
    _queue = queue
    _lead_store = lead_store
    _state_store = state_store


class PublicDecisionRequest(BaseModel):
    token: str = Field(..., min_length=10, max_length=200)
    decision: str = Field(..., description="approve | reject | request_changes "
                                           "(Gate 1: proceed_with_limitations | request_more_info | stop)")
    feedback: Optional[str] = Field(None, max_length=1000)


def _auth_check(approval_id: str, token: str) -> None:
    """Verify the signed link token. Raises 403 on any mismatch."""
    if not verify_approval_token(approval_id, token or ""):
        raise HTTPException(
            403,
            "This link is not valid. Use the latest approval email, or open "
            "the dashboard (Approvals) to decide there.",
        )


def _sanitize_expires(record) -> str:
    try:
        return record.expires_at.isoformat()
    except Exception:
        return str(record.expires_at)


@router.get("/approval/{approval_id}")
async def public_get_approval(approval_id: str, token: str = ""):
    """Limited, token-gated approval view for the email decision page."""
    if _gate is None:
        raise HTTPException(503, "Approval gate not configured")
    _auth_check(approval_id, token)

    record = _gate.approval_store.get(approval_id)
    if record is None:
        raise HTTPException(404, "This approval no longer exists.")

    payload = record.payload if isinstance(record.payload, dict) else {}
    kind = record.kind.value if hasattr(record.kind, "value") else str(record.kind)
    status = record.status.value if hasattr(record.status, "value") else str(record.status)

    # Best-effort company name for the decision page (never fatal):
    # approval → run (has lead_id) → lead (has company name).
    lead_company = None
    lead_id = None
    try:
        run = None
        if _state_store is not None:
            run = await _state_store.load_latest(record.run_id, record.workspace_id)
        lead_id = getattr(run, "lead_id", None) or getattr(record, "lead_id", None)
        if _lead_store is not None and lead_id:
            lead = await _lead_store.get(record.workspace_id, lead_id)
            lead_company = (getattr(lead, "company_name", None)
                            or getattr(lead, "company", None)) or None
    except Exception:
        lead_company = None

    return {
        "approval_id": record.id,
        "run_id": record.run_id,
        "lead_id": lead_id,
        "lead_company": lead_company,
        "kind": kind,
        "status": status,
        "created_at": record.created_at.isoformat(),
        "expires_at": _sanitize_expires(record),
        "decision": record.decision,
        # The fields the decision needs — nothing more.
        "subject": payload.get("subject"),
        "to": payload.get("to"),
        "from": payload.get("from_"),
        "body_preview": (payload.get("body") or "")[:600],
        "summary": payload.get("summary"),
    }


@router.post("/approval/{approval_id}/decision")
@limiter.limit(APPROVAL_DECISION_LIMIT)
async def public_submit_decision(
    request: Request,
    approval_id: str,
    req: PublicDecisionRequest,
):
    """Submit a decision through a signed email link (no sign-in).

    Same semantics as POST /approvals/{id}/decision — the gate enforces
    single-use, expiry, and valid-decision rules; the run is re-enqueued
    so the worker resumes it.
    """
    if _gate is None:
        raise HTTPException(503, "Approval gate not configured")
    # The token is verified again HERE, not trusted from the page.
    _auth_check(approval_id, req.token)

    # Resolve the record's own workspace from the store — the signed token
    # is the capability; the gate still enforces its workspace binding.
    record = _gate.approval_store.get(approval_id)
    if record is None:
        raise HTTPException(404, "This approval no longer exists.")

    # Audit marker: the decision came from an email link. Only a short,
    # non-reversible prefix of the token is stored (never the secret).
    decided_by = f"email_link:{req.token[:8]}…"

    try:
        record = await _gate.decide(
            approval_id=approval_id,
            workspace_id=record.workspace_id,
            decision=req.decision,
            decided_by=decided_by,
            feedback=req.feedback,
        )
    except ApprovalNotFoundError:
        raise HTTPException(404, "This approval no longer exists.")
    except AlreadyResolvedError as e:
        raise HTTPException(409, f"Already decided: {e.message}")
    except InvalidDecisionError as e:
        raise HTTPException(422, str(e))

    # Re-enqueue the run so the worker resumes it (same as the dashboard).
    if _queue is not None:
        try:
            await _queue.enqueue(record.workspace_id, record.run_id)
        except Exception as e:
            import logging
            logging.getLogger("opsmesh.api.public_approval").warning(
                f"Failed to re-enqueue run {record.run_id} after email-link decision: {e}"
            )

    return {
        "approval_id": record.id,
        "decision": record.decision or "",
        "status": record.status.value if hasattr(record.status, "value") else str(record.status),
        "decided_at": record.decided_at.isoformat() if record.decided_at else None,
        "decided_by": decided_by,
    }


__all__ = ["router", "configure_public_approval_route"]
