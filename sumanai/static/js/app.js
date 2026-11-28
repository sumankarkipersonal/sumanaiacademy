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
