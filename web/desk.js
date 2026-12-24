// Browser port of lantern/sharing.py, routing.py and publishing.py. tests/test_parity.py runs both and requires the same results.
(function (root) {
  "use strict";
  function make(E, redact, supportReply) {
    var cfg = E.cfg, SH = cfg.sharing, RT = cfg.routing, TOPICS = cfg.evidence.topics;
    var DR = {}; Object.keys(cfg.draft).forEach(function (k) { DR[k] = new RegExp(cfg.draft[k], k === "mention" ? "g" : "i"); });
    function has(a, x) { return a.indexOf(x) >= 0; }
    function round2(x) { return Math.round(x * 100) / 100; }

    // ---- sharing.py ----
    function confidential(d) { return !d.discoverable || d.groups.every(function (g) { return has(SH.confidential, g); }); }
    function readers(users, groups) { return Object.keys(users).filter(function (u) { return users[u].groups.some(function (g) { return has(groups, g); }); }); }
    function assess(d, groups) {
      var old = d.groups, added = groups.filter(function (g) { return !has(old, g); }), kept = groups.filter(function (g) { return has(old, g); });
      var wide = function (gs) { return gs.some(function (g) { return has(SH.wide, g); }); };
      if (added.length && confidential(d)) return [kept, added, "confidential page"];
      if (wide(added) && !wide(old)) return [kept, added, "opened to everyone"];
      return [groups.slice(), [], null];
    }
    function pastQuestions(messages) {
      var seen = {}, out = [];
      messages.forEach(function (m) {
        var k = JSON.stringify([m.asker, m.channel || null, m.question]);
        if (seen[k] || m.question === "(not stored)") return;
        seen[k] = 1; out.push([m.asker, m.channel || null, m.question]);
      });
      return out;
    }
    function replay(before, after, messages, st, users, channels) {
      var out = [];
      pastQuestions(messages).forEach(function (q) {
        var r = [before, after].map(function (ix) { var a = E.ask(ix, q[2], q[0], q[1], st, users, channels); return { decision: a.decision, doc: a.doc, visibility: a.visibility }; });
        if (JSON.stringify(r[0]) !== JSON.stringify(r[1])) out.push({ asker: q[0], channel: q[1], question: q[2], before: r[0], after: r[1] });
      });
      return out;
    }
    function withGroups(ix, id, groups) {
      return new E.Index(ix.list().map(function (d) { return d.id === id ? Object.assign({}, d, { groups: groups.slice() }) : d; }), ix.overruled, ix.bothRight);
    }
    function impact(ix, id, groups, messages, st, users, channels) {
      var old = readers(users, ix.docs[id].groups), now = readers(users, groups);
      function all(ch, set) { return channels[ch].members.every(function (m) { return has(set, m); }); }
      return { gain: now.filter(function (u) { return !has(old, u); }), lose: old.filter(function (u) { return !has(now, u); }),
        open_in: Object.keys(channels).filter(function (c) { return all(c, now) && !all(c, old); }),
        closed_in: Object.keys(channels).filter(function (c) { return all(c, old) && !all(c, now); }),
        answers: replay(ix, withGroups(ix, id, groups), messages, st, users, channels) };
    }
    function explain(ix, who, id, users, channels, channel) {
      var d = ix.docs[id], via = d.groups.filter(function (g) { return has(users[who].groups, g); });
      var blockers = channel ? channels[channel].members.filter(function (m) { return !E.canRead(ix, users[m].groups, id); }) : [];
      return { can: via.length > 0, via: via, shared_with: d.groups.slice(), named: d.discoverable, archived: !!d.superseded_by, in_channel: !!channel && !blockers.length, blockers: blockers };
    }
    function trace(ix, question, who, channel, settings, users, channels) {
      var st = Object.assign({}, cfg.defaults, settings), r = E.ask(ix, question, who, channel, settings, users, channels), out = [], seen = {};
      ix.search(question, function () { return true; }, st)[1].forEach(function (h) {
        if (seen[h.doc] || out.length === 6) return;
        seen[h.doc] = 1;
        var d = ix.docs[h.doc], e = explain(ix, who, h.doc, users, channels, channel);
        var what = r.chunks.some(function (c) { return c.split("#")[0] === h.doc; }) ? "used" : d.superseded_by ? "archived" : !e.can ? (e.named ? "not shared" : "hidden") :
          !E.strong(h, st) ? "weak match" : channel && e.blockers.length ? "not for this channel" : "another page matched better";
        out.push({ doc: h.doc, chunk: h.chunk, score: round2(h.score), what: what, blockers: e.blockers });
      });
      return { decision: r.decision, visibility: r.visibility, doc: r.doc, text: r.text || null, pages: out };
    }

    // ---- routing.py ----
    function candidates(ix, question, gaps, users, asker, tried) {
      var near = {}, topic = E.topicOf(new Set(E.tokenize(question))), out = [];
      ix.search(question, function (d) { return ix.docs[d].discoverable && !ix.docs[d].superseded_by; }, cfg.defaults)[1].forEach(function (h) {
        var o = ix.docs[h.doc].owner;
        if (h.matched >= 2 && !near[o]) near[o] = h;
      });
      Object.keys(users).forEach(function (u) {
        if (has(users[u].groups, "contractors")) return;
        var why = [], points = 0, p;
        if (near[u]) { p = round2(3 * Math.min(1, near[u].score / cfg.defaults.answer_threshold)); points += p; why.push({ kind: "owns", doc: near[u].doc, points: p }); }
        var done = gaps.filter(function (g) { return has(["answered", "published"], g.state) && g.answered_by === u; })
          .map(function (g) { return [E.similar(question, g.question), g.id]; }).filter(function (d) { return d[0] >= RT.near; })
          .sort(function (a, b) { return b[0] - a[0] || (a[1] < b[1] ? -1 : 1); });
        if (done.length) { p = round2(2 * Math.min(1, done.reduce(function (s, d) { return s + d[0]; }, 0))); points += p; why.push({ kind: "answered", gap: done[0][1], n: done.length, points: p }); }
        if (topic && TOPICS[topic].owner === u) { points += 2; why.push({ kind: "topic", topic: topic, points: 2 }); }
        var load = gaps.filter(function (g) { return g.owner === u && has(["open", "assigned"], g.state); }).length;
        out.push({ user: u, points: why.length ? round2(points - 0.4 * load) : 0, why: why, load: load,
          out: u === asker ? "asked it" : has(tried || [], u) ? "already had it" : (RT.away[u] || "") >= cfg.now ? "away until " + RT.away[u] : load >= RT.capacity ? "at capacity" : null });
      });
      return out.sort(function (a, b) { return !!a.out - !!b.out || !a.why.length - !b.why.length || b.points - a.points || (a.user < b.user ? -1 : 1); });
    }
    function pick(ix, question, gaps, users, asker, tried) {
      var cs = candidates(ix, question, gaps, users, asker, tried).filter(function (c) { return !c.out; });
      var best = cs.filter(function (c) { return c.why.length; })[0];
      return best ? best.user : RT.admins.filter(function (a) { return cs.some(function (c) { return c.user === a; }); })[0] || null;
    }

    // ---- publishing.py ----
    function tidy(s) {
      s = s.replace(DR.filler, "").trim();
      s = s.slice(0, 1).toUpperCase() + s.slice(1);
      return s.endsWith(".") ? s : s.replace(/!+$/, "") + ".";
    }
    function draft(thread, asker) {
      var used = [], left = [];
      thread.forEach(function (m, i) {
        var text = redact(m.text.replace(DR.mention, ""))[0], fix = DR.correction.test(text);
        text.replace(DR.correction, "").split(/(?<=[.!?])\s+/).map(function (s) { return s.trim(); }).filter(Boolean).forEach(function (s) {
          var why = s.endsWith("?") ? "a question" : DR.chatter.test(s) ? "chatter" : DR.unsure.test(text) ? "a guess" : asker && m.by === asker ? "from the person asking" : null;
          if (why) { left.push({ message: i, sentence: s, why: why }); return; }
          var clean = tidy(s);
          if (fix) {
            var kinds = Object.keys(E.quantities(clean)), terms = E.about(clean);
            used = used.filter(function (u) {
              var n = E.meet(terms, E.about(u.sentence));
              var same = Object.keys(E.quantities(u.sentence)).some(function (k) { return has(kinds, k); }) || n >= 2 || (n && /\d/.test(clean) && /\d/.test(u.sentence));
              if (thread[u.message].by !== m.by || u.message === i || !same) return true;
              left.push({ message: u.message, sentence: u.sentence, why: "corrected later" });
              return false;
            });
          }
          used.push({ message: i, sentence: clean });
        });
      });
      left.sort(function (a, b) { return a.message - b.message; });
      return { text: used.map(function (u) { return u.sentence; }).join(" "), used: used, left_out: left };
    }
    function page(g, text, groups) {
      return { id: "FAQ-" + g.id.slice(2), title: "FAQ: " + g.question, source: "lantern", path: "Lantern / Answered questions", owner: g.owner, groups: groups.slice(),
        discoverable: true, updated: cfg.now, review_by: cfg.review_again, sections: [["Answer", text]] };
    }
    function leaks(ix, text, groups, users) {
      var pub = has(groups, "public"), people = readers(users, groups), out = [];
      function open(d) { return !pub && people.every(function (u) { return E.canRead(ix, users[u].groups, d); }); }
      E.sentences(text).forEach(function (s) {
        var mine = new Set(E.tokenize(s)), values = E.quantities(s), found = {};
        ix.list().forEach(function (d) {
          d.sections.forEach(function (sec) {
            E.sentences(sec[1]).forEach(function (t) {
              var shared = E.meet(mine, new Set(E.tokenize(t))), q = E.quantities(t);
              var figure = E.meet(E.about(s), E.about(t)) >= 2 && Object.keys(values).some(function (k) {
                return values[k].some(function (v) { return (q[k] || []).some(function (y) { return y[0] === v[0]; }); });
              });
              if ((shared >= 4 && shared >= 0.6 * mine.size) || figure) found[d.id] = t;
            });
          });
        });
        var ids = Object.keys(found).sort();
        if (ids.length && !ids.some(open)) out.push({ sentence: s, doc: ids[0], source: found[ids[0]] });
      });
      return out;
    }
    function check(ix, g, text, groups, messages, st, users, channels, help) {
      var asks = g.asks && g.asks.length ? g.asks : [{ asker: g.asker, channel: g.channel, question: g.question }];
      var pub = g.kind === "help center gap";
      groups = pub ? ["public"] : groups;
      var d = page(g, text, groups), id = d.id, answers, changed = [], disputes = [], trial;
      var others = function (x) { return x.list().filter(function (y) { return y.id !== id; }); };
      if (pub) {
        trial = new E.Index(others(help).concat([d]));
        answers = asks.map(function (a) { return { asker: a.asker, question: a.question, found: supportReply(trial, a.question).article === id, readable: true }; });
      } else {
        var base = new E.Index(others(ix), ix.overruled, ix.bothRight);
        trial = new E.Index(others(ix).concat([d]), ix.overruled, ix.bothRight);
        answers = asks.map(function (a) {
          var mine = users[a.asker].groups, r = E.decide(trial, a.question, function (x) { return x === id || E.canRead(trial, mine, x); }, st);
          return { asker: a.asker, question: a.question, found: r.doc === id && r.decision === "answer", readable: E.canRead(trial, mine, id) };
        });
        var meant = g.kind === "answer not helpful" ? asks.map(function (a) { return a.question; }) : [];
        changed = replay(base, trial, messages, st, users, channels).filter(function (c) { return c.before.decision === "answer" && c.before.doc !== c.after.doc && !has(meant, c.question); });
        disputes = trial.conflicts().filter(function (c) { return c.keep.doc === id || c.drop.doc === id; });
      }
      var found = leaks(ix, text, groups, users), blockers = [], warnings = [];
      if (found.length) blockers.push("leak");
      if (!answers.some(function (a) { return a.found; })) blockers.push("not found");
      if (changed.length) blockers.push("takes over");
      if (disputes.some(function (c) { return c.settled && c.drop.doc === id; })) blockers.push("contradicts");
      if (answers.some(function (a) { return a.found && !a.readable; })) warnings.push("some can't read it");
      if (answers.some(function (a) { return !a.found; }) && !has(blockers, "not found")) warnings.push("some not answered");
      if (disputes.length && !has(blockers, "contradicts")) warnings.push("disagrees");
      return { answers: answers, changed: changed, conflicts: disputes, leaks: found, blockers: blockers, warnings: warnings };
    }
    // ---- corrections.py ----
    function told(m) { return m.corrected && m.corrected.length ? m.corrected[m.corrected.length - 1] : m; }
    function restsOn(t, id) { return (t.chunks || []).some(function (c) { return c.split("#")[0] === id; }); }
    function states(text, claim, other) {
      var said = E.quantities(text || ""), lost = E.quantities(claim.sentence), kept = E.quantities(other.sentence);
      function gives(q, k, v) { return (q[k] || []).some(function (y) { return y[0] === v; }); }
      return Object.keys(lost).some(function (k) { return (said[k] || []).some(function (v) { return gives(lost, k, v[0]) && !gives(kept, k, v[0]); }); });
    }
    function toPeople(rows, doc, ix, users, channels) {
      var out = {};
      rows.forEach(function (r) {
        if (!users[r.asker]) return;
        var reads = doc === null || E.canRead(ix, users[r.asker].groups, doc);
        var all = doc === null || (r.channel && channels[r.channel].members.every(function (m) { return E.canRead(ix, users[m].groups, doc); }));
        var where = r.channel && r.open && all ? r.channel : null, k = r.asker + "|" + (where || "");
        var p = out[k] = out[k] || { asker: r.asker, channel: where, reads: reads, ids: [] };
        p.ids.push(r.id); p.question = r.question;
      });
      return Object.keys(out).map(function (k) { return out[k]; });
    }
    function corrections(ix, messages, gaps, rulings, users, channels) {
      var answers = messages.filter(function (m) { return m.decision === "answer"; }), out = [];
      function row(m) { return { id: m.id, asker: m.asker, channel: m.channel || null, open: m.visibility === "channel", question: m.question }; }
      Object.keys(rulings).sort().forEach(function (id) {
        var r = rulings[id], win = r.keep, lose = r.drop, page = ix.docs[win.doc];
        if (r.both || !page || !page.sections.some(function (s) { return s[1].indexOf(win.sentence) >= 0; })) return;
        var rows = answers.filter(function (m) { return restsOn(told(m), lose.doc) && states(told(m).text, lose, win); }).map(row);
        if (rows.length) out.push({ id: id, kind: "ruling", doc: win.doc, chunk: win.chunk, was: lose.value, now: win.value, sentence: win.sentence, old_doc: lose.doc, people: toPeople(rows, win.doc, ix, users, channels) });
      });
      gaps.slice().sort(function (a, b) { return a.id < b.id ? -1 : 1; }).forEach(function (g) {
        if (g.kind === "help center gap") return;
        var id = "FAQ-" + g.id.slice(2), page = ix.docs[id] || null, now = page ? page.sections[0][1] : null;
        function wrong(t) {
          var said = t.basis || t.text; if (said === undefined) said = null;
          return now === null ? said !== null : said === null || E.sentences(said).some(function (s) { return now.indexOf(s) < 0; });
        }
        var rows = answers.filter(function (m) { return restsOn(told(m), id) && wrong(told(m)); }).map(row);
        if (now === null) (g.told || []).forEach(function (t) { rows.push({ id: g.id + ":" + t.user, asker: t.user, channel: null, open: false, question: g.question }); });
        if (rows.length) out.push({ id: g.id, kind: "answer", doc: page ? id : null, chunk: id + "#1", was: null, now: now, sentence: now, old_doc: id, people: toPeople(rows, page ? id : null, ix, users, channels) });
      });
      return out;
    }
    function correction(c, p, title, ask) {
      var lead = p.question === "(not stored)" ? "Correction: " : "Correction to “" + p.question + "”\n";
      function cap(x) { return x.slice(0, 1).toUpperCase() + x.slice(1); }
      if (c.now === null) return lead + "The answer you got has been withdrawn. " + ask + " can tell you more.";
      if (!p.reads) return lead + (c.was === null ? "The answer you got" : cap(c.was)) + " is no longer right. Ask " + ask + ".";
      if (c.kind === "ruling") return lead + cap(c.now) + ", not " + c.was + ".\n" + c.sentence + "\nSource: " + title;
      return lead + c.now;
    }
    return { corrections: corrections, correction: correction, told: told, confidential: confidential, readers: readers, assess: assess, impact: impact, explain: explain, trace: trace, candidates: candidates, pick: pick, draft: draft, page: page, check: check };
  }
  if (typeof module !== "undefined" && module.exports) module.exports = { make: make };
  else root.LanternDesk = { make: make };
})(this);
