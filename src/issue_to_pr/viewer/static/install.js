/* The install page's form: fill the workflow file in the browser, as `issue-to-pr workflow` does.
 *
 * The template is the page's own <template id="workflow-template">, written by the site build from
 * issue_to_pr/github/workflow.py; the rules below are that module's, and a test runs both on the
 * same values and compares the files. Nothing is sent anywhere: there is no network call here.
 */
(function (root) {
  "use strict";

  var MODELS = ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"];
  var EFFORTS = ["low", "medium", "high", "xhigh", "max"];
  var LABEL = /^[A-Za-z0-9](?:[A-Za-z0-9._\/ :-]{0,48}[A-Za-z0-9._\/-])?$/;
  var MAX_USD = /^\d{1,2}(?:\.\d{1,2})?$/;
  var REF = /^[A-Za-z0-9._\/-]{1,100}$/;

  function quote(text) {
    return "'" + text.split("'").join("''") + "'";
  }

  /* Each field that is not acceptable, with a sentence saying what is (the same fields as workflow.problems). */
  function problems(v) {
    var found = {};
    if (!LABEL.test(v.label) || v.label.indexOf(": ") !== -1) {
      found.label = "Use 1 to 50 letters, digits, spaces and . _ / : - , starting with a letter or digit, " +
        "with no quotes, no # and no colon followed by a space.";
    }
    if (MODELS.indexOf(v.model) === -1) found.model = "Choose " + MODELS.join(", ") + ".";
    if (EFFORTS.indexOf(v.effort) === -1) found.effort = "Choose " + EFFORTS.join(", ") + ".";
    if (!MAX_USD.test(v.max_usd)) {
      found.max_usd = "Give dollars with at most two decimals, for example 0.50.";
    } else if (Number(v.max_usd) < 0.01 || Number(v.max_usd) > 50) {
      found.max_usd = "Give an amount from 0.01 to 50 dollars.";
    }
    if (v.test_command.length > 300) {
      found.test_command = "Keep it under 300 characters.";
    } else if (/[\u0000-\u001f\u007f]/.test(v.test_command)) {
      found.test_command = "Keep it on one line, with no control characters.";
    }
    if (!REF.test(v.ref)) found.ref = "A branch, tag or commit of the action's repository.";
    return found;
  }

  function render(template, v) {
    var replacements = [
      ["__LABEL_RAW__", v.label],
      ["__LABEL__", quote(v.label)],
      ["__MODEL__", v.model],
      ["__EFFORT__", v.effort],
      ["__MAX_USD__", quote(Number(v.max_usd).toFixed(2))],
      ["__TEST_COMMAND__", quote(v.test_command)],
      ["__REF__", v.ref]
    ];
    var text = template;
    replacements.forEach(function (pair) { text = text.split(pair[0]).join(pair[1]); });
    return text;
  }

  var api = { problems: problems, render: render, quote: quote };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (typeof document === "undefined") return;

  function wire() {
    var form = document.getElementById("workflow-form");
    var source = document.getElementById("workflow-template");
    var out = document.getElementById("workflow-text");
    if (!form || !source || !out) return;
    var template = source.content ? source.content.textContent : source.textContent;
    var copy = document.getElementById("copy-workflow");
    var download = document.getElementById("download-workflow");
    var status = document.getElementById("workflow-status");
    var capEcho = document.querySelectorAll("[data-cap-echo]");
    var labelEcho = document.querySelectorAll("[data-label-echo]");
    var fields = {
      label: form.elements.label, effort: form.elements.effort, max_usd: form.elements.max_usd,
      test_command: form.elements.test_command
    };

    function values() {
      var model = form.querySelector('input[name="model"]:checked');
      return {
        label: fields.label.value.trim(), model: model ? model.value : "", effort: fields.effort.value,
        max_usd: fields.max_usd.value.trim().replace(/^\$/, ""), test_command: fields.test_command.value.trim(),
        ref: form.dataset.ref || "main"
      };
    }

    function show(name, message) {
      var input = fields[name];
      var error = document.getElementById(name + "-error");
      if (!input || !error) return;
      if (message) {
        input.setAttribute("aria-invalid", "true");
        error.textContent = message;
        error.hidden = false;
      } else {
        input.removeAttribute("aria-invalid");
        error.textContent = "";
        error.hidden = true;
      }
    }

    function update() {
      var v = values();
      var found = problems(v);
      Object.keys(fields).forEach(function (name) { show(name, found[name]); });
      var ok = Object.keys(found).length === 0;
      out.classList.toggle("stale", !ok);
      if (status) status.textContent = ok ? "" : "Fix the field marked above; the file still shows the last values that were valid.";
      if (!ok) return;
      var text = render(template, v);
      out.textContent = text;
      if (download) download.href = "data:text/yaml;charset=utf-8," + encodeURIComponent(text);
      capEcho.forEach(function (el) { el.textContent = "$" + Number(v.max_usd).toFixed(2); });
      labelEcho.forEach(function (el) { el.textContent = v.label; });
    }

    form.addEventListener("input", update);
    form.addEventListener("change", update);
    form.addEventListener("submit", function (event) { event.preventDefault(); update(); });

    if (copy) {
      copy.hidden = false;
      copy.addEventListener("click", function () {
        var text = out.textContent;
        function done(message) { if (status) status.textContent = message; }
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(function () { done("Copied the workflow file."); },
            function () { select(); done("Selected: press Ctrl+C or ⌘C to copy."); });
        } else {
          select();
          done("Selected: press Ctrl+C or ⌘C to copy.");
        }
      });
    }

    function select() {
      var range = document.createRange();
      range.selectNodeContents(out);
      var selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
    }

    update();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wire);
  } else {
    wire();
  }
})(this);
