// Browser port of lantern/support.py: redaction and what the website assistant does with a message.
// tests/test_parity.py runs both on the same messages and requires the same results.
(function (root) {
  "use strict";
  function make(D, E, hours) {
    var R = D.support_rules, help = new E.Index(JSON.parse(JSON.stringify(D.svc.help))), RX = {};
    Object.keys(R.patterns).forEach(function (k) { RX[k] = new RegExp(R.patterns[k], "i"); });
    var RED = R.redact.map(function (p) { return [new RegExp(p[0], "g"), p[1]]; }), DATES = new RegExp(R.dates);
    function redact(text) {
      var found = [];
      RED.forEach(function (p) {
        var clean = (p[1] === "[email]" ? [text] : text.split(DATES)).map(function (x, i) { return i % 2 ? x : x.replace(p[0], p[1]); }).join("");
        if (clean !== text) { found.push(p[1].replace(/[\[\]]/g, "")); text = clean; }
      });
      return [text, found];
    }
    function reply(text, ix) {
      ix = ix || help;
      var r = redact(text), clean = r[0], base = { clean: clean, redacted: r[1] };
      function o(x) { return Object.assign({}, base, x); }
      if (RX.thanks.test(clean)) return o({ kind: "close", text: "Glad that helped. Ask any time." });
      if (RX.inject.test(clean)) return o({ kind: "refused", text: "I can only help with Fernhill Dispatch, from our public help center." });
      if (RX.urgent.test(clean)) return o({ kind: "handoff", priority: "high", reason: "refund, cancellation or complaint", text: "I'm handing this to a person on our billing team, marked urgent. They'll reply by email today." });
      if (RX.human.test(clean)) return o({ kind: "handoff", priority: "normal", reason: "asked for a person", text: "I'll pass this to our support team now. They'll reply by email, usually within " + (hours ? hours() : 4) + " working hours." });
      if (RX.account.test(clean)) return o({ kind: "handoff", priority: "normal", reason: "about their own account, which the assistant can't see", text: "That needs someone who can look at your account. I've passed it to our support team with this conversation." });
      var q = clean + " " + Object.keys(R.words).filter(function (k) { return new RegExp("\\b" + k, "i").test(clean); }).map(function (k) { return R.words[k]; }).join(" ");
      var d = E.decide(ix, q, function () { return true; }, Object.assign({}, D.engine.defaults, R.settings));
      if (d.decision === "answer") { var doc = ix.docs[d.doc]; return o({ kind: "answer", text: d.text, article: doc.id, title: doc.title, chunks: d.chunks, stale: d.stale }); }
      return o({ kind: "handoff", priority: "low", reason: "not in the help center", gap: true, text: "I couldn't find that in our help center, so I've asked the support team. They'll reply by email." });
    }
    return { redact: redact, reply: reply, help: help };
  }
  if (typeof module !== "undefined" && module.exports) module.exports = { make: make };
  else root.LanternSupport = { make: make };
})(this);
