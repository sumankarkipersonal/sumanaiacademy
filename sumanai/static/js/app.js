// Progressive enhancements only: every page works without JavaScript.
(function () {
  // Pre-select the visitor's time zone on registration forms.
  document.querySelectorAll("select[data-detect-timezone]").forEach(function (select) {
    var tz;
    try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone; } catch (e) { return; }
    if (!tz) return;
    var match = Array.prototype.find.call(select.options, function (o) { return o.value === tz; });
    if (!match) {
      match = new Option(tz, tz);
      select.add(match, 0);
    }
    select.value = tz;
  });

  // Password strength meter.
  document.querySelectorAll("input[data-strength]").forEach(function (input) {
    var bar = document.getElementById(input.dataset.strength);
    var label = document.getElementById(input.dataset.strength + "-label");
    if (!bar) return;
    input.addEventListener("input", function () {
      var v = input.value, score = 0;
      if (v.length >= 10) score++;
      if (/[a-z]/.test(v) && /[A-Z]/.test(v)) score++;
      if (/\d/.test(v)) score++;
      if (/[^A-Za-z0-9]/.test(v) || v.length >= 14) score++;
      var colours = ["#b91c1c", "#b91c1c", "#b45309", "#0f9d76", "#0f9d76"];
      var words = ["Too weak", "Weak", "Okay", "Strong", "Very strong"];
      bar.style.width = (score / 4 * 100) + "%";
      bar.style.background = colours[score];
      if (label) label.textContent = v ? words[score] : "";
    });
  });

  // Confirm destructive admin actions.
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (!window.confirm(form.dataset.confirm)) e.preventDefault();
    });
  });
})();

// Show only the settings block that matches the selected course type.
(function () {
  var radios = document.querySelectorAll("input[name=course_type]");
  if (!radios.length) return;
  function sync() {
    var chosen = document.querySelector("input[name=course_type]:checked");
    document.querySelectorAll("[data-show-for]").forEach(function (el) {
      el.hidden = !chosen || el.dataset.showFor !== chosen.value;
    });
  }
  radios.forEach(function (r) { r.addEventListener("change", sync); });
  sync();
})();

// Quiz builder: show only the answer fields for the chosen question type.
(function () {
  var select = document.querySelector("select[data-question-kind]");
  if (!select) return;
  function sync() {
    document.querySelectorAll("[data-kind]").forEach(function (el) { el.hidden = el.dataset.kind !== select.value; });
  }
  select.addEventListener("change", sync);
  sync();
})();

// Assignment form: show the deadline field matching the chosen mode.
(function () {
  var radios = document.querySelectorAll("input[name=due_mode]");
  if (!radios.length) return;
  function sync() {
    var chosen = document.querySelector("input[name=due_mode]:checked");
    document.querySelectorAll("[data-due]").forEach(function (el) { el.hidden = !chosen || el.dataset.due !== chosen.value; });
  }
  radios.forEach(function (r) { r.addEventListener("change", sync); });
  sync();
})();

// Site notices: let visitors dismiss a banner (remembered per browser).
(function () {
  var KEY = "dismissedNotices", dismissed = [];
  try { dismissed = JSON.parse(localStorage.getItem(KEY) || "[]"); } catch (e) { dismissed = []; }
  document.querySelectorAll("[data-notice]").forEach(function (el) {
    var id = el.dataset.notice;
    if (dismissed.indexOf(id) !== -1) { el.hidden = true; return; }
    var btn = el.querySelector("[data-dismiss-notice]");
    if (!btn) return;
    btn.hidden = false;
    btn.addEventListener("click", function () {
      el.hidden = true;
      dismissed.push(id);
      try { localStorage.setItem(KEY, JSON.stringify(dismissed.slice(-50))); } catch (e) { /* storage blocked */ }
    });
  });
})();

// Close the notification menu when clicking elsewhere.
document.addEventListener("click", function (e) {
  document.querySelectorAll("details.bell[open]").forEach(function (d) { if (!d.contains(e.target)) d.removeAttribute("open"); });
});

// Print buttons (certificates).
document.querySelectorAll("[data-print]").forEach(function (b) {
  b.hidden = false;
  b.addEventListener("click", function () { window.print(); });
});

// Announcement form: show only the target picker for the chosen audience.
(function () {
  var radios = document.querySelectorAll("input[name=audience]");
  if (!radios.length) return;
  function sync() {
    var chosen = document.querySelector("input[name=audience]:checked");
    document.querySelectorAll("[data-audience]").forEach(function (el) { el.hidden = !chosen || el.dataset.audience !== chosen.value; });
  }
  radios.forEach(function (r) { r.addEventListener("change", sync); });
  sync();
})();

// Phase 4 -------------------------------------------------------------------------
document.documentElement.classList.add("js");

// Course player: collapsible outline on phones.
document.querySelectorAll("[data-outline-toggle]").forEach(function (btn) {
  var box = btn.closest(".outline");
  btn.addEventListener("click", function () {
    var open = box.classList.toggle("open");
    btn.setAttribute("aria-expanded", open ? "true" : "false");
    btn.textContent = open ? "Hide course contents" : "Show course contents";
  });
});

// Copy buttons (affiliate links).
document.querySelectorAll("[data-copy]").forEach(function (btn) {
  btn.hidden = false;
  btn.addEventListener("click", function () {
    var input = document.getElementById(btn.dataset.copy);
    if (!input) return;
    var done = function () { var t = btn.textContent; btn.textContent = "Copied!"; setTimeout(function () { btn.textContent = t; }, 1500); };
    if (navigator.clipboard) { navigator.clipboard.writeText(input.value).then(done, function () { input.select(); }); }
    else { input.select(); }
  });
});

// Installable app: register the service worker (served from the site root).
if ("serviceWorker" in navigator && window.isSecureContext) {
  window.addEventListener("load", function () { navigator.serviceWorker.register("/sw.js").catch(function () {}); });
}

// Charts that scroll on small screens start at the newest data (the right-hand end).
document.querySelectorAll(".chart-scroll").forEach(function (el) { el.scrollLeft = el.scrollWidth; });
