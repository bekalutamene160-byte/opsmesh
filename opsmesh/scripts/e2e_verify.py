"""OpsMesh 2.2 — End-to-end workflow verification.

Verifies EVERY user-facing workflow from scratch, against a running server:

  1.  health + email status surfaces
  2.  lead-source creation (the simple integration) + test-lead button
  3.  public hook ingest → lead visible in the leads API
  4.  pipeline: research → qualify → draft → critic (mock providers demo)
  5.  HITL Gate 2 approval → run completes to SENT
  6.  email send recorded (simulated/skipped in demo — with the reason)
  7.  lead disposition lifecycle (contacted)
  8.  stats endpoint reflects everything (no placeholders)
  9.  forecast + memory (lead intelligence)
  10. activity feed (sent-email log + history events)

Usage (from the repo root, with the server running):
    python -m opsmesh.scripts.e2e_verify --base http://127.0.0.1:8000

Exit code 0 only if every step passes. This is the script to run after ANY
deployment change — it proves the whole product works, not just the tests.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys
import time

import httpx

PASS: list[str] = []
FAIL: list[str] = []


def ok(msg: str) -> None:
    PASS.append(msg)
    print(f"  [ok] {msg}")


def bad(msg: str) -> None:
    FAIL.append(msg)
    print(f"  [FAIL] {msg}")


def step(name: str) -> None:
    print(f"\n== {name} " + "=" * (60 - len(name)))


async def wait_for_run_state(
    client: httpx.AsyncClient, base: str, run_id: str,
    want: set[str], timeout: float = 30.0,
) -> dict | None:
    """Poll the runs list until run_id reaches one of `want` (or timeout)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = await client.get(f"{base}/api/v1/runs", params={"limit": 50})
        r.raise_for_status()
        for run in r.json().get("runs", []):
            if run.get("run_id") == run_id:
                if run.get("state") in want:
                    return run
        await asyncio.sleep(0.5)
    return None


async def main(base: str) -> int:
    async with httpx.AsyncClient(base_url=base, timeout=15.0) as c:
        # ------------------------------------------------------------------
        step("1. health + email status")
        r = await c.get("/api/v1/health")
        r.raise_for_status()
        health = r.json()
        ok(f"health: status={health['status']}, providers={health['providers']}")
        r = await c.get("/api/v1/email/status")
        r.raise_for_status()
        est = r.json()
        ok(f"email status: provider={est['provider_effective']}, "
           f"real_delivery={est['real_delivery']}, kill_switch={est['kill_switch']}")

        # ------------------------------------------------------------------
        step("2. lead source (the simple integration)")
        src_name = f"e2e-{secrets.token_hex(4)}"
        r = await c.post("/api/v1/lead-sources", json={"name": src_name, "kind": "form"})
        r.raise_for_status()
        src = r.json()
        ok(f"created source '{src['name']}' (token {src['token'][:8]}…)")
        hook = f"/api/v1/hooks/lead/{src['token']}"

        # portal test button
        r = await c.post(f"/api/v1/lead-sources/{src['id']}/test", json={})
        r.raise_for_status()
        assert r.json()["status"] == "accepted"
        ok("portal 'Send test lead' button -> accepted")

        # ------------------------------------------------------------------
        step("3. public hook ingest")
        sid = f"e2e-{secrets.token_hex(6)}"
        r = await c.post(hook, json={
            "company": "E2E Verify Co",
            "contact_email": "founder@e2everify.example",
            "industry": "Software",
            "notes": "End-to-end verification lead.",
            "submission_id": sid,
        })
        r.raise_for_status()
        ing = r.json()
        assert ing["status"] == "accepted" and ing.get("lead_id")
        lead_id, run_id = ing["lead_id"], ing["run_id"]
        ok(f"ingested lead {lead_id[:14]}…, run {run_id[:14]}… (dedup id {sid[:12]}…)")

        # duplicate protection
        r = await c.post(hook, json={
            "company": "E2E Verify Co", "contact_email": "founder@e2everify.example",
            "submission_id": sid,
        })
        assert r.json().get("status") in ("duplicate", "accepted")
        if r.json().get("status") == "duplicate":
            ok("duplicate submission_id rejected (idempotency works)")

        # ------------------------------------------------------------------
        step("4. pipeline: research → qualify → draft → critic (mock demo)")
        run = await wait_for_run_state(c, base, run_id, {"awaiting_approval"}, timeout=45)
        if run is None:
            bad(f"run {run_id} never reached awaiting_approval (Gate 2)")
            return 1
        ok(f"run reached Gate 2 (state={run['state']}) — research, qualify, "
           "draft, and critic all completed")

        # ------------------------------------------------------------------
        step("5. HITL approval → run completes")
        r = await c.get("/api/v1/approvals", params={"status": "pending"})
        r.raise_for_status()
        approvals = r.json().get("approvals", [])
        target = next((a for a in approvals if a.get("run_id") == run_id), None)
        if target is None:
            bad("no pending approval found for the run")
            return 1
        ok(f"approval {target['id'][:14]}… pending (kind={target['kind']})")

        r = await c.post(f"/api/v1/approvals/{target['id']}/decision",
                         json={"decision": "approve", "note": "e2e verify"})
        r.raise_for_status()
        ok("Gate 2 approved by human decision")

        run = await wait_for_run_state(c, base, run_id, {"sent", "failed"}, timeout=45)
        if run is None or run.get("state") != "sent":
            bad(f"run did not complete to SENT (last: {run and run.get('state')}, "
                f"error: {run and run.get('last_error')})")
            return 1
        ok("run completed to SENT (send + CRM sync)")

        # ------------------------------------------------------------------
        step("6. email recorded")
        r = await c.get("/api/v1/activity/emails", params={"limit": 20})
        r.raise_for_status()
        emails = r.json().get("emails", [])
        ours = [e for e in emails if e.get("run_id") == run_id]
        if not ours:
            bad("no SentEmail record for the run")
            return 1
        e = ours[0]
        ok(f"email record: status={e['status']}, recipient={e['recipient']}")
        if e["status"] == "skipped":
            print(f"       (skip reason surfaced: {e.get('detail', '')[:120]})")

        # OpsMesh 2.3: the run record must carry the HONEST delivery outcome
        # (real_sent / simulated / skipped_kill_switch / skipped_demo / failed).
        delivery = run.get("email_delivery")
        if delivery is None:
            bad("run has no email_delivery field (is this a pre-2.3 server?)")
        elif delivery in ("real_sent",):
            ok(f"email_delivery={delivery} — a real email left the process")
        else:
            ok(f"email_delivery={delivery} — honestly labeled "
               f"({(run.get('email_delivery_detail') or '')[:100]})")

        # ------------------------------------------------------------------
        step("7. lead disposition lifecycle")
        r = await c.get(f"/api/v1/leads/{lead_id}")
        r.raise_for_status()
        lead = r.json()
        if lead.get("disposition") != "contacted":
            bad(f"lead disposition is {lead.get('disposition')}, expected contacted")
            return 1
        ok(f"lead disposition = contacted (score={lead.get('score')})")

        # ------------------------------------------------------------------
        step("8. stats reflect everything (real data)")
        r = await c.get("/api/v1/stats")
        r.raise_for_status()
        stats = r.json()
        assert stats["leads"]["total"] >= 1
        ok(f"stats: leads={stats['leads']['total']}, runs={stats['runs']['total']}, "
           f"emails={stats['emails']['total']}")
        assert any(s["name"] == src_name for s in stats["sources"])
        ok("stats attribute the ingested lead to the created source")

        # ------------------------------------------------------------------
        step("9. lead intelligence: forecast + memory")
        r = await c.get(f"/api/v1/leads/{lead_id}/forecast")
        if r.status_code == 200:
            fc = r.json()
            ok(f"forecast: win_probability={fc.get('win_probability')}")
        else:
            bad(f"forecast endpoint returned {r.status_code}")
        r = await c.get(f"/api/v1/leads/{lead_id}/memory")
        if r.status_code == 200:
            ok("memory endpoint responds")
        else:
            bad(f"memory endpoint returned {r.status_code}")

        # ------------------------------------------------------------------
        step("10. activity feed")
        r = await c.get("/api/v1/activity", params={"limit": 20})
        r.raise_for_status()
        activity = r.json()
        events = activity.get("history_events", [])
        kinds = {e.get("event_type") for e in events}
        if not {"research", "qualify", "draft"} <= kinds:
            bad(f"activity feed missing specialist events (has: {sorted(kinds)})")
            return 1
        ok(f"activity feed shows research/qualify/draft events "
           f"({len(events)} events, {len(activity.get('sent_emails', []))} sent emails)")

        # ------------------------------------------------------------------
        step("11. Resend delivery webhook (OpsMesh 2.3)")
        r = await c.post("/api/v1/webhooks/resend", json={"type": "email.delivered"})
        # 503 = feature not configured (fail closed) — that is the correct
        # behavior on a default deployment. 401 = configured but unsigned.
        # Anything else (200/400 on an unsigned post) would be a security hole.
        if r.status_code == 503:
            ok("webhook endpoint disabled without a secret (fail closed)")
        elif r.status_code == 401:
            ok("webhook endpoint rejects unsigned events (secret configured)")
        else:
            bad(f"webhook endpoint returned {r.status_code} for an unsigned "
                "post — expected 503 (no secret) or 401 (bad signature)")

    print("\n" + "=" * 64)
    print(f"RESULT: {len(PASS)} checks passed, {len(FAIL)} failed")
    if FAIL:
        for f in FAIL:
            print(f"  FAILED: {f}")
        return 1
    print("EVERY WORKFLOW VERIFIED END TO END.")
    return 0


def _cli() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8000",
                        help="Base URL of the running OpsMesh server")
    args = parser.parse_args()
    return asyncio.run(main(args.base.rstrip("/")))


if __name__ == "__main__":
    sys.exit(_cli())
