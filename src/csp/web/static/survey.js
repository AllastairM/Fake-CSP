/* Survey branching on the respondent page (V2 Phase 6). Mirrors services/survey_logic.path: questions off the
   respondent's route are hidden and not required. Without this script every question shows and the server drops
   answers to skipped questions, so the page works either way. No inline script: loaded from /static (CSP). */
(function () {
  "use strict";
  var form = document.querySelector("[data-survey-form]");
  if (!form) { return; }
  var blocks = Array.prototype.slice.call(form.querySelectorAll(".survey-q"));
  if (!blocks.length) { return; }
  var notes = form.querySelectorAll(".survey-nojs");
  for (var n = 0; n < notes.length; n++) { notes[n].hidden = true; }

  function answer(block) {
    var kind = block.getAttribute("data-kind");
    var inputs = block.querySelectorAll("input, textarea");
    if (kind === "multiple") {
      var out = [];
      for (var i = 0; i < inputs.length; i++) { if (inputs[i].checked) { out.push(inputs[i].value); } }
      return out.length ? out : null;
    }
    if (kind === "text") { return inputs[0] && inputs[0].value.trim() ? inputs[0].value : null; }
    for (var j = 0; j < inputs.length; j++) {
      if (inputs[j].checked) { return kind === "rating" ? parseInt(inputs[j].value, 10) : inputs[j].value; }
    }
    return null;
  }

  function matches(kind, rule, a) {
    if (a === null) { return false; }
    if (kind === "rating") {
      return rule.op === "lte" ? a <= rule.value : rule.op === "gte" ? a >= rule.value : rule.op === "eq" && a === rule.value;
    }
    if (kind === "single") { return rule.op === "is" ? a === rule.value : rule.op === "is_not" && a !== rule.value; }
    if (kind === "multiple") {
      var has = a.indexOf(rule.value) >= 0;
      return rule.op === "includes" ? has : rule.op === "excludes" && !has;
    }
    return false;
  }

  function route() {
    var index = {};
    blocks.forEach(function (b, i) { index[b.getAttribute("data-key")] = i; });
    var shown = {};
    var key = blocks[0].getAttribute("data-key");
    while (key && key !== "end" && index.hasOwnProperty(key) && !shown[key]) {
      shown[key] = true;
      var i = index[key], b = blocks[i], kind = b.getAttribute("data-kind"), a = answer(b);
      var rules = [];
      try { rules = JSON.parse(b.getAttribute("data-rules") || "[]"); } catch (e) { rules = []; }
      var next = i + 1 < blocks.length ? blocks[i + 1].getAttribute("data-key") : "end";
      for (var r = 0; r < rules.length; r++) { if (matches(kind, rules[r], a)) { next = rules[r].goto; break; } }
      key = next;
    }
    blocks.forEach(function (b) {
      var on = !!shown[b.getAttribute("data-key")];
      b.hidden = !on;
      var req = b.getAttribute("data-required") === "1";
      var fields = b.querySelectorAll("input[type=radio], textarea");
      for (var f = 0; f < fields.length; f++) { fields[f].required = on && req; }
    });
  }

  form.addEventListener("change", route);
  form.addEventListener("input", route);
  route();
})();
