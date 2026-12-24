"""OPSMESH demo seed — populate the workspace with sample leads.

Usage:
    python -m opsmesh.scripts.seed              # 6 leads, no runs
    python -m opsmesh.scripts.seed --with-runs  # + drive mock runs

Leads are created through the REAL LeadIntakeService (dedup + suppression +
run + job enqueue), so seeding exercises the same path as production
webhook/manual intake. With --with-runs, the seeded jobs are processed with
mock providers so the dashboard shows runs and Activity entries immediately.
"""

from __future__ import annotations

import argparse
import asyncio
import os

# Force mock providers for seeding (never call real Groq/Exa/Resend/HubSpot).
os.environ.setdefault("OPSMESH_LLM_PROVIDER", "mock")
os.environ.setdefault("OPSMESH_RESEARCH_PROVIDER", "mock")
os.environ.setdefault("OPSMESH_EMAIL_PROVIDER", "mock")
os.environ.setdefault("OPSMESH_CRM_PROVIDER", "mock")

SEED_LEADS: list[dict] = [
    {"company": "Northwind Traders", "contact_email": "ops@northwind.example",
     "contact_name": "Sara Hailu", "industry": "Logistics", "employees": 340,
     "website": "https://northwind.example", "notes": "Asked about automating inbound RFQ triage."},
    {"company": "Falcon Analytics", "contact_email": "founder@falconanalytics.example",
     "contact_name": "Daniel Mekonnen", "industry": "Data Analytics", "employees": 45,
     "website": "https://falconanalytics.example", "notes": "Evaluating outreach automation."},
    {"company": "Tana Coffee Exports", "contact_email": "sales@tanacoffee.example",
     "contact_name": "Hana Tesfaye", "industry": "Agriculture", "employees": 120,
     "notes": "Interested in B2B lead capture for EU buyers."},
    {"company": "Rift Valley Robotics", "contact_email": "ceo@rvrobotics.example",
     "contact_name": "Yonatan Abebe", "industry": "Industrial Automation", "employees": 60,
     "website": "https://rvrobotics.example", "notes": "Needs evidence-based outreach."},
    {"lead_type": "individual", "company": "",
     "contact_email": "dana.visitor@example.com", "contact_name": "Dana W.",
     "industry": "Product Design", "notes": "Saw the embed form; wants a quote for her studio."},
    {"company": "Zula Logistics", "contact_email": "info@zulalogistics.example",
     "contact_name": "Meron Girma", "industry": "Logistics", "employees": 210,
     "notes": "Referred by an existing customer."},
]


async def _seed(with_runs: bool) -> None:
    from opsmesh.adapters.db.connection import (
        configure_backend, init_db, reset_db_state,
    )
    from opsmesh.config import get_settings, resolve_bound_workspace
    from opsmesh.job_queue import InMemoryJobQueue
    from opsmesh.state_store import InMemoryStateStore
    from opsmesh.adapters.db.lead_store import create_lead_store
    from opsmesh.services.lead_intake import LeadIntakeService
    from opsmesh.models import LeadSource

    settings = get_settings()
    workspace_id = resolve_bound_workspace(settings)

    reset_db_state()
    configure_backend(
        database_path=settings.database_path or None,
        database_url=settings.database_url or None,
    )
    if settings.database_path or settings.database_url:
        from opsmesh.adapters.db.sqlite_state_store import SQLiteStateStore
        from opsmesh.adapters.db.sqlite_job_queue import SQLiteJobQueue

        await init_db(
            database_path=settings.database_path or None,
            database_url=settings.database_url or None,
        )
        store = SQLiteStateStore()
        queue = SQLiteJobQueue()
    else:
        store = InMemoryStateStore()
        queue = InMemoryJobQueue()

    lead_store = create_lead_store()
    intake = LeadIntakeService(store=store, queue=queue, lead_store=lead_store)

    created = []
    for lead_def in SEED_LEADS:
        result = await intake.create_lead(
            workspace_id=workspace_id, source=LeadSource.SIMULATED, **lead_def
        )
        created.append(result)
        print(f"  seeded {lead_def.get('company') or lead_def.get('contact_name')} "
              f"-> lead {result.lead_id}")

    if with_runs:
        from opsmesh.worker import Worker, build_in_process_supervisor
        from opsmesh.approval_store import create_approval_store
        from opsmesh.approval_gate import ApprovalGate
        from opsmesh.adapters.notifier.mock import MockNotifier
        from opsmesh.models import JobStatus

        approval_store = create_approval_store()
        gate = ApprovalGate(store=store, approval_store=approval_store,
                            notifier=MockNotifier())
        sup = build_in_process_supervisor(
            settings=settings, store=store, approval_gate=gate, lead_store=lead_store,
        )
        # Deterministic default reply for the mock LLM (no fixtures registered
        # for the seed prompts). Specialists fall back to it gracefully.
        try:
            research_spec = sup.specialists.get("researching")
            if research_spec and hasattr(research_spec.llm, "set_default_response"):
                research_spec.llm.set_default_response(
                    '{"summary": "Company operates in its stated industry with an active web presence.", '
                    '"sufficient_for_qualification": true}'
                )
        except Exception:
            pass
        processed = 0
        while True:
            job = await queue.claim("seed_worker")
            if job is None:
                break

            class _J:  # minimal job facade for the supervisor
                run_id = job.run_id
                workspace_id = job.workspace_id
                lead_id = ""

            await sup.run(_J())
            await queue.complete(job.id, "seed_worker", JobStatus.COMPLETED)
            processed += 1
        print(f"  processed {processed} run(s) with mock providers")

    print(f"Seeded {len(created)} lead(s) into workspace '{workspace_id}'.")
    print("Start the app: uvicorn opsmesh.api.app:create_app --factory --port 8000")


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed OPSMESH demo data")
    parser.add_argument(
        "--with-runs", action="store_true",
        help="Also drive each seeded lead through the mock pipeline "
        "(produces runs, approvals, and activity entries).",
    )
    args = parser.parse_args()
    asyncio.run(_seed(with_runs=args.with_runs))


if __name__ == "__main__":
    main()
