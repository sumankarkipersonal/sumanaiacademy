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
      var colours = ["#B91C1C", "#B91C1C", "#F97316", "#14B8A6", "#0F766E"];  // red, brand orange, brand teal
      var words = ["Too weak", "Weak", "Okay", "Strong", "Very strong"];
      bar.style.width = (score / 4 * 100) + "%";
      bar.style.background = colours[score];
      if (label) label.textContent = v ? words[score] : "";
    });
  });

})();

// Every POST form: confirm destructive actions (data-confirm), then block a second submission
// while the first is in flight, so a double-click can't pay, post or delete twice. Buttons are
// disabled after the browser has collected the form data (a disabled submitter's name=value
// would otherwise be dropped) and re-enabled if the page comes back from the history cache or
// the response was a download that didn't navigate away.
(function () {
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) { e.preventDefault(); return; }
    if ((form.getAttribute("method") || "").toLowerCase() !== "post" || form.target === "_blank" || form.hasAttribute("data-no-busy")) return;
    if (form.dataset.busy) { e.preventDefault(); return; }
    form.dataset.busy = "1";
    form.setAttribute("aria-busy", "true");
    var submitter = e.submitter;
    setTimeout(function () {
      form.querySelectorAll("button, input[type=submit]").forEach(function (b) { b.disabled = true; });
      if (submitter) submitter.classList.add("is-busy");
    }, 0);
    setTimeout(function () { release(form); }, 10000);
  });
  function release(form) {
    delete form.dataset.busy;
    form.removeAttribute("aria-busy");
    form.querySelectorAll("button, input[type=submit]").forEach(function (b) { b.disabled = false; b.classList.remove("is-busy"); });
  }
  window.addEventListener("pageshow", function () { document.querySelectorAll("form[data-busy]").forEach(release); });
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

// Phase 5 -------------------------------------------------------------------------
function csrfToken() {
  var m = document.querySelector("meta[name=csrf-token]");
  return m ? m.content : "";
}

// Lesson time tracking: report active seconds every 30s while the page is visible.
(function () {
  var el = document.querySelector("[data-heartbeat]");
  if (!el || !window.fetch) return;
  var url = el.dataset.heartbeat, pending = 0, last = Date.now();
  function tick() {
    var now = Date.now();
    if (document.visibilityState === "visible") pending += Math.min((now - last) / 1000, 60);
    last = now;
  }
  function send(useBeacon) {
    tick();
    var secs = Math.round(pending);
    if (secs < 5) return;
    pending = 0;
    var body = new URLSearchParams({ seconds: String(secs), _csrf: csrfToken() });
    if (useBeacon && navigator.sendBeacon) { navigator.sendBeacon(url, body); return; }
    fetch(url, { method: "POST", body: body, credentials: "same-origin", keepalive: true }).catch(function () {});
  }
  setInterval(function () { send(false); }, 30000);
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "hidden") send(true); else last = Date.now();
  });
})();

// Timed quiz: count down and submit automatically when time runs out.
(function () {
  var box = document.querySelector("[data-seconds-left]");
  var form = document.querySelector("form[data-timed-quiz]");
  if (!box || !form) return;
  var display = box.querySelector("[data-timer-display]");
  var end = Date.now() + parseInt(box.dataset.secondsLeft, 10) * 1000, submitted = false;
  form.addEventListener("submit", function () { submitted = true; });
  function render() {
    var left = Math.max(0, Math.round((end - Date.now()) / 1000));
    display.textContent = Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
    box.classList.toggle("urgent", left <= 60);
    if (left === 60) box.setAttribute("aria-live", "assertive");
    if (left <= 0 && !submitted) {
      submitted = true;
      form.querySelectorAll("[required]").forEach(function (i) { i.removeAttribute("required"); });
      form.submit();
      return;
    }
    setTimeout(render, 500);
  }
  render();
})();

// Drag-and-drop reordering (admin curriculum). Lists marked data-sortable="<url>" POST the new order.
(function () {
  document.querySelectorAll("[data-sortable]").forEach(function (list) {
    var dragged = null;
    list.querySelectorAll("[data-id]").forEach(function (item) {
      item.draggable = true;
      item.classList.add("draggable");
      item.addEventListener("dragstart", function (e) { dragged = item; item.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; });
      item.addEventListener("dragend", function () {
        item.classList.remove("dragging");
        dragged = null;
        var ids = Array.prototype.map.call(list.querySelectorAll(":scope > [data-id]"), function (el) { return el.dataset.id; });
        var body = new URLSearchParams({ order: ids.join(","), _csrf: csrfToken() });
        fetch(list.dataset.sortable, { method: "POST", body: body, credentials: "same-origin" })
          .then(function (r) { list.classList.toggle("save-failed", !r.ok); })
          .catch(function () { list.classList.add("save-failed"); });
      });
      item.addEventListener("dragover", function (e) {
        if (!dragged || dragged === item || dragged.parentNode !== list) return;
        e.preventDefault();
        var rect = item.getBoundingClientRect();
        list.insertBefore(dragged, (e.clientY - rect.top) > rect.height / 2 ? item.nextSibling : item);
      });
    });
  });
})();

// Modal site notices: shown once per browser.
(function () {
  var KEY = "seenModalNotices", seen = [];
  try { seen = JSON.parse(localStorage.getItem(KEY) || "[]"); } catch (e) { seen = []; }
  var modal = Array.prototype.find.call(document.querySelectorAll("dialog[data-notice-modal]"), function (d) {
    return seen.indexOf(d.dataset.noticeModal) === -1;
  });
  if (!modal || !modal.showModal) return;
  modal.showModal();
  function close() {
    modal.close();
    seen.push(modal.dataset.noticeModal);
    try { localStorage.setItem(KEY, JSON.stringify(seen.slice(-50))); } catch (e) { /* storage blocked */ }
  }
  modal.querySelector("[data-close-modal]").addEventListener("click", close);
  modal.addEventListener("cancel", close);
})();

// Google Analytics: only loaded when configured AND the visitor accepted cookies.
(function () {
  var id = document.body.dataset.gaId;
  if (!id || !/^G-[A-Z0-9]{4,15}$/.test(id)) return;
  var s = document.createElement("script");
  s.async = true;
  s.src = "https://www.googletagmanager.com/gtag/js?id=" + encodeURIComponent(id);
  document.head.appendChild(s);
  window.dataLayer = window.dataLayer || [];
  window.gtag = function () { window.dataLayer.push(arguments); };
  window.gtag("js", new Date());
  window.gtag("config", id, { anonymize_ip: true });
})();

// Phase 6 -------------------------------------------------------------------------
// Editor image upload: send in the background and insert the Markdown at the cursor.
document.querySelectorAll("form[data-image-upload]").forEach(function (form) {
  if (!window.fetch || !window.FormData) return;
  var target = document.getElementById(form.dataset.imageUpload);
  var status = form.querySelector("[data-upload-status]");
  var touched = false;  // only trust the cursor position once the author has clicked into the editor
  if (target) ["focus", "click", "keyup"].forEach(function (ev) { target.addEventListener(ev, function () { touched = true; }); });
  form.addEventListener("submit", function (e) {
    if (!target) return;
    e.preventDefault();
    status.textContent = "Uploading…";
    fetch(form.action, { method: "POST", body: new FormData(form), credentials: "same-origin",
                         headers: { "X-Requested-With": "fetch", "Accept": "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.ok) { status.textContent = data.error || "Upload failed."; return; }
        var start = touched ? target.selectionStart : target.value.length;
        var end = touched ? target.selectionEnd : start;
        var text = (start && target.value[start - 1] !== "\n" ? "\n" : "") + data.markdown + "\n";
        target.value = target.value.slice(0, start) + text + target.value.slice(end);
        target.focus();
        target.selectionStart = target.selectionEnd = start + text.length;
        status.textContent = "Inserted.";
        form.reset();
      })
      .catch(function () { status.textContent = "Upload failed. Please try again."; });
  });
});

// Avatars: drop a photo that fails to load so the initials underneath show instead.
document.querySelectorAll("img[data-avatar]").forEach(function (img) {
  function drop() { img.remove(); }
  if (img.complete && !img.naturalWidth) drop(); else img.addEventListener("error", drop);
});

// Image inputs: check type and size before upload and preview the chosen picture.
// Optional: data-preview-class (frame classes, default an avatar), data-preview-label,
// data-type-message (shown for a wrong file type).
document.querySelectorAll("input[type=file][data-image-preview]").forEach(function (input) {
  var box = document.getElementById(input.dataset.imagePreview);
  var error = document.getElementById(input.id.replace(/-file$/, "") + "-error");
  var maxBytes = parseFloat(input.dataset.maxMb || "0") * 1024 * 1024;
  var allowed = (input.accept || "").split(",").map(function (t) { return t.trim(); }).filter(Boolean);
  var original = box ? box.innerHTML : "";
  input.addEventListener("change", function () {
    var file = input.files && input.files[0], problem = "";
    if (file && file.type && allowed.length && allowed.indexOf(file.type) === -1) {
      problem = input.dataset.typeMessage || "Please choose a JPG, PNG or WebP image.";
    }
    else if (file && maxBytes && file.size > maxBytes) problem = "That image is " + (file.size / 1048576).toFixed(1) + " MB. The limit is " + input.dataset.maxMb + " MB.";
    input.setCustomValidity(problem);
    if (error) { error.textContent = problem; error.hidden = !problem; }
    if (!box) return;
    if (!file || problem) { box.innerHTML = original; return; }
    var reader = new FileReader();
    reader.onload = function () {
      var img = new Image();
      img.alt = "";
      img.onload = function () {
        var frame = document.createElement("span");
        frame.className = input.dataset.previewClass || "av av-lg";
        frame.setAttribute("role", "img");
        frame.setAttribute("aria-label", input.dataset.previewLabel || "Preview of your new photo");
        frame.appendChild(img);
        var note = document.createElement("p");
        note.className = "small muted m-0";
        note.textContent = "Preview: not saved yet";
        box.replaceChildren(frame, note);
      };
      img.onerror = function () {
        var msg = "That file isn't a readable image. Please choose another.";
        input.setCustomValidity(msg);
        if (error) { error.textContent = msg; error.hidden = false; }
        box.innerHTML = original;
      };
      img.src = reader.result;
    };
    reader.readAsDataURL(file);
  });
});
