/*!
 * OPSMESH Chat Widget v1.0
 * Drop-in AI chat assistant for static sites (no backend required).
 *
 * Usage (endpoint is auto-derived from where this script loads):
 *   <script src="https://your-opsmesh-host/ui/chat.js" async></script>
 *   <div id="opsmesh-chat"
 *        data-token="pk_live_xxxxxxxxxxxxxxxx"
 *        data-color="#6366f1"
 *        data-title="Chat with us"
 *        data-greeting="Hi! Ask anything about what we do."></div>
 *
 * Optional attributes:
 *   data-token    - publishable key (same OPSMESH_PUBLIC_TOKEN as the form widget)
 *   data-color    - accent color hex (default #6366f1)
 *   data-title    - panel title (default "Chat with us")
 *   data-greeting - first assistant message (default "Hi! How can we help?")
 *
 * Behavior:
 *   - Floating button (bottom-right) opens a chat panel.
 *   - Messages go to POST /api/v1/public/chat (token-gated, rate-limited,
 *     injection-screened on the server).
 *   - "Talk to a human" button asks the visitor for an email and hands the
 *     conversation to the operator as an OPSMESH lead (source: website_chat).
 *   - Conversation history is kept per session in the visitor's browser.
 *
 * The token is a publishable key: it can only chat and create leads — never
 * read, send, or approve anything.
 */
(function () {
  "use strict";

  var SCRIPT_SRC = "";
  try {
    SCRIPT_SRC = (document.currentScript && document.currentScript.src) || "";
  } catch (e) {}

  function deriveEndpoint(src) {
    if (!src) return "";
    try {
      var u = new URL(src, window.location.href);
      return u.origin + "/api/v1/public/chat";
    } catch (e) {
      return "";
    }
  }

  function findContainer() {
    return document.getElementById("opsmesh-chat");
  }

  function sessionId() {
    try {
      var k = "opsmesh_chat_session";
      var s = localStorage.getItem(k);
      if (!s) {
        s = "chat_" + Math.random().toString(36).slice(2, 12);
        localStorage.setItem(k, s);
      }
      return s;
    } catch (e) {
      return "chat_" + Math.random().toString(36).slice(2, 12);
    }
  }

  function esc(s) {
    var d = document.createElement("div");
    d.textContent = String(s == null ? "" : s);
    return d.innerHTML;
  }

  function boot() {
    var host = findContainer();
    if (!host) return;

    var token = host.getAttribute("data-token") || "";
    var accent = host.getAttribute("data-color") || "#6366f1";
    var title = host.getAttribute("data-title") || "Chat with us";
    var greeting = host.getAttribute("data-greeting") || "Hi! How can we help?";
    var endpoint = host.getAttribute("data-endpoint") || deriveEndpoint(SCRIPT_SRC);

    if (!token || !endpoint) {
      host.style.display = "none";
      if (window.console) console.warn("[opsmesh-chat] data-token is required.");
      return;
    }

    var css = document.createElement("style");
    css.textContent = [
      ".opsmesh-chat-btn{position:fixed;right:22px;bottom:22px;width:54px;height:54px;border-radius:50%;" +
        "background:" + accent + ";color:#fff;display:flex;align-items:center;justify-content:center;" +
        "cursor:pointer;box-shadow:0 8px 24px rgba(0,0,0,.25);z-index:99999;border:none;}",
      ".opsmesh-chat-panel{position:fixed;right:22px;bottom:88px;width:330px;max-width:calc(100vw - 44px);" +
        "height:420px;max-height:calc(100vh - 120px);background:#fff;border-radius:14px;" +
        "box-shadow:0 12px 40px rgba(0,0,0,.22);z-index:99999;display:none;flex-direction:column;" +
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;overflow:hidden;border:1px solid #e5e7eb;}",
      ".opsmesh-chat-panel.open{display:flex;}",
      ".opsmesh-chat-head{background:" + accent + ";color:#fff;padding:12px 14px;font-size:14px;font-weight:600;}",
      ".opsmesh-chat-body{flex:1;overflow-y:auto;padding:12px;background:#f8fafc;}",
      ".opsmesh-msg{max-width:82%;margin:6px 0;padding:9px 12px;border-radius:12px;font-size:13px;line-height:1.45;word-wrap:break-word;}",
      ".opsmesh-msg.user{margin-left:auto;background:" + accent + ";color:#fff;border-bottom-right-radius:4px;}",
      ".opsmesh-msg.bot{background:#fff;border:1px solid #e5e7eb;color:#111827;border-bottom-left-radius:4px;}",
      ".opsmesh-chat-input{display:flex;border-top:1px solid #e5e7eb;background:#fff;}",
      ".opsmesh-chat-input input{flex:1;border:none;padding:12px;font-size:13px;outline:none;}",
      ".opsmesh-chat-input button{background:" + accent + ";color:#fff;border:none;padding:0 16px;cursor:pointer;font-size:13px;}",
      ".opsmesh-chat-actions{padding:6px 10px;background:#fff;border-top:1px solid #f1f5f9;}",
      ".opsmesh-chat-actions button{background:none;border:1px solid #e5e7eb;border-radius:8px;color:#374151;" +
        "font-size:12px;padding:5px 10px;cursor:pointer;}",
      ".opsmesh-msg.dim{color:#9ca3af;font-style:italic;}"
    ].join("\n");
    document.head.appendChild(css);

    // Floating button
    var btn = document.createElement("button");
    btn.className = "opsmesh-chat-btn";
    btn.setAttribute("aria-label", "Open chat");
    btn.innerHTML =
      '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>';
    document.body.appendChild(btn);

    // Panel
    var panel = document.createElement("div");
    panel.className = "opsmesh-chat-panel";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", title);
    panel.innerHTML =
      '<div class="opsmesh-chat-head"></div>' +
      '<div class="opsmesh-chat-body" aria-live="polite"></div>' +
      '<div class="opsmesh-chat-actions"><button type="button" data-handoff>Talk to a human</button></div>' +
      '<form class="opsmesh-chat-input"><input type="text" placeholder="Type a message..." aria-label="Message" maxlength="1000"><button type="submit" aria-label="Send">Send</button></form>';
    panel.querySelector(".opsmesh-chat-head").textContent = title;
    document.body.appendChild(panel);

    var body = panel.querySelector(".opsmesh-chat-body");
    var input = panel.querySelector("input");
    var form = panel.querySelector("form");

    function bubble(text, who) {
      var d = document.createElement("div");
      d.className = "opsmesh-msg " + who;
      d.innerHTML = esc(text);
      body.appendChild(d);
      body.scrollTop = body.scrollHeight;
    }

    bubble(greeting, "bot");

    var open = false;
    btn.addEventListener("click", function () {
      open = !open;
      panel.classList.toggle("open", open);
      if (open) input.focus();
    });

    var handoffMode = false;
    panel.querySelector("[data-handoff]").addEventListener("click", function () {
      handoffMode = true;
      bubble("Sure — what's your email address? One of our team will follow up.", "bot");
      input.focus();
    });

    function send(message) {
      bubble(message, "user");
      var waiting = document.createElement("div");
      waiting.className = "opsmesh-msg bot dim";
      waiting.textContent = "typing...";
      body.appendChild(waiting);
      body.scrollTop = body.scrollHeight;

      fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
        body: JSON.stringify({ session_id: sessionId(), message: message }),
      })
        .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
        .then(function (res) {
          waiting.remove();
          if (!res.ok) {
            bubble(res.j && res.j.detail ? res.j.detail : "Something went wrong. Please try again.", "bot");
            return;
          }
          bubble(res.j.reply, "bot");
          if (res.j.handoff_requested) {
            bubble("Your conversation was passed to our team.", "bot dim");
          }
          handoffMode = false;
        })
        .catch(function () {
          waiting.remove();
          bubble("Network error — please try again.", "bot");
        });
    }

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var text = input.value.trim();
      if (!text) return;
      input.value = "";
      if (handoffMode && text.indexOf("@") !== -1) {
        send("Please contact me at " + text + " — human handoff requested.");
      } else {
        send(text);
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
