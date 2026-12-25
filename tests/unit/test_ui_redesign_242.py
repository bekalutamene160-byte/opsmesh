"""OpsMesh 2.4.2 UI regression tests — the professional-redesign contract.

Owner-reported issues these tests pin:

1. "About page notes are not readable — blurred, not professional."
   Cause: about.html used inline fallback colors for CSS variables that
   don't exist in the design system (--text-dim, --bg-2, --line),
   producing washed-out gray text. The 2.4.2 page must use ONLY design
   tokens / semantic classes — no unknown-variable fallbacks.

2. "Remove the email delivery notes from the integration page — only
   the website and other integrations must be shown."
   The integrations page must NOT contain the email-delivery admin card
   or its test-send UI. (The /api/v1/email/* endpoints stay — they are
   API surface with their own tests; only the UI is removed.)

3. "After picking api/webhook/… in lead sources the rest is not clear."
   The create flow must have a real type picker with per-type guidance,
   and the page must keep the endpoints the backend wires.

4. Settings was unreachable (not in the nav) — shell.js must include it.
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from opsmesh.api.app import create_app
from opsmesh.config import get_settings

import os


@pytest.fixture()
def client(monkeypatch):
    for var in (
        "OPSMESH_SUPABASE_JWT_SECRET",
        "OPSMESH_SESSION_SECRET",
        "OPSMESH_GOOGLE_OAUTH_CLIENT_ID",
        "OPSMESH_GOOGLE_OAUTH_CLIENT_SECRET",
        "OPSMESH_PRODUCTION_MODE",
    ):
        monkeypatch.delenv(var, raising=False)
    get_settings.cache_clear()
    app = create_app()
    yield TestClient(app)
    get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 1. About page: readable, professional, design-token only
# ---------------------------------------------------------------------------


class TestAboutPage:
    def test_reachable_and_has_root(self, client):
        r = client.get("/ui/about.html")
        assert r.status_code == 200
        assert '<div id="root">' in r.text

    def test_no_unknown_css_variable_fallbacks(self, client):
        """The 2.4 bug: inline styles fell back to colors for variables
        that don't exist (--text-dim, --bg-2, --line) — washed-out text.
        The redesigned page must not reference them at all."""
        r = client.get("/ui/about.html")
        for bad in ("--text-dim", "--bg-2", "--line,", "--line)"):
            assert bad not in r.text, f"about.html still uses {bad}"

    def test_no_ascii_art_pipeline(self, client):
        """The <pre> box-drawing pipeline was illegible at small sizes.
        The redesign renders the pipeline as styled chips instead."""
        r = client.get("/ui/about.html")
        assert "RESEARCH ──▶" not in r.text
        assert "pipe-chip" in r.text  # the replacement component

    def test_uses_semantic_typography(self, client):
        """Body copy goes through doc classes (defined in the design
        system with readable colors), not ad-hoc inline gray."""
        r = client.get("/ui/about.html")
        assert "doc-lead" in r.text
        assert "doc-body" in r.text
        assert "doc-section-title" in r.text

    def test_keeps_integration_table_and_data_section(self, client):
        r = client.get("/ui/about.html")
        assert "Connecting your website" in r.text
        assert "Lead sources" in r.text
        assert "Where your data lives" in r.text


# ---------------------------------------------------------------------------
# 2. Integrations page: no email-delivery UI; connector gallery instead
# ---------------------------------------------------------------------------


class TestIntegrationsPage:
    def test_reachable(self, client):
        r = client.get("/ui/integrations.html")
        assert r.status_code == 200
        assert '<div id="root">' in r.text

    def test_no_email_delivery_admin_card(self, client):
        """The email-delivery card (status table, test-send button, SMTP
        recipes) is removed from this page per the owner's request."""
        r = client.get("/ui/integrations.html")
        assert "Email delivery" not in r.text
        assert "email-test-btn" not in r.text
        assert "Send a REAL test email" not in r.text
        assert "Send test email" not in r.text
        assert "Enable real delivery" not in r.text
        # The SMTP env recipes moved out of this page too
        assert "OPSMESH_SMTP_HOST" not in r.text
        assert "email-card" not in r.text

    def test_connector_gallery_present(self, client):
        """Industry-standard pattern: cards with icon/name/category/
        description + status, each opening a setup flow."""
        r = client.get("/ui/integrations.html")
        assert "intg-grid" in r.text
        for name in ("Lead sources", "Signed webhook", "Embed form widget",
                     "AI chat widget", "Tally forms"):
            assert name in r.text, f"connector card '{name}' missing"

    def test_lead_source_flow_has_type_picker_and_guidance(self, client):
        """The reported bug: after picking a type nothing further was
        clear. The flow must offer a picker with per-type hints and a
        create form wired to the API. The options are rendered from the
        KINDS map in JS, so assert on the map + the picker markup."""
        r = client.get("/ui/integrations.html")
        assert "kind-picker" in r.text          # segmented type picker
        assert 'data-kind="\' + k + \'"' in r.text  # option template
        # The KINDS map must define every backend kind with a label+desc
        for kind in ("form", "webhook", "api", "automation", "chat"):
            assert kind + ":" in r.text, f"KINDS map missing {kind}"
        # Per-type guidance hints must exist
        assert "hints = {" in r.text
        assert "Zapier" in r.text               # webhook hint mentions Zapier
        assert "src-name-input" in r.text       # the name field
        assert "src-create-btn" in r.text       # the create button
        assert "/api/v1/lead-sources" in r.text # wired to the real API
        # The create call posts name + kind together
        assert "{ name: name, kind: selectedKind }" in r.text

    def test_setup_steps_pattern(self, client):
        """Numbered setup steps (Typeform/Tally webhook flow pattern)."""
        r = client.get("/ui/integrations.html")
        assert "setup-steps" in r.text
        assert "setup-step-num" in r.text

    def test_keeps_required_api_references(self, client):
        """Contract from test_phase5_frontend: the page still calls the
        health + integrations endpoints and names the providers."""
        r = client.get("/ui/integrations.html")
        assert "/api/v1/health" in r.text
        assert "/api/v1/integrations" in r.text
        for name in ("LLM", "Research", "Email", "CRM", "Database"):
            assert name in r.text, f"service label {name} missing"

    def test_keeps_capture_endpoints_documented(self, client):
        """The page still documents all five capture endpoints."""
        r = client.get("/ui/integrations.html")
        assert "/api/v1/hooks/lead/" in r.text       # lead-source hook
        assert "/api/v1/events/new_lead" in r.text   # signed webhook
        assert "/api/v1/public/lead" in r.text       # embed
        assert "/api/v1/events/tally" in r.text      # tally
        assert "/ui/embed.js" in r.text
        assert "/ui/chat.js" in r.text


# ---------------------------------------------------------------------------
# 3. Settings page: professional status page, no email test-send UI
# ---------------------------------------------------------------------------


class TestSettingsPage:
    def test_reachable(self, client):
        r = client.get("/ui/settings.html")
        assert r.status_code == 200
        assert '<div id="root">' in r.text

    def test_no_email_test_send_ui(self, client):
        """Same removal as the integrations page."""
        r = client.get("/ui/settings.html")
        assert "Send real test email" not in r.text
        assert "test-send-btn" not in r.text
        assert "test-to" not in r.text

    def test_keeps_provider_and_health_sections(self, client):
        r = client.get("/ui/settings.html")
        assert "Provider configuration" in r.text
        assert "Server health" in r.text
        assert "Account" in r.text


# ---------------------------------------------------------------------------
# 4. Shell: Settings reachable; mobile nav exists
# ---------------------------------------------------------------------------


class TestShell:
    def test_settings_in_nav(self, client):
        r = client.get("/ui/js/shell.js")
        assert '"/ui/settings.html"' in r.text
        assert "Settings" in r.text

    def test_mobile_topbar_present(self, client):
        """Below 720px the sidebar is display:none — without a topbar the
        app had NO navigation on phones. The shell now renders one."""
        css = client.get("/ui/css/app.css").text
        assert ".topbar" in css
        assert "topbar-nav" in css
        r = client.get("/ui/js/shell.js")
        assert "topbar" in r.text

    def test_all_pages_reference_v25_assets(self, client):
        for page in ("dashboard.html", "leads.html", "runs.html",
                     "approvals.html", "activity.html", "integrations.html",
                     "settings.html", "about.html"):
            r = client.get(f"/ui/{page}")
            assert "v=25" in r.text, f"{page} not referencing v25 assets"

    def test_new_css_components_defined(self, client):
        css = client.get("/ui/css/app.css").text
        for cls in (".intg-card", ".intg-grid", ".kind-picker", ".kind-opt",
                    ".setup-step", ".src-item", ".endpoint-bar", ".svc-tile",
                    ".doc-lead", ".doc-body", ".pipe-flow", ".pipe-chip",
                    ".doc-num-item", ".feature-tile"):
            assert cls in css, f"{cls} missing from app.css"

    def test_mobile_overflow_fixes_present(self, client):
        """The 2.4.2 browser-verified fix: flex children refusing to shrink
        pushed pages to 900-1100px wide at a 375px viewport. The CSS must
        keep the shrink chain open and clamp .main on small screens."""
        css = client.get("/ui/css/app.css").text
        # The shrink chain: every main-wrap child can shrink
        assert ".main-wrap > * { min-width: 0; }" in css
        # .main itself allows shrinking and fills width
        assert "flex: 1 1 auto; min-width: 0; width: 100%;" in css
        # Mobile clamp + single-column forms
        assert "max-width: 100vw; overflow-x: hidden;" in css
        assert "grid-template-columns: 1fr; }" in css

    def test_inline_js_syntax_valid(self, client):
        """node --check every page's inline scripts (the pages build
        their DOM in inline JS — a syntax error means a blank page)."""
        import subprocess
        import tempfile
        for page in ("integrations.html", "about.html", "settings.html"):
            html = client.get(f"/ui/{page}").text
            scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
            assert scripts, f"{page} has no inline script"
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".js", delete=False, encoding="utf-8"
            ) as f:
                f.write("\n".join(scripts))
                path = f.name
            try:
                result = subprocess.run(
                    ["node", "--check", path],
                    capture_output=True, text=True, timeout=15,
                )
                assert result.returncode == 0, (
                    f"{page} inline JS has syntax errors:\n{result.stderr[:800]}"
                )
            finally:
                os.unlink(path)
