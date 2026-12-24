/* The demo app. Decisions come from engine.js, desk.js and support.js, the ports of the Python rules; this file keeps the
   state of this browser tab and draws it. Every string that isn't markup goes through esc(). */
(function () {
  "use strict";
  var D = window.LANTERN, SV = D.svc, U = D.users, CH = D.channels, G = D.groups, NOW = D.now;
  var E = window.LanternEngine.make(D.engine), SUP = window.LanternSupport.make(D, E, function () { return S.service.reply_target_hours; });
  var K = window.LanternDesk.make(E, SUP.redact, function (ix, t) { return SUP.reply(t, ix); });
  var STAFF = {}; Object.keys(U).forEach(function (u) { if (u !== "sam") STAFF[u] = U[u]; });
  var TOPICS = D.engine.evidence.topics, copy = function (x) { return JSON.parse(JSON.stringify(x)); };

  var S = {
    as: "ruth", docs: copy(D.docs), msgs: D.messages.map(function (m, i) { return Object.assign(copy(m), { t: clock(i) }); }),
    gaps: copy(D.gaps), reviews: copy(D.reviews), held: {}, rulings: {}, published: [], audit: [],
    chats: copy(SV.conversations), tickets: copy(SV.tickets), service: copy(SV.settings),
    answer: Object.assign({}, D.engine.defaults), jobs: copy(SV.jobs),
  };
  D.held.forEach(function (h) { S.held[h.doc] = copy(h); });
  var V = { pane: null, edit: {}, trace: { person: "maya", channel: "", q: "What is the salary band for an engineer L3?" }, why: {}, tryGroups: {}, filter: "", last: null };
  var ix, helpIx, undo = null;

  // ---------- small helpers ----------
  function clock(i) { var m = 9 * 60 + 4 + i * 7; return String(Math.floor(m / 60)).padStart(2, "0") + ":" + String(m % 60).padStart(2, "0"); }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function has(a, x) { return a.indexOf(x) >= 0; }
  function name(u) { return (U[u] || SV.users[u] || { name: String(u).indexOf("visitor:") === 0 ? "Website visitor" : u === "system" ? "Lantern" : u }).name; }
  function first(u) { return name(u).split(" ")[0]; }
  function role(u) { return (SV.users[u] || {}).role || "Employee"; }
  function can(perm) { return has(SV.perms[perm] || [], role(S.as)); }
  function admin() { return can("gap.manage"); }
  function mine() { return (STAFF[S.as] || { groups: [] }).groups; }
  function reads(id) { return !!ix.docs[id] && E.canRead(ix, mine(), id); }
  function knows(id) { var d = ix.docs[id]; return !!d && (d.discoverable || d.owner === S.as || reads(id)); }
  function title(id) { var d = ix.docs[id] || helpIx.docs[id]; return d ? d.title : id; }
  function source(d) { return (D.sources[d.source] || { name: "Lantern" }).name; }
  function groups(gs) { return gs.length ? list(gs.map(function (g) { return g === "public" ? "Customers" : G[g]; })) : "Nobody"; }
  function list(xs) { return xs.length < 2 ? xs.join("") : xs.slice(0, -1).join(", ") + " and " + xs[xs.length - 1]; }
  function n(k, one, many) { return k + " " + (k === 1 ? one : many || one + "s"); }
  function cap(s) { return s.charAt(0).toUpperCase() + s.slice(1); }
  function date(iso) { var p = String(iso).slice(0, 10).split("-"); return +p[2] + " " + "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ")[+p[1] - 1] + (p[0] === NOW.slice(0, 4) ? "" : " " + p[0]); }
  function av(u) { return '<span class="av" aria-hidden="true">' + esc(name(u).split(" ").map(function (p) { return p[0]; }).join("").slice(0, 2)) + "</span>"; }
  var LAMP = '<span class="av lamp" aria-hidden="true"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M9 4h6M8 7h8l1.5 10h-11zM8 20h8M12 11v3"/></svg></span>';
  function btn(label, act, o) { o = o || {}; return '<button type="button" class="' + (o.cls || "btn") + '" data-act="' + act + '"' + Object.keys(o.data || {}).map(function (k) { return " data-" + k + '="' + esc(o.data[k]) + '"'; }).join("") + (o.off ? " disabled" : "") + (o.pressed == null ? "" : ' aria-pressed="' + o.pressed + '"') + ">" + esc(label) + "</button>"; }
  function table(head, rows, cls) {
    return '<div class="scroll" tabindex="0" role="region" aria-label="Table"><table class="' + (cls || "") + '"><thead><tr>' + head.map(function (h) { return '<th scope="col">' + esc(h) + "</th>"; }).join("") + "</tr></thead><tbody>" +
      rows.map(function (r) { return "<tr>" + r.map(function (c) { return "<td>" + c + "</td>"; }).join("") + "</tr>"; }).join("") + "</tbody></table></div>";
  }
  function status(kind, text) { return '<span class="st ' + kind + '">' + esc(text) + "</span>"; }
  function empty(t) { return '<p class="empty">' + esc(t) + "</p>"; }
  function options(pairs, sel) { return pairs.map(function (p) { return '<option value="' + esc(p[0]) + '"' + (p[0] === sel ? " selected" : "") + ">" + esc(p[1]) + "</option>"; }).join(""); }

  // ---------- state ----------
  function rebuild() {
    var over = {}, both = [];
    Object.keys(S.rulings).forEach(function (k) { var r = S.rulings[k]; if (r.both) both.push(k); else (over[r.drop.doc] = over[r.drop.doc] || []).push(r.drop.sentence); });
    ix = new E.Index(S.docs, over, both);
    helpIx = new E.Index(copy(SV.help).concat(S.published));
  }
  function change(text, fn) {  // one undoable change
    var before = copy(S);
    fn();
    rebuild();
    undo = before;
    toast(text, true);
    render();
  }
  function log(action, target, detail) { S.audit.unshift({ actor: S.as, role: role(S.as), action: action, target: target, detail: detail || {} }); }
  function toast(text, canUndo) {
    var t = document.getElementById("toast");
    t.innerHTML = "<span>" + esc(text) + "</span>" + (canUndo ? btn("Undo", "undo", { cls: "link" }) : "");
    t.className = "on";
    clearTimeout(toast.timer);
    toast.timer = setTimeout(function () { t.className = ""; }, canUndo ? 8000 : 4000);
  }
  function addReview(doc, reason) {
    var r = S.reviews.filter(function (x) { return x.doc === doc && x.state === "open"; })[0];
    if (r) { if (r.reason.indexOf(reason) < 0) r.reason += "; " + reason; return; }
    S.reviews.push({ id: "R-" + String(S.reviews.length + 1).padStart(2, "0"), doc: doc, owner: ix.docs[doc].owner, reason: reason, state: "open" });
  }
  function addGap(q, asker, channel, owner, kind) {
    var pub = kind === "help center gap", best = null, top = 0;
    S.gaps.forEach(function (g) {
      if (!openGap(g) || (g.kind === "help center gap") !== pub) return;
      var s = Math.max.apply(null, g.asks.map(function (a) { return E.similar(q, a.question); }));
      if (s >= E.mergeAt && s > top) { best = g; top = s; }
    });
    if (best) { best.asks.push({ asker: asker, channel: channel, question: q, kind: kind }); return [best, true]; }
    var g = { id: "G-" + String(S.gaps.length + 1).padStart(2, "0"), question: q, asker: asker, channel: channel, owner: owner, state: "open", kind: kind,
      history: [["open", asker]], asks: [{ asker: asker, channel: channel, question: q, kind: kind }], due: pub ? null : "2026-11-25" };
    S.gaps.push(g);
    return [g, false];
  }
  function openGap(g) { return has(["open", "assigned", "answered"], g.state); }
  function people(g) { var s = {}; g.asks.forEach(function (a) { s[a.asker] = 1; }); return Object.keys(s); }
  function myGaps() { return S.gaps.filter(function (g) { return admin() || g.owner === S.as; }); }
  function waiting() { return myGaps().filter(function (g) { return openGap(g) && g.owner === S.as; }).length; }
  function mayShare(id) { return ix.docs[id].owner === S.as || (admin() && reads(id)); }
  function heldForMe() { return Object.keys(S.held).filter(function (d) { return S.held[d].state === "waiting" && mayShare(d); }); }
  function conflicts() { return ix.conflicts().filter(function (c) { return reads(c.keep.doc) && reads(c.drop.doc); }); }
  function maySettle(c) { return c.decider === S.as || admin(); }
  function health(id) {
    var who = {}, answers = [];
    S.msgs.forEach(function (m) {
      if (!(m.chunks || []).some(function (c) { return c.split("#")[0] === id; })) return;
      answers.push(m);
      m.feedback.forEach(function (f) { who[f[0]] = who[f[0]] || f[1] !== "helpful"; });
    });
    var all = Object.keys(who).length, bad = Object.keys(who).filter(function (u) { return who[u]; }).length;
    return { answers: answers, all: all, bad: bad, flagged: all >= S.service.health_min_feedback && bad / all >= D.engine.insights.health.bad_share };
  }
  function pageIssues(d) { return S.reviews.some(function (r) { return r.doc === d.id && r.state === "open"; }); }
  function pagesTodo() {
    return conflicts().filter(maySettle).length + S.reviews.filter(function (r) { return r.state === "open" && r.owner === S.as; }).length;
  }

  function ask(q, channel) {
    var r = E.ask(ix, q, S.as, channel, S.answer, STAFF, CH);
    var m = Object.assign({ id: "M-" + String(S.msgs.length + 1).padStart(3, "0"), asker: S.as, channel: channel, question: q, feedback: [], t: "Now" }, r);
    if (r.decision === "unknown") {
      m.owner = K.pick(ix, q, S.gaps, STAFF, S.as, []) || r.owner;
      var g = addGap(q, S.as, channel, m.owner, "no answer");
      m.gap = g[0].id; m.gap_merged = g[1];
    }
    S.msgs.push(m);
    log("question", m.id, { decision: m.decision });
  }

  // ---------- routes ----------
  var OPS = { jobs: "jobs", sources: "sources", integrations: "integrations", audit: "audit", roles: "roles", webhooks: "webhooks", api: "keys", settings: "service", logs: "logs" };
  function route() {
    var h = decodeURIComponent(location.hash.slice(1)), p = h.split("/"), to = null, home = Object.keys(CH).filter(function (c) { return has(CH[c].members, S.as); })[0];
    if (!h) to = home ? "c/" + (has(CH["ask-people-ops"].members, S.as) ? "ask-people-ops" : home) : S.as === "ivy" ? "settings/audit" : "support";
    else if (p[0] === "gaps" || p[0] === "demand") to = "questions";
    else if (p[0] === "gap") to = "questions/" + p[1];
    else if (p[0] === "doc") to = "pages/" + p[1] + (p[2] ? "/" + p[2] : "");
    else if (p[0] === "sources" || p[0] === "audit") to = "settings/" + p[0];
    else if (p[0] === "evals") to = "settings/quality";
    else if (p[0] === "ops") to = "settings/" + (OPS[p[1]] || "jobs");
    else if (p[0] === "tickets") {
      var t = S.tickets.filter(function (x) { return String(x.id) === p[1] || x.session === p[1]; })[0];
      to = "support" + (t ? "/" + t.session : "");
    } else if (!has(["c", "dm", "questions", "pages", "access", "support", "settings"], p[0]) || (p[0] === "c" && !CH[p[1]])) to = "dm";
    if (to !== null) { history.replaceState(null, "", "#" + to); p = to.split("/"); }
    return p;
  }

  // ---------- shell ----------
  function nav(p) {
    function item(href, label, count, on, what) { return '<a href="#' + href + '"' + (on ? ' aria-current="page"' : "") + "><span>" + esc(label) + "</span>" + (count ? '<span class="count" aria-label="' + esc(count + " " + what) + '">' + count + "</span>" : "") + "</a>"; }
    var staff = !!STAFF[S.as], h = '<div class="brand"><b>Lantern</b><a href="https://github.com/sibrahimpa1/slack-kb">Demo data</a></div><nav aria-label="Main">';
    if (staff) {
      h += '<h2>Channels</h2>' + Object.keys(CH).filter(function (c) { return has(CH[c].members, S.as); }).map(function (c) { return item("c/" + c, "# " + c, 0, p[0] === "c" && p[1] === c); }).join("") + item("dm", "Direct message", 0, p[0] === "dm");
      h += "<h2>Knowledge</h2>" + item("questions", "Questions", waiting(), p[0] === "questions", "waiting for you") + item("pages", "Pages", pagesTodo(), p[0] === "pages", "to look at") + item("access", "Access", heldForMe().length, p[0] === "access", "to decide");
    } else if (S.as === "sam") h += "<h2>Knowledge</h2>" + item("questions", "Questions", waiting(), p[0] === "questions", "waiting for you");
    h += "<h2>Customers</h2>" + item("support", "Support", can("ticket.read") ? S.tickets.filter(function (t) { return t.status !== "solved"; }).length : 0, p[0] === "support", "open tickets") + '<div class="gapline"></div>' + item("settings", "Settings", 0, p[0] === "settings");
    var ids = Object.keys(STAFF).concat(["sam", "ivy"]);
    return h + '</nav><label class="me">' + av(S.as) + '<span><span class="vh">Signed in as</span><select data-act="as" id="as">' + options(ids.map(function (u) { return [u, name(u)]; }), S.as) + "</select><small>" + esc(U[S.as] ? U[S.as].title : role(S.as)) + "</small></span></label>";
  }
  function head(t, right, sub) { return '<header class="top"><a class="back" href="#" data-act="menu" aria-label="Menu"><svg viewBox="0 0 20 20" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M3 6h14M3 10h14M3 14h14"/></svg></a><h1 tabindex="-1">' + esc(t) + "</h1>" + (sub ? '<span class="sub">' + esc(sub) + "</span>" : "") + (right || "") + "</header>"; }
  function denied(t, why) { return head(t) + '<div class="body">' + empty(why) + "</div>"; }
  function split(t, side, detail, open, base) {
    return head(t) + '<div class="split' + (open ? " open" : "") + '"><div class="col" role="navigation" aria-label="' + esc(t) + ' list">' + side + '</div><section class="detail">' + (open ? '<a class="up" href="#' + base + '/">Back</a>' : "") + detail + "</section></div>";
  }
  function row(href, on, main, sub, tag) { return '<a class="row" href="#' + href + '"' + (on ? ' aria-current="true"' : "") + "><span>" + main + "</span>" + (sub ? "<small>" + sub + "</small>" : "") + (tag || "") + "</a>"; }
  function section(t, rows) { return rows.length ? "<h2>" + esc(t) + "</h2>" + rows.join("") : ""; }

  // ---------- chat ----------
  function ruleText(c) {
    var d = ix.docs[c.other], t = TOPICS[(c.topic || E.topicOf(E.about(c.value + " " + title(c.other))))];
    if (!c.settled) return "Not settled: " + d.title + " says " + c.other_value + ". " + name(c.decider) + " decides.";
    return d.title + " says " + c.other_value + (c.rule === "owner" ? ". This page counts, " + first(c.decider) + " is responsible" + (t ? " for " + t.name.toLowerCase() : "") + "." : ", but is past its review date.");
  }
  function chat(p) {
    var ch = p[0] === "c" ? p[1] : null;
    if (ch && !has(CH[ch].members, S.as)) return denied("# " + ch, first(S.as) + " isn't in this channel.");
    if (!STAFF[S.as]) return denied("Lantern", "Staff questions are for employees. Switch person to ask one.");
    var ms = S.msgs.filter(function (m) { return ch ? m.channel === ch && (m.visibility === "channel" || m.asker === S.as) : !m.channel && m.asker === S.as; });
    var tries = ch ? { "ask-people-ops": ["How much are meals on business travel?", "What is the salary band for an engineer L3?"], "eng-help": ["How many approving reviews does a change to main need?", "Who gets production access?"], "sales-floor": ["Who approves a 15% discount on a deal?", "Can I give a multi-year price lock?"] }[ch] :
      ["How long do I have to submit receipts for expenses?", "How much annual leave do I get?"];
    return head(ch ? "# " + ch : "Direct message", "", ch ? n(CH[ch].members.length, "person", "people") + " · " + CH[ch].topic : "Only you see this") +
      '<div class="chatwrap' + (V.pane ? " withpane" : "") + '"><div class="chat"><div class="log" id="log" role="log" aria-label="Messages" tabindex="0">' + (ms.map(message).join("") || empty("Ask something to start.")) + "</div>" +
      '<div class="ask"><div class="tries">' + tries.map(function (q) { return btn(q, "try", { cls: "try", data: { q: q } }); }).join("") + '</div><form data-form="ask" data-ch="' + esc(ch || "") + '"><label class="vh" for="q">Question</label><input id="q" autocomplete="off" maxlength="2000" placeholder="' + (ch ? "Ask in #" + esc(ch) : "Ask Lantern") + '"><button class="btn pri">Ask</button></form></div></div>' + pane() + "</div>";
  }
  function message(m) {
    var g = m.gap && S.gaps.filter(function (x) { return x.id === m.gap; })[0], b = "";
    if (m.decision === "answer") {
      b = '<p class="ans">' + esc(m.text) + "</p>" + '<div class="src">' + m.chunks.map(function (c) {
        var id = c.split("#")[0], d = ix.docs[id];
        if (!d) return "<span>Page withdrawn</span>";
        return btn(d.title, "pane", { cls: "link", data: { c: c } }) + "<span>" + esc(source(d) + ", updated " + date(d.updated)) + "</span>";
      }).join("") + "<span>" + esc(cap(m.confidence || "high")) + " confidence</span></div>";
      if (m.conflict && ix.docs[m.conflict.other]) b += '<p class="note">' + esc(ruleText(m.conflict)) + " " + (reads(m.conflict.other) ? '<a href="#pages/' + esc(m.conflict.other) + '">Compare</a>' : "") + "</p>";
      if (m.stale) b += '<p class="note">The page was due for review on ' + esc(date((ix.docs[m.doc] || {}).review_by || NOW)) + ".</p>";
      if (m.visibility === "ephemeral") b += '<p class="note">Only you see this. The page isn\'t shared with everyone in the channel.</p>';
      b += '<div class="fb">' + [["helpful", "Helpful"], ["not_helpful", "Not helpful"], ["outdated", "Outdated"]].map(function (k) {
        var c = m.feedback.filter(function (f) { return f[1] === k[0]; }).length, me = m.feedback.some(function (f) { return f[1] === k[0] && f[0] === S.as; });
        return btn(k[1] + (c ? " " + c : ""), "react", { cls: "react", pressed: me, data: { m: m.id, k: k[0] } });
      }).join("") + "</div>";
    } else if (m.decision === "restricted") {
      b = "<p>" + esc(title(m.doc)) + " covers this, but isn't shared with " + (m.asker === S.as ? "you" : esc(first(m.asker))) + ". Ask " + esc(name(ix.docs[m.doc].owner)) + '.</p><p class="note"><a href="#access/' + esc(m.doc) + '">Why</a></p>';
    } else {
      var own = g ? g.owner : m.owner, thread = g && g.thread && m.channel && g.channel === m.channel && g.question === m.question ? g.thread : [];
      b = "<p>" + (g && g.state === "published" ? "Answered since: " + esc(g.answer) : "This isn't written down yet. " + esc(name(own)) + " has the question" + (g && people(g).length > 1 ? ", and " + n(people(g).length, "person is", "people are") + " waiting." : ".")) + "</p>";
      if (thread.length) b += '<div class="thread">' + thread.map(function (r) { return '<div class="tm">' + av(r.by) + "<div><b>" + esc(name(r.by)) + "</b><p>" + esc(r.text) + "</p></div></div>"; }).join("") + "</div>";
      if (g && (admin() || g.owner === S.as) && g.state !== "published") b += '<p class="note"><a href="#questions/' + esc(g.id) + '">' + (thread.length ? "Turn into a page" : "Open question") + "</a></p>";
    }
    return '<article class="m">' + av(m.asker) + '<div><div class="who"><b>' + esc(name(m.asker)) + "</b><time>" + esc(m.t) + "</time></div><p>" + esc(m.question) + '</p></div></article><article class="m">' + LAMP + '<div><div class="who"><b>Lantern</b></div>' + b + "</div></article>";
  }
  function pageText(d, hit) {
    return d.sections.map(function (s, i) { return '<div class="sec"><h3>' + esc(s[0]) + "</h3><p>" + (hit === i + 1 ? "<mark>" + esc(s[1]) + "</mark>" : esc(s[1])) + "</p></div>"; }).join("");
  }
  function pane() {
    if (!V.pane) return "";
    var id = V.pane.split("#")[0], d = ix.docs[id];
    if (!d || !reads(id)) return "";
    return '<aside class="pane" aria-label="Source"><div class="panehead"><h2>' + esc(d.title) + "</h2>" + btn("Close", "closepane", { cls: "link" }) + '</div><p class="meta">' + esc(source(d) + ", " + d.path) + "</p>" + pageText(d, +V.pane.split("#")[1]) + '<p><a href="#pages/' + esc(id) + '">Open page</a></p></aside>';
  }

  // ---------- questions ----------
  var GS = { open: ["warn", "Open"], assigned: ["warn", "Open"], answered: ["warn", "Draft"], published: ["ok", "Published"], dismissed: ["", "Dismissed"] };
  function questions(p) {
    var all = myGaps();
    var order = function (a, b) { return people(b).length - people(a).length || (a.id < b.id ? -1 : 1); };
    var me = all.filter(function (g) { return openGap(g) && g.owner === S.as; }).sort(order), rest = all.filter(function (g) { return openGap(g) && g.owner !== S.as; }).sort(order), done = all.filter(function (g) { return !openGap(g); });
    var cur = all.filter(function (g) { return g.id === p[1]; })[0];
    if (p[1] && !cur) return split("Questions", side(null), empty("This question isn't yours to see."), true, "questions");
    var show = cur || (p.length < 2 ? me[0] || rest[0] || done[0] : null);
    function side(c) {
      var r = function (g) { return row("questions/" + g.id, c && g.id === c.id, esc(g.question), esc(n(people(g).length, "person", "people") + " waiting" + (g.owner === S.as ? "" : " · " + name(g.owner)))); };
      var f = function (g) { return row("questions/" + g.id, c && g.id === c.id, esc(g.question), GS[g.state][1]); };
      return section("Yours", me.map(r)) + section("With others", rest.map(r)) + section("Closed", done.map(f)) || empty("No questions for " + first(S.as) + ".");
    }
    return split("Questions", side(show), show ? gapView(show) : empty(all.length ? "Choose a question." : "Nothing is waiting for an answer."), !!cur, "questions");
  }
  function edit(g) {
    if (!V.edit[g.id]) {
      var d = K.draft(g.thread || [], g.asker);
      V.edit[g.id] = { text: g.answer || d.text, groups: g.groups || ["all_staff"], reason: "" };
    }
    return V.edit[g.id];
  }
  function gapView(g) {
    var e = edit(g), pub = g.kind === "help center gap", d = K.draft(g.thread || [], g.asker), h = "<h2 class=\"dt\">" + esc(g.question) + "</h2>";
    var others = g.asks.map(function (a) { return a.question; }).filter(function (q, i, all) { return q !== g.question && all.indexOf(q) === i; });
    h += '<dl class="facts"><div><dt>Waiting</dt><dd>' + esc(list(people(g).map(name))) + "</dd></div><div><dt>Owner</dt><dd>" + esc(name(g.owner)) + "</dd></div>" + (g.due && openGap(g) ? "<div><dt>Moves on</dt><dd>" + esc(date(g.due)) + "</dd></div>" : "") + "<div><dt>Status</dt><dd>" + status(GS[g.state][0], GS[g.state][1]) + "</dd></div></dl>";
    if (others.length) h += '<p class="meta">Also asked as: ' + esc(others.join(" / ")) + "</p>";
    if (g.state === "published") return h + '<div class="block"><h3>Answer</h3><p>' + esc(g.answer) + '</p><p class="meta">Readers: ' + esc(groups(pub ? ["public"] : g.groups)) + (g.override ? ". Published anyway by " + esc(name(g.override.by)) + ": " + esc(g.override.reason) : "") + '</p><div class="acts">' + (pub ? "" : '<a class="btn" href="#pages/' + esc(g.doc) + '">Open page</a>') + btn("Withdraw", "retract", { data: { g: g.id } }) + "</div></div>";
    if (g.state === "dismissed") return h + "<p>" + esc(g.reason || "") + "</p>" + (admin() ? '<div class="acts">' + btn("Reopen", "reopen", { data: { g: g.id } }) + "</div>" : "");
    h += '<div class="block"><h3><label for="answer">Answer</label></h3><textarea id="answer" data-g="' + esc(g.id) + '" rows="5" maxlength="5000">' + esc(e.text) + "</textarea>";
    h += pub ? '<p class="meta">Readers: customers, in the help center</p>' : '<fieldset class="checks" data-g="' + esc(g.id) + '"><legend>Readers</legend>' + Object.keys(G).map(function (k) { return '<label><input type="checkbox" data-act="reader" value="' + k + '"' + (has(e.groups, k) ? " checked" : "") + "> " + esc(G[k]) + "</label>"; }).join("") + "</fieldset>";
    h += '<div id="check">' + checkView(g) + "</div></div>";
    if ((g.thread || []).length) {
      h += '<div class="block"><h3>Thread</h3><div class="thread">' + g.thread.map(function (m, i) {
        var used = d.used.some(function (u) { return u.message === i; }), out = d.left_out.filter(function (x) { return x.message === i; }).map(function (x) { return x.why; }).filter(function (x, k, a) { return a.indexOf(x) === k; });
        return '<div class="tm' + (used ? "" : " dim") + '">' + av(m.by) + "<div><b>" + esc(name(m.by)) + "</b><p>" + esc(m.text) + "</p>" + (out.length ? "<small>Left out: " + esc(out.join(", ")) + "</small>" : "") + "</div></div>";
      }).join("") + "</div></div>";
    }
    if (admin() && !pub) {
      h += '<div class="block"><h3>Who may know</h3>' + table(["Person", "Why", "Open questions", ""], K.candidates(ix, g.question, S.gaps, STAFF, g.asker, g.tried || []).map(function (c) {
        var why = c.why.map(function (w) { return w.kind === "owns" ? "Owns " + (knows(w.doc) ? title(w.doc) : "a related page") : w.kind === "topic" ? "Responsible for " + TOPICS[w.topic].name.toLowerCase() : "Answered " + n(w.n, "similar question"); });
        return [esc(name(c.user)), esc(why.join(", ") || (c.out ? "" : "Nothing similar")) + (c.out ? (why.length ? ". " : "") + esc(cap(c.out.replace(/\d{4}-\d\d-\d\d/, date))) : ""), String(c.load), c.user === g.owner ? "Owner" : c.out === "asked it" ? "" : btn("Hand over", "assign", { cls: "link", data: { g: g.id, to: c.user } })];
      })) + "</div>";
    }
    return h + (admin() ? '<div class="acts">' + btn("Dismiss question", "dismiss", { cls: "link", data: { g: g.id } }) + "</div>" : "");
  }
  function check(g) { var e = edit(g); return K.check(ix, g, e.text, e.groups, S.msgs, S.answer, STAFF, CH, helpIx); }
  function checkView(g) {
    var e = edit(g), pub = g.kind === "help center gap";
    if (!e.text.trim()) return '<div class="acts">' + btn("Publish", "publish", { cls: "btn pri", off: true }) + "</div>";
    if (!pub && !e.groups.length) return '<ul class="found"><li class="bad">Choose who can read it</li></ul><div class="acts">' + btn("Publish", "publish", { cls: "btn pri", off: true }) + "</div>";
    var r = check(g), li = [], good = r.answers.filter(function (a) { return a.found && a.readable; });
    function add(k, t) { li.push('<li class="' + k + '">' + t + "</li>"); }
    r.leaks.forEach(function (x) { add("bad", reads(x.doc) ? "“" + esc(x.sentence) + "” repeats " + esc(title(x.doc)) + ", which " + (pub ? "customers" : "some readers") + " can't open" : "“" + esc(x.sentence) + "” repeats a page some readers can't open"); });
    r.changed.forEach(function (c) { if (admin() || c.asker === S.as) add("bad", "Takes over “" + esc(c.question) + "” from " + esc(knows(c.before.doc) ? title(c.before.doc) : "another page")); else add("bad", "Takes over an answer someone else gets today"); });
    r.conflicts.forEach(function (c) { var o = c.keep.doc === "FAQ-" + g.id.slice(2) ? c.drop : c.keep, m = o === c.keep ? c.drop : c.keep; add(c.settled && o === c.keep ? "bad" : "warn", reads(o.doc) ? "Says " + esc(m.value) + ", " + esc(title(o.doc)) + " says " + esc(o.value) : "Contradicts another page"); });
    r.answers.forEach(function (a) { if (!a.found) add(has(r.blockers, "not found") ? "bad" : "warn", "Not found by “" + esc(a.question) + "”"); else if (!a.readable) add("warn", esc(first(a.asker)) + " asked and can't read it"); });
    if (good.length) add("ok", "Answers " + (pub ? "the visitor" : esc(list(good.map(function (a) { return first(a.asker); }).filter(function (x, i, a) { return a.indexOf(x) === i; })))));
    var leak = has(r.blockers, "leak"), stop = r.blockers.length > 0, h = '<ul class="found" aria-label="Check">' + li.join("") + "</ul>";
    if (stop && !leak && admin()) h += '<div class="over"><label for="reason">Reason to publish anyway</label><input id="reason" data-g="' + esc(g.id) + '" value="' + esc(e.reason) + '" maxlength="500"></div>';
    return h + '<div class="acts">' + btn(stop ? "Publish anyway" : "Publish", "publish", { cls: "btn pri", off: leak || (stop && !(admin() && e.reason.trim())), data: { g: g.id } }) + "</div>";
  }

  // ---------- pages ----------
  function pages(p) {
    if (!STAFF[S.as]) return denied("Pages", "Company pages are for employees.");
    var cs = conflicts(), cur = p[1] ? ix.docs[p[1]] : null, all = ix.list().filter(function (d) { return knows(d.id); });
    var todo = {}; cs.forEach(function (c) { todo[c.keep.doc] = todo[c.drop.doc] = 1; });
    var seen = {}, pairs = []; cs.forEach(function (c) { [[c.keep, c.drop, c], [c.drop, c.keep, c]].forEach(function (s) { if (!seen[s[0].doc]) { seen[s[0].doc] = 1; pairs.push(s); } }); });
    if (p[1] && (!cur || !knows(p[1]))) return split("Pages", side(null), empty("There's no page here for " + first(S.as) + "."), true, "pages");
    var show = cur || (p.length < 2 ? (cs[0] ? ix.docs[cs[0].keep.doc] : all[0]) : null);
    function side(c) {
      var r = function (d, sub) { return row("pages/" + d.id, c && d.id === c.id, esc(d.title), esc(sub || source(d) + (reads(d.id) ? "" : " · not shared with you"))); };
      return section("Disagree", pairs.map(function (x) { return row("pages/" + x[0].doc, c && x[0].doc === c.id, esc(title(x[0].doc)), esc(x[2].settled ? x[0].value + "; other page says " + x[1].value : x[0].value + " or " + x[1].value)); })) +
        section("To review", all.filter(function (d) { return pageIssues(d) && !todo[d.id]; }).map(function (d) { return r(d, name(d.owner)); })) +
        section("Up to date", all.filter(function (d) { return !d.superseded_by && !todo[d.id] && !pageIssues(d); }).map(function (d) { return r(d); })) + section("Archived", all.filter(function (d) { return d.superseded_by; }).map(function (d) { return r(d); }));
    }
    return split("Pages", side(show), show ? pageView(show, +p[2] || 0) : empty("Choose a page."), !!cur, "pages");
  }
  function conflictView(c) {
    function half(s) {
      var d = ix.docs[s.doc], say = maySettle(c);
      return '<div class="half' + (c.settled && s === c.keep ? " wins" : "") + '"><h4><a href="#pages/' + esc(s.doc) + '">' + esc(d.title) + '</a></h4><p class="val">' + esc(s.value) + "</p><p>" + esc(s.sentence) + '</p><p class="meta">' + esc(name(d.owner) + ", updated " + date(d.updated) + (d.review_by < NOW ? ", past review" : "")) + "</p>" + (say ? btn("Use this", "settle", { cls: "btn", data: { c: c.id, keep: s.doc } }) : "") + "</div>";
    }
    var t = c.topic ? TOPICS[c.topic].name.toLowerCase() : "this", why = c.rule === "owner" ? "Answers use " + title(c.keep.doc) + ". " + name(c.decider) + " is responsible for " + t + "." : c.rule === "in date" ? "Answers use " + title(c.keep.doc) + ". The other page is past its review date." : "Answers show both until " + name(c.decider) + " decides.";
    return '<div class="block"><h3>Pages disagree</h3><div class="halves">' + half(c.keep) + half(c.drop) + '</div><div class="acts"><span class="meta">' + esc(why) + "</span>" + (maySettle(c) ? btn("Both are right", "settle", { cls: "link", data: { c: c.id, keep: "both" } }) : "") + "</div></div>";
  }
  function pageView(d, hit) {
    var h = '<h2 class="dt">' + esc(d.title) + "</h2>", open = S.reviews.filter(function (r) { return r.doc === d.id && r.state === "open"; }), boss = d.owner === S.as || admin();
    h += '<dl class="facts"><div><dt>Owner</dt><dd>' + esc(name(d.owner)) + "</dd></div><div><dt>Source</dt><dd>" + esc(source(d)) + "</dd></div><div><dt>Updated</dt><dd>" + esc(date(d.updated)) + "</dd></div><div><dt>Review by</dt><dd>" + (d.review_by < NOW && !d.superseded_by ? status("bad", date(d.review_by)) : esc(date(d.review_by))) + "</dd></div>" + '<div><dt>Readers</dt><dd><a href="#access/' + esc(d.id) + '">' + esc(groups(d.groups)) + "</a></dd></div></dl>";
    if (!reads(d.id)) return h + empty("Not shared with " + first(S.as) + ". Ask " + name(d.owner) + ".");
    conflicts().forEach(function (c) { if (c.keep.doc === d.id || c.drop.doc === d.id) h += conflictView(c); });
    Object.keys(S.rulings).forEach(function (k) {
      var r = S.rulings[k];
      if ((r.keep.doc !== d.id && r.drop.doc !== d.id) || !reads(r.keep.doc) || !reads(r.drop.doc)) return;
      h += '<div class="block line"><p>' + esc(r.both ? title(r.keep.doc) + " and " + title(r.drop.doc) + " are both right" : r.keep.value + " counts, not " + r.drop.value + " from " + title(r.drop.doc)) + '. <span class="meta">' + esc(name(r.by)) + "</span></p>" + (r.by === S.as || admin() ? btn("Reopen", "unsettle", { cls: "link", data: { c: k } }) : "") + "</div>";
    });
    open.forEach(function (r) {
      h += '<div class="block line"><p>Review: ' + esc(cap(r.reason.replace(/\d{4}-\d\d-\d\d/g, date).replace(/by (\w+)/g, function (x, u) { return U[u] ? "by " + first(u) : x; }))) + "</p>" + (boss ? '<span class="pair">' + btn("Still correct", "review", { data: { r: r.id, ok: 1 } }) + btn("Fixed at the source", "review", { cls: "link", data: { r: r.id, ok: "" } }) + "</span>" : "") + "</div>";
    });
    h += '<div class="block doc">' + pageText(d, hit) + "</div>";
    if (boss) {
      var a = health(d.id);
      if (a.answers.length) h += '<div class="block"><h3>Used in answers' + (a.all ? ' <span class="meta">' + a.bad + " of " + n(a.all, "reader") + " not satisfied</span>" : "") + "</h3>" + table(["Question", "Asked by", "Reactions"], a.answers.slice(-8).reverse().map(function (m) { return [esc(m.question), esc(admin() ? name(m.asker) : "A colleague"), esc(m.feedback.map(function (f) { return f[1].replace("_", " "); }).join(", ") || "None")]; })) + "</div>";
    }
    return h;
  }

  // ---------- access ----------
  function access(p) {
    if (!STAFF[S.as]) return denied("Access", "Company pages are for employees.");
    var held = heldForMe(), all = ix.list().filter(function (d) { return knows(d.id) && !d.superseded_by; }), tr = p[1] === "trace" && admin();
    var cur = !tr && p[1] ? ix.docs[p[1]] : null;
    if (!tr && p[1] && (!cur || !knows(p[1]))) return split("Access", side(null), empty("There's no page here for " + first(S.as) + "."), true, "access");
    var show = cur || (p.length < 2 ? ix.docs[held[0]] || all[0] : null);
    function side(c) {
      return (admin() ? row("access/trace", tr, "Trace a question") : "") + section("Waiting for you", held.map(function (id) { return row("access/" + id, !tr && c && c.id === id, esc(title(id)), "Opened to " + esc(groups(S.held[id].added))); })) +
        section("Pages", all.filter(function (d) { return !has(held, d.id); }).map(function (d) { return row("access/" + d.id, !tr && c && d.id === c.id, esc(d.title), esc(groups(d.groups))); }));
    }
    return split("Access", side(show), tr ? traceView() : show ? accessView(show) : empty("Choose a page."), !!cur || tr, "access");
  }
  function impactView(id, gs) {
    var r = K.impact(ix, id, gs, S.msgs, S.answer, STAFF, CH), h = '<dl class="facts">';
    h += "<div><dt>Gain access</dt><dd>" + esc(list(r.gain.map(name)) || "Nobody") + "</dd></div><div><dt>Lose access</dt><dd>" + esc(list(r.lose.map(name)) || "Nobody") + "</dd></div>";
    if (r.open_in.length || r.closed_in.length) h += "<div><dt>" + (r.open_in.length ? "Quoted openly in" : "No longer quoted in") + "</dt><dd>" + esc(list((r.open_in.length ? r.open_in : r.closed_in).map(function (c) { return "#" + c; }))) + "</dd></div>";
    h += "<div><dt>Past answers that change</dt><dd>" + r.answers.length + "</dd></div></dl>";
    var say = function (x) { return x.decision === "answer" ? (knows(x.doc) ? title(x.doc) : "Another page") + (x.visibility === "ephemeral" ? " (private)" : "") : x.decision === "restricted" ? "Not shared" : "No answer"; };
    if (admin() && r.answers.length) h += table(["Question", "Asked by", "Today", "After"], r.answers.map(function (a) { return [esc(a.question), esc(name(a.asker)), esc(say(a.before)), esc(say(a.after))]; }));
    return h;
  }
  function accessView(d) {
    var h = '<h2 class="dt">' + esc(d.title) + "</h2>", boss = d.owner === S.as || admin(), held = S.held[d.id];
    var e = K.explain(ix, S.as, d.id, STAFF, CH, null);
    if (!boss) return h + "<p>" + (e.can ? "You can read this as part of " + esc(groups(e.via)) + "." : "Not shared with you. It's open to " + esc(groups(d.groups)) + ". " + esc(name(d.owner)) + " owns it.") + "</p>" + channelsView(d);
    if (held && held.state === "waiting" && mayShare(d.id)) h += '<div class="block"><h3>' + esc(source(d)) + " now shares this with " + esc(groups(held.added)) + "</h3>" + impactView(d.id, held.groups) + '<div class="acts">' + btn("Keep closed", "refuse", { cls: "btn pri", data: { d: d.id } }) + btn("Allow", "allow", { data: { d: d.id } }) + "</div></div>";
    if (held && held.state === "refused") h += '<div class="block line"><p>Kept closed for ' + esc(groups(held.added)) + ', still open in ' + esc(source(d)) + '. <span class="meta">' + esc(name(held.by)) + "</span></p></div>";
    h += '<div class="block"><h3>Readers</h3>' + table(["Person", "Access", "Because"], Object.keys(STAFF).map(function (u) {
      var x = K.explain(ix, u, d.id, STAFF, CH, null);
      return [esc(name(u)), x.can ? status("ok", "Can read") : status("", "No access"), esc(x.can ? "In " + groups(x.via) : "Not in " + (d.groups.length > 1 ? d.groups.slice(0, -1).map(function (g) { return G[g]; }).join(", ") + " or " + G[d.groups[d.groups.length - 1]] : groups(d.groups)))];
    })) + "</div>" + channelsView(d);
    var acl = held ? null : D.acl[d.id];
    if (acl) h += '<div class="block"><h3>Sharing in ' + esc(source(d)) + "</h3>" + table(["Shared with", "Counts as"], acl.map(function (a) { var g = D.mapping[d.source][a]; return ["<code>" + esc(a) + "</code>", g ? esc(G[g]) : status("warn", "Ignored, unknown here")]; })) + "</div>";
    var gs = V.tryGroups[d.id] || d.groups, changed = gs.slice().sort().join() !== d.groups.slice().sort().join();
    h += '<div class="block"><h3>What if</h3><fieldset class="checks" data-d="' + esc(d.id) + '"><legend class="vh">Shared with</legend>' + Object.keys(G).map(function (k) { return '<label><input type="checkbox" data-act="whatif" value="' + k + '"' + (has(gs, k) ? " checked" : "") + "> " + esc(G[k]) + "</label>"; }).join("") + "</fieldset>" + (changed ? impactView(d.id, gs) : "") + "</div>";
    return h;
  }
  function channelsView(d) {
    var cs = Object.keys(CH).filter(function (c) { return admin() || has(CH[c].members, S.as); });
    return '<div class="block"><h3>In channels</h3>' + table(["Channel", "Answers", "Because"], cs.map(function (c) {
      var x = K.explain(ix, S.as, d.id, STAFF, CH, c);
      return ["#" + esc(c), x.in_channel ? status("ok", "Openly") : status("", "Privately"), esc(x.in_channel ? "Everyone can read it" : list(x.blockers.map(first)) + " can't read it")];
    })) + "</div>";
  }
  function traceView() {
    var t = V.trace, h = '<h2 class="dt">Trace a question</h2><form data-form="trace" class="traceform"><div><label for="tp">Person</label><select id="tp">' + options(Object.keys(STAFF).map(function (u) { return [u, name(u)]; }), t.person) + '</select></div><div><label for="tc">Where</label><select id="tc">' + options([["", "Direct message"]].concat(Object.keys(CH).map(function (c) { return [c, "#" + c]; })), t.channel) + '</select></div><div class="wide"><label for="tq">Question</label><input id="tq" maxlength="2000" value="' + esc(t.q) + '"></div><button class="btn pri">Trace</button></form>';
    if (!t.q.trim()) return h;
    if (t.channel && !has(CH[t.channel].members, t.person)) return h + empty(first(t.person) + " isn't in #" + t.channel + ".");
    var r = K.trace(ix, t.q, t.person, t.channel || null, S.answer, STAFF, CH), hidden = r.doc && !knows(r.doc);
    var out = hidden || r.decision === "unknown" ? "No answer. The question goes to someone who may know." : r.decision === "restricted" ? "Told that " + title(r.doc) + " exists and who owns it." : "Answered from " + title(r.doc) + (r.visibility === "ephemeral" ? ", privately." : ".");
    var W = { used: ["ok", "Used"], "not shared": ["bad", "Not shared with " + first(t.person)], hidden: ["bad", "Hidden from " + first(t.person)], archived: ["", "Archived"], "weak match": ["", "Weak match"], "another page matched better": ["", "Lower match"], "not for this channel": ["warn", "Not for this channel"] };
    var rows = r.pages.filter(function (x) { return knows(x.doc); });
    return h + '<div class="block"><h3>' + esc(first(t.person)) + "</h3><p>" + esc(out) + "</p>" + (r.text && reads(r.doc) ? '<p class="quote">' + esc(r.text) + "</p>" : "") + (rows.length ? table(["Page", "Match", "Result"], rows.map(function (x) { return ['<a href="#access/' + esc(x.doc) + '">' + esc(title(x.doc)) + "</a>", x.score.toFixed(1), status(W[x.what][0], W[x.what][1] + (x.blockers.length && x.what === "not for this channel" ? ", " + list(x.blockers.map(first)) + " can't read it" : ""))]; })) : "") + "</div>";
  }

  // ---------- support ----------
  var KIND = { answer: ["ok", "Answered"], handoff: ["warn", "With a person"], refused: ["bad", "Refused"], close: ["ok", "Closed"] };
  function support(p) {
    var all = S.chats, cur = all.filter(function (c) { return c.id === p[1]; })[0];
    if (!can("ticket.read")) return denied("Support", "Customer conversations are for support agents, knowledge admins and auditors.");
    var show = cur || (p.length < 2 ? all.filter(function (c) { return tk(c) && tk(c).status !== "solved"; })[0] || all[0] : null);
    function tk(c) { return S.tickets.filter(function (t) { return t.session === c.id; })[0]; }
    function r(c) { var t = tk(c); return row("support/" + c.id, show && c.id === show.id, esc((c.turns[0] || { clean: "New conversation" }).clean), esc(t ? "#" + t.id + " · " + t.priority : c.page)); }
    var open = all.filter(function (c) { return tk(c) && tk(c).status !== "solved"; }).sort(function (a, b) { var o = ["high", "normal", "low"]; return o.indexOf(tk(a).priority) - o.indexOf(tk(b).priority); });
    var side = '<div class="colact">' + btn("New conversation", "newchat") + "</div>" + section("Needs a reply", open.map(r)) + section("Done", all.filter(function (c) { return open.indexOf(c) < 0; }).map(r));
    return split("Support", side, show ? convView(show, tk(show)) : empty("Choose a conversation."), !!cur, "support");
  }
  function convView(c, t) {
    var h = '<h2 class="dt">' + esc((c.turns[0] || { clean: "New conversation" }).clean) + "</h2>";
    h += '<dl class="facts"><div><dt>From</dt><dd>' + esc(c.email || "Visitor") + "</dd></div><div><dt>Page</dt><dd>" + esc(c.page) + "</dd></div>" + (t ? "<div><dt>Ticket</dt><dd>#" + esc(t.id) + "</dd></div><div><dt>Priority</dt><dd>" + (t.priority === "high" ? status("bad", "High") : esc(cap(t.priority))) + "</dd></div><div><dt>Handed over</dt><dd>" + esc(cap(t.reason)) + "</dd></div><div><dt>Status</dt><dd>" + status(t.status === "solved" ? "ok" : "warn", cap(t.status || "open")) + "</dd></div>" : "") + "</dl>";
    h += '<div class="conv">' + c.turns.map(function (x) {
      if (x.who === "customer") return '<div class="bub"><small>Visitor</small><p>' + esc(x.clean) + "</p>" + (x.redacted && x.redacted.length ? "<small>Removed: " + esc(x.redacted.join(", ")) + "</small>" : "") + "</div>";
      var a = x.article && helpIx.docs[x.article];
      return '<div class="bub bot"><small>Assistant</small><p>' + esc(x.text) + "</p>" + (a ? "<small>From " + esc(a.title) + "</small>" : "") + "</div>";
    }).join("") + (t ? t.replies.map(function (r) { return '<div class="bub bot"><small>' + esc(name(r.by)) + "</small><p>" + esc(r.text) + "</p></div>"; }).join("") : "") + "</div>";
    if (t && t.status !== "solved") {
      h += can("ticket.reply") ? '<form class="reply" data-form="reply" data-t="' + esc(t.id) + '"><label for="rt">Reply by email</label><textarea id="rt" rows="3" maxlength="5000"></textarea><div class="acts"><button class="btn pri">Send and solve</button></div></form>' : "";
      var g = S.gaps.filter(function (x) { return x.kind === "help center gap" && x.asks.some(function (a) { return a.asker === "visitor:" + c.id; }) && openGap(x); })[0];
      if (g && (admin() || g.owner === S.as)) h += '<p><a href="#questions/' + esc(g.id) + '">Add to the help center</a></p>';
    }
    return h + (S.service.widget_enabled ? '<form class="visitor" data-form="chat" data-c="' + esc(c.id) + '"><label for="wq">Write as the visitor</label><div><input id="wq" autocomplete="off" maxlength="2000"><button class="btn">Send</button></div></form>' : empty("The website assistant is off."));
  }

  // ---------- settings ----------
  var TABS = [["answers", "Answers", "settings.edit"], ["service", "Service", "settings.edit"], ["sources", "Sources", "audit.read"], ["quality", "Quality", "audit.read"], ["jobs", "Jobs", "audit.read"], ["audit", "Audit log", "audit.read"], ["webhooks", "Webhooks", "webhooks.manage"], ["keys", "API keys", "keys.manage"], ["integrations", "Integrations", "audit.read"], ["roles", "Roles", "audit.read"], ["logs", "Logs", "jobs.manage"]];
  function settings(p) {
    var tabs = TABS.filter(function (t) { return can(t[2]); });
    if (!tabs.length) return denied("Settings", "Settings are for knowledge admins.");
    var cur = tabs.filter(function (t) { return t[0] === p[1]; })[0];
    if (p[1] && !cur) return split("Settings", tabs.map(function (t) { return row("settings/" + t[0], false, t[1]); }).join(""), empty("Not open to " + first(S.as) + "."), true, "settings");
    var show = cur || (p.length < 2 ? tabs[0] : null);
    return split("Settings", tabs.map(function (t) { return row("settings/" + t[0], t === show, t[1]); }).join(""), show ? '<h2 class="dt">' + show[1] + "</h2>" + SET[show[0]]() : empty("Choose a section."), !!cur, "settings");
  }
  function field(label, control, id, unit) { return '<div class="field"><label for="' + id + '">' + esc(label) + "</label><span>" + control + (unit ? ' <span class="meta">' + unit + "</span>" : "") + "</span></div>"; }
  function num(where, k, lo, hi, step) { return '<input type="number" id="s-' + k + '" data-act="set" data-w="' + where + '" data-k="' + k + '" min="' + lo + '" max="' + hi + '" step="' + (step || 1) + '" value="' + S[where][k] + '">'; }
  function tick(where, k) { return '<input type="checkbox" id="s-' + k + '" data-act="set" data-w="' + where + '" data-k="' + k + '"' + (S[where][k] ? " checked" : "") + ">"; }
  var DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
  var SET = {
    answers: function () {
      var q = S.msgs.slice(0, 40), was = q.filter(function (m) { return m.decision === "answer"; }).length, now = q.filter(function (m) { return E.ask(ix, m.question, m.asker, m.channel, S.answer, STAFF, CH).decision === "answer"; }).length;
      return '<div class="fields">' + field("Lowest match score", num("answer", "answer_threshold", 1, 12, 0.5), "s-answer_threshold") + field("Matching words needed", num("answer", "min_terms", 1, 5), "s-min_terms") + field("Name restricted pages and their owner", tick("answer", "hint_restricted"), "s-hint_restricted") + '</div><p class="meta">' + now + " of the last " + q.length + " questions get an answer" + (now === was ? "" : ", " + was + " when they were asked") + ".</p>";
    },
    service: function () {
      return '<div class="fields">' + field("Website assistant", tick("service", "widget_enabled"), "s-widget_enabled") + field("Keep question text", tick("service", "store_question_text"), "s-store_question_text") + field("Urgent tickets go to", '<input id="s-escalation_channel" data-act="set" data-w="service" data-k="escalation_channel" pattern="#[a-z0-9_\\-]{1,80}" value="' + esc(S.service.escalation_channel) + '">', "s-escalation_channel") +
        field("Reply target", num("service", "reply_target_hours", 1, 168), "s-reply_target_hours", "working hours") + field("Unanswered questions move on after", num("service", "answer_within_hours", 1, 336), "s-answer_within_hours", "hours") + field("Sync sources every", num("service", "sync_every_minutes", 5, 1440), "s-sync_every_minutes", "minutes") +
        field("Website messages per visitor", num("service", "chat_per_minute", 1, 600), "s-chat_per_minute", "a minute") + field("Reactions before a page is judged", num("service", "health_min_feedback", 1, 50), "s-health_min_feedback") +
        field("Weekly digest", '<select id="s-digest_weekday" data-act="set" data-w="service" data-k="digest_weekday">' + options(DAYS.map(function (d, i) { return [String(i), d]; }), String(S.service.digest_weekday)) + "</select>", "s-digest_weekday", "at " + String(S.service.digest_hour).padStart(2, "0") + ":00 UTC") + "</div>";
    },
    sources: function () {
      return table(["Source", "Pages", "Sharing ignored"], SV.sources.map(function (s) { return [esc((D.sources[s.source] || SV.help_source).name), String(s.docs), s.warnings.filter(function (w) { return knows(w.doc); }).map(function (w) { return esc(title(w.doc)) + ": <code>" + esc(w.principals.join(", ")) + "</code>"; }).join("<br>") || "None"]; }));
    },
    quality: function () {
      var v = D.evals, bad = v.cases.filter(function (c) { return !c.pass; }).length;
      return table(["Check", "Result"], [["Questions behave as expected", v.passed + " of " + v.total], ["Restricted text in an answer", n(v.leaks.length, "leak") + " in " + v.probes + " tries"], ["Same question recognised", v.merge.right + " of " + v.merge.total], ["Contradictions recognised", v.conflicts.right + " of " + v.conflicts.total], ["Unhelpful pages flagged", v.health.right + " of " + v.health.total], ["Sample drafts rejected", String(v.drafts_rejected.length)]].map(function (r) { return r.map(esc); })) +
        "<h3>Questions" + (bad ? ", " + bad + " failing" : "") + "</h3>" + table(["Question", "Asked by", "Expected", "Result"], v.cases.map(function (c) { return [esc(c.q), esc(first(c.who) + (c.where ? " in #" + c.where : "")), esc(c.expect === "answer" ? "Answer" : c.expect === "restricted" ? "Not shared" : "No answer"), status(c.pass ? "ok" : "bad", c.pass ? "Passed" : "Failed")]; }));
    },
    jobs: function () {
      var st = { done: ["ok", "Done"], dead: ["bad", "Parked"], dropped: ["", "Dropped"], retry: ["warn", "Retrying"], queued: ["", "Queued"], running: ["warn", "Running"] };
      return table(["Job", "Type", "Tries", "Status", "Error"], S.jobs.map(function (j) { return [String(j.id), "<code>" + esc(j.kind) + "</code>", String(j.attempts), status(st[j.status][0], st[j.status][1]), esc((j.last_error || "").replace(/^\w+: /, ""))]; }));
    },
    audit: function () {
      var f = V.filter.toLowerCase(), all = S.audit.concat(SV.audit).filter(function (e) { return !f || (name(e.actor) + " " + e.action + " " + e.target).toLowerCase().indexOf(f) >= 0; });
      return '<div class="fields one"><div class="field"><label for="af">Filter</label><input id="af" data-act="filter" value="' + esc(V.filter) + '"></div></div><p class="meta">' + (SV.audit_ok.ok ? "Chain verified" : "Chain broken") + ". " + n(all.length, "entry", "entries") + ".</p>" + table(["", "Who", "Action", "Target", "Detail"], all.slice(0, 120).map(function (e) { return [esc(e.seq || "New"), esc(name(e.actor)), "<code>" + esc(e.action) + "</code>", esc(e.target || ""), '<span class="clip">' + esc(Object.keys(e.detail || {}).map(function (k) { return k + ": " + (typeof e.detail[k] === "object" ? JSON.stringify(e.detail[k]) : e.detail[k]); }).join(", ")) + "</span>"]; }));
    },
    webhooks: function () {
      var o = { accepted: ["ok", "Accepted"], duplicate: ["", "Seen before"], rejected: ["bad", "Refused"], ignored: ["", "Ignored"] };
      return "<h3>Incoming</h3>" + table(["From", "Event", "Outcome", "Reason"], SV.webhook_events.map(function (e) { return [esc(cap(e.source)), "<code>" + esc(e.event_id || "") + "</code>", status(o[e.outcome][0], o[e.outcome][1]), esc(e.reason || "")]; })) +
        "<h3>Subscriptions</h3>" + table(["Address", "Events", "Added by"], SV.subscriptions.map(function (s) { return ["<code>" + esc(s.url) + "</code>", esc(s.events.join(", ")), esc(name(s.created_by))]; })) +
        "<h3>Deliveries</h3>" + table(["Event", "Result"], SV.deliveries.map(function (d, i) { var id = JSON.parse(d.body).id, again = SV.deliveries.slice(i + 1).some(function (x) { return JSON.parse(x.body).id === id; }); return ["<code>" + esc(id) + "</code>", again ? status("warn", "Failed, sent again") : status("ok", "Delivered")]; }));
    },
    keys: function () {
      return table(["Key", "Acts as", "Label", "Status"], SV.keys.map(function (k) { return ["<code>" + esc(k.prefix) + "…</code>", esc(name(k.user_id)), esc(k.label), k.revoked_at ? status("bad", "Revoked") : status("ok", "Active")]; }));
    },
    integrations: function () { return table(["Integration", "Mode", "Credentials"], SV.integrations.map(function (a) { return [esc(a.name), a.mode === "mock" ? "Mock" : "Live", a.needs.map(function (x) { return "<code>" + esc(x) + "</code>"; }).join("<br>")]; })); },
    roles: function () {
      var m = SV.roles;
      return table(["Permission"].concat(m.roles), Object.keys(m.actions).map(function (a) { return ["<code>" + esc(a) + "</code>"].concat(m.actions[a].map(function (x) { return x ? "Yes" : '<span class="meta">No</span>'; })); }));
    },
    logs: function () { return '<pre tabindex="0">' + SV.logs.map(function (l) { return esc(JSON.stringify(l)); }).join("\n") + "</pre>"; },
  };

  // ---------- render ----------
  var VIEW = { c: chat, dm: chat, questions: questions, pages: pages, access: access, support: support, settings: settings };
  function render() {
    var p = route(), key = p.join("/"), moved = key !== V.last, el = document.activeElement, keep = el && el.id, app = document.getElementById("app");
    var acted = el && el.dataset && el.dataset.act ? el.dataset : null, det = document.querySelector(".detail"), col = document.querySelector(".col"), y = det ? det.scrollTop : 0, cy = col ? col.scrollTop : 0;
    var sameList = V.last && V.last.split("/")[0] === p[0];
    if (moved && V.last !== null) V.menu = false;
    app.className = V.menu ? "menu" : "";
    app.innerHTML = '<div class="side">' + nav(p) + '</div><main id="main">' + VIEW[p[0]](p) + "</main>";
    document.title = (document.querySelector("h1") || { textContent: "" }).textContent + " · Lantern";
    col = document.querySelector(".col"); det = document.querySelector(".detail");
    if (sameList && col) col.scrollTop = cy;
    if (!moved && det) det.scrollTop = y;
    var l = document.getElementById("log");
    if (l && (moved || V.jump)) l.scrollTop = l.scrollHeight;
    V.jump = false;
    var next = keep && document.getElementById(keep);
    if (!next && acted && !moved) next = Array.prototype.filter.call(document.querySelectorAll("[data-act='" + acted.act + "']"), function (b) { return Object.keys(acted).every(function (k) { return b.dataset[k] === acted[k]; }); })[0];
    if (next) next.focus({ preventScroll: true });
    else if (V.last !== null && (moved || acted)) (document.querySelector(moved ? ".detail .dt" : "h1") || document.querySelector("h1")).setAttribute("tabindex", "-1"), (document.querySelector(moved ? ".detail .dt" : "h1") || document.querySelector("h1")).focus({ preventScroll: true });
    V.last = key;
  }
  function gapById(id) { return S.gaps.filter(function (g) { return g.id === id; })[0]; }
  function setDoc(id, patch) { S.docs = S.docs.map(function (d) { return d.id === id ? Object.assign({}, d, patch) : d; }); }

  var ACT = {
    menu: function () { V.menu = !V.menu; document.getElementById("app").className = V.menu ? "menu" : ""; },
    undo: function () { if (!undo) return; var who = S.as; S = undo; S.as = who; undo = null; V.edit = {}; rebuild(); toast("Undone"); render(); },
    pane: function (d) { V.pane = V.pane === d.c ? null : d.c; render(); },
    closepane: function () { V.pane = null; render(); },
    "try": function (d) { send(d.q); },
    react: function (d) {
      var m = S.msgs.filter(function (x) { return x.id === d.m; })[0], was = m.feedback.some(function (f) { return f[0] === S.as && f[1] === d.k; });
      if (was) return;
      change({ helpful: "Noted", not_helpful: "Sent to " + first(m.owner), outdated: "Review task for " + first(m.owner) }[d.k], function () {
        m = S.msgs.filter(function (x) { return x.id === d.m; })[0];
        m.feedback.push([S.as, d.k]);
        if (d.k === "not_helpful") addGap(m.question, S.as, m.channel, m.owner, "answer not helpful");
        if (d.k === "outdated") addReview(m.doc, "flagged outdated by " + S.as);
        log("feedback", m.id, { kind: d.k });
      });
    },
    publish: function (d) {
      var g = gapById(d.g), e = edit(g), r = check(g);
      if (has(r.blockers, "leak") || (r.blockers.length && !(admin() && e.reason.trim()))) return;
      var told = r.answers.filter(function (a) { return a.readable && STAFF[a.asker]; }).map(function (a) { return first(a.asker); }).filter(function (x, i, a) { return a.indexOf(x) === i; });
      change(told.length ? "Published. " + list(told) + (told.length > 1 ? " have" : " has") + " the answer" : "Published", function () {
        var pub = g.kind === "help center gap", doc = K.page(g, e.text.trim(), pub ? ["public"] : e.groups);
        g = gapById(d.g);
        Object.assign(g, { answer: e.text.trim(), groups: pub ? ["public"] : e.groups.slice(), answered_by: S.as, state: "published", doc: doc.id });
        if (r.blockers.length) g.override = { by: S.as, reason: e.reason.trim() };
        if (pub) S.published = S.published.concat([doc]); else S.docs = S.docs.concat([doc]);
        g.history.push(["published", S.as]);
        log("gap.publish", g.id, { readers: g.groups });
      });
    },
    retract: function (d) {
      change("Withdrawn", function () {
        var g = gapById(d.g), id = g.doc;
        S.docs = S.docs.filter(function (x) { return x.id !== id; }); S.published = S.published.filter(function (x) { return x.id !== id; });
        g.state = "answered"; delete g.doc; delete g.override;
        log("gap.retract", g.id);
      });
    },
    assign: function (d) { change("Handed to " + first(d.to), function () { var g = gapById(d.g); g.owner = d.to; g.state = "assigned"; g.history.push(["assigned", S.as]); log("gap.assign", g.id, { to: d.to }); }); },
    dismiss: function (d) { change("Dismissed", function () { var g = gapById(d.g); g.state = "dismissed"; g.reason = "Dismissed by " + name(S.as); log("gap.dismiss", g.id); }); },
    reopen: function (d) { change("Reopened", function () { gapById(d.g).state = "open"; log("gap.reopen", d.g); }); },
    settle: function (d) {
      var c = ix.conflicts().filter(function (x) { return x.id === d.c; })[0], swap = d.keep === c.drop.doc, w = swap ? c.drop : c.keep, l = swap ? c.keep : c.drop;
      change(d.keep === "both" ? "Both pages stand" : w.value + " counts. Review task for " + first(ix.docs[l.doc].owner), function () {
        S.rulings[c.id] = { by: S.as, both: d.keep === "both", keep: w, drop: l };
        if (d.keep !== "both") addReview(l.doc, "says " + l.value + ", " + title(w.doc) + " says " + w.value);
        log("conflict.settled", c.id, { keep: d.keep });
      });
    },
    unsettle: function (d) { change("Reopened", function () { delete S.rulings[d.c]; log("conflict.reopened", d.c); }); },
    review: function (d) {
      change(d.ok ? "Next review " + date(D.engine.review_again) : "Review closed", function () {
        var r = S.reviews.filter(function (x) { return x.id === d.r; })[0];
        r.state = "done"; r.closed_by = S.as;
        if (d.ok) setDoc(r.doc, { review_by: D.engine.review_again });
        log("review.done", r.id, { still_correct: !!d.ok });
      });
    },
    allow: function (d) { change("Shared with " + groups(S.held[d.d].added), function () { setDoc(d.d, { groups: S.held[d.d].groups }); delete S.held[d.d]; log("sharing.allowed", d.d); }); },
    refuse: function (d) { change("Kept closed", function () { S.held[d.d].state = "refused"; S.held[d.d].by = S.as; log("sharing.refused", d.d); }); },
    newchat: function () { var id = "W-" + (200 + S.chats.filter(function (c) { return c.mine; }).length + 1); S.chats.push({ id: id, page: "/help", turns: [], handoff: null, mine: true }); location.hash = "support/" + id; },
  };
  function send(q) {
    q = q.trim();
    if (!q) return;
    var p = route();
    ask(q.slice(0, 2000), p[0] === "c" ? p[1] : null);
    V.jump = true; undo = null;
    render();
  }
  function visitor(id, text) {
    var c = S.chats.filter(function (x) { return x.id === id; })[0], r = SUP.reply(text, helpIx);
    c.turns.push({ who: "customer", clean: r.clean, redacted: r.redacted });
    if (c.handoff && r.kind !== "close") r = Object.assign({}, r, { kind: "handoff", gap: false, text: "I've added this to your ticket. Someone from support will reply by email." });
    c.turns.push({ who: "assistant", kind: r.kind, text: r.text, article: r.article });
    if (r.kind === "handoff" && !c.handoff) {
      c.handoff = { priority: r.priority, reason: r.reason };
      S.tickets.push({ id: Math.max.apply(null, S.tickets.map(function (t) { return t.id; })) + 1, session: id, priority: r.priority, reason: r.reason, replies: [], status: "open" });
      if (r.gap) addGap(r.clean, "visitor:" + id, "website chat", "sam", "help center gap");
    }
  }
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-act]");
    if (b && b.tagName === "SELECT") return;
    if (b && ACT[b.dataset.act] && !b.disabled) { e.preventDefault(); ACT[b.dataset.act](b.dataset); }
    else if (V.menu && e.target.closest("main")) ACT.menu();
  });
  document.addEventListener("submit", function (e) {
    var f = e.target.dataset;
    e.preventDefault();
    if (f.form === "ask") send(document.getElementById("q").value);
    if (f.form === "trace") { V.trace = { person: document.getElementById("tp").value, channel: document.getElementById("tc").value, q: document.getElementById("tq").value }; render(); }
    if (f.form === "chat") { var w = document.getElementById("wq").value.trim(); if (w) { visitor(f.c, w); render(); } }
    if (f.form === "reply") {
      var t = document.getElementById("rt").value.trim();
      if (!t) return document.getElementById("rt").focus();
      change("Sent and solved", function () { var k = S.tickets.filter(function (x) { return String(x.id) === f.t; })[0]; k.replies.push({ by: S.as, text: t }); k.status = "solved"; log("ticket.replied", "ticket:" + k.id); });
    }
  });
  var wait;
  document.addEventListener("input", function (e) {
    var t = e.target;
    if (t.id === "answer" || t.id === "reason") {
      var g = gapById(t.dataset.g);
      V.edit[g.id][t.id === "answer" ? "text" : "reason"] = t.value;
      clearTimeout(wait);
      wait = setTimeout(function () {
        var box = document.getElementById("check"), at = t.selectionStart;
        if (!box) return;
        box.innerHTML = checkView(g);
        if (t.id === "reason" && at !== null) { var r = document.getElementById("reason"); if (r) { r.focus(); r.setSelectionRange(at, at); } }
      }, 250);
    }
    if (t.dataset.act === "filter") { V.filter = t.value; var p = t.selectionStart; render(); document.getElementById("af").setSelectionRange(p, p); }
  });
  document.addEventListener("change", function (e) {
    var t = e.target, a = t.dataset.act, on;
    if (a === "as") { S.as = t.value; V.pane = null; V.edit = {}; undo = null; document.getElementById("toast").className = ""; var h = location.hash.split("/")[0]; if (h === "#c" && !has(CH[route()[1]].members, S.as) || !STAFF[S.as]) history.replaceState(null, "", "#"); render(); }
    if (a === "reader" || a === "whatif") {
      on = Array.prototype.map.call(t.closest("fieldset").querySelectorAll("input:checked"), function (x) { return x.value; });
      var box = t.closest("fieldset").dataset;
      if (a === "reader") { V.edit[box.g].groups = on; document.getElementById("check").innerHTML = checkView(gapById(box.g)); }
      else { V.tryGroups[box.d] = on; render(); var again = document.querySelector('[data-act="whatif"][value="' + t.value + '"]'); if (again) again.focus({ preventScroll: true }); }
    }
    if (a === "set") {
      if (!can("settings.edit")) return;
      var d = t.dataset, v = t.type === "checkbox" ? t.checked : t.type === "number" || t.tagName === "SELECT" ? +t.value : t.value;
      if (!t.checkValidity() || t.value === "") { t.setAttribute("aria-invalid", "true"); return toast(t.type === "number" ? "Between " + t.min + " and " + t.max : "Use a channel like #support"); }
      change("Saved", function () { S[d.w][d.k] = v; log("settings.changed", d.k, { value: v }); });
    }
  });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    if (V.menu) ACT.menu(); else if (V.pane) ACT.closepane();
  });
  window.addEventListener("hashchange", function () { V.pane = null; render(); });
  rebuild();
  render();
})();
