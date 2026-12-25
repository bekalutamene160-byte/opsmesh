/* =========================================================================
   OPSMESH sidebar shell (2.4.2 restyle) — renders the consistent app shell.
   Each page calls OPSMESH.renderShell("page-id") at load.

   OpsMesh 2.4.2 changes:
     - "Settings" nav entry (provider/server status) — the page existed
       but was unreachable from the nav.
     - Mobile topbar: below 720px the sidebar is hidden, so a compact
       horizontal nav replaces it (the app was unnavigable on phones).
     - Live approvals badge retained; "+ New lead" quick action retained.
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
    settings: '<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>',
    about: '<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>',
  };

  var NAV_ITEMS = [
    { id: "overview",     href: "/ui/dashboard.html",     label: "Overview" },
    { id: "leads",        href: "/ui/leads.html",          label: "Leads" },
    { id: "runs",         href: "/ui/runs.html",           label: "Runs" },
    { id: "approvals",    href: "/ui/approvals.html",      label: "Approvals" },
    { id: "activity",     href: "/ui/activity.html",       label: "Activity" },
    { id: "integrations", href: "/ui/integrations.html",   label: "Integrations" },
    { id: "settings",     href: "/ui/settings.html",       label: "Settings" },
    { id: "about",        href: "/ui/about.html",          label: "About &amp; docs" },
  ];

  function renderShell(activePageId, mainContentHtml) {
    var user = (global.OPSMESH && global.OPSMESH.auth && global.OPSMESH.auth.user) || {};
    var email = user.email || "";
    var mode = user.mode || "demo";

    function navItem(item, mobile) {
      var cls = item.id === activePageId ? "active" : "";
      var icon = ICONS[item.id] || "";
      var badge = item.id === "approvals"
        ? '<span class="nav-badge" id="nav-approvals-badge' + (mobile ? "-m" : "") + '" style="display:none;">0</span>'
        : "";
      return '<a href="' + item.href + '" class="' + cls + '" data-nav="' + item.id + '" title="' + item.label.replace(/&amp;/g, "&") + '">'
        + icon + (mobile ? "" : '<span>' + item.label + "</span>") + badge + "</a>";
    }

    var nav = NAV_ITEMS.map(function (i) { return navItem(i, false); }).join("");
    var mobileNav = NAV_ITEMS.map(function (i) { return navItem(i, true); }).join("");

    var isDemo = (mode === "demo" || mode === "dev");
    var userBlock = isDemo
      ? '<div class="email">' + uiEscape(email || "workspace owner") + "</div>"
      : '<div class="email">' + uiEscape(email) + "</div>" +
        '<button id="logout-btn" class="btn ghost">Sign out</button>';

    return '' +
      '<div class="app-shell">' +
        '<aside class="sidebar">' +
          '<div class="brand"><span class="brand-mark">M</span><span class="brand-text">OPSMESH<small>Lead Operations</small></span></div>' +
          '<a class="btn primary nav-cta" href="/ui/leads.html?new=1">+ New lead</a>' +
          '<nav>' + nav + "</nav>" +
          '<div class="user">' + userBlock + "</div>" +
        "</aside>" +
        '<div class="main-wrap">' +
          '<header class="topbar">' +
            '<span class="brand-mark">M</span>' +
            '<nav class="topbar-nav">' + mobileNav + "</nav>" +
            '<a class="btn small primary" href="/ui/leads.html?new=1" style="margin-left:auto;">+ New</a>' +
          "</header>" +
          '<main class="main">' + (mainContentHtml || "") + "</main>" +
        "</div>" +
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
    if (!global._opsmeshBadgeTimer) {
      global._opsmeshBadgeTimer = setInterval(refreshApprovalsBadge, 8000);
    }
  }

  function refreshApprovalsBadge() {
    if (!global.OPSMESH || !global.OPSMESH.api) return;
    global.OPSMESH.api.get("/api/v1/approvals").then(function (data) {
      var count = (data && data.approvals) ? data.approvals.length : 0;
      ["nav-approvals-badge", "nav-approvals-badge-m"].forEach(function (id) {
        var el = document.getElementById(id);
        if (!el) return;
        if (count > 0) {
          el.textContent = count;
          el.style.display = "inline-flex";
          el.setAttribute("title", count + " approval" + (count === 1 ? "" : "s") + " waiting for your decision");
        } else {
          el.style.display = "none";
        }
      });
    }).catch(function () { /* best-effort */ });
  }

  global.OPSMESH = global.OPSMESH || {};
  global.OPSMESH.renderShell = renderShell;
  global.OPSMESH.attachShellHandlers = attachShellHandlers;
})(window);
