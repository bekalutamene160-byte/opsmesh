"""OPSMESH Public Chat Routes — the website chatbot endpoint.

Endpoints (token-gated with the SAME publishable token as the embed form):
  POST /api/v1/public/chat          — one visitor message -> one assistant reply
  GET  /api/v1/public/chat/status   — whether the chatbot is enabled

Security model (identical to POST /public/lead):
  - Authorization: Bearer <OPSMESH_PUBLIC_TOKEN>, constant-time compare.
  - Rate-limited per-IP (slowapi) — cost abuse protection.
  - Raw body parsed manually (avoids the slowapi string-annotation pitfall
    documented in leads.py).
  - Visitor input screened by the existing PromptInjectionHeuristic BEFORE
    the LLM sees it (inside ChatService).
  - The chatbot can only: answer, remember, and create a lead on explicit
    handoff. It can never read data, send email, or approve anything.
"""

import hmac
import json

from fastapi import APIRouter, HTTPException, Request

from opsmesh.api.rate_limit import CHAT_LIMIT, limiter

router = APIRouter(prefix="/api/v1", tags=["public-chat"])

# Module-level state — set by configure_chat_routes()
_chat_service = None
_intake_service = None
_public_token_value = ""
_chat_enabled = False


def configure_chat_routes(chat_service, intake_service, public_token: str, enabled: bool) -> None:
    """Wire the chat routes with the ChatService + intake service."""
    global _chat_service, _intake_service, _public_token_value, _chat_enabled
    _chat_service = chat_service
    _intake_service = intake_service
    _public_token_value = public_token or ""
    _chat_enabled = enabled


def _check_token(request: Request) -> None:
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token.")
    provided = auth[7:].strip()
    if not _public_token_value or not hmac.compare_digest(provided, _public_token_value):
        raise HTTPException(status_code=401, detail="Invalid publishable token.")


@router.get("/public/chat/status")
async def public_chat_status():
    """Report whether the chatbot endpoint is enabled (no token leak)."""
    return {"enabled": bool(_chat_enabled and _public_token_value)}


@router.post("/public/chat", status_code=200)
@limiter.limit(CHAT_LIMIT)
async def public_chat(request: Request):
    """One chat turn. Body: {"session_id": "...", "message": "..."}"""
    if _chat_service is None or not (_public_token_value and _chat_enabled):
        raise HTTPException(
            status_code=401,
            detail="Website chat is not enabled. Set OPSMESH_PUBLIC_TOKEN on the server.",
        )
    _check_token(request)

    raw_body = await request.body()
    try:
        data = json.loads(raw_body) if raw_body else {}
    except json.JSONDecodeError:
        raise HTTPException(status_code=422, detail="Body must be valid JSON.")

    session_id = str(data.get("session_id") or "")[:64].strip()
    message = str(data.get("message") or "")[:4000]
    if not session_id:
        raise HTTPException(status_code=422, detail="session_id is required.")
    if not message.strip():
        raise HTTPException(status_code=422, detail="message is required.")

    from opsmesh.config import get_settings, resolve_bound_workspace

    workspace_id = resolve_bound_workspace(get_settings())
    reply = await _chat_service.handle_message(
        workspace_id=workspace_id,
        session_id=session_id,
        content=message,
        intake_service=_intake_service,
    )
    return {
        "reply": reply.reply,
        "handoff_requested": reply.handoff_requested,
        "lead_id": reply.lead_id,
        "session_id": session_id,
    }


__all__ = ["router", "configure_chat_routes"]
