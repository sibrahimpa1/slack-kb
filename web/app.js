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
    answer: Object.assign({}, D.engine.defaults), jobs: copy(SV.jobs), notes: [],
  };
  D.held.forEach(function (h) { S.held[h.doc] = copy(h); });
  var V = { pane: null, edit: {}, trace: { person: "maya", channel: "", q: "What is the salary band for an engineer L3?" }, why: {}, tryGroups: {}, filter: "", find: "", kind: null, all: false, last: null };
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
  function icon(k) { return '<svg class="i" viewBox="0 0 24 24" aria-hidden="true">' + (D.icons[k] || "") + "</svg>"; }
  var LAMP = '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 4h6M8 7h8l1.5 10h-11zM8 20h8M12 11v3"/></svg>', SRC = { confluence: "cloud", drive: "database", notion: "book-open", lantern: "sparkles" };
  function av(u) {
    var who = name(u), c = Object.keys(U).indexOf(u);
    return '<span class="av c' + (c < 0 ? 0 : c % 5 + 1) + '" title="' + esc(who) + '" aria-hidden="true">' + esc(who.split(" ").map(function (p) { return p[0]; }).join("").slice(0, 2)) + "</span>";
  }
  function btn(label, act, o) {
    o = o || {};
    return '<button type="button" class="' + (o.cls || "btn") + '" data-act="' + act + '"' + Object.keys(o.data || {}).map(function (k) { return " data-" + k + '="' + esc(o.data[k]) + '"'; }).join("") + (o.off ? " disabled" : "") + (o.pressed == null ? "" : ' aria-pressed="' + o.pressed + '"') + (o.label ? ' aria-label="' + esc(o.label) + '"' : "") + ">" + (o.icon ? icon(o.icon) : "") + esc(label) + (o.count ? "<b>" + o.count + "</b>" : "") + "</button>";
  }
  function table(head, rows, o) {
    return card(o.icon, o.title, rows.length ? '<div class="scroll" tabindex="0" role="region" aria-label="' + esc(o.title) + '"><table><thead><tr>' + head.map(function (h) { return '<th scope="col">' + esc(h) + "</th>"; }).join("") + "</tr></thead><tbody>" +
      rows.map(function (r) { return "<tr>" + r.map(function (c) { return "<td>" + c + "</td>"; }).join("") + "</tr>"; }).join("") + "</tbody></table></div>" : empty("Nothing here.", "search"), { flush: true, note: o.note, end: o.end });
  }
  function status(kind, text, ic) { return '<span class="badge ' + kind + '">' + (ic ? icon(ic) : "") + "<span>" + esc(text) + "</span></span>"; }
  function empty(t, ic) { return '<div class="empty"><span class="ico">' + icon(ic || "search") + "</span><p>" + esc(t) + "</p></div>"; }
  function cardEmpty(t, ic) { return '<section class="card">' + empty(t, ic) + "</section>"; }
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
  function mayCorrect(c) {
    if (c.kind === "answer") return gapById(c.id).owner === S.as || admin();
    return reads(c.doc) && (!ix.docs[c.old_doc] || reads(c.old_doc)) && (S.rulings[c.id].by === S.as || admin());
  }
  function corrections() { return STAFF[S.as] ? K.corrections(ix, S.msgs, S.gaps, S.rulings, STAFF, CH).filter(mayCorrect) : []; }
  function toldPeople(c) { return c.people.map(function (p) { return p.asker; }).filter(function (u, i, a) { return a.indexOf(u) === i; }); }
  function askWhom(c) { return c.kind === "answer" ? gapById(c.id).owner : S.rulings[c.id].by; }
  function toldIf(c, keep) {  // how many people a ruling for this side would have to be corrected
    var r = {}, win = c.keep.doc === keep ? c.keep : c.drop;
    r[c.id] = { both: false, keep: win, drop: win === c.keep ? c.drop : c.keep };
    var f = K.corrections(ix, S.msgs, [], r, STAFF, CH)[0];
    return f ? toldPeople(f).length : 0;
  }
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
    return conflicts().filter(maySettle).length + corrections().filter(function (c) { return c.kind === "ruling"; }).length + S.reviews.filter(function (r) { return r.state === "open" && r.owner === S.as; }).length;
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
  function homeChannel() { var c = Object.keys(CH).filter(function (x) { return has(CH[x].members, S.as); }); return !c.length ? "dm" : "c/" + (has(c, "ask-people-ops") ? "ask-people-ops" : c[0]); }
  var OPS = { jobs: "jobs", sources: "sources", integrations: "integrations", audit: "audit", roles: "roles", webhooks: "webhooks", api: "keys", settings: "service", logs: "logs" };
  function route() {
    var h = decodeURIComponent(location.hash.slice(1)), p = h.split("/"), to = null;
    if (!h) to = "home";
    else if (p[0] === "gaps" || p[0] === "demand") to = "questions";
    else if (p[0] === "gap") to = "questions/" + p[1];
    else if (p[0] === "doc") to = "pages/" + p[1] + (p[2] ? "/" + p[2] : "");
    else if (p[0] === "sources" || p[0] === "audit") to = "settings/" + p[0];
    else if (p[0] === "evals") to = "settings/quality";
    else if (p[0] === "ops") to = "settings/" + (OPS[p[1]] || "jobs");
    else if (p[0] === "tickets") {
      var t = S.tickets.filter(function (x) { return String(x.id) === p[1] || x.session === p[1]; })[0];
      to = "support" + (t ? "/" + t.session : "");
    } else if (!has(["home", "c", "dm", "questions", "pages", "access", "support", "settings"], p[0]) || (p[0] === "c" && !CH[p[1]])) to = "home";
    if (to !== null) { history.replaceState(null, "", "#" + to); p = to.split("/"); }
    return p;
  }
  // ---------- shell ----------
  function person(small) {
    var ids = Object.keys(STAFF).concat(["sam", "ivy"]);
    return '<label class="me' + (small ? " small" : "") + '">' + av(S.as) + '<span><span class="vh">Signed in as</span><select data-act="as" id="as">' + options(ids.map(function (u) { return [u, name(u)]; }), S.as) + "</select><small>" + esc(U[S.as] ? U[S.as].title : role(S.as)) + "</small></span>" + icon("chevron-down") + "</label>";
  }
  function nav(p) {
    function item(href, label, ic, count, on, what) { return '<a href="#' + href + '"' + (on ? ' aria-current="page"' : "") + '><span class="ico">' + icon(ic) + "</span><span>" + esc(label) + "</span>" + (count ? '<span class="count" aria-label="' + esc(count + " " + what) + '">' + count + "</span>" : "") + "</a>"; }
    var staff = !!STAFF[S.as], h = item("home", "Home", "house", 0, p[0] === "home");
    if (staff) h += item(p[0] === "c" || p[0] === "dm" ? p.join("/") : homeChannel(), "Chat", "messages-square", 0, p[0] === "c" || p[0] === "dm");
    if (staff || S.as === "sam") h += item("questions", "Questions", "circle-question-mark", waiting(), p[0] === "questions", "waiting for you");
    if (staff) h += item("pages", "Pages", "file-text", pagesTodo(), p[0] === "pages", "to look at") + item("access", "Access", "key-round", heldForMe().length, p[0] === "access", "to decide");
    if (can("ticket.read")) h += item("support", "Support", "headset", S.tickets.filter(function (t) { return t.status !== "solved"; }).length, p[0] === "support", "open tickets");
    return '<a class="logo" href="#home" aria-label="Lantern"><span class="mark">' + LAMP + '</span></a><nav class="nav" aria-label="Main">' + h + '</nav><div class="side-foot">' +
      (can("audit.read") ? '<div class="nav">' + item("settings", "Settings", "settings", 0, p[0] === "settings") + "</div>" : "") + '<a class="src" href="https://github.com/sibrahimpa1/slack-kb">Demo data</a></div>';
  }
  function head(t, right, sub) {
    return '<header class="head"><div class="grow"><h1 tabindex="-1">' + esc(t) + "</h1>" + (sub ? "<p>" + esc(sub) + "</p>" : "") + "</div>" + (right || "") +
      (can("audit.read") ? '<a class="btn icon gear" href="#settings" aria-label="Settings">' + icon("settings") + "</a>" : "") + person() + "</header>";
  }
  function card(ic, t, body, o) {
    o = o || {};
    return '<section class="card' + (o.flush ? " flush" : "") + (o.cls ? " " + o.cls : "") + '">' + (t ? '<div class="card-head"><h3 class="chip"><span class="ico">' + icon(ic) + "</span>" + esc(t) + "</h3>" + (o.note ? '<span class="muted small">' + esc(o.note) + "</span>" : "") + (o.end ? '<div class="end">' + o.end + "</div>" : "") + "</div>" : "") + body + "</section>";
  }
  function denied(t, why) { return head(t) + '<section class="card">' + empty(why, "lock") + "</section>"; }
  function split(t, side, detail, open, base, right, sub) {
    return head(t, right, sub) + '<div class="split' + (open ? " open" : "") + '"><nav class="card flush col" aria-label="' + esc(t) + ' list">' + side + '</nav><div class="detail">' + (open ? '<a class="btn sm up" href="#' + base + '/">' + icon("chevron-left") + "Back</a>" : "") + detail + "</div></div>";
  }
  function row(href, on, main, sub, o) {
    o = o || {};
    return '<a class="row" href="#' + href + '"' + (on ? ' aria-current="true"' : "") + ">" + (o.icon ? '<span class="ico ' + (o.tone || "") + '">' + icon(o.icon) + "</span>" : "") + '<span class="tx"><b>' + main + "</b>" + (sub ? "<small>" + sub + "</small>" : "") + "</span>" + (o.tag || "") + "</a>";
  }
  function section(t, rows) { return rows.length ? '<div class="sect"><h2>' + esc(t) + '<span class="n">' + rows.length + "</span></h2>" + rows.join("") + "</div>" : ""; }
  function finder(what) { return '<div class="search">' + icon("search") + '<input class="field" type="search" id="find" data-act="find" placeholder="Search" aria-label="Search ' + what + '" value="' + esc(V.find || "") + '"></div>'; }
  function facts(rows) { return '<dl class="facts">' + rows.filter(Boolean).map(function (r) { return "<div><dt>" + esc(r[0]) + "</dt><dd>" + r[1] + "</dd></div>"; }).join("") + "</dl>"; }
  function stack(us) { return '<span class="stack">' + us.slice(0, 4).map(av).join("") + (us.length > 4 ? '<span class="av c0">+' + (us.length - 4) + "</span>" : "") + "</span>"; }
  function bar(share, cls) { return '<svg class="bar ' + (cls || "") + '" viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true"><rect class="bg" width="100" height="8"/><rect class="fg" width="' + Math.max(share > 0 ? 2 : 0, Math.min(100, share * 100)).toFixed(1) + '" height="8"/></svg>'; }
  function donut(parts, big, small) {
    var r = 58, len = 2 * Math.PI * r, all = parts.reduce(function (a, x) { return a + x[1]; }, 0) || 1, at = 0;
    return '<div class="donut"><svg viewBox="0 0 150 150" role="img" aria-label="' + esc(parts.map(function (x) { return x[1] + " " + x[0]; }).join(", ")) + '"><circle class="track" cx="75" cy="75" r="' + r + '"/>' + parts.map(function (x) {
      if (!x[1]) return "";
      var w = x[1] / all * len, gap = w >= len - 1 ? 0 : 4, h = '<circle class="s-' + x[2] + '" cx="75" cy="75" r="' + r + '" stroke-dasharray="' + Math.max(1, w - gap).toFixed(2) + " " + (len - Math.max(1, w - gap)).toFixed(2) + '" stroke-dashoffset="' + (-at).toFixed(2) + '" transform="rotate(-90 75 75)"><title>' + esc(x[1] + " " + x[0]) + "</title></circle>";
      at += w;
      return h;
    }).join("") + '</svg><div class="mid"><b>' + esc(big) + "</b><small>" + esc(small) + '</small></div></div><ul class="legend">' + parts.map(function (x) { return "<li>" + (x[3] ? '<a href="#' + x[3] + '">' : "<span>") + '<i class="dot d-' + x[2] + '"></i>' + esc(cap(x[0])) + "<b>" + x[1] + "</b>" + (x[3] ? "</a>" : "</span>") + "</li>"; }).join("") + "</ul>";
  }

  // ---------- home ----------
  var KINDS = [["open", "Answered in the channel", "a"], ["private", "Answered privately", "b"], ["restricted", "Page not shared", "c"], ["unknown", "Not written down", "d"]];
  function kindOf(m) { return m.decision === "answer" ? (m.visibility === "channel" ? "open" : "private") : m.decision; }
  function seen() { return S.msgs.filter(function (m) { return admin() || m.asker === S.as || (m.channel && m.visibility === "channel" && has(CH[m.channel].members, S.as)); }); }
  function buckets(ms) {
    var out = {}, keys = [];
    ms.forEach(function (m) {
      var k = m.t === "Now" ? "Now" : m.t.slice(0, 3) + (+m.t.slice(3) < 30 ? "00" : "30");
      if (!out[k]) { out[k] = { label: k, n: {} }; keys.push(k); }
      out[k].n[kindOf(m)] = (out[k].n[kindOf(m)] || 0) + 1;
    });
    return keys.sort(function (a, b) { return a === "Now" ? 1 : b === "Now" ? -1 : a < b ? -1 : 1; }).map(function (k) { return out[k]; });
  }
  function drawChart() {
    var box = document.getElementById("chart");
    if (!box) return;
    var bs = buckets(seen()), W = Math.max(260, box.clientWidth), H = 236, L = 26, B = 26, max = 1;
    bs.forEach(function (b) { b.sum = KINDS.reduce(function (a, k) { return a + (b.n[k[0]] || 0); }, 0); max = Math.max(max, b.sum); });
    var step = max > 12 ? 5 : max > 5 ? 2 : 1, top = Math.ceil(max / step) * step, y = function (v) { return 10 + (H - B - 10) * (1 - v / top); }, slot = (W - L) / Math.max(1, bs.length), w = Math.min(44, slot * 0.58), h = "", v;
    for (v = 0; v <= top; v += step) h += '<path class="gridline" d="M' + L + " " + y(v) + "H" + W + '"/><text x="' + (L - 10) + '" y="' + (y(v) + 4) + '" text-anchor="end">' + v + "</text>";
    bs.forEach(function (b, i) {
      var x = L + slot * i + (slot - w) / 2, at = 0;
      h += '<clipPath id="cp' + i + '"><path d="M' + x + " " + y(0) + "V" + (y(b.sum) + 7) + "q0 -7 7 -7h" + (w - 14) + "q7 0 7 7V" + y(0) + 'Z"/></clipPath><g clip-path="url(#cp' + i + ')">';
      KINDS.forEach(function (k) {
        var c = b.n[k[0]] || 0;
        if (c) h += '<rect class="f-' + k[2] + (V.kind && V.kind !== k[0] ? " off" : "") + '" x="' + x + '" width="' + w + '" y="' + (y(at + c) + (at + c < b.sum ? 2 : 0)) + '" height="' + (y(at) - y(at + c) - (at + c < b.sum ? 2 : 0)) + '"/>';
        at += c;
      });
      h += "</g>";
      if (slot > 40 || i % 2 === 0) h += '<text x="' + (x + w / 2) + '" y="' + (H - 6) + '" text-anchor="middle">' + b.label + "</text>";
      h += '<rect class="hit" data-i="' + i + '" x="' + (L + slot * i) + '" y="0" width="' + slot + '" height="' + (H - B) + '"/>';
    });
    box.innerHTML = '<svg width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="Questions by half hour: ' + esc(bs.map(function (b) { return b.label + ", " + b.sum; }).join("; ")) + '"><defs><linearGradient id="ga" x2="0" y2="1"><stop stop-color="#e07a35"/><stop offset="1" stop-color="#b4501e"/></linearGradient><linearGradient id="gb" x2="0" y2="1"><stop stop-color="#fdc896"/><stop offset="1" stop-color="#f7a663"/></linearGradient></defs>' + h + '</svg><div class="tip" hidden></div>';
    var tip = box.querySelector(".tip");
    box.onpointerleave = function () { tip.hidden = true; };
    box.onpointermove = function (e) {
      var i = e.target.getAttribute && e.target.getAttribute("data-i");
      if (i === null) return;
      var b = bs[+i];
      tip.innerHTML = "<b>" + esc(b.label) + "</b>" + KINDS.filter(function (k) { return b.n[k[0]]; }).map(function (k) { return '<span><i class="dot d-' + k[2] + '"></i>' + k[1] + "<b>" + b.n[k[0]] + "</b></span>"; }).join("");
      tip.hidden = false;
      tip.style.left = Math.min(Math.max(0, L + slot * i + slot / 2 - tip.offsetWidth / 2), W - tip.offsetWidth) + "px";
      tip.style.top = Math.max(0, y(b.sum) - tip.offsetHeight - 8) + "px";
    };
  }
  function todos() {
    var out = [];
    if (STAFF[S.as]) {
      heldForMe().forEach(function (d) { out.push(["key-round", "bad", title(d), source(ix.docs[d]) + " opened it to " + groups(S.held[d].added), "access/" + d, "Decide"]); });
      corrections().forEach(function (c) { out.push(["message-circle-warning", "bad", n(toldPeople(c).length, "person was", "people were") + " told " + (c.was || "an answer that " + (c.now === null ? "was withdrawn" : "changed")), c.was ? "It is " + c.now + " now" : gapById(c.id).question, c.kind === "answer" ? "questions/" + c.id : "pages/" + c.doc, "Correct"]); });
      conflicts().filter(maySettle).forEach(function (c) { out.push(["scale", "warn", cap(c.keep.value) + " or " + c.drop.value, title(c.keep.doc) + " and " + title(c.drop.doc), "pages/" + c.keep.doc, "Compare"]); });
    }
    if (can("ticket.reply")) S.tickets.forEach(function (t) {
      var c = S.chats.filter(function (x) { return x.id === t.session; })[0];
      if (t.status !== "solved" && c && (t.priority === "high" || !admin())) out.push(["headset", t.priority === "high" ? "bad" : "accent", (c.turns[0] || { clean: "Conversation" }).clean, "Ticket #" + t.id + (t.priority === "high" ? ", urgent" : ""), "support/" + c.id, "Reply"]);
    });
    myGaps().filter(function (g) { return openGap(g) && g.owner === S.as; }).sort(function (a, b) { return people(b).length - people(a).length; }).forEach(function (g) { out.push(["circle-question-mark", "accent", g.question, n(people(g).length, "person", "people") + " waiting", "questions/" + g.id, "Answer"]); });
    S.reviews.forEach(function (r) { if (r.state === "open" && r.owner === S.as && ix.docs[r.doc]) out.push(["file-text", "", title(r.doc), reason(r), "pages/" + r.doc, "Review"]); });
    return out;
  }
  function todoCard(list, skip) {
    var rows = list.filter(function (t) { return t[4] !== skip; }), show = V.all ? rows : rows.slice(0, 5);
    return card("list-checks", "Needs you", rows.length ? '<div class="list">' + show.map(function (t) {
      return '<div><span class="ico ' + t[1] + '">' + icon(t[0]) + '</span><div class="tx"><b>' + esc(t[2]) + "</b><small>" + esc(t[3]) + '</small></div><a class="btn sm" href="#' + esc(t[4]) + '" aria-label="' + esc(t[5] + ": " + t[2]) + '">' + t[5] + "</a></div>";
    }).join("") + (rows.length > 5 ? '<div class="more">' + btn(V.all ? "Show fewer" : "Show all " + rows.length, "all", { cls: "btn ghost sm" }) + "</div>" : "") + "</div>" : empty("Nothing is waiting for " + first(S.as) + ".", "circle-check"), { flush: true, note: rows.length ? String(rows.length) : "" });
  }
  function hero(todo) {
    var g = myGaps().filter(function (x) { return openGap(x) && x.owner === S.as; }).sort(function (a, b) { return people(b).length - people(a).length || (a.id < b.id ? -1 : 1); })[0];
    if (g) {
      var draft = !g.answer && (g.thread || []).length && K.draft(g.thread, g.asker).text;
      return { href: "questions/" + g.id, html: '<section class="card hero"><span class="badge glass">Not written down</span><h2>' + esc(g.question) + "</h2><p>" + (draft ? "Colleagues answered in the thread. The draft is ready." : "Nobody has written this down.") + '</p><div class="who">' + stack(people(g)) + "<span>" + n(people(g).length, "person", "people") + ' waiting</span></div><a class="btn" href="#questions/' + esc(g.id) + '">' + (draft ? "Check the draft" : "Write the answer") + icon("arrow-right") + "</a></section>" };
    }
    if (!STAFF[S.as]) {
      var t = todo[0];
      return { href: t && t[4], html: t ? '<section class="card hero"><span class="badge glass">' + esc(t[3]) + "</span><h2>" + esc(t[2]) + '</h2><a class="btn" href="#' + esc(t[4]) + '">' + t[5] + icon("arrow-right") + "</a></section>" : "" };
    }
    return { href: "", html: '<section class="card hero"><span class="badge glass">Lantern</span><h2>What do you need to know?</h2><form data-form="ask" data-ch="" class="heroask"><label class="vh" for="q">Question</label><input class="field" id="q" autocomplete="off" maxlength="2000" placeholder="How much annual leave do I get?"><button class="btn">Ask' + icon("arrow-right") + "</button></form></section>" };
  }
  function home() {
    var todo = todos(), top = hero(todo), sub = todo.length ? n(todo.length, "thing needs", "things need") + " you" : "Nothing needs you";
    if (!STAFF[S.as]) return head("Home", "", S.as === "ivy" ? "" : sub) + '<div class="grid g-side">' + customers() + (top.html || quality()) + "</div>" + (S.as === "ivy" ? SET.audit("scroll-text") : todoCard(todo, top.href));
    var ms = seen(), count = {};
    ms.forEach(function (m) { count[kindOf(m)] = (count[kindOf(m)] || 0) + 1; });
    var got = (count.open || 0) + (count.private || 0), rate = ms.length ? Math.round(got / ms.length * 100) : 0;
    var chart = '<section class="card chartcard"><div class="plot"><div class="muted">' + (admin() ? "Questions today" : "Questions you can see today") + '</div><div class="big"><b>' + ms.length + '</b><span class="badge good">' + rate + '% answered</span></div><div id="chart"></div></div><div class="picks" role="group" aria-label="Highlight">' + KINDS.map(function (k) {
      return '<button type="button" class="pick" data-act="kind" data-k="' + k[0] + '" aria-pressed="' + (V.kind === k[0]) + '"><span><i class="dot d-' + k[2] + '"></i>' + k[1] + "</span><b>" + (count[k[0]] || 0) + "</b></button>";
    }).join("") + "</div></section>";
    var all = ix.list().filter(function (d) { return knows(d.id); }), cs = conflicts(), dis = {}, rev = 0, old = 0;
    cs.forEach(function (c) { dis[c.keep.doc] = dis[c.drop.doc] = 1; });
    all.forEach(function (d) { if (dis[d.id]) return; if (d.superseded_by) old++; else if (pageIssues(d)) rev++; });
    var bad = Object.keys(dis).length, ok = all.length - bad - rev - old;
    var pagesCard = card("file-text", "Pages", '<div class="ring">' + donut([["up to date", ok, "a", "pages"], ["disagree", bad, "bad", cs[0] ? "pages/" + cs[0].keep.doc : ""], ["to review", rev, "b", "pages"], ["archived", old, "c", "pages"]], String(all.length), "pages") + "</div>");
    return head("Home", "", sub) + '<div class="grid g-side">' + chart + top.html + '</div><div class="grid g-side">' + todoCard(todo, top.href) + pagesCard + "</div>" + '<div class="grid ' + (can("ticket.read") ? "g2" : "") + '">' + used(ms) + (can("ticket.read") ? customers() : "") + "</div>";
  }
  function used(ms) {
    var c = {};
    ms.forEach(function (m) { if (m.decision === "answer" && ix.docs[m.doc] && reads(m.doc)) c[m.doc] = (c[m.doc] || 0) + 1; });
    var ids = Object.keys(c).sort(function (a, b) { return c[b] - c[a] || (a < b ? -1 : 1); }).slice(0, 5);
    return card("book-open", "Most used pages", ids.length ? '<div class="bars">' + ids.map(function (id) {
      return '<a href="#pages/' + esc(id) + '"><span>' + esc(title(id)) + "</span><b>" + c[id] + "</b>" + bar(c[id] / c[ids[0]]) + "</a>";
    }).join("") + "</div>" : empty("No answers yet.", "book-open"), { note: "Answers today" });
  }
  function customers() {
    var k = { answer: 0, handoff: 0, refused: 0 };
    S.chats.forEach(function (c) { if (c.handoff) k.handoff++; else if (c.turns.some(function (t) { return t.kind === "refused"; })) k.refused++; else if (c.turns.length) k.answer++; });
    return card("headset", "Customers", '<div class="ring">' + donut([["answered", k.answer, "a", "support"], ["passed to a person", k.handoff, "b", "support"], ["refused", k.refused, "c", "support"]], String(k.answer + k.handoff + k.refused), "chats") + "</div>", { note: "Website chat" });
  }
  function quality() {
    var v = D.evals;
    return card("gauge", "Quality", '<div class="bars">' + [["Questions as expected", v.passed, v.total], ["Same question recognised", v.merge.right, v.merge.total], ["Contradictions recognised", v.conflicts.right, v.conflicts.total], ["Unhelpful pages flagged", v.health.right, v.health.total]].map(function (r) { return "<a href=\"#settings/quality\"><span>" + r[0] + "</span><b>" + r[1] + " of " + r[2] + "</b>" + bar(r[1] / r[2]) + "</a>"; }).join("") + "</div>");
  }

  // ---------- chat ----------
  function ruleText(c) {
    var d = ix.docs[c.other], t = TOPICS[(c.topic || E.topicOf(E.about(c.value + " " + title(c.other))))];
    if (!c.settled) return "Not settled: " + d.title + " says " + c.other_value + ". " + name(c.decider) + " decides.";
    return d.title + " says " + c.other_value + (c.rule === "owner" ? ". This page counts, " + first(c.decider) + " is responsible" + (t ? " for " + t.name.toLowerCase() : "") + "." : ", but is past its review date.");
  }
  function chatMsgs(ch) { return S.msgs.filter(function (m) { return ch ? m.channel === ch && (m.visibility === "channel" || m.asker === S.as) : !m.channel && m.asker === S.as; }); }
  function chat(p) {
    var ch = p[0] === "c" ? p[1] : null;
    if (!STAFF[S.as]) return denied("Chat", "Staff questions are for employees.");
    var mineCh = Object.keys(CH).filter(function (c) { return has(CH[c].members, S.as); });
    var seg = '<div class="seg" role="navigation" aria-label="Channels">' + mineCh.map(function (c) { return '<a href="#c/' + c + '"' + (c === ch ? ' aria-current="page"' : "") + ">" + icon("hash") + esc(c) + "</a>"; }).join("") + '<a href="#dm"' + (ch ? "" : ' aria-current="page"') + ">" + icon("lock") + "Direct</a></div>";
    if (ch && !has(CH[ch].members, S.as)) return head("Chat", seg) + '<section class="card">' + empty(first(S.as) + " isn't in #" + ch + ".", "lock") + "</section>";
    var ms = chatMsgs(ch), open = shown(ms);
    var tries = ch ? { "ask-people-ops": ["How much are meals on business travel?", "What is the salary band for an engineer L3?"], "eng-help": ["How many approving reviews does a change to main need?", "Who gets production access?"], "sales-floor": ["Who approves a 15% discount on a deal?", "Can I give a multi-year price lock?"] }[ch] :
      ["How long do I have to submit receipts for expenses?", "How much annual leave do I get?"];
    return head("Chat", seg) +
      '<div class="chatwrap' + (open ? " withpane" : "") + '"><section class="card flush chat"><div class="card-head"><span class="ico coin">' + icon(ch ? "hash" : "lock") + "</span><div><h2>" + esc(ch || "Direct message") + '</h2><p class="muted small">' + esc(ch ? CH[ch].topic : "Only you see this") + "</p></div>" + (ch ? '<div class="end">' + stack(CH[ch].members) + "</div>" : "") + '</div><div class="log" id="log" role="log" aria-label="Messages" tabindex="0">' + (thread(ms, ch, open) || empty("Ask something to start.", "message-circle")) + "</div>" +
      '<div class="ask"><div class="tries">' + tries.map(function (q) { return btn(q, "try", { cls: "try", data: { q: q } }); }).join("") + '</div><form data-form="ask" data-ch="' + esc(ch || "") + '"><label class="vh" for="q">Question</label><input class="field" id="q" autocomplete="off" maxlength="2000" placeholder="' + (ch ? "Ask in #" + esc(ch) : "Ask Lantern") + '"><button class="btn primary" aria-label="Ask">' + icon("send-horizontal") + "<span>Ask</span></button></form></div></section>" + pane(open) + "</div>";
  }
  function shown(ms) {  // the source beside the thread: the one that was opened, else the latest answer's on a wide screen
    if (V.pane === "none") return null;
    var c = V.pane;
    if (!c && window.matchMedia("(min-width: 1000px)").matches) ms.forEach(function (m) { if (m.decision === "answer" && ix.docs[m.doc] && reads(m.doc)) c = m.chunks[0]; });
    var id = c && c.split("#")[0];
    return id && ix.docs[id] && reads(id) ? c : null;
  }
  function message(m, open) {
    var g = m.gap && S.gaps.filter(function (x) { return x.id === m.gap; })[0], b = "", tags = "", conf = m.confidence || "high";
    if (m.decision === "answer") {
      if (m.visibility === "ephemeral") tags += status("", "Only you see this", "lock");
      tags += status(conf === "high" ? "good" : conf === "low" ? "bad" : "warn", cap(conf) + " confidence", "gauge");
      var fixes = m.corrected || [];
      if (fixes.length) tags = status("warn", "Corrected", "history");
      b = '<p class="ans' + (fixes.length ? " old" : "") + '">' + esc(m.text) + "</p>" + (m.conflict && !fixes.length && ix.docs[m.conflict.other] ? '<p class="note warn">' + icon("scale") + "<span>" + esc(ruleText(m.conflict)) + (reads(m.conflict.other) ? ' <a href="#pages/' + esc(m.conflict.other) + '">Compare</a>' : "") + "</span></p>" : "") +
        (m.stale ? '<p class="note warn">' + icon("clock-alert") + "<span>The page was due for review on " + esc(date((ix.docs[m.doc] || {}).review_by || NOW)) + ".</span></p>" : "") + '<div class="srcs">' + m.chunks.map(function (c) {
          var id = c.split("#")[0], d = ix.docs[id];
          if (!d) return '<span class="source gone">' + icon("archive") + "<span><b>Page withdrawn</b></span></span>";
          if (!reads(id)) return '<span class="source gone">' + icon("lock") + "<span><b>" + (knows(id) ? esc(d.title) : "A page") + "</b><small>No longer shared with you</small></span></span>";
          return '<button type="button" class="source" data-act="pane" data-c="' + esc(c) + '" aria-expanded="' + (c === open) + '">' + icon("file-text") + "<span><b>" + esc(d.title) + "</b><small>" + esc(source(d) + ", " + date(d.updated)) + "</small></span></button>";
        }).join("") + '</div><div class="fb">' + [["helpful", "Helpful", "thumbs-up"], ["not_helpful", "Not helpful", "thumbs-down"], ["outdated", "Outdated", "history"]].map(function (k) {
          var c = m.feedback.filter(function (f) { return f[1] === k[0]; }).length, me = m.feedback.some(function (f) { return f[1] === k[0] && f[0] === S.as; });
          return btn(k[1], "react", { cls: "react", icon: k[2], count: c, pressed: me, data: { m: m.id, k: k[0] } });
        }).join("") + "</div>";
    } else if (m.decision === "restricted") {
      tags = status("bad", "Not shared", "lock");
      b = '<p class="ans">' + esc(title(m.doc)) + " covers this, but isn't shared with " + (m.asker === S.as ? "you" : esc(first(m.asker))) + ". Ask " + esc(name((ix.docs[m.doc] || { owner: m.owner }).owner)) + '.</p><div class="fb"><a class="react" href="#access/' + esc(m.doc) + '">' + icon("key-round") + "Why</a></div>";
    } else {
      var own = g ? g.owner : m.owner, thread = g && g.thread && m.channel && g.channel === m.channel && g.question === m.question ? g.thread : [];
      tags = g && g.state === "published" ? status("good", "Answered since", "check") : status("warn", "Not written down", "circle-question-mark");
      b = '<p class="ans">' + (g && g.state === "published" ? esc(g.answer) : esc(name(own)) + " has the question" + (g && people(g).length > 1 ? ", and " + n(people(g).length, "person is", "people are") + " waiting." : ".")) + "</p>";
      if (thread.length) b += threadView(thread);
      if (g && (admin() || g.owner === S.as) && g.state !== "published") b += '<div class="fb"><a class="btn sm" href="#questions/' + esc(g.id) + '">' + (thread.length ? "Turn into a page" : "Open question") + icon("arrow-right") + "</a></div>";
    }
    return '<article class="m">' + av(m.asker) + '<div><div class="who"><b>' + esc(name(m.asker)) + "</b><time>" + esc(m.t) + "</time></div><p>" + esc(m.question) + '</p></div></article><article class="m bot' + (open && m.chunks && has(m.chunks, open) ? " on" : "") + '"><span class="av lamp">' + LAMP + '</span><div class="reply"><div class="who"><b>Lantern</b>' + tags + "</div>" + b + "</div></article>";
  }
  function thread(ms, ch, open) {  // corrections stand where they were sent, after the messages that were there then
    var notes = S.notes.filter(function (f) { return f.channel === (ch || null) && (ch || f.asker === S.as); }), at = 0, out = "";
    ms.forEach(function (m) {
      for (; at < notes.length && notes[at].after <= S.msgs.indexOf(m); at++) out += noteView(notes[at]);
      out += message(m, open);
    });
    return out + notes.slice(at).map(noteView).join("");
  }
  function noteView(f) {
    return '<article class="m bot note-m"><span class="av lamp">' + LAMP + '</span><div class="reply"><div class="who"><b>Lantern</b>' + status("warn", "Correction", "history") + "<time>Now</time></div><p>" + esc((f.channel ? name(f.asker) + ": " : "") + f.question) + "</p>" + fixView(f) + "</div></article>";
  }
  function fixView(f) {
    var c = f.text && f.chunks[0], d = c && ix.docs[c.split("#")[0]];
    return '<div class="fixed">' + (f.was && f.now ? swap(f) : "") + '<p class="ans">' + esc(f.text || (f.was ? cap(f.was) + " is no longer right. Ask " + name(f.ask) + "." : "This answer was withdrawn. " + name(f.ask) + " can tell you more.")) + "</p>" +
      (d && reads(d.id) ? '<button type="button" class="source" data-act="pane" data-c="' + esc(c) + '">' + icon("file-text") + "<span><b>" + esc(d.title) + "</b><small>" + esc(source(d) + ", " + date(d.updated)) + "</small></span></button>" : "") + "</div>";
  }
  function threadView(thread, mark) {
    return '<div class="thread">' + thread.map(function (r, i) { var x = mark ? mark(r, i) : ["", ""]; return '<div class="tm ' + x[0] + '">' + av(r.by) + "<div><b>" + esc(name(r.by)) + "</b><p>" + esc(r.text) + "</p>" + x[1] + "</div></div>"; }).join("") + "</div>";
  }
  function pageText(d, hit) {
    return d.sections.map(function (s, i) { return '<div class="sec' + (hit === i + 1 ? " hit" : "") + '"><h3>' + esc(s[0]) + "</h3><p>" + (hit === i + 1 ? "<mark>" + esc(s[1]) + "</mark>" : esc(s[1])) + "</p></div>"; }).join("");
  }
  function pane(c) {
    if (!c) return "";
    var id = c.split("#")[0], d = ix.docs[id];
    return '<aside class="card flush pane" aria-label="Source"><div class="panehead"><span class="ico coin">' + icon(SRC[d.source] || "file-text") + "</span><div><h2>" + esc(d.title) + '</h2><p class="muted small">' + esc(source(d) + ", " + d.path) + "</p></div>" + btn("", "closepane", { cls: "btn icon ghost", icon: "x", label: "Close" }) + '</div><div class="sheet">' + pageText(d, +c.split("#")[1]) + '</div><div class="panefoot">' + av(d.owner) + "<span><b>" + esc(name(d.owner)) + "</b><small>Updated " + esc(date(d.updated)) + '</small></span><a class="btn sm" href="#pages/' + esc(id) + '">Open page</a></div></aside>';
  }

  // ---------- questions ----------
  var GS = { open: ["warn", "Open"], assigned: ["warn", "Open"], answered: ["accent", "Draft"], published: ["good", "Published"], dismissed: ["", "Dismissed"] };
  function questions(p) {
    if (!STAFF[S.as] && S.as !== "sam") return denied("Questions", "Questions are for employees and support.");
    var all = myGaps();
    var order = function (a, b) { return people(b).length - people(a).length || (a.id < b.id ? -1 : 1); };
    var me = all.filter(function (g) { return openGap(g) && g.owner === S.as; }).sort(order), rest = all.filter(function (g) { return openGap(g) && g.owner !== S.as; }).sort(order), done = all.filter(function (g) { return !openGap(g); });
    var cur = all.filter(function (g) { return g.id === p[1]; })[0];
    if (p[1] && !cur) return split("Questions", side(null), cardEmpty("This question isn't yours to see.", "lock"), true, "questions");
    var show = cur || (p.length < 2 ? me[0] || rest[0] || done[0] : null);
    function side(c) {
      var r = function (g) { return row("questions/" + g.id, c && g.id === c.id, esc(g.question), esc(g.owner === S.as ? g.kind === "help center gap" ? "Website visitor" : "Asked by " + first(g.asker) : name(g.owner)), { tag: '<span class="demand" title="People waiting">' + icon("users") + people(g).length + "</span>" }); };
      var f = function (g) { return row("questions/" + g.id, c && g.id === c.id, esc(g.question), "", { tag: status(GS[g.state][0], GS[g.state][1]) }); };
      return section("Yours", me.map(r)) + section("With others", rest.map(r)) + section("Closed", done.map(f)) || empty("No questions for " + first(S.as) + ".", "circle-check");
    }
    return split("Questions", side(show), show ? gapView(show) : cardEmpty(all.length ? "Choose a question." : "Nothing is waiting for an answer.", "circle-check"), !!cur, "questions");
  }
  function edit(g) {
    if (!V.edit[g.id]) {
      var d = K.draft(g.thread || [], g.asker);
      V.edit[g.id] = { text: g.answer || d.text, groups: g.groups || ["all_staff"], reason: "" };
    }
    return V.edit[g.id];
  }
  function checks(attr, act, on, legend) {
    return '<fieldset class="checks" ' + attr + '><legend' + (legend ? "" : ' class="vh"') + ">" + (legend || "Shared with") + "</legend>" + Object.keys(G).map(function (k) { return '<label><input type="checkbox" data-act="' + act + '" value="' + k + '"' + (has(on, k) ? " checked" : "") + "><span>" + icon("check") + esc(G[k]) + "</span></label>"; }).join("") + "</fieldset>";
  }
  function gapView(g) {
    var e = edit(g), pub = g.kind === "help center gap", d = K.draft(g.thread || [], g.asker);
    var others = g.asks.map(function (a) { return a.question; }).filter(function (q, i, all) { return q !== g.question && all.indexOf(q) === i; });
    var h = '<section class="card title"><div class="tags">' + status(GS[g.state][0], GS[g.state][1]) + (openGap(g) ? status("", n(people(g).length, "person", "people") + " waiting", "users") : "") + "</div>" + '<h2 class="dt">' + esc(g.question) + "</h2>" + (others.length ? '<p class="muted">Also asked as: ' + esc(others.join(" / ")) + "</p>" : "") +
      facts([["Waiting", stack(people(g)) + esc(list(people(g).map(first)))], ["Owner", av(g.owner) + esc(name(g.owner))], g.due && openGap(g) && ["Moves on", esc(date(g.due))]]) + "</section>";
    corrections().forEach(function (c) { if (c.id === g.id) h += correctionView(c); });
    if (g.state === "published") return h + card("badge-check", "Answer", '<p class="lead">' + esc(g.answer) + '</p><p class="muted">Readers: ' + esc(groups(pub ? ["public"] : g.groups)) + (g.override ? ". Published anyway by " + esc(name(g.override.by)) + ": " + esc(g.override.reason) : "") + '</p><div class="acts">' + (pub ? "" : '<a class="btn" href="#pages/' + esc(g.doc) + '">Open page</a>') + btn("Withdraw", "retract", { data: { g: g.id } }) + "</div>");
    if (g.state === "dismissed") return h + card("archive", "Dismissed", "<p>" + esc(g.reason || "") + "</p>" + (admin() ? '<div class="acts">' + btn("Reopen", "reopen", { data: { g: g.id } }) + "</div>" : ""));
    var write = card("pencil", "Answer", '<label class="vh" for="answer">Answer</label><textarea class="field" id="answer" data-g="' + esc(g.id) + '" rows="5" maxlength="5000" placeholder="Write the answer">' + esc(e.text) + "</textarea>" +
      (pub ? "" : checks('data-g="' + esc(g.id) + '"', "reader", e.groups, "Readers")) + '<div id="check">' + checkView(g) + "</div>", { note: pub ? "For customers, in the help center" : d.text && e.text === d.text ? "Drafted from the thread" : "" });
    var aside = "";
    if ((g.thread || []).length) aside += card("messages-square", "Thread", threadView(g.thread, function (m, i) {
      var used = d.used.some(function (u) { return u.message === i; }), out = d.left_out.filter(function (x) { return x.message === i; }).map(function (x) { return x.why; }).filter(function (x, k, a) { return a.indexOf(x) === k; });
      return [used ? "used" : "dim", out.length ? "<small>Left out: " + esc(out.join(", ")) + "</small>" : ""];
    }));
    var know = "";
    if (admin() && !pub) know = card("route", "Who may know", '<div class="list">' + K.candidates(ix, g.question, S.gaps, STAFF, g.asker, g.tried || []).map(function (c) {
      var why = c.why.map(function (w) { return w.kind === "owns" ? "Owns " + (knows(w.doc) ? title(w.doc) : "a related page") : w.kind === "topic" ? "Responsible for " + TOPICS[w.topic].name.toLowerCase() : "Answered " + n(w.n, "similar question"); });
      return "<div>" + av(c.user) + '<div class="tx"><b>' + esc(name(c.user)) + "</b><small>" + esc(why.join(", ") || (c.out ? "" : "Nothing similar")) + (c.out ? (why.length ? ". " : "") + esc(cap(c.out.replace(/\d{4}-\d\d-\d\d/, date))) : "") + (c.load ? ". " + n(c.load, "open question") : "") + "</small></div>" + (c.user === g.owner ? status("accent", "Owner") : c.out === "asked it" ? "" : btn("Hand over", "assign", { cls: "btn sm", data: { g: g.id, to: c.user }, label: "Hand over to " + name(c.user) })) + "</div>";
    }).join("") + "</div>", { flush: true });
    return h + '<div class="' + (aside ? "two" : "") + '"><div class="stackv">' + write + know + (admin() ? '<div class="acts">' + btn("Dismiss question", "dismiss", { cls: "btn ghost sm", icon: "archive", data: { g: g.id } }) + "</div>" : "") + "</div>" + (aside ? '<div class="stackv">' + aside + "</div>" : "") + "</div>";
  }
  function check(g) { var e = edit(g); return K.check(ix, g, e.text, e.groups, S.msgs, S.answer, STAFF, CH, helpIx); }
  function checkView(g) {
    var e = edit(g), pub = g.kind === "help center gap", IC = { bad: "x", warn: "triangle-alert", ok: "check" };
    if (!e.text.trim()) return '<div class="acts">' + btn("Publish", "publish", { cls: "btn primary", off: true }) + "</div>";
    if (!pub && !e.groups.length) return '<ul class="found"><li class="bad">' + icon("x") + '<span>Choose who can read it</span></li></ul><div class="acts">' + btn("Publish", "publish", { cls: "btn primary", off: true }) + "</div>";
    var r = check(g), li = [], good = r.answers.filter(function (a) { return a.found && a.readable; });
    function add(k, t) { li.push('<li class="' + k + '">' + icon(IC[k]) + "<span>" + t + "</span></li>"); }
    r.leaks.forEach(function (x) { add("bad", reads(x.doc) ? "“" + esc(x.sentence) + "” repeats " + esc(title(x.doc)) + ", which " + (pub ? "customers" : "some readers") + " can't open" : "“" + esc(x.sentence) + "” repeats a page some readers can't open"); });
    r.changed.forEach(function (c) { if (admin() || c.asker === S.as) add("bad", "Takes over “" + esc(c.question) + "” from " + esc(knows(c.before.doc) ? title(c.before.doc) : "another page")); else add("bad", "Takes over an answer someone else gets today"); });
    r.conflicts.forEach(function (c) { var o = c.keep.doc === "FAQ-" + g.id.slice(2) ? c.drop : c.keep, m = o === c.keep ? c.drop : c.keep; add(c.settled && o === c.keep ? "bad" : "warn", reads(o.doc) ? "Says " + esc(m.value) + ", " + esc(title(o.doc)) + " says " + esc(o.value) : "Contradicts another page"); });
    r.answers.forEach(function (a) { if (!a.found) add(has(r.blockers, "not found") ? "bad" : "warn", "Not found by “" + esc(a.question) + "”"); else if (!a.readable) add("warn", esc(first(a.asker)) + " asked and can't read it"); });
    if (good.length) add("ok", "Answers " + (pub ? "the visitor" : esc(list(good.map(function (a) { return first(a.asker); }).filter(function (x, i, a) { return a.indexOf(x) === i; })))));
    var leak = has(r.blockers, "leak"), stop = r.blockers.length > 0, h = '<ul class="found" aria-label="Check">' + li.join("") + "</ul>";
    if (stop && !leak && admin()) h += '<div class="over"><label for="reason">Reason to publish anyway</label><input class="field" id="reason" data-g="' + esc(g.id) + '" value="' + esc(e.reason) + '" maxlength="500"></div>';
    return h + '<div class="acts">' + btn(stop ? "Publish anyway" : "Publish", "publish", { cls: "btn primary", off: leak || (stop && !(admin() && e.reason.trim())), data: { g: g.id } }) + "</div>";
  }

  // ---------- pages ----------
  function pages(p) {
    if (!STAFF[S.as]) return denied("Pages", "Company pages are for employees.");
    var cs = conflicts(), cur = p[1] ? ix.docs[p[1]] : null, all = ix.list().filter(function (d) { return knows(d.id); });
    var todo = {}; cs.forEach(function (c) { todo[c.keep.doc] = todo[c.drop.doc] = 1; });
    var seen = {}, pairs = []; cs.forEach(function (c) { [[c.keep, c.drop, c], [c.drop, c.keep, c]].forEach(function (s) { if (!seen[s[0].doc]) { seen[s[0].doc] = 1; pairs.push(s); } }); });
    if (p[1] && (!cur || !knows(p[1]))) return split("Pages", side(null), cardEmpty("There's no page here for " + first(S.as) + ".", "lock"), true, "pages");
    var show = cur || (p.length < 2 ? (cs[0] ? ix.docs[cs[0].keep.doc] : all[0]) : null);
    function side(c) {
      var r = function (d, sub, tone) { return row("pages/" + d.id, c && d.id === c.id, esc(d.title), esc(sub || source(d)), { icon: reads(d.id) ? SRC[d.source] || "file-text" : "lock", tone: tone }); };
      return finder("pages") + section("Disagree", pairs.map(function (x) { return row("pages/" + x[0].doc, c && x[0].doc === c.id, esc(title(x[0].doc)), esc(cap(x[0].value) + ", not " + x[1].value), { icon: "scale", tone: "bad" }); })) +
        section("To review", all.filter(function (d) { return pageIssues(d) && !todo[d.id]; }).map(function (d) { return r(d, name(d.owner), "warn"); })) +
        section("Up to date", all.filter(function (d) { return !d.superseded_by && !todo[d.id] && !pageIssues(d); }).map(function (d) { return r(d); })) + section("Archived", all.filter(function (d) { return d.superseded_by && !todo[d.id] && !pageIssues(d); }).map(function (d) { return r(d); }));
    }
    return split("Pages", side(show), show ? pageView(show, +p[2] || 0) : cardEmpty("Choose a page.", "file-text"), !!cur, "pages");
  }
  function conflictView(c) {
    function half(s) {
      var d = ix.docs[s.doc], wins = c.settled && s === c.keep, told = toldIf(c, (s === c.keep ? c.drop : c.keep).doc);
      return '<div class="half' + (wins ? " wins" : "") + '"><div class="tags">' + (wins ? status("good", "Used in answers", "check") : status("", c.settled ? "Not used" : "Undecided")) + (d.review_by < NOW ? status("warn", "Past review") : "") + '</div><p class="val">' + esc(cap(s.value)) + "</p><p>" + esc(s.sentence) + '</p><div class="by">' + av(d.owner) + '<span><a href="#pages/' + esc(s.doc) + '">' + esc(d.title) + "</a><small>" + esc(name(d.owner) + ", " + date(d.updated)) + "</small></span></div>" + (maySettle(c) && told ? '<p class="note warn">' + icon("message-circle-warning") + "<span>" + n(told, "person was", "people were") + " told this</span></p>" : "") + (maySettle(c) ? btn("Use " + s.value, "settle", { cls: "btn" + (wins ? " primary" : ""), data: { c: c.id, keep: s.doc } }) : "") + "</div>";
    }
    var t = c.topic ? TOPICS[c.topic].name.toLowerCase() : "this", why = c.rule === "owner" ? name(c.decider) + " is responsible for " + t + ", so that page counts." : c.rule === "in date" ? "The other page is past its review date." : "Answers show both until " + name(c.decider) + " decides.";
    return card("scale", "Pages disagree", '<div class="halves">' + half(c.keep) + '<span class="vs" aria-hidden="true">or</span>' + half(c.drop) + '</div><div class="acts between"><span class="muted">' + esc(why) + "</span>" + (maySettle(c) ? btn("Both are right", "settle", { cls: "btn ghost sm", data: { c: c.id, keep: "both" } }) : "") + "</div>");
  }
  function swap(c) { return c.was ? '<p class="swap"><s>' + esc(cap(c.was)) + "</s>" + icon("arrow-right") + "<b>" + esc(cap(c.now)) + "</b></p>" : ""; }
  function correctionView(c) {
    var who = toldPeople(c), p = c.people[0], see = admin(), text = K.correction(c, p, c.doc ? title(c.doc) : "", name(askWhom(c)));
    var rows = see ? c.people.map(function (x) {
      return "<div>" + av(x.asker) + '<div class="tx"><b>' + esc(name(x.asker)) + "</b><small>" + esc(x.question) + "</small></div>" + status("", x.channel || "Direct message", x.channel ? "hash" : "lock") + "</div>";
    }).join("") : "";
    return card("message-circle-warning", c.was ? "Told the old figure" : c.now === null ? "Told an answer that was withdrawn" : "Told the old answer",
      '<div class="fix"><div class="told">' + swap(c) + (rows ? '<div class="list">' + rows + "</div>" : "") + '</div><div class="preview"><span class="av lamp">' + LAMP + '</span><p><b>Lantern</b>' + esc(see ? text : text.replace(/ to “.*”\n/, ": ")) + "</p></div></div>" +
      '<div class="acts">' + btn("Correct " + (who.length === 1 && see ? first(who[0]) : n(who.length, "person", "people")), "correct", { cls: "btn primary", icon: "send-horizontal", data: { c: c.id } }) + "</div>", { cls: "alert", note: n(who.length, "person", "people") });
  }
  function reason(r) { return cap(r.reason.replace(/\d{4}-\d\d-\d\d/g, date).replace(/by (\w+)/g, function (x, u) { return U[u] ? "by " + first(u) : x; })); }
  function pageView(d, hit) {
    var open = S.reviews.filter(function (r) { return r.doc === d.id && r.state === "open"; }), boss = d.owner === S.as || admin(), late = d.review_by < NOW && !d.superseded_by;
    var h = '<section class="card title"><div class="tags">' + status("", source(d), SRC[d.source]) + (d.superseded_by ? status("", "Archived", "archive") : late ? status("warn", "Past review", "clock-alert") : status("good", "Up to date", "check")) + '</div><h2 class="dt">' + esc(d.title) + "</h2>" +
      facts([["Owner", av(d.owner) + esc(name(d.owner))], ["Updated", esc(date(d.updated))], ["Review by", esc(date(d.review_by))], ["Readers", '<a href="#access/' + esc(d.id) + '">' + esc(groups(d.groups)) + "</a>"]]) + "</section>";
    if (!reads(d.id)) return h + cardEmpty("Not shared with " + first(S.as) + ". Ask " + name(d.owner) + ".", "lock");
    conflicts().forEach(function (c) { if (c.keep.doc === d.id || c.drop.doc === d.id) h += conflictView(c); });
    Object.keys(S.rulings).forEach(function (k) {
      var r = S.rulings[k];
      if ((r.keep.doc !== d.id && r.drop.doc !== d.id) || !reads(r.keep.doc) || !reads(r.drop.doc)) return;
      h += line("badge-check", "good", r.both ? title(r.keep.doc) + " and " + title(r.drop.doc) + " are both right" : r.keep.value + " counts, not " + r.drop.value + " from " + title(r.drop.doc), "Decided by " + name(r.by), r.by === S.as || admin() ? btn("Reopen", "unsettle", { cls: "btn sm", data: { c: k } }) : "");
    });
    corrections().forEach(function (c) { if (c.kind === "ruling" && (c.doc === d.id || c.old_doc === d.id)) h += correctionView(c); });
    open.forEach(function (r) {
      h += line("clock-alert", "warn", reason(r), "Review for " + name(r.owner), boss ? btn("Still correct", "review", { cls: "btn sm primary", data: { r: r.id, ok: 1 } }) + btn("Fixed at the source", "review", { cls: "btn sm", data: { r: r.id, ok: "" } }) : "");
    });
    h += card("book-open", "Page", '<div class="sheet">' + pageText(d, hit) + "</div>", { note: d.path });
    if (boss) {
      var a = health(d.id);
      if (a.answers.length) h += table(["Question", "Asked by", "Reactions"], a.answers.slice(-8).reverse().map(function (m) { return ["<b>" + esc(m.question) + "</b>", esc(admin() ? name(m.asker) : "A colleague"), m.feedback.map(function (f) { return status(f[1] === "helpful" ? "good" : "bad", cap(f[1].replace("_", " "))); }).join(" ") || '<span class="muted">None</span>']; }), { icon: "message-circle", title: "Used in answers", note: a.all ? a.bad + " of " + n(a.all, "reader") + " not satisfied" : "" });
    }
    return h;
  }
  function line(ic, tone, main, sub, acts) { return '<section class="card line"><span class="ico ' + tone + '">' + icon(ic) + '</span><div class="tx"><b>' + esc(main) + "</b><small>" + esc(sub) + "</small></div>" + (acts ? '<div class="acts">' + acts + "</div>" : "") + "</section>"; }

  // ---------- access ----------
  function access(p) {
    if (!STAFF[S.as]) return denied("Access", "Company pages are for employees.");
    var held = heldForMe(), all = ix.list().filter(function (d) { return knows(d.id) && !d.superseded_by; }), tr = p[1] === "trace" && admin();
    var cur = !tr && p[1] ? ix.docs[p[1]] : null;
    var right = admin() ? '<a class="btn' + (tr ? " primary" : "") + '" href="#access/trace">' + icon("route") + "Trace a question</a>" : "";
    if (!tr && p[1] && (!cur || !knows(p[1]))) return split("Access", side(null), cardEmpty("There's no page here for " + first(S.as) + ".", "lock"), true, "access", right);
    var show = cur || (p.length < 2 ? ix.docs[held[0]] || all[0] : null);
    function side(c) {
      return finder("pages") + section("Waiting for you", held.map(function (id) { return row("access/" + id, !tr && c && c.id === id, esc(title(id)), "Opened to " + esc(groups(S.held[id].added)), { icon: "key-round", tone: "bad" }); })) +
        section("Pages", all.filter(function (d) { return !has(held, d.id); }).map(function (d) { return row("access/" + d.id, !tr && c && d.id === c.id, esc(d.title), esc(groups(d.groups)), { icon: reads(d.id) ? "users" : "lock" }); }));
    }
    return split("Access", side(show), tr ? traceView() : show ? accessView(show) : cardEmpty("Choose a page.", "key-round"), !!cur || tr, "access", right);
  }
  function impactView(id, gs) {
    var r = K.impact(ix, id, gs, S.msgs, S.answer, STAFF, CH);
    var who = function (us) { return us.length ? stack(us) + esc(list(us.map(first))) : "Nobody"; };
    var h = facts([["Gain access", who(r.gain)], ["Lose access", who(r.lose)], (r.open_in.length || r.closed_in.length) && [r.open_in.length ? "Quoted openly in" : "No longer quoted in", esc(list((r.open_in.length ? r.open_in : r.closed_in).map(function (c) { return "#" + c; })))], ["Past answers that change", '<b class="numb">' + r.answers.length + "</b>"]]);
    var say = function (x) { return x.decision === "answer" ? (knows(x.doc) ? title(x.doc) : "Another page") + (x.visibility === "ephemeral" ? " (private)" : "") : x.decision === "restricted" ? "Not shared" : "No answer"; };
    if (admin() && r.answers.length) h += '<div class="changes">' + r.answers.map(function (a) { return "<div>" + av(a.asker) + '<div class="tx"><b>' + esc(a.question) + "</b><small>" + esc(name(a.asker)) + '</small></div><span class="flow">' + status("", say(a.before)) + icon("arrow-right") + status("accent", say(a.after)) + "</span></div>"; }).join("") + "</div>";
    return h;
  }
  function accessView(d) {
    var boss = d.owner === S.as || admin(), held = S.held[d.id];
    var h = '<section class="card title"><div class="tags">' + status("", source(d), SRC[d.source]) + (reads(d.id) ? status("good", "You can read it", "eye") : status("bad", "Not shared with you", "lock")) + '</div><h2 class="dt">' + esc(d.title) + "</h2>" + facts([["Owner", av(d.owner) + esc(name(d.owner))], ["Shared with", esc(groups(d.groups))], reads(d.id) && ["Page", '<a href="#pages/' + esc(d.id) + '">Open</a>']]) + "</section>";
    var e = K.explain(ix, S.as, d.id, STAFF, CH, null);
    if (!boss) return h + line(e.can ? "eye" : "lock", e.can ? "good" : "bad", e.can ? "You can read this as part of " + groups(e.via) : "It's open to " + groups(d.groups), e.can ? "" : name(d.owner) + " can share it", "") + channelsView(d);
    if (held && held.state === "waiting" && mayShare(d.id)) h += card("key-round", source(d) + " now shares this with " + groups(held.added), impactView(d.id, held.groups) + '<div class="acts">' + btn("Keep closed", "refuse", { cls: "btn primary", icon: "lock", data: { d: d.id } }) + btn("Allow", "allow", { data: { d: d.id } }) + "</div>", { cls: "alert" });
    if (held && held.state === "refused") h += line("lock", "good", "Kept closed for " + groups(held.added), "Still open in " + source(d) + ". Decided by " + name(held.by), "");
    h += card("users", "Readers", '<div class="people">' + Object.keys(STAFF).map(function (u) {
      var x = K.explain(ix, u, d.id, STAFF, CH, null);
      return '<div class="' + (x.can ? "" : "no") + '">' + av(u) + '<div class="tx"><b>' + esc(name(u)) + "</b><small>" + esc(x.can ? groups(x.via) : "Not in " + (d.groups.length > 1 ? d.groups.slice(0, -1).map(function (g) { return G[g]; }).join(", ") + " or " + G[d.groups[d.groups.length - 1]] : groups(d.groups))) + "</small></div>" + status(x.can ? "good" : "", x.can ? "Can read" : "No access") + "</div>";
    }).join("") + "</div>") + channelsView(d);
    var gs = V.tryGroups[d.id] || d.groups, changed = gs.slice().sort().join() !== d.groups.slice().sort().join();
    h += card("sliders-horizontal", "What if it were shared with", checks('data-d="' + esc(d.id) + '"', "whatif", gs) + (changed ? impactView(d.id, gs) : ""));
    var acl = held ? null : D.acl[d.id];
    if (acl) h += table(["Shared with", "Counts as"], acl.map(function (a) { var g = D.mapping[d.source][a]; return ["<code>" + esc(a) + "</code>", g ? esc(G[g]) : status("warn", "Ignored, unknown here")]; }), { icon: "share-2", title: "Sharing in " + source(d) });
    return h;
  }
  function channelsView(d) {
    var cs = Object.keys(CH).filter(function (c) { return admin() || has(CH[c].members, S.as); });
    return card("hash", "In channels", '<div class="people">' + cs.map(function (c) {
      var x = K.explain(ix, S.as, d.id, STAFF, CH, c);
      return '<div><span class="ico">' + icon("hash") + '</span><div class="tx"><b>' + esc(c) + "</b><small>" + esc(x.in_channel ? "Everyone can read it" : list(x.blockers.map(first)) + " can't read it") + "</small></div>" + status(x.in_channel ? "good" : "", x.in_channel ? "Openly" : "Privately") + "</div>";
    }).join("") + "</div>");
  }
  function traceView() {
    var t = V.trace, h = card("route", "Trace a question", '<h2 class="dt vh">Trace a question</h2><form data-form="trace" class="traceform"><div class="wide"><label for="tq">Question</label><input class="field" id="tq" maxlength="2000" value="' + esc(t.q) + '"></div><div><label for="tp">Person</label><select class="field" id="tp">' + options(Object.keys(STAFF).map(function (u) { return [u, name(u)]; }), t.person) + '</select></div><div><label for="tc">Where</label><select class="field" id="tc">' + options([["", "Direct message"]].concat(Object.keys(CH).map(function (c) { return [c, "#" + c]; })), t.channel) + '</select></div><button class="btn primary">Trace</button></form>');
    if (!t.q.trim()) return h;
    if (t.channel && !has(CH[t.channel].members, t.person)) return h + cardEmpty(first(t.person) + " isn't in #" + t.channel + ".", "lock");
    var r = K.trace(ix, t.q, t.person, t.channel || null, S.answer, STAFF, CH), hidden = r.doc && !knows(r.doc);
    var none = hidden || r.decision === "unknown", out = none ? "No answer. The question goes to someone who may know." : r.decision === "restricted" ? "Told that " + title(r.doc) + " exists and who owns it." : "Answered from " + title(r.doc) + (r.visibility === "ephemeral" ? ", privately." : ".");
    var W = { used: ["good", "Used"], "not shared": ["bad", "Not shared with " + first(t.person)], hidden: ["bad", "Hidden from " + first(t.person)], archived: ["", "Archived"], "weak match": ["", "Weak match"], "another page matched better": ["", "Lower match"], "not for this channel": ["warn", "Not for this channel"] };
    var rows = r.pages.filter(function (x) { return knows(x.doc); }), max = rows.reduce(function (a, x) { return Math.max(a, x.score); }, 0) || 1;
    return h + '<section class="card outcome"><div class="by">' + av(t.person) + "<span><b>" + esc(name(t.person)) + "</b><small>" + esc(t.channel ? "#" + t.channel : "Direct message") + "</small></span>" + status(none ? "warn" : r.decision === "restricted" ? "bad" : "good", none ? "No answer" : r.decision === "restricted" ? "Not shared" : "Answered") + '</div><p class="lead">' + esc(out) + "</p>" + (r.text && reads(r.doc) ? '<p class="quote">' + esc(r.text) + "</p>" : "") + "</section>" +
      (rows.length ? card("list-checks", "Pages considered", '<div class="matches">' + rows.map(function (x) { return '<div><a href="#access/' + esc(x.doc) + '">' + esc(title(x.doc)) + "</a><span>" + bar(x.score / max, x.what === "used" ? "" : "dimbar") + "<b>" + x.score.toFixed(1) + "</b></span>" + status(W[x.what][0], W[x.what][1] + (x.blockers.length && x.what === "not for this channel" ? ", " + list(x.blockers.map(first)) + " can't read it" : "")) + "</div>"; }).join("") + "</div>") : "");
  }

  // ---------- support ----------
  function support(p) {
    var all = S.chats, cur = all.filter(function (c) { return c.id === p[1]; })[0];
    if (!can("ticket.read")) return denied("Support", "Customer conversations are for support agents, knowledge admins and auditors.");
    var show = cur || (p.length < 2 ? all.filter(function (c) { return tk(c) && tk(c).status !== "solved" && tk(c).priority === "high"; })[0] || all.filter(function (c) { return tk(c) && tk(c).status !== "solved"; })[0] || all[0] : null);
    function tk(c) { return S.tickets.filter(function (t) { return t.session === c.id; })[0]; }
    function r(c) {
      var t = tk(c), open = t && t.status !== "solved";
      return row("support/" + c.id, show && c.id === show.id, esc((c.turns[0] || { clean: "New conversation" }).clean), esc(t ? "#" + t.id + ", " + t.reason : c.page), { icon: open ? "headset" : "message-circle", tone: open && t.priority === "high" ? "bad" : open ? "accent" : "", tag: open && t.priority === "high" ? status("bad", "Urgent") : "" });
    }
    var open = all.filter(function (c) { return tk(c) && tk(c).status !== "solved"; }).sort(function (a, b) { var o = ["high", "normal", "low"]; return o.indexOf(tk(a).priority) - o.indexOf(tk(b).priority); });
    var side = section("Needs a reply", open.map(r)) + section("Done", all.filter(function (c) { return open.indexOf(c) < 0; }).map(r));
    return split("Support", side, show ? convView(show, tk(show)) : cardEmpty("Choose a conversation.", "headset"), !!cur, "support", S.service.widget_enabled ? btn("New chat", "newchat", { icon: "plus" }) : "");
  }
  function convView(c, t) {
    var bub = function (cls, who, text, foot) { return '<div class="bub ' + cls + '"><small>' + esc(who) + "</small><p>" + esc(text) + "</p>" + (foot || "") + "</div>"; };
    var talk = '<div class="conv">' + (c.turns.map(function (x) {
      if (x.who === "customer") return bub("", c.email || "Visitor", x.clean, x.redacted && x.redacted.length ? status("", "Removed: " + x.redacted.join(", "), "shield") : "");
      var a = x.article && helpIx.docs[x.article];
      return bub("bot", "Assistant", x.text, a ? status("accent", a.title, "book-open") : "");
    }).join("") + (t ? t.replies.map(function (r) { return bub("bot human", name(r.by), r.text); }).join("") : "") || empty("Write the first message as the visitor.", "message-circle")) + "</div>";
    var foot = "";
    if (t && t.status !== "solved" && can("ticket.reply")) foot += '<form class="reply" data-form="reply" data-t="' + esc(t.id) + '"><label class="vh" for="rt">Reply by email</label><textarea class="field" id="rt" rows="3" maxlength="5000" placeholder="Reply by email"></textarea><button class="btn primary">' + icon("mail") + "Send and solve</button></form>";
    foot += S.service.widget_enabled ? '<form class="visitor" data-form="chat" data-c="' + esc(c.id) + '"><label class="vh" for="wq">Write as the visitor</label><input class="field" id="wq" autocomplete="off" maxlength="2000" placeholder="Write as the visitor"><button class="btn">Send</button></form>' : '<p class="muted">The website assistant is off.</p>';
    var g = t && t.status !== "solved" && S.gaps.filter(function (x) { return x.kind === "help center gap" && x.asks.some(function (a) { return a.asker === "visitor:" + c.id; }) && openGap(x); })[0];
    var side = card("headset", t ? "Ticket #" + t.id : "Conversation", facts([["From", esc(c.email || "Visitor")], ["Page", "<code>" + esc(c.page) + "</code>"], t && ["Handed over", esc(cap(t.reason))], t && ["Priority", status(t.priority === "high" ? "bad" : "", t.priority === "high" ? "Urgent" : cap(t.priority))], t ? ["Status", status(t.status === "solved" ? "good" : "warn", cap(t.status || "open"))] : c.turns.length ? ["Status", status("good", "Answered")] : null]) + (g && (admin() || g.owner === S.as) ? '<div class="acts"><a class="btn sm" href="#questions/' + esc(g.id) + '">' + icon("book-open") + "Add to the help center</a></div>" : ""), { cls: "factcard" });
    return '<div class="two"><section class="card flush talk"><div class="card-head"><h2 class="dt">' + esc((c.turns[0] || { clean: "New conversation" }).clean) + "</h2></div>" + talk + '<div class="compose">' + foot + '</div></section><div class="stackv">' + side + "</div></div>";
  }

  // ---------- settings ----------
  var TABS = [["answers", "Answers", "settings.edit", "sliders-horizontal"], ["service", "Service", "settings.edit", "server-cog"], ["sources", "Sources", "audit.read", "database"], ["quality", "Quality", "audit.read", "gauge"], ["jobs", "Jobs", "audit.read", "list-checks"], ["audit", "Audit log", "audit.read", "scroll-text"], ["webhooks", "Webhooks", "webhooks.manage", "webhook"], ["keys", "API keys", "keys.manage", "key"], ["integrations", "Integrations", "audit.read", "plug"], ["roles", "Roles", "audit.read", "shield"], ["logs", "Logs", "jobs.manage", "terminal"]];
  function settings(p) {
    var tabs = TABS.filter(function (t) { return can(t[2]); });
    if (!tabs.length) return denied("Settings", "Settings are for knowledge admins.");
    var cur = tabs.filter(function (t) { return t[0] === p[1]; })[0], show = cur || (p.length < 2 ? tabs[0] : null);
    var side = '<div class="sect tabs">' + tabs.map(function (t) { return row("settings/" + t[0], t === show, t[1], "", { icon: t[3] }); }).join("") + "</div>";
    if (p[1] && !cur) return split("Settings", side, cardEmpty("Not open to " + first(S.as) + ".", "lock"), true, "settings");
    return split("Settings", side, show ? '<h2 class="dt vh">' + show[1] + "</h2>" + SET[show[0]](show[3]) : cardEmpty("Choose a section.", "settings"), !!cur, "settings");
  }
  function field(label, control, id, unit) { return '<div class="setting"><label for="' + id + '">' + esc(label) + "</label><span>" + control + (unit ? '<span class="muted small">' + unit + "</span>" : "") + "</span></div>"; }
  function num(where, k, lo, hi, step) { return '<input class="field" type="number" id="s-' + k + '" data-act="set" data-w="' + where + '" data-k="' + k + '" min="' + lo + '" max="' + hi + '" step="' + (step || 1) + '" value="' + S[where][k] + '">'; }
  function tick(where, k) { return '<input class="sw" type="checkbox" role="switch" id="s-' + k + '" data-act="set" data-w="' + where + '" data-k="' + k + '"' + (S[where][k] ? " checked" : "") + ">"; }
  function kpis(xs) { return '<div class="grid kpis' + (xs.length === 6 ? " six" : "") + '">' + xs.map(function (x) { return '<div class="card kpi"><div class="label"><i class="dot d-' + x[2] + '"></i>' + esc(x[0]) + '</div><div class="value">' + esc(x[1]) + "</div>" + (x[3] == null ? "" : bar(x[3])) + "</div>"; }).join("") + "</div>"; }
  var DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
  var SET = {
    answers: function (ic) {
      var q = S.msgs.slice(0, 40), was = q.filter(function (m) { return m.decision === "answer"; }).length, now = q.filter(function (m) { return E.ask(ix, m.question, m.asker, m.channel, S.answer, STAFF, CH).decision === "answer"; }).length;
      return card(ic, "Answers", '<div class="fields">' + field("Lowest match score", num("answer", "answer_threshold", 1, 12, 0.5), "s-answer_threshold") + field("Matching words needed", num("answer", "min_terms", 1, 5), "s-min_terms") + field("Name restricted pages and their owner", tick("answer", "hint_restricted"), "s-hint_restricted") + "</div>") +
        card("gauge", "With these settings", '<div class="ring">' + donut([["answered", now, "a"], ["not answered", q.length - now, "c"]], q.length ? Math.round(now / q.length * 100) + "%" : "0%", "answered") + "</div>", { note: now === was ? "Last " + q.length + " questions" : was + " answered when asked" });
    },
    service: function (ic) {
      return card(ic, "Service", '<div class="fields">' + field("Website assistant", tick("service", "widget_enabled"), "s-widget_enabled") + field("Keep question text", tick("service", "store_question_text"), "s-store_question_text") + field("Urgent tickets go to", '<input class="field" id="s-escalation_channel" data-act="set" data-w="service" data-k="escalation_channel" pattern="#[a-z0-9_\\-]{1,80}" value="' + esc(S.service.escalation_channel) + '">', "s-escalation_channel") +
        field("Reply target", num("service", "reply_target_hours", 1, 168), "s-reply_target_hours", "working hours") + field("Unanswered questions move on after", num("service", "answer_within_hours", 1, 336), "s-answer_within_hours", "hours") + field("Sync sources every", num("service", "sync_every_minutes", 5, 1440), "s-sync_every_minutes", "minutes") +
        field("Website messages per visitor", num("service", "chat_per_minute", 1, 600), "s-chat_per_minute", "a minute") + field("Reactions before a page is judged", num("service", "health_min_feedback", 1, 50), "s-health_min_feedback") +
        field("Weekly digest", '<select class="field" id="s-digest_weekday" data-act="set" data-w="service" data-k="digest_weekday">' + options(DAYS.map(function (d, i) { return [String(i), d]; }), String(S.service.digest_weekday)) + "</select>", "s-digest_weekday", "at " + String(S.service.digest_hour).padStart(2, "0") + ":00 UTC") + "</div>");
    },
    sources: function () {
      return '<div class="grid g2">' + SV.sources.map(function (s) {
        var w = s.warnings.filter(function (x) { return knows(x.doc); });
        return '<section class="card tile"><div class="by"><span class="ico coin">' + icon(SRC[s.source] || "book-open") + "</span><span><b>" + esc((D.sources[s.source] || SV.help_source).name) + "</b><small>" + n(s.docs, "page") + "</small></span>" + status("good", "Synced", "check") + "</div>" + (w.length ? '<div class="well"><small class="muted">Sharing ignored, unknown here</small>' + w.map(function (x) { return "<p><b>" + esc(title(x.doc)) + "</b> <code>" + esc(x.principals.join(", ")) + "</code></p>"; }).join("") + "</div>" : "") + "</section>";
      }).join("") + "</div>";
    },
    quality: function () {
      var v = D.evals, bad = v.cases.filter(function (c) { return !c.pass; }).length;
      return kpis([["Questions as expected", v.passed + " of " + v.total, "a", v.passed / v.total], ["Same question recognised", v.merge.right + " of " + v.merge.total, "a", v.merge.right / v.merge.total], ["Contradictions recognised", v.conflicts.right + " of " + v.conflicts.total, "a", v.conflicts.right / v.conflicts.total], ["Unhelpful pages flagged", v.health.right + " of " + v.health.total, "a", v.health.right / v.health.total], ["Leaks in " + v.probes + " tries", String(v.leaks.length), v.leaks.length ? "bad" : "good"], ["Sample drafts rejected", String(v.drafts_rejected.length), "b"]]) +
        table(["Question", "Expected", "Result"], v.cases.map(function (c) { return ["<b>" + esc(c.q) + '</b><span class="sub">' + esc(first(c.who) + (c.where ? " in #" + c.where : "")) + "</span>", esc(c.expect === "answer" ? "Answer" : c.expect === "restricted" ? "Not shared" : "No answer"), status(c.pass ? "good" : "bad", c.pass ? "Passed" : "Failed")]; }), { icon: "circle-question-mark", title: "Test questions", note: bad ? bad + " failing" : "" });
    },
    jobs: function (ic) {
      var st = { done: ["good", "Done"], dead: ["bad", "Parked"], dropped: ["", "Dropped"], retry: ["warn", "Retrying"], queued: ["", "Queued"], running: ["warn", "Running"] }, c = function (s) { return S.jobs.filter(function (j) { return j.status === s; }).length; }, again = S.jobs.filter(function (j) { return j.attempts > 1; }).length;
      return kpis([["Done", String(c("done")), "good"], ["Needed another try", String(again), "b"], ["Parked", String(c("dead")), "bad"], ["Dropped", String(c("dropped")), "c"]]) +
        table(["Job", "Tries", "Status", "Error"], S.jobs.map(function (j) { return ["<b>" + esc(cap(j.kind.replace(".", " "))) + '</b><span class="sub">#' + j.id + "</span>", String(j.attempts), status(st[j.status][0], st[j.status][1]), esc((j.last_error || "").replace(/^\w+: /, ""))]; }), { icon: ic, title: "Jobs" });
    },
    audit: function (ic) {
      var f = V.filter.toLowerCase(), all = S.audit.concat(SV.audit).filter(function (e) { return !f || (name(e.actor) + " " + e.action + " " + e.target).toLowerCase().indexOf(f) >= 0; });
      return table(["Who", "Action", "Target", "Detail"], all.slice(0, 120).map(function (e) { return ['<span class="cellby">' + av(e.actor) + "<b>" + esc(name(e.actor)) + "</b></span>", esc(cap(e.action.replace(/[._]/g, " "))) + '<span class="sub">' + esc(e.seq ? "#" + e.seq : "New") + "</span>", esc(e.target || ""), '<span class="clip">' + esc(Object.keys(e.detail || {}).map(function (k) { return k + ": " + (typeof e.detail[k] === "object" ? JSON.stringify(e.detail[k]) : e.detail[k]); }).join(", ")) + "</span>"]; }), { icon: ic, title: "Audit log", note: n(all.length, "entry", "entries"), end: status(SV.audit_ok.ok ? "good" : "bad", SV.audit_ok.ok ? "Chain verified" : "Chain broken", "shield") + '<div class="search">' + icon("search") + '<input class="field" id="af" type="search" data-act="filter" placeholder="Search" aria-label="Search the audit log" value="' + esc(V.filter) + '"></div>' });
    },
    webhooks: function (ic) {
      var o = { accepted: ["good", "Accepted"], duplicate: ["", "Seen before"], rejected: ["bad", "Refused"], ignored: ["", "Ignored"] };
      return table(["Address", "Events", "Added by"], SV.subscriptions.map(function (s) { return ["<code>" + esc(s.url) + "</code>", s.events.map(function (e) { return status("", e); }).join(" "), esc(name(s.created_by))]; }), { icon: ic, title: "Subscriptions" }) +
        table(["Event", "Result"], SV.deliveries.map(function (d, i) { var id = JSON.parse(d.body).id, again = SV.deliveries.slice(i + 1).some(function (x) { return JSON.parse(x.body).id === id; }); return ["<code>" + esc(id) + "</code>", again ? status("warn", "Failed, sent again") : status("good", "Delivered")]; }), { icon: "send-horizontal", title: "Sent" }) +
        table(["From", "Outcome", "Reason"], SV.webhook_events.map(function (e) { return ["<b>" + esc(cap(e.source)) + '</b><span class="sub">' + esc(e.event_id || "No id") + "</span>", status(o[e.outcome][0], o[e.outcome][1]), esc(cap(e.reason || ""))]; }), { icon: "shield", title: "Received" });
    },
    keys: function (ic) {
      return table(["Key", "Acts as", "Status"], SV.keys.map(function (k) { return ["<b>" + esc(k.label) + '</b><span class="sub"><code>' + esc(k.prefix) + "…</code></span>", '<span class="cellby">' + av(k.user_id) + esc(name(k.user_id)) + "</span>", k.revoked_at ? status("bad", "Revoked") : status("good", "Active")]; }), { icon: ic, title: "API keys" });
    },
    integrations: function () {
      var IC = { confluence: "cloud", drive: "database", notion: "book-open", zendesk_guide: "book-open", zendesk: "headset", slack: "hash", claude: "sparkles", webhooks: "webhook" };
      return '<div class="grid g2">' + SV.integrations.map(function (a) { return '<section class="card tile"><div class="by"><span class="ico coin">' + icon(IC[a.key] || "plug") + "</span><span><b>" + esc(a.name) + "</b></span>" + status(a.mode === "mock" ? "" : "good", a.mode === "mock" ? "Mock" : "Live") + '</div><div class="tags">' + a.needs.map(function (x) { return "<code>" + esc(x) + "</code>"; }).join(" ") + "</div></section>"; }).join("") + "</div>";
    },
    roles: function (ic) {
      var m = SV.roles;
      return table(["Permission"].concat(m.roles), Object.keys(m.actions).map(function (a) { return ["<b>" + esc(cap(a.replace(".", " "))) + "</b>"].concat(m.actions[a].map(function (x) { return x ? '<span class="yes">' + icon("check") + '<span class="vh">Yes</span></span>' : '<span class="muted" aria-label="No">–</span>'; })); }), { icon: ic, title: "Roles" });
    },
    logs: function (ic) { return card(ic, "Logs", '<pre tabindex="0">' + SV.logs.map(function (l) { return esc(JSON.stringify(l)); }).join("\n") + "</pre>"); },
  };

  // ---------- render ----------
  var VIEW = { home: home, c: chat, dm: chat, questions: questions, pages: pages, access: access, support: support, settings: settings };
  function filterList() {
    var f = (V.find || "").trim().toLowerCase();
    document.querySelectorAll(".col .sect").forEach(function (s) {
      var k = 0, tag = s.querySelector("h2 .n");
      s.querySelectorAll(".row").forEach(function (r) { r.hidden = !!f && r.textContent.toLowerCase().indexOf(f) < 0; if (!r.hidden) k++; });
      s.hidden = !k;
      if (tag) tag.textContent = k;
    });
  }
  function render() {
    var p = route(), key = p.join("/"), moved = key !== V.last, el = document.activeElement, keep = el && el.id, app = document.getElementById("app");
    var acted = el && el.dataset && el.dataset.act ? el.dataset : null, col = document.querySelector(".col"), cy = col ? col.scrollTop : 0, y = window.scrollY, old = document.getElementById("log"), ly = old ? old.scrollTop : 0;
    var sameList = V.last && V.last.split("/")[0] === p[0];
    if (!sameList) V.find = "";
    app.innerHTML = '<aside class="side">' + nav(p) + '</aside><main id="main" class="main' + (p[0] === "c" || p[0] === "dm" ? " fit" : "") + '">' + VIEW[p[0]](p) + "</main>";
    document.title = (document.querySelector("h1") || { textContent: "" }).textContent + " · Lantern";
    filterList();
    drawChart();
    col = document.querySelector(".col");
    if (sameList && col) col.scrollTop = cy;
    window.scrollTo(0, moved ? 0 : y);
    var l = document.getElementById("log");
    if (l) l.scrollTop = moved || V.jump ? l.scrollHeight : ly;
    V.jump = false;
    var next = keep && document.getElementById(keep);
    if (!next && acted && !moved) next = Array.prototype.filter.call(document.querySelectorAll("[data-act='" + acted.act + "']"), function (b) { return Object.keys(acted).every(function (k) { return b.dataset[k] === acted[k]; }); })[0];
    if (next) next.focus({ preventScroll: true });
    else if (V.last !== null && (moved || acted)) { var to = document.querySelector(moved ? ".detail .dt" : "h1") || document.querySelector("h1"); to.setAttribute("tabindex", "-1"); to.focus({ preventScroll: true }); }
    V.last = key;
  }
  function gapById(id) { return S.gaps.filter(function (g) { return g.id === id; })[0]; }
  function setDoc(id, patch) { S.docs = S.docs.map(function (d) { return d.id === id ? Object.assign({}, d, patch) : d; }); }

  var ACT = {
    undo: function () { if (!undo) return; var who = S.as; S = undo; S.as = who; undo = null; V.edit = {}; rebuild(); toast("Undone"); render(); },
    pane: function (d, b) { V.pane = b.getAttribute("aria-expanded") === "true" ? "none" : d.c; render(); },
    closepane: function () { V.pane = "none"; render(); },
    kind: function (d) { V.kind = V.kind === d.k ? null : d.k; render(); },
    all: function () { V.all = !V.all; render(); },
    "try": function (d) { send(d.q); },
    react: function (d) {
      var m = S.msgs.filter(function (x) { return x.id === d.m; })[0], was = m.feedback.some(function (f) { return f[0] === S.as && f[1] === d.k; });
      if (was) return;
      change({ helpful: "Noted", not_helpful: "Sent to " + first(m.owner), outdated: ix.docs[m.doc] ? "Review task for " + first(m.owner) : "Noted" }[d.k], function () {
        m = S.msgs.filter(function (x) { return x.id === d.m; })[0];
        m.feedback.push([S.as, d.k]);
        if (d.k === "not_helpful") addGap(m.question, S.as, m.channel, m.owner, "answer not helpful");
        if (d.k === "outdated" && ix.docs[m.doc]) addReview(m.doc, "flagged outdated by " + S.as);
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
        delete g.override;
        if (r.blockers.length) g.override = { by: S.as, reason: e.reason.trim() };
        if (pub) S.published = S.published.concat([doc]); else S.docs = S.docs.concat([doc]);
        g.told = pub ? [] : people(g).filter(function (u) { return STAFF[u] && E.canRead({ docs: { x: doc } }, STAFF[u].groups, "x"); }).sort().map(function (u) { return { user: u }; });
        g.history.push(["published", S.as]);
        log("gap.publish", g.id, { readers: g.groups });
      });
    },
    retract: function (d) {
      change("Withdrawn", function () {
        var g = gapById(d.g), id = g.doc;
        S.docs = S.docs.filter(function (x) { return x.id !== id; }); S.published = S.published.filter(function (x) { return x.id !== id; });
        S.reviews.forEach(function (r) { if (r.doc === id && r.state === "open") r.state = "done"; });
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
    correct: function (d) {
      var c = corrections().filter(function (x) { return x.id === d.c; })[0];
      if (!c) return;
      var by = askWhom(c), who = toldPeople(c);
      c.people.forEach(function (p) {
        var knows = p.reads && c.now !== null, fix = { text: knows ? c.sentence : null, chunks: knows || c.kind === "answer" ? [c.chunk] : [], was: c.was, now: knows ? c.now : null, by: S.as, ask: by };
        S.notes.push(Object.assign({ asker: p.asker, channel: p.channel, question: p.question, after: S.msgs.length }, fix));
        p.ids.forEach(function (id) {
          var m = S.msgs.filter(function (x) { return x.id === id; })[0];
          if (m) (m.corrected = m.corrected || []).push(fix);
          else { var g = gapById(c.id); g.told = g.told.filter(function (t) { return t.user !== p.asker; }); }
        });
      });
      log("correction.sent", c.id, { people: who.length });
      undo = null;  // a message that was sent can't be taken back
      toast((who.length === 1 && admin() ? first(who[0]) : cap(n(who.length, "person", "people"))) + (who.length === 1 ? " has" : " have") + " the correction");
      render();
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
    if (p[0] !== "c" && p[0] !== "dm") history.pushState(null, "", "#dm");
    V.jump = true; V.pane = null; undo = null;
    render();
  }
  function visitor(id, text) {
    var c = S.chats.filter(function (x) { return x.id === id; })[0], r = SUP.reply(text, helpIx);
    c.turns.push({ who: "customer", clean: r.clean, redacted: r.redacted });
    var added = c.handoff && r.kind !== "close";
    if (added) {
      var tk = S.tickets.filter(function (t) { return t.session === id; })[0];
      if (r.priority === "high") { c.handoff.priority = "high"; c.handoff.reason = r.reason; }
      if (tk) Object.assign(tk, { priority: c.handoff.priority, reason: c.handoff.reason, status: "open" });
    }
    if (added) r = Object.assign({}, r, { kind: "handoff", gap: false, text: "I've added this to your ticket. Someone from support will reply by email." });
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
    if (b && ACT[b.dataset.act] && !b.disabled) { e.preventDefault(); ACT[b.dataset.act](b.dataset, b); }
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
    if (t.dataset.act === "find") { V.find = t.value; filterList(); }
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
    if (document.querySelector(".pane")) ACT.closepane();
  });
  window.addEventListener("hashchange", function () { V.pane = null; render(); });
  window.addEventListener("resize", drawChart);
  rebuild();
  render();
})();
