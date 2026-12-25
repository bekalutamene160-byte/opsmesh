"""OpsMesh 2.3 unit tests — Resend provider error explanation quality.

The incident: operators saw "Resend API error: 403" with no clue that their
sender identity was the problem. These tests pin the _explain_send_error
contract: every common Resend rejection must surface (a) Resend's own
message, (b) a CAUSE, and (c) an actionable FIX.

Uses httpx.MockTransport injected into the provider's client (the provider
reuses a pre-set client, so no network is touched).
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from opsmesh.adapters.email.base import EmailMessage
from opsmesh.adapters.email.resend import ResendEmailProvider
from opsmesh.retry import RateLimitError, TransientError


def _msg(to: str = "buyer@example.org") -> EmailMessage:
    return EmailMessage(
        to=to,
        from_="OpsMesh <onboarding@resend.dev>",
        subject="Hi",
        body="Body",
        approval_id="ap_000000000000",
        idempotency_key="idem_test",
    )


def _provider(handler) -> ResendEmailProvider:
    p = ResendEmailProvider(api_key="re_test")
    transport = httpx.MockTransport(handler)
    p._client = httpx.AsyncClient(
        base_url="https://api.resend.com",
        headers={"Authorization": "Bearer re_test"},
        transport=transport,
        timeout=5.0,
    )
    return p


def _json_response(status: int, body: dict) -> httpx.Response:
    return httpx.Response(status, json=body)


class TestErrorExplanations:
    @pytest.mark.asyncio
    async def test_test_sender_restriction_explains_the_trap(self):
        """Resend's most confusing rejection: the shared resend.dev sender
        only delivers to the account owner's address."""
        def handler(request):
            return _json_response(403, {
                "name": "access_restricted",
                "message": "You can only send testing emails to your own email address (owner@resend.dev)",
                "statusCode": 403,
            })

        provider = _provider(handler)
        with pytest.raises(ValueError) as ei:
            await provider.send(_msg())
        text = str(ei.value)
        assert "own email address" in text
        assert "CAUSE" in text
        assert "FIX" in text
        assert "resend.com/domains" in text
        await provider.close()

    @pytest.mark.asyncio
    async def test_unverified_domain_error_explains_domain_verification(self):
        def handler(request):
            return _json_response(403, {
                "name": "verification_error",
                "message": "The from address does not match a verified domain",
                "statusCode": 403,
            })

        provider = _provider(handler)
        with pytest.raises(ValueError) as ei:
            await provider.send(_msg())
        text = str(ei.value)
        assert "verified" in text
        assert "DKIM/SPF" in text
        await provider.close()

    @pytest.mark.asyncio
    async def test_invalid_api_key_error_explains_key_fix(self):
        def handler(request):
            return _json_response(401, {
                "name": "unauthorized",
                "message": "Invalid API key provided",
                "statusCode": 401,
            })

        provider = _provider(handler)
        with pytest.raises(ValueError) as ei:
            await provider.send(_msg())
        text = str(ei.value)
        assert "OPSMESH_EMAIL_API_KEY" in text
        assert "resend.com/api-keys" in text
        await provider.close()

    @pytest.mark.asyncio
    async def test_generic_422_includes_resend_message(self):
        def handler(request):
            return _json_response(422, {
                "name": "validation_error",
                "message": "`to` must be a valid email address",
                "statusCode": 422,
            })

        provider = _provider(handler)
        with pytest.raises(ValueError) as ei:
            await provider.send(_msg())
        assert "must be a valid email" in str(ei.value)
        await provider.close()

    @pytest.mark.asyncio
    async def test_rate_limit_raises_ratelimiterror_with_retry_after(self):
        def handler(request):
            return httpx.Response(429, headers={"retry-after": "7"})

        provider = _provider(handler)
        with pytest.raises(RateLimitError) as ei:
            await provider.send(_msg())
        assert ei.value.retry_after == 7.0
        await provider.close()

    @pytest.mark.asyncio
    async def test_server_error_raises_transienterror(self):
        def handler(request):
            return httpx.Response(503, text="upstream down")

        provider = _provider(handler)
        with pytest.raises(TransientError):
            await provider.send(_msg())
        await provider.close()

    @pytest.mark.asyncio
    async def test_network_error_raises_transienterror(self):
        def handler(request):
            raise httpx.ConnectError("connection refused")

        provider = _provider(handler)
        with pytest.raises(TransientError):
            await provider.send(_msg())
        await provider.close()

    @pytest.mark.asyncio
    async def test_timeout_raises_asyncio_timeout(self):
        def handler(request):
            raise httpx.ReadTimeout("read timed out")

        provider = _provider(handler)
        with pytest.raises(asyncio.TimeoutError):
            await provider.send(_msg())
        await provider.close()

    @pytest.mark.asyncio
    async def test_success_returns_message_id(self):
        def handler(request):
            return _json_response(200, {"id": "resend-123"})

        provider = _provider(handler)
        result = await provider.send(_msg())
        assert result.message_id == "resend-123"
        assert result.status == "sent"
        await provider.close()
