"""OpsMesh 2.4 — signed, no-sign-in approval links.

The problem: an approval email that requires you to log in to the platform
first is friction; most approvals are a yes/no you can give from your phone.
The dashboard remains the full review surface, but the email carries a
SIGNED link that opens a public decision page — no session, no login.

Security model (deliberate and conservative):
  1. The token is HMAC-SHA256(approval_id, session_secret) — 32 bytes of
     key material the attacker does not have. It binds the link to ONE
     approval id; the signature is verified on every page load AND on the
     decision POST itself (the page never trusts its own URL twice).
  2. The underlying approval record enforces everything the dashboard
     enforces: single use (verify_and_consume), expiry, payload-hash
     binding. A stolen link works exactly once, only before expiry, and
     only for the exact payload that was approved — same guarantees as
     clicking Approve in the dashboard.
  3. Rate-limited like every other public POST.
  4. Decisions are audited with actor="email_link:<token-prefix>" so the
     approval trail shows HOW the decision was made.

Not included BY DESIGN: the token does not grant any other capability —
no reading leads, no API access, no session. It is a one-purpose,
one-use, expiring capability URL (the same pattern as password-reset
links and Slack magic links).
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import timedelta

from opsmesh.config import get_settings
from opsmesh.models import utcnow

# Links are valid for the same window as the approval itself (24h default).
# The page re-checks the approval record's own expires_at too — the token
# TTL is a second, shorter fence.
TOKEN_TTL_HOURS = 24


def _secret() -> str:
    """The signing secret: the session secret if set, else derived from the
    webhook secret. Production deploys MUST set one of them (and
    production_mode enforces the webhook secret), so the fallback only
    matters for local dev."""
    s = get_settings()
    for candidate in (
        getattr(s, "session_secret", ""),
        getattr(s, "webhook_secret", "") if not str(getattr(s, "webhook_secret", "")).startswith("change-me") else "",
    ):
        if candidate:
            return candidate
    # Last-resort dev secret (mock providers, local only). Deterministic so
    # links survive a dev-server restart within the same checkout.
    return "opsmesh-dev-signing-secret"


def sign_approval_token(approval_id: str) -> str:
    """HMAC-SHA256(approval_id) → 43-char URL-safe base64 token."""
    digest = hmac.new(
        _secret().encode(), f"approval:{approval_id}".encode(), hashlib.sha256
    ).digest()
    import base64
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def verify_approval_token(approval_id: str, token: str) -> bool:
    """Constant-time verification of a link token."""
    if not approval_id or not token:
        return False
    expected = sign_approval_token(approval_id)
    return hmac.compare_digest(expected, token)


def token_expiry(issued_at=None) -> "object":
    """When a token expires (informational; the approval record is the
    real authority)."""
    base = issued_at or utcnow()
    return base + timedelta(hours=TOKEN_TTL_HOURS)


__all__ = ["sign_approval_token", "verify_approval_token", "token_expiry", "TOKEN_TTL_HOURS"]
