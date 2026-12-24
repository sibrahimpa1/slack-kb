// Browser port of lantern/engine.py. tests/test_parity.py runs this with node
// on the same questions and requires the same decisions as the Python engine.
(function (root) {
  "use strict";
  function make(cfg) {
    var STOP = new Set(cfg.stop), SYN = cfg.synonyms, K1 = 1.5, B = 0.75;

    function stem(t) {
      if (t.length > 4 && t.endsWith("ies")) return t.slice(0, -3) + "y";
      if (t.length > 3 && t.endsWith("s") && !t.endsWith("ss")) return t.slice(0, -1);
      return t;
    }
    function tokenize(text) {
      var out = [];
      text.toLowerCase().replace(/[^a-z0-9]+/g, " ").split(" ").forEach(function (t) {
        if (!t) return;
        if (Object.prototype.hasOwnProperty.call(SYN, t)) t = SYN[t];
        if (STOP.has(t) || (t.length < 2 && !/^[0-9]$/.test(t))) return;
        out.push(stem(t));
      });
      return out;
    }
    function chunksOf(docs, overruled) {
      var out = [];
      docs.forEach(function (d) {
        d.sections.forEach(function (s, i) {
          var text = s[1];
          ((overruled || {})[d.id] || []).forEach(function (x) { text = text.split(x).join("").split(/\s+/).filter(Boolean).join(" "); });
          if (text) out.push({ id: d.id + "#" + (i + 1), doc: d.id, heading: s[0], text: text, search: d.title + " " + s[0] + " " + text });
        });
      });
      return out;
    }
    function Index(docs, overruled, bothRight) {
      this.overruled = overruled || {};
      this.bothRight = bothRight || [];
      this.docs = {};
      this.order = [];
      var self = this;
      docs.forEach(function (d) { self.docs[d.id] = d; self.order.push(d.id); });
      this.build();
    }
    Index.prototype.add = function (doc) {
      if (!this.docs[doc.id]) this.order.push(doc.id);
      this.docs[doc.id] = doc;
      this.build();
    };
    Index.prototype.build = function () {
      var self = this;
      this.chunks = chunksOf(this.order.map(function (id) { return self.docs[id]; }), this.overruled);
      this.tf = [];
      this._conflicts = null;
      var df = {};
      this.chunks.forEach(function (c) {
        var toks = tokenize(c.search), counts = {};
        toks.forEach(function (t) { counts[t] = (counts[t] || 0) + 1; });
        self.tf.push([counts, toks.length]);
        Object.keys(counts).forEach(function (t) { df[t] = (df[t] || 0) + 1; });
      });
      var n = this.chunks.length, tot = 0;
      this.tf.forEach(function (x) { tot += x[1]; });
      this.avgdl = tot / n;
      this.idf = {};
      Object.keys(df).forEach(function (t) { self.idf[t] = Math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)); });
    };
    Index.prototype.remove = function (id) {
      delete this.docs[id];
      this.order = this.order.filter(function (x) { return x !== id; });
      this.build();
    };
    Index.prototype.list = function () { var self = this; return this.order.map(function (id) { return self.docs[id]; }); };
    Index.prototype.conflicts = function () {
      if (!this._conflicts) this._conflicts = conflicts(this.list(), this.overruled, this.bothRight);
      return this._conflicts;
    };
    Index.prototype.score = function (q, i) {
      var counts = this.tf[i][0], dl = this.tf[i][1], s = 0;
      for (var k = 0; k < q.length; k++) {
        var f = counts[q[k]] || 0;
        if (f) s += this.idf[q[k]] * f * (K1 + 1) / (f + K1 * (1 - B + B * dl / this.avgdl));
      }
      return s;
    };
    Index.prototype.search = function (question, ok, st) {
      var q = Array.from(new Set(tokenize(question))).sort(), hits = [], self = this;
      this.chunks.forEach(function (c, i) {
        if (!ok(c.doc)) return;
        var s = self.score(q, i);
        if (s <= 0) return;
        if (self.docs[c.doc].superseded_by) s *= st.superseded_weight;
        var matched = q.filter(function (t) { return self.tf[i][0][t]; }).length;
        hits.push({ chunk: c.id, doc: c.doc, score: Math.round(s * 1e6) / 1e6, matched: matched });
      });
      hits.sort(function (a, b) { return b.score - a.score || (a.chunk < b.chunk ? -1 : a.chunk > b.chunk ? 1 : 0); });
      return [q, hits];
    };

    function canRead(ix, groups, docId) {
      var g = ix.docs[docId].groups;
      return groups.some(function (x) { return g.indexOf(x) >= 0; });
    }
    function visibleToAll(ix, members, docId, users) {
      return members.every(function (m) { return canRead(ix, users[m].groups, docId); });
    }
    function strong(h, st) { return h.score >= st.answer_threshold && h.matched >= st.min_terms; }
    function sentences(text) { return text.split(/(?<=\.)\s+/).map(function (s) { return s.trim(); }).filter(Boolean); }
    function extract(chunk, q) {
      var sents = sentences(chunk.text);
      var scored = sents.map(function (s, i) {
        var st = new Set(tokenize(s));
        return [-q.filter(function (t) { return st.has(t); }).length, i];
      });
      scored.sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; });
      var keep = [scored[0][0] < 0 ? scored[0][1] : 0];
      if (scored.length > 1 && scored[1][0] <= -2) keep.push(scored[1][1]);
      keep.sort(function (a, b) { return a - b; });
      return keep.map(function (i) { return sents[i]; }).join(" ");
    }
    // Port of lantern/evidence.py: pages that disagree, and which one counts.
    var EV = cfg.evidence || { words: [], minutes: {}, scopes: [], generic: [], topics: {} };
    var SCOPES = new Set(EV.scopes), GENERIC = new Set(EV.generic);
    var MONEY = /\bEUR\s?([\d,]*\d)(?:\s+(?:per|a|each)\s+(\w+))?/g, PERCENT = /\b(\d+)\s?(?:%|percent\b)/g, CLOCK = /\b(\d\d):(\d\d)\b/g;
    var COUNT = new RegExp("\\b(\\d+|" + (EV.words.join("|") || "$^") + ")(?:st|nd|rd|th)?\\s+(?:(working|approving)\\s+)?(minute|hour|day|week|month|year|review)s?\\b", "gi");
    function each(rx, s, fn) { var m; rx.lastIndex = 0; while ((m = rx.exec(s))) fn(m); }
    function quantities(s) {
      var out = {};
      function add(k, v, w) { (out[k] = out[k] || []).push([v, w]); }
      each(MONEY, s, function (m) { add("EUR" + (m[2] ? "/" + m[2].toLowerCase() : ""), parseFloat(m[1].replace(/,/g, "")), "EUR " + m[1]); });
      each(PERCENT, s, function (m) { add("%", parseFloat(m[1]), m[1] + "%"); });
      each(CLOCK, s, function (m) { add("clock", +m[1] * 60 + +m[2], m[0]); });
      each(COUNT, s, function (m) {
        var raw = m[1].toLowerCase(), how = (m[2] || "").toLowerCase(), unit = m[3].toLowerCase();
        var n = EV.words.indexOf(raw) >= 0 ? EV.words.indexOf(raw) : parseFloat(raw);
        if (unit === "review") add("reviews", n, m[0]);
        else if (how === "working") add("working " + unit, n, m[0]);
        else add("time", n * EV.minutes[unit], m[0]);
      });
      return out;
    }
    function about(s) { return new Set(tokenize(s).filter(function (t) { return !GENERIC.has(t) && !/^\d/.test(t); })); }
    function meet(a, b) { var n = 0; a.forEach(function (t) { if (b.has(t)) n++; }); return n; }
    function claims(docs, overruled) {
      var out = [];
      docs.forEach(function (d) {
        if (d.superseded_by) return;
        d.sections.forEach(function (sec, i) {
          sentences(sec[1]).forEach(function (s) {
            if ((overruled[d.id] || []).indexOf(s) >= 0) return;
            var terms = about(s), q = quantities(s), scope = new Set(Array.from(terms).filter(function (t) { return SCOPES.has(t); }));
            Object.keys(q).sort().forEach(function (k) {
              out.push({ doc: d.id, chunk: d.id + "#" + (i + 1), sentence: s, kind: k, values: q[k], terms: terms, scope: scope,
                contractors: (d.title + " " + sec[0] + " " + s).toLowerCase().indexOf("contractor") >= 0 && s.toLowerCase().indexOf("employee") < 0 });
            });
          });
        });
      });
      return out;
    }
    function disagree(a, b) {
      if (a.kind !== b.kind || a.contractors !== b.contractors) return false;
      if (a.scope.size && b.scope.size && !meet(a.scope, b.scope)) return false;
      var n = meet(a.terms, b.terms);
      if (n < EV.min_shared || n < EV.min_overlap * Math.min(a.terms.size, b.terms.size)) return false;
      return !a.values.some(function (x) { return b.values.some(function (y) { return Math.abs(x[0] - y[0]) <= EV.same * Math.max(x[0], y[0]); }); });
    }
    function topicOf(terms) {
      var best = null, most = 0;
      EV.topic_order.forEach(function (k) {
        var n = meet(new Set(tokenize(EV.topics[k].words)), terms);
        if (n > most) { best = k; most = n; }
      });
      return best;
    }
    function settle(a, b, docs, topic) {
      var da = docs[a.doc], db = docs[b.doc], boss = topic ? EV.topics[topic].owner : null;
      if ((da.owner === boss) !== (db.owner === boss)) return da.owner === boss ? [a, b, "owner", true] : [b, a, "owner", true];
      var fa = da.review_by >= cfg.now, fb = db.review_by >= cfg.now;
      if (fa !== fb) return fa ? [a, b, "in date", true] : [b, a, "in date", true];
      var newer = da.updated > db.updated || (da.updated === db.updated && a.chunk >= b.chunk);
      return newer ? [a, b, "newer", false] : [b, a, "newer", false];
    }
    function side(c) { return { doc: c.doc, chunk: c.chunk, sentence: c.sentence, value: c.values.map(function (v) { return v[1]; }).join(" or ") }; }
    function conflicts(docs, overruled, bothRight) {
      var byId = {}, cs = claims(docs, overruled || {}), out = {};
      docs.forEach(function (d) { byId[d.id] = d; });
      cs.forEach(function (x, i) {
        cs.slice(i + 1).forEach(function (y) {
          if (x.doc === y.doc) return;
          var a = x.chunk <= y.chunk ? x : y, b = a === x ? y : x;
          if (!disagree(a, b)) return;
          var id = (a.chunk + "~" + b.chunk + "~" + a.kind).replace(/#/g, ".").replace(/\//g, "-").replace(/ /g, "-");
          if (out[id] || bothRight.indexOf(id) >= 0) return;
          var topic = topicOf(new Set(Array.from(a.terms).concat(Array.from(b.terms)))), s = settle(a, b, byId, topic);
          out[id] = { id: id, kind: a.kind, topic: topic, keep: side(s[0]), drop: side(s[1]), rule: s[2], settled: s[3],
            decider: topic ? EV.topics[topic].owner : byId[s[0].doc].owner };
        });
      });
      return Object.keys(out).sort().map(function (k) { return out[k]; });
    }
    function disputed(ix, chunk, text, canSee) {
      var found = null;
      ix.conflicts().some(function (c) {
        return [[c.keep, c.drop], [c.drop, c.keep]].some(function (p) {
          if (p[0].chunk === chunk && text.indexOf(p[0].sentence) >= 0 && canSee(p[1].doc)) { found = c; return true; }
          return false;
        });
      });
      return found;
    }
    function confidence(r, hit, st) {
      var why = [];
      if (r.conflict) why.push(r.conflict.settled ? "settled conflict" : "open conflict");
      if (r.stale) why.push("past review");
      if (hit.score < st.answer_threshold * 1.25) why.push("weak match");
      return [why.indexOf("open conflict") >= 0 ? "low" : why.length ? "medium" : "high", why];
    }
    function decide(ix, question, canSee, settings) {
      var st = Object.assign({}, cfg.defaults, settings || {});
      var r = ix.search(question, canSee, st), q = r[0], hits = r[1];
      var byId = {};
      ix.chunks.forEach(function (c) { byId[c.id] = c; });
      var top = hits.filter(function (h) { return !ix.docs[h.doc].superseded_by; });
      var best = top[0] || null;
      if (best && strong(best, st)) {
        var text = extract(byId[best.chunk], q), retrieved = hits.slice(0, st.top_k).map(function (h) { return h.chunk; });
        var c = disputed(ix, best.chunk, text, canSee), conflict = null, use = best.chunk, avoid = null;
        if (c) {
          var here = c.settled || c.keep.chunk === use ? c.keep : c.drop, there = here === c.keep ? c.drop : c.keep;
          if (here.chunk !== use) {
            use = here.chunk; text = extract(byId[use], q);
            if (text.indexOf(here.sentence) < 0) text = here.sentence;
            retrieved = [use].concat(retrieved.filter(function (r) { return r !== use; }).slice(0, st.top_k - 1));
          }
          avoid = there.doc;
          conflict = { id: c.id, settled: c.settled, rule: c.rule, decider: c.decider, value: here.value, other: there.doc, other_chunk: there.chunk, other_value: there.value };
        }
        var docId = use.split("#")[0], doc = ix.docs[docId], cites = [use];
        for (var k = 1; k < Math.min(top.length, st.top_k); k++) {
          var h = top[k];
          if ([docId, best.doc, avoid].indexOf(h.doc) < 0 && strong(h, st) && h.score >= best.score * 0.8) { cites.push(h.chunk); break; }
        }
        var older = Array.from(new Set(hits.filter(function (h) { return ix.docs[h.doc].superseded_by === docId; }).map(function (h) { return h.doc; }))).sort();
        var out = { decision: "answer", doc: docId, chunks: cites, terms: q, text: text,
          stale: doc.review_by < cfg.now, superseded_seen: older, owner: doc.owner, retrieved: retrieved, conflict: conflict };
        var sure = confidence(out, best, st);
        out.confidence = sure[0]; out.why = sure[1];
        return out;
      }
      var hidden = ix.search(question, function (d) { return !canSee(d); }, st)[1].filter(function (h) {
        return strong(h, st) && !ix.docs[h.doc].superseded_by;
      });
      var route = best ? best.doc : null;
      if (hidden.length && st.hint_restricted && ix.docs[hidden[0].doc].discoverable) {
        var d = ix.docs[hidden[0].doc];
        return { decision: "restricted", doc: d.id, owner: d.owner, terms: q, chunks: [], retrieved: [] };
      }
      return { decision: "unknown", doc: null, owner: route ? ix.docs[route].owner : "ruth", near: route, terms: q,
        chunks: [], retrieved: hits.slice(0, st.top_k).map(function (h) { return h.chunk; }) };
    }
    function ask(ix, question, asker, channel, settings, users, channels) {
      var mine = users[asker].groups;
      var personal = decide(ix, question, function (d) { return canRead(ix, mine, d); }, settings);
      if (personal.decision === "unknown" && personal.owner === asker) personal.owner = asker === "ruth" ? "leo" : "ruth";
      if (!channel) return Object.assign(personal, { visibility: "dm" });
      var members = channels[channel].members;
      var pub = decide(ix, question, function (d) { return visibleToAll(ix, members, d, users); }, settings);
      if (pub.decision === "answer") return Object.assign(pub, { visibility: "channel" });
      if (personal.decision === "answer") return Object.assign(personal, { visibility: "ephemeral" });
      if (personal.decision === "restricted") return Object.assign(personal, { visibility: "ephemeral" });
      return Object.assign(personal, { visibility: "channel" });
    }
    // Port of lantern/insights.py similar(): does a new question join an open gap?
    var INS = cfg.insights || { merge_at: 0.5, min_shared: 2, weak: [] }, WEAK = new Set(INS.weak);
    function similar(a, b) {
      var ta = new Set(tokenize(a)), tb = new Set(tokenize(b)), shared = [], union = new Set();
      ta.forEach(function (t) { union.add(t); if (tb.has(t)) shared.push(t); });
      tb.forEach(function (t) { union.add(t); });
      if (shared.length < INS.min_shared || !shared.some(function (t) { return !WEAK.has(t); })) return 0;
      var w = function (ts) { var s = 0; ts.forEach(function (t) { s += WEAK.has(t) ? 0.5 : 1; }); return s; };
      return Math.round(w(shared) / w(union) * 1000) / 1000;
    }
    return { cfg: cfg, sentences: sentences, strong: strong, quantities: quantities, about: about, meet: meet, topicOf: topicOf, tokenize: tokenize, Index: Index, decide: decide, ask: ask, canRead: canRead, similar: similar, mergeAt: INS.merge_at };
  }

  if (typeof module !== "undefined" && module.exports) module.exports = { make: make };
  else root.LanternEngine = { make: make };
})(this);
