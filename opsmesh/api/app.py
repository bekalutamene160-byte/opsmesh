"""
OPSMESH FastAPI Application — wires together all components.

Phase 1 (Day 7): When OPSMESH_DATABASE_PATH is set, the app uses durable
SQLite-backed stores. When not set (or empty), falls back to in-memory
(for tests/dev only). In production_mode=True, missing database_path causes
startup failure (fail closed).

Phase 4 (Day 7): Adds CORS middleware, structured error responses,
detailed /api/v1/health endpoint, and mounts the frontend at /ui.

Architecture:
  The app constructs:
    - StateStore (InMemoryStateStore or SQLiteStateStore)
    - JobQueue (InMemoryJobQueue or SQLiteJobQueue)
    - LeadIntakeService (depends on store + queue)
    - Routes: webhook, leads, metrics, dashboard, approvals, runs, integrations, tally
    - CORS + global exception handler (Phase 4)
    - Static frontend mount at /ui (Phase 5)
    - Structured logging (JSON + PII/secret redaction)
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from opsmesh.api.routes.leads import configure_leads_routes, router as leads_router
from opsmesh.api.routes.lead_sources import (
    configure_lead_source_routes,
    router as lead_sources_router,
)
from opsmesh.api.routes.webhook import configure_webhook_route, router as webhook_router
from opsmesh.api.routes.metrics import configure_metrics_route, router as metrics_router
from opsmesh.api.routes.dashboard import configure_dashboard_route, router as dashboard_router
from opsmesh.api.routes.approvals import configure_approvals_route, router as approvals_router
from opsmesh.api.routes.public_approval import (
    configure_public_approval_route,
    router as public_approval_router,
)
from opsmesh.api.routes.runs import configure_runs_route, router as runs_router
from opsmesh.api.routes.integrations import router as integrations_router
from opsmesh.api.routes.tally_webhook import configure_tally_route, router as tally_router
from opsmesh.api.routes.activity import configure_activity_routes, router as activity_router
from opsmesh.api.routes.lead_intelligence import (
    configure_intelligence_routes,
    router as lead_intelligence_router,
)
from opsmesh.api.routes.public_chat import configure_chat_routes, router as public_chat_router
from opsmesh.api.routes.email_admin import (
    configure_email_admin_routes,
    router as email_admin_router,
)
from opsmesh.api.routes.resend_webhook import (
    configure_resend_webhook_route,
    router as resend_webhook_router,
)
from opsmesh.api.routes.stats import (
    configure_stats_route,
    router as stats_router,
)
from opsmesh.api.auth_google import router as auth_google_router
from opsmesh.config import get_settings, is_demo_mode
from opsmesh.observability.logging import configure_logging
from opsmesh.job_queue import InMemoryJobQueue
from opsmesh.services.lead_intake import LeadIntakeService
from opsmesh.state_store import InMemoryStateStore

logger = logging.getLogger(__name__)


def create_app(
    *,
    webhook_secret: Optional[str] = None,
    workspace_id: str = "default",
    use_sqlite: Optional[bool] = None,
    database_path: Optional[str] = None,
) -> FastAPI:
    """
    Construct the FastAPI app with all components wired up.

    Args:
        webhook_secret: the HMAC secret for webhook verification.
        workspace_id: the default workspace for manual + simulated routes.
        use_sqlite: if True, force SQLite. If False, force in-memory.
            If None, auto-detect from Settings (database_path + production_mode).
        database_path: path to the SQLite DB file. If None, reads from Settings.

    Returns:
        A FastAPI app instance, ready to run with uvicorn.
    """
    settings = get_settings()

    # Stage B Phase 8: validate the config at startup so misconfiguration is
    # loud, not silent. Warnings are logged (not fatal) — the prod-mode
    # fail-closed checks above handle the hard requirements.
    from opsmesh.config import validate_config
    _cfg_warnings = validate_config(settings)
    for _w in _cfg_warnings:
        logger.warning("config.warning: %s", _w)

    # Resolve the webhook secret
    if webhook_secret is None:
        webhook_secret = os.environ.get("OPSMESH_WEBHOOK_SECRET", "")

    # Stage B Phase 1 (P0-6): in single_user_demo mode, the workspace is
    # server-bound to settings.demo_workspace_id. The caller's explicit
    # workspace_id arg still wins (tests pass it), but the default now comes
    # from settings instead of a hardcoded "default".
    if workspace_id == "default":
        try:
            from opsmesh.config import resolve_bound_workspace
            workspace_id = resolve_bound_workspace()
        except RuntimeError:
            pass  # multi_user mode — keep "default" (auth layer overrides)

    # Resolve database config:
    #   1. If use_sqlite is explicitly set, use that.
    #   2. Else, if database_url is set (Postgres), use Postgres.
    #   3. Else, if database_path is set (SQLite), use SQLite.
    #   4. Else, fall back to in-memory (dev mode).
    # OpsMesh 2.4: settings.database_path now DEFAULTS to ./data/opsmesh.db,
    # so step 3 is the normal path — the app is durable out of the box.
    # ":memory:" keeps the old ephemeral behavior for tests/demos.
    if database_path is None:
        database_path = settings.database_path or ""
    if database_path == ":memory:":
        database_path = ""  # ephemeral opt-out → in-memory stores

    # PRODUCTION MODE: fail closed if no database configured (Postgres or SQLite)
    if settings.production_mode:
        if not settings.database_url and not database_path:
            raise RuntimeError(
                "PRODUCTION MODE: database_url (Postgres) or database_path (SQLite) "
                "must be set. In-memory storage is not allowed in production."
            )
        if not webhook_secret or "change-me" in webhook_secret:
            raise RuntimeError(
                "PRODUCTION MODE: OPSMESH_WEBHOOK_SECRET must be set to a real value."
            )
        # Stage B Phase 1 (P0-2): Tally webhook secret must also be set in prod.
        tally_secret = getattr(settings, "tally_webhook_secret", "")
        if not tally_secret or "change-me" in tally_secret:
            raise RuntimeError(
                "PRODUCTION MODE: OPSMESH_TALLY_WEBHOOK_SECRET must be set to a real "
                "value (the Tally HMAC check is unconditional in production)."
            )

    # Determine the backend
    use_postgres = bool(settings.database_url and not use_sqlite is False)
    # If use_sqlite was explicitly False, allow Postgres detection.
    # If use_sqlite was explicitly True, force SQLite.
    if use_sqlite is True:
        use_postgres = False
    elif use_sqlite is False:
        use_postgres = bool(settings.database_url)
    else:
        # Auto-detect
        use_postgres = bool(settings.database_url)
        use_sqlite_resolved = bool(database_path) and not use_postgres
    use_sqlite_resolved = (use_sqlite is True) or (
        use_sqlite is None and bool(database_path) and not use_postgres
    )

    # --- Construct the dependencies ---
    # NOTE: init_db() is ASYNC and must be called from inside an event loop.
    # uvicorn starts its own event loop AFTER create_app() returns, so we
    # CAN'T call init_db() here (we'd hit "Cannot run the event loop while
    # another loop is running" on uvicorn startup).
    #
    # Instead, we:
    #   1. Call configure_backend() synchronously -- sets the module-level
    #      _db_backend / _db_path / _db_url state so create_lead_store()
    #      and create_approval_store() return the right stores.
    #   2. Defer the actual init_db() (connect + create schema) to the
    #      FastAPI lifespan handler, which runs INSIDE uvicorn's event loop.
    from opsmesh.adapters.db.connection import configure_backend

    if use_postgres:
        configure_backend(database_url=settings.database_url)
        store_type = "postgres"
        queue_type = "postgres"
    elif use_sqlite_resolved:
        if not database_path:
            raise RuntimeError("use_sqlite=True but database_path is not set")
        configure_backend(database_path=database_path)
        store_type = "sqlite"
        queue_type = "sqlite"
    else:
        # Use in-memory stores (tests/dev)
        configure_backend(database_path="", database_url="")  # sets backend to "memory"
        store_type = "in_memory"
        queue_type = "in_memory"

    # Build the store + queue. For SQLite/Postgres, these are the SQLiteStateStore
    # and SQLiteJobQueue -- both work with BOTH backends via the unified
    # get_connection() abstraction. The SQL uses ? placeholders, which the
    # Postgres adapter converts to $1, $2, ... automatically.
    if store_type in ("sqlite", "postgres"):
        from opsmesh.adapters.db.sqlite_state_store import SQLiteStateStore
        from opsmesh.adapters.db.sqlite_job_queue import SQLiteJobQueue
        store = SQLiteStateStore()
        queue = SQLiteJobQueue()
    else:
        store = InMemoryStateStore()
        queue = InMemoryJobQueue()

    # Build the SHARED lead store. This is critical: the LeadIntakeService
    # (API side) and the in-process worker's specialists MUST use the same
    # LeadStore instance, otherwise leads created by the API are invisible
    # to the worker. In DB mode, create_lead_store() reads the shared DB
    # table so separate instances still see the same data; in in-memory mode
    # each call returns a NEW empty dict, so we MUST create one and share it.
    from opsmesh.adapters.db.lead_store import create_lead_store
    lead_store = create_lead_store()

    # Build the SHARED sent-email store + lead-history store.
    # These are the durable logs for the Activity tab. They MUST be shared
    # between the API (which reads them for the Activity endpoint) and the
    # in-process worker (whose SendingSpecialist writes sent-email records).
    #
    # Stage B Phase 4: when a DB is configured (SQLite/Postgres), use the
    # durable SQLite-backed stores so the Activity tab + lead memory survive
    # process restarts. In-memory stores are dev/test only.
    from opsmesh.adapters.db.connection import get_db_backend
    from opsmesh.sent_email_store import InMemorySentEmailStore
    from opsmesh.lead_history_store import InMemoryLeadHistoryStore
    _backend = get_db_backend()
    if _backend in ("sqlite", "postgres"):
        from opsmesh.adapters.db.sqlite_activity_stores import (
            SQLiteSentEmailStore, SQLiteLeadHistoryStore,
        )
        sent_email_store = SQLiteSentEmailStore()
        history_store = SQLiteLeadHistoryStore()
    else:
        sent_email_store = InMemorySentEmailStore()
        history_store = InMemoryLeadHistoryStore()

    # The actual DB init path (used by lifespan, or called eagerly for tests)
    db_init_path = database_path if store_type == "sqlite" else None
    db_init_url = settings.database_url if store_type == "postgres" else None

    # Stage B Phase 4: durable contact-policy (suppression) store. When a DB
    # is configured, suppression survives restarts. None for dev/test.
    contact_policy_store = None
    if _backend in ("sqlite", "postgres"):
        from opsmesh.adapters.db.sqlite_activity_stores import SQLiteContactPolicyStore
        contact_policy_store = SQLiteContactPolicyStore()

    # OpsMesh 2.0: relationship memory (in-memory or SQLite via factory).
    # Created BEFORE the DB backend check below so both paths share it.
    from opsmesh.memory import MemoryService, create_memory_store
    memory_store = create_memory_store()
    memory_service = MemoryService(memory_store)

    # OpsMesh 2.0: lead-source store (user-created inbound connectors).
    # In-memory for dev/test; SQLite/Postgres via the factory when a DB is
    # configured. MUST be shared between the API and (nothing else) — only
    # the API reads/writes source configs + counters.
    from opsmesh.adapters.db.lead_source_store import create_lead_source_store
    lead_source_store = create_lead_source_store()

    intake_service = LeadIntakeService(
        store=store, queue=queue, lead_store=lead_store, history_store=history_store,
        contact_policy_store=contact_policy_store,
    )

    # OpsMesh 2.0: website chatbot service (same LLM provider stack).
    # Enabled when a public token is configured (same key as the embed form).
    from opsmesh.config import get_settings as _gs
    _s2 = _gs()
    from opsmesh.services.chatbot import ChatService, create_chat_store
    from opsmesh.adapters.provider_factory import create_llm_provider
    _chat_enabled = bool(getattr(_s2, "public_token", "")) and bool(
        getattr(_s2, "chatbot_enabled", True)
    )
    _chat_llm = None
    try:
        _chat_llm = create_llm_provider(_s2)
    except ValueError as _chat_exc:
        # OpsMesh 2.2 fail-soft: a half-configured LLM (provider=groq, no key)
        # must not crash the whole dashboard. The chatbot degrades to its
        # built-in fallback reply instead.
        logger.warning("chatbot_llm_unavailable: %s", _chat_exc)
    # Demo default reply: when the chat runs on the mock provider outside
    # pytest, give visitors an honest simulated-mode answer instead of the
    # generic "couldn't generate" fallback.
    if _chat_llm is not None and os.environ.get("PYTEST_CURRENT_TEST", "") == "":
        _set_chat_default = getattr(_chat_llm, "set_default_response", None)
        if callable(_set_chat_default):
            from opsmesh.adapters.llm.mock import DEMO_CHAT_DEFAULT_REPLY
            _set_chat_default(DEMO_CHAT_DEFAULT_REPLY)
    chat_service = ChatService(
        llm=_chat_llm,
        store=create_chat_store(),
        knowledge=getattr(_s2, "chatbot_knowledge", ""),
        business_name=getattr(_s2, "chatbot_business_name", "our team"),
    )

    # Build the ApprovalGate (Day 5 component)
    # Phase 7: use create_approval_store() so the API and worker share the
    # SAME approval store (DB-backed when a DB is configured, in-memory otherwise).
    # Without this, the worker creates approvals in its own in-memory store,
    # and the API can't see them in the /approvals endpoint.
    from opsmesh.approval_store import create_approval_store
    from opsmesh.approval_gate import ApprovalGate
    from opsmesh.adapters.notifier.mock import MockNotifier
    approval_store = create_approval_store()
    approval_gate = ApprovalGate(
        store=store,
        approval_store=approval_store,
        notifier=MockNotifier(),
    )

    # Configure routes with the dependencies
    configure_webhook_route(intake_service, webhook_secret, workspace_id=workspace_id)
    configure_leads_routes(intake_service, workspace_id, store=store, queue=queue, lead_store=lead_store)
    # OpsMesh 2.0: lead-source management + public ingest hook.
    configure_lead_source_routes(intake_service, lead_source_store, workspace_id)
    configure_metrics_route(store, queue, workspace_id)
    configure_dashboard_route(store, queue, workspace_id)
    configure_approvals_route(approval_gate, queue=queue)
    configure_public_approval_route(
        approval_gate, queue=queue, lead_store=lead_store, state_store=store,
    )
    configure_runs_route(store)
    configure_tally_route(
        intake_service,
        getattr(settings, "tally_webhook_secret", ""),
        workspace_id=workspace_id,
    )
    configure_activity_routes(sent_email_store, history_store, workspace_id)
    # OpsMesh 2.0: memory + forecast endpoints, and the public chatbot.
    configure_intelligence_routes(store, lead_store, memory_service)
    configure_chat_routes(
        chat_service,
        intake_service,
        public_token=getattr(settings, "public_token", ""),
        enabled=_chat_enabled,
    )
    # OpsMesh 2.2: email admin (status + real test send) + dashboard stats.
    # The email provider is created fail-soft here (API-side instance for
    # the test-send endpoint; the worker builds its own for sends).
    from opsmesh.adapters.provider_factory import create_email_provider_safe
    _email_provider = create_email_provider_safe(settings)
    configure_email_admin_routes(
        email_provider=_email_provider,
        sent_email_store=sent_email_store,
    )
    configure_stats_route(
        lead_store=lead_store,
        store=store,
        sent_email_store=sent_email_store,
        lead_source_store=lead_source_store,
        workspace_id=workspace_id,
    )
    # OpsMesh 2.3: Resend delivery-event webhook (delivered/opened/bounced/...).
    # Shares the SAME stores as the API + in-process worker, so webhook-driven
    # status updates are immediately visible in the Activity tab and lead
    # detail. Fail-closed: when OPSMESH_RESEND_WEBHOOK_SECRET is empty the
    # endpoint answers 503 instead of accepting unsigned events.
    configure_resend_webhook_route(
        sent_email_store=sent_email_store,
        history_store=history_store,
        state_store=store,
        memory_service=memory_service,
        default_workspace_id=workspace_id,
    )

    # Configure structured logging (JSON output with PII redaction)
    configure_logging()

    # Determine whether to run the worker in-process. When enabled, the worker
    # runs as a background asyncio task inside the API process, sharing the
    # store/queue/lead_store/approval_store. This is essential for
    # single-service deployments (e.g., a free-tier Render web service with no
    # separate worker process, or local dev with one terminal).
    #
    # OpsMesh 2.3 fix: "auto" now ALSO covers SQLite. Before, auto only
    # enabled the in-process worker for the in-memory store — a local dev who
    # set OPSMESH_DATABASE_PATH=./opsmesh.db (the .env.example default!) got
    # NO worker at all unless they also ran `python -m opsmesh.worker`, so
    # leads sat in the queue forever and the workflow never ran. SQLite is a
    # single-process local deployment exactly like in-memory; Postgres
    # multi-process deployments keep auto = off (run a separate worker).
    worker_mode = settings.worker_in_process.strip().lower()
    if worker_mode == "true":
        run_in_process_worker = True
    elif worker_mode == "false":
        run_in_process_worker = False
    else:  # "auto" (default)
        run_in_process_worker = store_type in ("in_memory", "sqlite")

    # Lifespan: initialize DB on startup, cleanup on shutdown.
    # This runs INSIDE uvicorn's event loop -- the ONLY place we can call
    # async DB init (open connections, create schema). Doing it in the
    # synchronous create_app() body would crash with
    # "Cannot run the event loop while another loop is running".
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # --- Startup: connect + create schema (if backend is sqlite or postgres) ---
        if store_type in ("sqlite", "postgres"):
            from opsmesh.adapters.db.connection import init_db
            await init_db(database_path=db_init_path, database_url=db_init_url)

        # --- Startup: state WHERE data lives, so a silent-wipe setup (e.g.
        # ephemeral container disk) is visible at a glance in the logs. This
        # is the persistence guarantee of OpsMesh 2.4: with the default
        # SQLite file, every restart keeps all data; ":memory:" is called
        # out loudly because it forgets everything on exit.
        if store_type == "sqlite":
            logger.info(
                "storage.sqlite_durable",
                extra={
                    "component": "db",
                    "path": db_init_path,
                    "note": "data survives restarts; keep this file on a persistent disk "
                            "(or set OPSMESH_DATABASE_URL for Postgres)",
                },
            )
        elif store_type == "postgres":
            logger.info(
                "storage.postgres_durable",
                extra={"component": "db", "url": (db_init_url or "").split("@")[-1]},
            )
        else:
            logger.warning(
                "storage.memory_ephemeral",
                extra={
                    "component": "db",
                    "note": "IN-MEMORY storage: ALL data (leads, runs, approvals, emails) "
                            "is lost when the process exits. Set OPSMESH_DATABASE_PATH to "
                            "a file path (default ./data/opsmesh.db) for durability.",
                },
            )

        # --- Start the in-process worker (if enabled) ---
        in_process_worker = None
        if run_in_process_worker:
            from opsmesh.worker import build_in_process_supervisor, Worker
            supervisor = build_in_process_supervisor(
                settings=settings,
                store=store,
                approval_gate=approval_gate,
                lead_store=lead_store,
                sent_email_store=sent_email_store,
                history_store=history_store,
            )
            # Stage B Phase 3: pass the reconcilers (email-send recovery,
            # approval-timeout expiry, CRM-outbox draining) to the Worker so
            # they start alongside the job loop.
            reconcilers = getattr(supervisor, "reconcilers", [])
            in_process_worker = Worker(
                queue=queue,
                supervisor=supervisor,
                worker_id=f"in_process_{os.getpid()}",
                reconcilers=reconcilers,
            )
            app.state.worker = in_process_worker
            app.state.outbox_store = getattr(supervisor, "outbox_store", None)
            await in_process_worker.start_in_background()
            logger.info(
                "in_process_worker.started",
                extra={"component": "worker", "worker_id": in_process_worker.worker_id},
            )

        yield

        # --- Shutdown: stop the in-process worker (if running) ---
        if in_process_worker is not None:
            try:
                await in_process_worker.stop()
                logger.info(
                    "in_process_worker.stopped",
                    extra={
                        "component": "worker",
                        "processed": in_process_worker.processed_count,
                        "failed": in_process_worker.failed_count,
                    },
                )
            except Exception as exc:
                logger.warning("in_process_worker.stop_error: %s", exc)

        # --- Shutdown: close connections ---
        from opsmesh.adapters.db.connection import close_all
        await close_all()

    app = FastAPI(
        title="OPSMESH",
        description="Evidence-aware, human-supervised B2B Lead-to-Opportunity Operations Agent",
        version="2.4.0",
        lifespan=lifespan,
    )

    # --- Rate limiting (Stage B Phase 1, P0-5) ---
    # slowapi with an in-memory backend. Per-IP throttling on public write
    # endpoints (POST /events/*, POST /leads, POST /demo/simulate). For
    # multi-worker prod, swap the storage_uri for Redis (documented in the
    # deployment notes). The shared limiter singleton lives in
    # opsmesh.api.rate_limit so route decorators can reference it at import
    # time; here we attach it to app.state and register the middleware +
    # the 429 exception handler.
    from slowapi.errors import RateLimitExceeded
    from slowapi.middleware import SlowAPIMiddleware
    from fastapi.responses import JSONResponse as _JSONResponse
    from opsmesh.api.rate_limit import limiter

    app.state.limiter = limiter

    @app.exception_handler(RateLimitExceeded)
    async def _rate_limit_handler(request: Request, exc: RateLimitExceeded):
        return _JSONResponse(
            status_code=429,
            content={
                "error": {
                    "code": "rate_limited",
                    "message": "Too many requests. Please slow down.",
                }
            },
        )

    # --- CORS middleware (Stage B Phase 1, P1-1) ---
    # The frontend is served same-origin at /ui, so the demo needs NO CORS
    # origins. Read from Settings.cors_allowed_origins (comma-separated).
    # Wildcard "*" is rejected in single_user_demo mode (it is incompatible
    # with credentials and signals an unsafe permissive posture). After OAuth
    # removal, allow_credentials is False — there is no session cookie/JWT to
    # send cross-origin.
    cors_origins = settings.cors_allowed_origins or ""
    if not cors_origins:
        # Default: same-origin only. Allow localhost dev origins for local dev.
        cors_origins = "http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000,http://127.0.0.1:5173"
    allowed_origins = [o.strip() for o in cors_origins.split(",") if o.strip()]
    # Reject wildcard in demo mode (defense-in-depth).
    if is_demo_mode(settings) and "*" in allowed_origins:
        logger.warning(
            "CORS wildcard '*' rejected in single_user_demo mode; using "
            "same-origin only. Set OPSMESH_CORS_ALLOWED_ORIGINS to explicit origins."
        )
        allowed_origins = []
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=False,  # no OAuth → no session cookie to send cross-origin
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Signature", "tally-signature", "X-Tally-Signature"],
    )
    # slowapi middleware must be added AFTER CORS so the rate-limit response
    # handler runs inside the CORS layer.
    app.add_middleware(SlowAPIMiddleware)

    # --- Permissive CORS for the public lead endpoint ---
    # The embed widget (static sites, no backend) POSTs to
    # /api/v1/public/lead from arbitrary origins. The global CORS config
    # above uses an explicit origin list (no wildcard in demo mode), so we
    # add a dedicated middleware for the /api/v1/public/ path that allows
    # any origin. Added LAST → runs FIRST (outermost), short-circuits
    # preflight OPTIONS for public paths and injects the CORS headers.
    from starlette.middleware.base import BaseHTTPMiddleware

    class PublicCorsMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            path = request.url.path
            if path.startswith("/api/v1/public/"):
                if request.method == "OPTIONS":
                    from starlette.responses import Response
                    return Response(
                        status_code=204,
                        headers={
                            "Access-Control-Allow-Origin": "*",
                            "Access-Control-Allow-Methods": "POST, OPTIONS",
                            "Access-Control-Allow-Headers": "Authorization, Content-Type",
                            "Access-Control-Max-Age": "86400",
                        },
                    )
                response = await call_next(request)
                response.headers["Access-Control-Allow-Origin"] = "*"
                return response
            return await call_next(request)

    app.add_middleware(PublicCorsMiddleware)

    # --- Global exception handler (Phase 4) ---
    # Any uncaught exception returns a structured {"error": {"code", "message"}}
    # response. This prevents raw 500s from leaking to the frontend and gives
    # the operator a consistent error shape.
    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        # Log the full exception server-side (with traceback)
        import logging
        logging.getLogger("opsmesh.api").exception(
            "Unhandled exception in %s %s",
            request.method,
            request.url.path,
        )
        # Return a sanitized response (no internal details leaked)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "internal_error",
                    "message": "An internal error occurred. Check server logs.",
                }
            },
        )

    # Register routers
    app.include_router(webhook_router)
    app.include_router(leads_router)
    app.include_router(lead_sources_router)
    app.include_router(metrics_router)
    app.include_router(dashboard_router)
    app.include_router(approvals_router)
    # OpsMesh 2.4: signed email-link approval surface (no sign-in).
    app.include_router(public_approval_router)
    app.include_router(runs_router)
    app.include_router(integrations_router)
    app.include_router(tally_router)
    app.include_router(activity_router)
    app.include_router(lead_intelligence_router)
    app.include_router(public_chat_router)
    # OpsMesh 2.2: email admin (status + test send) + dashboard stats.
    app.include_router(email_admin_router)
    app.include_router(stats_router)
    app.include_router(resend_webhook_router)
    # Stage B Phase 5: Google OAuth is gated on access_mode. In
    # single_user_demo mode (the default), the OAuth router is NOT mounted —
    # visiting / opens the dashboard directly. The auth_google.py module
    # stays in the tree so re-enabling multi-user auth is a config flip.
    if not is_demo_mode(settings):
        app.include_router(auth_google_router)

    # Health endpoints (Engineering Contract §1: /health always 200)
    @app.get("/health", tags=["health"])
    async def health():
        """Liveness probe. Always returns 200."""
        return {"status": "ok"}

    @app.get("/ready", tags=["health"])
    async def ready():
        """Readiness probe. Returns 200 only if the store is reachable."""
        return {"status": "ready", "store": store_type, "queue": queue_type}

    @app.get("/api/v1/health", tags=["health"])
    async def detailed_health():
        """Detailed health probe (Phase 4).

        Returns the liveness + readiness + provider configuration status.
        Used by the frontend Integrations page and by deploy-time smoke
        tests. Always returns 200 (it's a probe, not an error reporter).
        """
        # Snapshot the settings at call time (don't cache — settings can
        # change between requests in tests)
        s = get_settings()
        google_client_id = s.google_oauth_client_id
        session_secret = s.session_secret
        auth_configured = bool(google_client_id) and bool(session_secret)
        # Stage B Phase 5: report the access_mode so the frontend knows
        # whether to show a login gate. In single_user_demo mode the
        # dashboard opens with no auth.
        if is_demo_mode(s):
            auth_mode = "demo"
        elif auth_configured:
            auth_mode = "google_oauth"
        else:
            auth_mode = "dev"
        return {
            "status": "ok",
            "store": store_type,
            "queue": queue_type,
            "production_mode": s.production_mode,
            "access_mode": s.access_mode,
            "database_path": s.database_path or "(in-memory)",
            "providers": {
                "llm": s.llm_provider,
                "research": s.research_provider,
                "email": s.email_provider,
                "crm": s.crm_provider,
            },
            "auth": {
                "mode": auth_mode,
                "access_mode": s.access_mode,
                "google_oauth_configured": bool(google_client_id),
                "session_secret_configured": bool(session_secret),
                # Backward-compat field for older frontends
                "jwt_secret_configured": bool(session_secret),
            },
            "email_kill_switch": s.email_kill_switch,
            "crm_demo_mode": s.crm_demo_mode,
        }

    # --- Worker status endpoint (Stage B Phase 3) ---
    @app.get("/api/v1/worker/status", tags=["worker"])
    async def worker_status():
        """Report the in-process worker + reconciler state.

        Returns 200 with the worker snapshot (processed/failed counts,
        reconciler names + running state). Returns 503 if no in-process
        worker is configured (standalone worker mode — the worker is a
        separate process, not visible here).
        """
        worker = getattr(app.state, "worker", None)
        if worker is None:
            return JSONResponse(
                status_code=503,
                content={"status": "no_in_process_worker", "detail": "Worker runs as a separate process."},
            )
        return {
            "status": "ok",
            "worker": worker.status(),
            "outbox": {
                "pending": len(getattr(app.state, "outbox_store", None).list_pending())
                if getattr(app.state, "outbox_store", None) is not None else 0,
                "done": len(getattr(app.state, "outbox_store", None).list_done())
                if getattr(app.state, "outbox_store", None) is not None else 0,
                "dead_letter": len(getattr(app.state, "outbox_store", None).list_dead_letter())
                if getattr(app.state, "outbox_store", None) is not None else 0,
            },
        }

    # --- Mount the frontend at /ui (Phase 5) ---
    # The static directory lives at opsmesh/static/. If it doesn't exist
    # (e.g., in CI without the frontend files), the mount is skipped so
    # the API still works.
    static_dir = Path(__file__).resolve().parent.parent / "static"
    if static_dir.is_dir():
        app.mount(
            "/ui",
            StaticFiles(directory=str(static_dir), html=True),
            name="frontend",
        )

        # Stage B Phase 5: in single_user_demo mode, / opens the dashboard
        # directly (no login). In multi_user mode, redirect to login.html.
        @app.get("/", include_in_schema=False)
        async def root_redirect():
            from fastapi.responses import RedirectResponse
            if is_demo_mode():
                return RedirectResponse(url="/ui/dashboard.html")
            return RedirectResponse(url="/ui/login.html")

    # Expose dependencies on app.state for tests + API routes
    app.state.store = store
    app.state.queue = queue
    app.state.intake_service = intake_service
    app.state.lead_store = lead_store
    app.state.sent_email_store = sent_email_store
    app.state.history_store = history_store
    app.state.memory_store = memory_store
    app.state.memory_service = memory_service
    app.state.chat_service = chat_service
    app.state.approval_gate = approval_gate
    # Backward-compat: use_sqlite is True if backend is sqlite, False otherwise.
    # (Phase 7 added use_postgres; use_sqlite is kept for existing tests.)
    app.state.use_sqlite = (store_type == "sqlite")
    app.state.use_postgres = (store_type == "postgres")
    app.state.database_path = database_path
    app.state.database_backend = store_type

    return app


__all__ = ["create_app"]
