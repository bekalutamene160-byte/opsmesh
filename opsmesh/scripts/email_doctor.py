"""OpsMesh 2.3 — Email Doctor: one command, the whole email pipeline diagnosed.

WHY THIS EXISTS
  "It says sent but nothing arrived" had four silent causes (kill switch on,
  demo guard with no test recipient, recipient != test recipient, mock
  fallback on a missing key) plus one provider-side cause (Resend's shared
  test sender only delivers to the account owner). Every one of them is a
  CONFIG problem — the code was doing exactly what it was told. The doctor
  walks the exact same decision tree the SendingSpecialist uses, prints
  PASS/FAIL per check with the precise fix, and optionally proves the chain
  live against the Resend API (key validity + domain verification + a real
  test send).

USAGE (from the repo root, venv active):
  python -m opsmesh.scripts.email_doctor            # offline config audit
  python -m opsmesh.scripts.email_doctor --live     # + verify key & domains via Resend API
  python -m opsmesh.scripts.email_doctor --live --send --to you@yourmail.com
                                                    # + send a REAL test email
Exit code 0 = every critical check passed; 1 = at least one FAIL.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

RESULTS: list[tuple[str, str]] = []  # (verdict, line)
CRITICAL_FAILS = 0


def _pass(msg: str) -> None:
    RESULTS.append(("PASS", msg))
    print(f"  [PASS] {msg}")


def _fail(msg: str, fix: str = "") -> None:
    global CRITICAL_FAILS
    CRITICAL_FAILS += 1
    RESULTS.append(("FAIL", msg))
    print(f"  [FAIL] {msg}")
    if fix:
        print(f"         FIX: {fix}")


def _warn(msg: str, fix: str = "") -> None:
    RESULTS.append(("WARN", msg))
    print(f"  [WARN] {msg}")
    if fix:
        print(f"         FIX: {fix}")


def _info(msg: str) -> None:
    RESULTS.append(("INFO", msg))
    print(f"  [INFO] {msg}")


def step(name: str) -> None:
    print(f"\n== {name} " + "=" * max(1, 62 - len(name)))


async def run_doctor(live: bool, send: bool, to: str) -> int:
    # Imports are inside so a broken install fails with a clear message.
    from opsmesh.config import get_settings, is_demo_mode

    step("1. Load configuration (.env in the current directory)")
    settings = get_settings()
    _info(
        f"email_provider={settings.email_provider!r}  "
        f"kill_switch={settings.email_kill_switch!r}  "
        f"access_mode={settings.access_mode!r}"
    )
    if settings.email_provider != "resend":
        _fail(
            f"OPSMESH_EMAIL_PROVIDER is {settings.email_provider!r}, not 'resend' "
            "— the lead workflow would send nothing real.",
            "set OPSMESH_EMAIL_PROVIDER=resend in .env (or on Render -> "
            "Environment), then restart the server.",
        )
    else:
        _pass("OPSMESH_EMAIL_PROVIDER=resend")

    step("2. Resend API key")
    if not settings.email_api_key:
        _fail(
            "OPSMESH_EMAIL_API_KEY is empty — provider creation silently falls "
            "back to the MOCK (simulated sends that never leave the process).",
            "set OPSMESH_EMAIL_API_KEY=re_xxx in .env (from "
            "https://resend.com/api-keys), then restart.",
        )
    elif not settings.email_api_key.startswith("re_"):
        _warn(
            "OPSMESH_EMAIL_API_KEY does not start with 're_' — double-check you "
            "copied a Resend API key, not the dashboard password or a domain ID.",
        )
    else:
        _pass("OPSMESH_EMAIL_API_KEY is set (re_...)")

    step("3. Kill switch")
    if settings.email_kill_switch:
        _fail(
            "OPSMESH_EMAIL_KILL_SWITCH=true — EVERY real send is blocked and "
            "the run records 'skipped' (this is the #1 cause of 'says sent, "
            "nothing arrived').",
            "set OPSMESH_EMAIL_KILL_SWITCH=false in .env, then restart.",
        )
    else:
        _pass("OPSMESH_EMAIL_KILL_SWITCH=false (real sends allowed)")

    step("4. Demo-mode recipient guard")
    if is_demo_mode(settings):
        _info("access_mode=single_user_demo (the default)")
        if not settings.email_test_recipient:
            _fail(
                "Demo mode + empty OPSMESH_EMAIL_TEST_RECIPIENT — real sends to "
                "ANY address are SKIPPED (recorded as skipped_demo, run still "
                "shows 'sent').",
                "set OPSMESH_EMAIL_TEST_RECIPIENT=<your own email> in .env "
                "(or set OPSMESH_ACCESS_MODE=multi_user for production).",
            )
        else:
            _pass(
                f"Demo mode test recipient: {settings.email_test_recipient} "
                "(the lead's contact_email must EQUAL this for the send to happen)"
            )
    else:
        _pass("access_mode=multi_user (no demo recipient restriction)")

    step("5. Sender identity (the Resend test-sender trap)")
    sender = settings.workspace_sender_identity
    _info(f"OPSMESH_WORKSPACE_SENDER_IDENTITY={sender!r}")
    if "resend.dev" in sender:
        _warn(
            "You are sending from Resend's shared test sender "
            "(onboarding@resend.dev). Resend policy: it can ONLY deliver to the "
            "exact email address you signed up to Resend with — any other "
            "recipient gets a 403 error.",
            "for real outreach: verify your own domain at "
            "https://resend.com/domains, then set "
            "OPSMESH_WORKSPACE_SENDER_IDENTITY='Your Name <you@yourdomain.com>'.",
        )
    else:
        _pass("Custom sender identity configured")

    step("6. Provider construction (same factory the server uses)")
    try:
        from opsmesh.adapters.provider_factory import create_email_provider

        provider = create_email_provider(settings)
        real = bool(getattr(provider, "REAL_DELIVERY", False))
        if real:
            _pass(
                f"Provider built: {type(provider).__name__} (REAL delivery)"
            )
        else:
            _fail(
                f"Provider built: {type(provider).__name__} — that is the MOCK, "
                "so sends are simulated.",
                "check OPSMESH_EMAIL_PROVIDER / OPSMESH_EMAIL_API_KEY above.",
            )
    except ValueError as e:
        _fail(f"Provider construction failed: {e}", "fix the env vars above.")

    step("7. Delivery webhook (optional, closes the feedback loop)")
    if getattr(settings, "resend_webhook_secret", ""):
        _pass("OPSMESH_RESEND_WEBHOOK_SECRET set (delivery events will be tracked)")
    else:
        _warn(
            "OPSMESH_RESEND_WEBHOOK_SECRET is empty — delivered/opened/bounced "
            "events from Resend are not ingested (optional).",
            "Resend dashboard -> Webhooks -> endpoint "
            "https://<your-host>/api/v1/webhooks/resend, copy the whsec_... "
            "secret into OPSMESH_RESEND_WEBHOOK_SECRET.",
        )

    # ------------------------------------------------------------------
    # LIVE checks — talk to Resend's API with the configured key
    # ------------------------------------------------------------------
    if live and settings.email_api_key:
        import httpx

        step("8. LIVE: verify the API key + domains (GET api.resend.com/domains)")
        try:
            async with httpx.AsyncClient(
                base_url="https://api.resend.com",
                headers={"Authorization": f"Bearer {settings.email_api_key}"},
                timeout=15.0,
            ) as client:
                r = await client.get("/domains")
                if r.status_code == 200:
                    _pass("API key is VALID (Resend accepted it)")
                    domains = r.json().get("data", []) or []
                    if not domains:
                        _warn(
                            "No domains in your Resend account — you can only "
                            "send from onboarding@resend.dev to your own "
                            "account address.",
                            "add + verify a domain at https://resend.com/domains.",
                        )
                    for d in domains:
                        name = d.get("name", "?")
                        status = d.get("status", "?")
                        if status == "verified":
                            _pass(f"Domain {name}: verified (can send to anyone)")
                        else:
                            _warn(
                                f"Domain {name}: status={status} (NOT verified — "
                                "sends from it will be rejected)",
                                "add the DKIM/SPF records Resend shows you, "
                                "then re-check.",
                            )
                elif r.status_code == 401:
                    _fail(
                        "Resend rejected the API key (401) — it is wrong, "
                        "revoked, or from a different account.",
                        "create a fresh key at https://resend.com/api-keys.",
                    )
                else:
                    _warn(f"Domains check returned HTTP {r.status_code}: {r.text[:120]}")
        except Exception as e:
            _warn(f"Could not reach Resend ({type(e).__name__}: {e})")

    if send:
        step("9. LIVE: send a REAL test email through the OpsMesh provider stack")
        recipient = to or settings.email_test_recipient
        if not recipient:
            _fail(
                "No test recipient: pass --to you@yourmail.com or set "
                "OPSMESH_EMAIL_TEST_RECIPIENT."
            )
        else:
            from opsmesh.adapters.email.base import EmailMessage

            provider = None
            try:
                from opsmesh.adapters.provider_factory import create_email_provider

                provider = create_email_provider(settings)
            except ValueError as e:
                _fail(f"Provider construction failed: {e}")
            if provider is not None:
                import secrets as _secrets

                msg = EmailMessage(
                    to=recipient,
                    from_=settings.workspace_sender_identity,
                    subject="OpsMesh email doctor — real delivery test",
                    body=(
                        "This is a REAL test email sent by "
                        "python -m opsmesh.scripts.email_doctor --send.\n\n"
                        "If you can read this, your OpsMesh -> Resend -> inbox "
                        "pipeline is working end to end."
                    ),
                    approval_id="ap_" + _secrets.token_hex(6),
                    idempotency_key=f"idem_doctor_{_secrets.token_hex(8)}",
                )
                try:
                    result = await provider.send(msg)
                    _pass(
                        f"Resend ACCEPTED the email (message_id={result.message_id}). "
                        f"Check the inbox (and spam folder) of {recipient} — "
                        "it should arrive within a minute."
                    )
                except Exception as e:
                    _fail(f"Resend rejected the send: {e}")
                finally:
                    closer = getattr(provider, "close", None)
                    if closer:
                        await closer()

    # ------------------------------------------------------------------
    # Summary
    # ------------------------------------------------------------------
    step("Summary")
    verdicts = [v for v, _ in RESULTS]
    print(
        f"  {verdicts.count('PASS')} passed, {CRITICAL_FAILS} failed, "
        f"{verdicts.count('WARN')} warnings"
    )
    if CRITICAL_FAILS:
        print(
            "\n  Verdict: EMAIL IS NOT FULLY WIRED. Fix every [FAIL] above, "
            "restart the server, and run the doctor again."
        )
        return 1
    print(
        "\n  Verdict: configuration is COMPLETE. Real sends will leave the "
        "process and be accepted by Resend."
    )
    if any("resend.dev" in (m or "") for _, m in RESULTS if _ == "WARN"):
        print(
            "  Reminder: with the resend.dev test sender, delivery only "
            "succeeds to your own Resend account address."
        )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="python -m opsmesh.scripts.email_doctor",
        description="Diagnose the OpsMesh -> Resend email pipeline end to end.",
    )
    parser.add_argument(
        "--live", action="store_true",
        help="Also verify the API key and domain verification against the Resend API.",
    )
    parser.add_argument(
        "--send", action="store_true",
        help="Also send a REAL test email through the configured provider "
        "(requires --live key checks to pass or --to).",
    )
    parser.add_argument(
        "--to", default="",
        help="Test recipient for --send (defaults to OPSMESH_EMAIL_TEST_RECIPIENT).",
    )
    args = parser.parse_args()

    print("=" * 66)
    print("OpsMesh Email Doctor — is email REALLY wired up end to end?")
    print("=" * 66)
    try:
        return asyncio.run(run_doctor(live=args.live, send=args.send, to=args.to))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
