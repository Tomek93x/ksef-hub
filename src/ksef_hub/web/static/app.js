// Small progressive enhancements; every page works without JavaScript.
(function () {
  "use strict";

  // Theme toggle
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-theme-toggle]");
    if (!button) return;
    var dark = !document.documentElement.classList.contains("dark");
    document.documentElement.classList.toggle("dark", dark);
    try { localStorage.setItem("theme", dark ? "dark" : "light"); } catch (e) { /* ignore */ }
  });

  // Toasts: triggered by the server (HX-Trigger: {"toast": {...}}) or by HTMX errors.
  function toast(message, kind) {
    var box = document.getElementById("toasts");
    if (!box) return;
    var item = document.createElement("div");
    var styles = {
      success: "border-emerald-200 bg-emerald-50 text-emerald-900 dark:border-emerald-800 dark:bg-emerald-950 dark:text-emerald-100",
      error: "border-rose-200 bg-rose-50 text-rose-900 dark:border-rose-800 dark:bg-rose-950 dark:text-rose-100",
      info: "border-slate-200 bg-white text-slate-900 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
    };
    item.className = "pointer-events-auto rounded-xl border px-4 py-3 text-sm shadow-lg " + (styles[kind] || styles.info);
    item.setAttribute("role", kind === "error" ? "alert" : "status");
    item.textContent = message;
    box.appendChild(item);
    setTimeout(function () { item.remove(); }, 6000);
  }
  document.body.addEventListener("toast", function (event) {
    toast(event.detail.message, event.detail.kind);
  });
  document.body.addEventListener("htmx:responseError", function (event) {
    var text = event.detail.xhr.responseText || "Wystąpił błąd. Spróbuj ponownie.";
    toast(text.length > 300 ? "Wystąpił błąd. Spróbuj ponownie." : text, "error");
  });
  document.body.addEventListener("htmx:sendError", function () {
    toast("Brak połączenia z serwerem.", "error");
  });
  document.body.addEventListener("htmx:configRequest", function (event) {
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta) event.detail.headers["X-CSRF-Token"] = meta.content;
  });

  // Chart tooltips: any element with data-tip, on hover and keyboard focus.
  var tip = null;
  function showTip(target, x, y) {
    if (!tip) {
      tip = document.createElement("div");
      tip.id = "tooltip";
      tip.className = "rounded-lg bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-white shadow-lg dark:bg-slate-100 dark:text-slate-900";
      document.body.appendChild(tip);
    }
    tip.textContent = target.getAttribute("data-tip");
    tip.hidden = false;
    var rect = tip.getBoundingClientRect();
    var left = Math.min(window.innerWidth - rect.width - 8, Math.max(8, x - rect.width / 2));
    tip.style.left = left + "px";
    tip.style.top = Math.max(8, y - rect.height - 12) + "px";
  }
  function hideTip() { if (tip) tip.hidden = true; }
  document.addEventListener("pointermove", function (event) {
    var target = event.target.closest && event.target.closest("[data-tip]");
    if (target) showTip(target, event.clientX, event.clientY); else hideTip();
  });
  document.addEventListener("focusin", function (event) {
    var target = event.target.closest && event.target.closest("[data-tip]");
    if (!target) return;
    var r = target.getBoundingClientRect();
    showTip(target, r.left + r.width / 2, r.top);
  });
  document.addEventListener("focusout", hideTip);

  // Invoice lines: add a row from the <template>, recalculate a row on demand.
  document.addEventListener("click", function (event) {
    var add = event.target.closest("[data-add-line]");
    if (!add) return;
    var body = document.getElementById("lines-body");
    var template = document.getElementById("line-template");
    if (!body || !template) return;
    var index = body.querySelectorAll("tr[data-line]").length;
    while (body.querySelector('[name="lines.' + index + '.name"]')) index++;
    var html = template.innerHTML.replace(/__i__/g, String(index)).replace(/__n__/g, String(index + 1));
    body.insertAdjacentHTML("beforeend", html);
    var input = body.querySelector('[name="lines.' + index + '.name"]');
    if (input) input.focus();
  });

  // Confirm dangerous actions (data-confirm on forms).
  document.addEventListener("submit", function (event) {
    var form = event.target;
    var message = form.getAttribute("data-confirm");
    if (message && !window.confirm(message)) event.preventDefault();
    var busy = form.querySelector("[data-busy]");
    if (busy && !event.defaultPrevented) {
      setTimeout(function () { busy.disabled = true; busy.setAttribute("aria-busy", "true"); }, 0);
    }
  });
})();
