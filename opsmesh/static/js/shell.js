/* =========================================================================
   OPSMESH sidebar shell (2.2 restyle) — renders the consistent app shell.
   Each page calls OPSMESH.renderShell("page-id") at load.

   New in 2.2:
     - Email-mode pill in the sidebar footer: DEMO (simulated) or LIVE
       (real delivery), read from GET /api/v1/email/status (best-effort).
     - Animated nav, live approvals badge (unchanged contract).
   ========================================================================= */
(function (global) {
  "use strict";

  var ICONS = {
    overview: '<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="9"/><rect x="14" y="3" width="7" height="5"/><rect x="14" y="12" width="7" height="9"/><rect x="3" y="16" width="7" height="5"/></svg>',
    leads: '<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>',
    runs: '<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>',
    approvals: '<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>',
    activity: '<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 6 13.5 15.5 8.5 10.5 1 18"/><polyline points="17 6 23 6 23 12"/></svg>',
    integrations: '<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7V4h16v3"/><path d="M9 20h6"/><path d="M12 4v16"/></svg>',
  };

  var NAV_ITEMS = [
    { id: "overview",     href: "/ui/dashboard.html",     label: "Overview" },
    { id: "leads",        href: "/ui/leads.html",          label: "Leads" },
    { id: "runs",         href: "/ui/runs.html",           label: "Runs" },
    { id: "approvals",    href: "/ui/approvals.html",      label: "Approvals" },
    { id: "activity",     href: "/ui/activity.html",       label: "Activity" },
    { id: "integrations", href: "/ui/integrations.html",   label: "Integrations" },
  ];

  function renderShell(activePageId, mainContentHtml) {
    var user = (global.OPSMESH && global.OPSMESH.auth && global.OPSMESH.auth.user) || {};
    var email = user.email || "demo@opsmesh.dev";
    var mode = user.mode || "demo";

    var nav = NAV_ITEMS.map(function (item) {
      var cls = item.id === activePageId ? "active" : "";
      var icon = ICONS[item.id] || "";
      var badge = item.id === "approvals"
        ? '<span class="nav-badge" id="nav-approvals-badge" style="display:none;">0</span>'
        : "";
      return '<a href="' + item.href + '" class="' + cls + '" data-nav="' + item.id + '">'
        + icon + '<span>' + item.label + "</span>" + badge + "</a>";
    }).join("");

    var isDemo = (mode === "demo" || mode === "dev");
    var userBlock = isDemo
      ? '<div class="mode-badge" id="opsmesh-mode-badge">' + uiEscape(mode) + " mode</div>" +
        '<div class="email">' + uiEscape(email) + "</div>" +
        '<div class="email" style="margin-top:6px;"><span id="opsmesh-email-pill" class="mode-badge" ' +
        'title="Email delivery status">checking email…</span></div>'
      : '<div class="email">' + uiEscape(email) + "</div>" +
        '<div>mode: ' + uiEscape(mode) + '</div>' +
        '<button id="logout-btn" class="btn ghost">Sign out</button>';

    return '' +
      '<div class="app-shell">' +
        '<aside class="sidebar">' +
          '<div class="brand"><span class="brand-mark">M</span><span class="brand-text">OPSMESH<small>Lead Operations</small></span></div>' +
          '<nav>' + nav + "</nav>" +
          '<div class="user">' + userBlock + "</div>" +
        "</aside>" +
        '<main class="main">' + (mainContentHtml || "") + "</main>" +
      "</div>";
  }

  function uiEscape(s) {
    if (s === null || s === undefined) return "";
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function attachShellHandlers() {
    var btn = document.getElementById("logout-btn");
    if (btn) {
      btn.addEventListener("click", function () {
        if (global.OPSMESH && global.OPSMESH.auth) {
          global.OPSMESH.auth.logout();
        }
      });
    }
    refreshApprovalsBadge();
    refreshEmailPill();
    if (!global._opsmeshBadgeTimer) {
      global._opsmeshBadgeTimer = setInterval(refreshApprovalsBadge, 8000);
    }
    if (!global._opsmeshEmailPillTimer) {
      global._opsmeshEmailPillTimer = setInterval(refreshEmailPill, 30000);
    }
  }

  function refreshApprovalsBadge() {
    if (!global.OPSMESH || !global.OPSMESH.api) return;
    global.OPSMESH.api.get("/api/v1/approvals").then(function (data) {
      var count = (data && data.approvals) ? data.approvals.length : 0;
      var el = document.getElementById("nav-approvals-badge");
      if (!el) return;
      if (count > 0) {
        el.textContent = count;
        el.style.display = "inline-flex";
        el.setAttribute("title", count + " approval" + (count === 1 ? "" : "s") + " waiting for your decision");
      } else {
        el.style.display = "none";
      }
    }).catch(function () { /* best-effort */ });
  }

  /* OpsMesh 2.2: sidebar pill showing whether email is SIMULATED or REAL.
     Data source: GET /api/v1/email/status (real provider config — not a guess). */
  function refreshEmailPill() {
    var pill = document.getElementById("opsmesh-email-pill");
    if (!pill || !global.OPSMESH || !global.OPSMESH.api) return;
    global.OPSMESH.api.get("/api/v1/email/status").then(function (st) {
      if (!st) return;
      var live = st.real_delivery && !st.kill_switch;
      pill.classList.toggle("live", live);
      var label = live ? "EMAIL LIVE" : "EMAIL DEMO";
      if (st.kill_switch && st.real_delivery) label = "EMAIL OFF";
      pill.textContent = label;
      var tip = live
        ? "Real email delivery is active (" + (st.provider_effective || "?") + ")."
        : "Email is currently simulated/blocked. See Integrations → Email to enable real delivery.";
      pill.setAttribute("title", tip);
    }).catch(function () {
      pill.textContent = "EMAIL ?";
    });
  }

  global.OPSMESH = global.OPSMESH || {};
  global.OPSMESH.renderShell = renderShell;
  global.OPSMESH.attachShellHandlers = attachShellHandlers;
})(window);
