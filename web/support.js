/* Lantern for customers and the operations view.
   #support/<conversation>  the website chat: a customer page with the assistant, and what code decided
   #tickets/<id>            the support inbox the handovers land in (Zendesk in production)
   #ops/<tab>               jobs, sources, integrations, audit log, roles, webhooks, api, settings, logs
   The recorded conversations, tickets and jobs are a real run of service.py, built into the page.
   A new message in the chat runs support rules ported from support.py (tests/test_parity.py checks
   they decide the same); what you do here changes this browser's copy only. */
(function (root) {
  "use strict";
  function make(D, E, A) {
    var SV = D.svc, R = D.support_rules, esc = A ? A.esc : String;
    var help = new E.Index(JSON.parse(JSON.stringify(SV.help)));
    var KEY = "lantern-support-v1";
    var L = (function () { if (typeof localStorage === "undefined") return {}; try { return JSON.parse(localStorage.getItem(KEY)) || {}; } catch (e) { return {}; } })();
    L.chats = L.chats || {}; L.tickets = L.tickets || {}; L.audit = L.audit || []; L.settings = L.settings || {}; L.jobs = L.jobs || {};
    function save() { try { localStorage.setItem(KEY, JSON.stringify(L)); } catch (e) { } }
    var RX = {}; Object.keys(R.patterns).forEach(function (k) { RX[k] = new RegExp(R.patterns[k], "i"); });
    var RED = R.redact.map(function (p) { return [new RegExp(p[0], "g"), p[1]]; });
    function role(u) { return (SV.users[u] || {}).role || "Employee"; }
    function can(u, perm) { return (SV.perms[perm] || []).indexOf(role(u)) >= 0; }
    function name(u) { return (SV.users[u] || { name: u }).name; }
    function audit(action, target, detail) { L.audit.unshift({ actor: A.S.as, role: role(A.S.as), action: action, target: target, detail: detail, local: true }); save(); }

    // ---- the rules (port of support.reply) ----
    function redact(text) {
      var found = [];
      RED.forEach(function (p) { if (text.match(p[0])) { found.push(p[1].replace(/[\[\]]/g, "")); text = text.replace(p[0], p[1]); } });
      return [text, found];
    }
    function reply(text, ix) {
      var r = redact(text), clean = r[0], base = { clean: clean, redacted: r[1] };
      function o(x) { return Object.assign({}, base, x); }
      if (RX.thanks.test(clean)) return o({ kind: "close", text: "Glad that helped. Ask any time." });
      if (RX.inject.test(clean)) return o({ kind: "refused", text: "I can only help with Fernhill Dispatch, from our public help center." });
      if (RX.human.test(clean)) return o({ kind: "handoff", priority: "normal", reason: "asked for a person", text: "I'll pass this to our support team now. They'll reply by email, usually within " + hours() + " working hours." });
      if (RX.urgent.test(clean)) return o({ kind: "handoff", priority: "high", reason: "refund, cancellation or complaint", text: "I'm handing this to a person on our billing team, marked urgent. They'll reply by email today." });
      if (RX.account.test(clean)) return o({ kind: "handoff", priority: "normal", reason: "about their own account, which the assistant can't see", text: "That needs someone who can look at your account. I've passed it to our support team with this conversation." });
      var q = clean + " " + Object.keys(R.words).filter(function (k) { return new RegExp("\\b" + k, "i").test(clean); }).map(function (k) { return R.words[k]; }).join(" ");
      var d = E.decide(ix || help, q, function () { return true; }, Object.assign({}, D.engine.defaults, R.settings));
      if (d.decision === "answer") { var doc = (ix || help).docs[d.doc]; return o({ kind: "answer", text: d.text, article: doc.id, title: doc.title, chunks: d.chunks, stale: d.stale }); }
      return o({ kind: "handoff", priority: "low", reason: "not in the help center", gap: true, text: "I couldn't find that in our help center, so I've asked the support team. They'll reply by email." });
    }

    function hours() { return L.settings.reply_target_hours || (SV.settings || {}).reply_target_hours || 4; }

    function convs() {
      var rec = SV.conversations.map(function (c) { return Object.assign({}, c, { local: false }); });
      Object.keys(L.chats).forEach(function (k) { rec.push(L.chats[k]); });
      return rec;
    }
    function ticketOf(sid) { return SV.tickets.filter(function (t) { return t.session === sid; })[0] || L.tickets[sid]; }
    var KIND = { answer: ["Answered", "ok"], handoff: ["Handed to a person", "warn"], refused: ["Refused", "lock"], close: ["Closed", "grey"] };
    var PRI = { high: "lock", normal: "warn", low: "grey" };

    function supportView(arg) {
      var all = convs(), cur = all.filter(function (c) { return c.id === arg; })[0] || all[0];
      var last = cur.turns.filter(function (t) { return t.who === "assistant"; }).slice(-1)[0] || {};
      var tk = ticketOf(cur.id);
      var list = all.map(function (c) {
        var a = c.turns.filter(function (t) { return t.who === "assistant"; }).slice(-1)[0] || {}, k = KIND[a.kind] || ["", "grey"];
        return '<a class="crow ' + (c.id === cur.id ? "on" : "") + '" href="#support/' + c.id + '"><b>' + esc(c.id) + '</b> <span class="pill ' + k[1] + '">' + k[0] + '</span><div class="small">' + esc((c.turns[0] || {}).clean || "New conversation") + '</div><div class="tiny">' + esc(c.page) + (c.local ? " · yours" : "") + "</div></a>";
      }).join("");
      var bubbles = cur.turns.map(function (t) {
        if (t.who === "customer") return '<div class="bub me">' + esc(t.clean) + (t.redacted && t.redacted.length ? '<div class="red">removed before storing: ' + esc(t.redacted.join(", ")) + "</div>" : "") + "</div>";
        var art = t.article ? SV.help.filter(function (h) { return h.id === t.article; })[0] : null;
        return '<div class="bub bot">' + esc(t.text) + (art ? '<a class="art" href="#support/' + cur.id + '">📄 ' + esc(art.title) + "</a>" : "") + "</div>";
      }).join("");
      var why = '<h3>What code decided</h3>';
      if (last.kind) {
        var k = KIND[last.kind];
        why += '<div class="dec"><span class="pill ' + k[1] + '">' + k[0] + "</span>" + (cur.handoff ? '<p><b>Why a person:</b> ' + esc(cur.handoff.reason) + '</p><p><b>Priority:</b> <span class="pill ' + PRI[cur.handoff.priority] + '">' + esc(cur.handoff.priority) + "</span></p>" : "") +
          (last.article ? "<p><b>Source:</b> " + esc(last.article) + " in the public help center. The customer index holds only published articles, so no internal page can reach a customer.</p>" : "") + "</div>";
      }
      if (tk) why += '<h3>Ticket</h3><a class="tk" href="#tickets/' + (tk.id || cur.id) + '"><b>#' + esc(tk.id || "pending") + "</b> " + esc(tk.subject) + '<div class="tiny">' + esc(tk.requester) + " · " + esc(tk.status || "open") + "</div></a><p class=\"tiny\">One ticket per conversation: the conversation id is the idempotency key, so a retry after a Zendesk outage or a second handover never opens another.</p>";
      why += '<h3>Rules, in order</h3><ol class="rules"><li>Remove emails, card numbers, phone numbers</li><li>Thanks closes; prompt injection is refused</li><li>Asked for a person → hand over</li><li>Refund, cancellation, complaint → urgent</li><li>Their own account → hand over</li><li>Answer from a help article, or hand over and log a gap</li></ol>';
      var off = !(L.settings.widget_enabled === undefined ? SV.settings.widget_enabled : L.settings.widget_enabled);
      return '<div class="head"><h1>Website chat</h1><span class="topic">The same assistant for customers, on fernhill-dispatch.example. Only the public help center.</span><a class="btn" href="#support/new" data-newchat="1">New conversation</a></div>' +
        '<div class="sup"><div class="clist">' + list + '</div><div class="site"><div class="bar"><span></span><span></span><span></span><code>fernhill-dispatch.example' + esc(cur.page) + '</code></div><div class="hero"><b>Fernhill Dispatch</b><p>Route planning, live tracking and proof of delivery for delivery teams.</p><div class="ghost"></div><div class="ghost s"></div><div class="ghost"></div></div>' +
        '<div class="widget"><div class="wh"><span class="dotlive"></span>Fernhill support · assistant</div><div class="wb" id="wb">' + bubbles + '</div><form class="wf" data-chat="' + esc(cur.id) + '"><input id="wq" placeholder="' + (off ? "The assistant is switched off in settings" : "Ask about Fernhill Dispatch") + '" ' + (off ? "disabled" : "") + ' autocomplete="off"><button class="btn pri" ' + (off ? "disabled" : "") + '>Send</button></form><div class="try">Try: <a data-try="Can drivers work without signal?">offline mode</a> · <a data-try="My card 4000 0000 0000 0002 was charged twice">charged twice</a> · <a data-try="Do you have a mobile app for Android?">not in the help center</a></div></div></div>' +
        '<aside class="why">' + why + "</aside></div>";
    }

    function ticketsView(arg) {
      var all = SV.tickets.map(function (t) { return Object.assign({}, t, L.tickets["#" + t.id] || {}); });
      Object.keys(L.tickets).forEach(function (k) { if (k[0] !== "#") all.push(L.tickets[k]); });
      var cur = all.filter(function (t) { return String(t.id) === arg || t.session === arg; })[0] || all[0], me = A.S.as;
      var list = all.map(function (t) { return '<a class="crow ' + (t === cur ? "on" : "") + '" href="#tickets/' + (t.id || t.session) + '"><b>#' + esc(t.id || "new") + '</b> <span class="pill ' + PRI[t.priority] + '">' + esc(t.priority) + '</span> <span class="pill ' + (t.status === "solved" ? "ok" : "grey") + '">' + esc(t.status || "open") + '</span><div class="small">' + esc(t.subject) + '</div><div class="tiny">' + esc(t.reason) + "</div></a>"; }).join("");
      var sug = (cur.suggested_articles || []).map(function (id) { var h = SV.help.filter(function (x) { return x.id === id; })[0]; return h ? '<span class="pill g">' + esc(id) + " " + esc(h.title) + "</span>" : ""; }).join("");
      var body = '<div class="tkhead"><h2>#' + esc(cur.id || "new") + " " + esc(cur.subject) + '</h2><div class="small">From ' + esc(cur.requester) + " · via website chat (" + esc(cur.session) + ") · " + esc(cur.reason) + '</div><div>' + (cur.tags || []).map(function (t) { return '<span class="pill grey">' + esc(t) + "</span>"; }).join("") + "</div></div>" +
        '<h3>Conversation, as stored (redacted)</h3>' + cur.transcript.map(function (x) { return '<div class="bub ' + (x.who === "customer" ? "me" : "bot") + '">' + esc(x.text) + "</div>"; }).join("") +
        (sug ? "<h3>Articles that may help</h3>" + sug : "") + "<h3>Replies</h3>" + ((cur.replies || []).map(function (r) { return '<div class="bub agent"><b>' + esc(name(r.by)) + ":</b> " + esc(r.text) + "</div>"; }).join("") || '<p class="tiny">No reply yet.</p>') +
        (can(me, "ticket.reply") ? (cur.status === "solved" ? "" : '<form class="reply" data-reply="' + esc(cur.id || cur.session) + '"><textarea id="rt" placeholder="Reply to the customer by email"></textarea><button class="btn pri">Send and solve</button></form>') : '<div class="lockmsg">' + esc(name(me)) + " is " + esc(role(me)) + ". Replying needs a support agent or knowledge admin: switch to Sam Rivera (support) or Ruth on the left.</div>");
      return '<div class="head"><h1>Support inbox</h1><span class="topic">Handovers from the assistant, as Zendesk tickets</span></div><div class="sup two"><div class="clist">' + list + '</div><div class="tkbody">' + body + "</div></div>";
    }

    function opsView(arg) {
      var sub = arg || "jobs", me = A.S.as, tabs = [["jobs", "Jobs"], ["sources", "Sources"], ["integrations", "Integrations"], ["audit", "Audit log"], ["roles", "Roles"], ["webhooks", "Webhooks"], ["api", "API and keys"], ["settings", "Settings"], ["logs", "Logs"]];
      var jobs = SV.jobs.map(function (j) { return Object.assign({}, j, { status: L.jobs[j.id] || j.status }); });
      var retried = jobs.filter(function (j) { return j.attempts > 1; }).length, dead = jobs.filter(function (j) { return j.status === "dead"; }).length;
      var figs = '<div class="figs"><div><b>' + jobs.length + '</b>jobs this morning</div><div><b>' + retried + '</b>recovered after an outage</div><div><b>' + SV.tickets.length + '</b>tickets, one per conversation</div><div><b class="okc">' + (SV.audit_ok.ok ? "Intact" : "Broken") + "</b>audit chain, verified</div></div>";
      var b = "";
      if (sub === "jobs") {
        b = '<p class="lede">Every sync, rebuild, ticket and Slack post runs as a job with an idempotency key. Failures retry with backoff; work that can never succeed is parked for a person. This morning Notion rate-limited a sync and Zendesk was down for two attempts; both recovered. An urgent ticket was posted to a channel that didn\'t exist: the job was parked, Ruth fixed the setting, dropped it and posted again.</p><table><thead><tr><th>#</th><th>Kind</th><th>Key</th><th>Tries</th><th>Status</th><th>Result or error</th></tr></thead><tbody>' +
          jobs.map(function (j) { return "<tr><td>" + j.id + "</td><td><code>" + esc(j.kind) + "</code></td><td><code class=\"mute\">" + esc(j.idempotency_key || "") + "</code></td><td>" + j.attempts + '</td><td><span class="pill ' + ({ done: "ok", dead: "lock", dropped: "grey", retry: "warn", queued: "grey" }[j.status]) + '">' + j.status + '</span></td><td class="small">' + esc(j.last_error || (j.result ? JSON.stringify(j.result).slice(0, 80) : "")) + "</td></tr>"; }).join("") + "</tbody></table>";
      } else if (sub === "sources") {
        b = '<p class="lede">Each sync reads changes from the source, maps its sharing to directory groups and rebuilds the index. Sharing that can\'t be mapped is dropped, so a page is never more visible here than at the source, and the drop is written to the audit log.</p><table><thead><tr><th>Source</th><th>Pages</th><th>Unmapped sharing (ignored)</th></tr></thead><tbody>' +
          SV.sources.map(function (s) { return "<tr><td><b>" + esc((D.sources[s.source] || SV.help_source).name) + "</b></td><td>" + s.docs + '</td><td class="small">' + (s.warnings.map(function (w) { return esc(w.doc + ": " + w.principals.join(", ")); }).join("<br>") || "none") + "</td></tr>"; }).join("") + "</tbody></table>";
      } else if (sub === "integrations") {
        b = '<p class="lede">Each integration sits behind an adapter. The demo runs on mocks that record every call; with credentials in the environment and <code>PRODUCT_LIVE=1</code> the live client takes over.</p><div class="cards">' +
          SV.integrations.map(function (a) { return '<div class="card"><b>' + esc(a.name) + '</b> <span class="pill grey">mock</span><div class="tiny">' + a.calls + ' calls this morning</div><div class="tiny">Live needs: ' + a.needs.map(function (n) { return "<code>" + esc(n) + "</code>"; }).join(" ") + "</div></div>"; }).join("") + "</div>";
      } else if (sub === "audit") {
        if (!can(me, "audit.read")) b = '<div class="lockmsg">Only knowledge admins and the auditor read the audit log. Switch to Ruth or Leo on the left.</div>';
        else b = '<p class="lede">Append-only, with each entry holding the hash of the one before. ' + (SV.audit_ok.ok ? "<b>Verified intact.</b> " : "") + "Tamper drill on a copy: editing entry " + SV.tamper.edited + " breaks the chain at entry " + SV.tamper.broken_at + '.</p><table><thead><tr><th>#</th><th>Who</th><th>Role</th><th>Action</th><th>Target</th><th>Detail</th><th>Hash</th></tr></thead><tbody>' +
          L.audit.concat(SV.audit).slice(0, 160).map(function (e) { return "<tr><td>" + (e.local ? "now" : e.seq) + "</td><td>" + esc(name(e.actor)) + '</td><td class="small">' + esc(e.role || "") + "</td><td><code>" + esc(e.action) + "</code></td><td><code>" + esc(e.target || "") + '</code></td><td class="small">' + esc(typeof e.detail === "string" ? e.detail : JSON.stringify(e.detail || {}).slice(0, 90)) + '</td><td><code class="mute">' + (e.hash ? e.hash.slice(0, 10) : "local") + "</code></td></tr>"; }).join("") + "</tbody></table>";
      } else if (sub === "roles") {
        var m = SV.roles;
        b = '<p class="lede">Who may do what. The API checks it on every request; the X-User header stands in for SSO.</p><table><thead><tr><th>Action</th>' + m.roles.map(function (r) { return "<th>" + esc(r) + "</th>"; }).join("") + "</tr></thead><tbody>" +
          Object.keys(m.actions).map(function (a) { return "<tr><td><code>" + esc(a) + "</code></td>" + m.actions[a].map(function (x) { return "<td>" + (x ? "✓" : '<span class="mute">–</span>') + "</td>"; }).join("") + "</tr>"; }).join("") + "</tbody></table>" +
          '<h3>People</h3><p class="small">' + Object.keys(SV.users).map(function (k) { return esc(SV.users[k].name) + " · " + esc(SV.users[k].role); }).join("<br>") + "</p>";
      } else if (sub === "webhooks") {
        var dl = SV.deliveries || [], ev = SV.webhook_events || [];
        b = '<p class="lede">Slack and Zendesk post to signed endpoints: a request must carry a valid HMAC signature over its timestamp and body, be under five minutes old and use an event id that hasn\'t been accepted before, so a forged or replayed request does nothing. Outgoing webhooks are signed the same way and delivered as jobs with retries; this morning the client\'s endpoint failed once and got the event on the next try, with the same event id.</p>' +
          '<h3>Incoming</h3><table><thead><tr><th>#</th><th>From</th><th>Event id</th><th>Outcome</th><th>Why</th></tr></thead><tbody>' +
          ev.map(function (e) { return "<tr><td>" + e.seq + "</td><td><b>" + esc(e.source) + '</b></td><td><code class="mute">' + esc(e.event_id || "–") + '</code></td><td><span class="pill ' + ({ accepted: "ok", duplicate: "grey", rejected: "lock" }[e.outcome]) + '">' + esc(e.outcome) + '</span></td><td class="small">' + esc(e.reason || (e.outcome === "duplicate" ? "seen before: handled once, nothing done" : "signature, age and event id checked")) + "</td></tr>"; }).join("") + "</tbody></table>" +
          '<h3>Outgoing subscriptions</h3><table><thead><tr><th>#</th><th>Endpoint</th><th>Events</th><th>Secret</th><th>Added by</th></tr></thead><tbody>' +
          (SV.subscriptions || []).map(function (x) { return "<tr><td>" + x.id + "</td><td><code>" + esc(x.url) + "</code></td><td>" + x.events.map(function (e) { return '<span class="pill g">' + esc(e) + "</span>"; }).join("") + '</td><td><code class="mute">' + esc(x.secret) + "</code></td><td>" + esc(name(x.created_by)) + "</td></tr>"; }).join("") + "</tbody></table>" +
          '<h3>Deliveries</h3><table><thead><tr><th>Event</th><th>Event id</th><th>Signature</th><th>Result</th></tr></thead><tbody>' +
          dl.map(function (d, i) { var body = JSON.parse(d.body), failed = dl.slice(i + 1).some(function (x) { return JSON.parse(x.body).id === body.id; }); return "<tr><td><code>" + esc(d.headers["X-Lantern-Event"]) + '</code></td><td><code class="mute">' + esc(body.id) + '</code></td><td><code class="mute">sha256=' + esc(d.headers["X-Lantern-Signature"].slice(0, 16)) + '…</code></td><td><span class="pill ' + (failed ? "warn" : "ok") + '">' + (failed ? "502, retried" : "delivered") + "</span></td></tr>"; }).join("") + "</tbody></table>";
      } else if (sub === "api") {
        b = '<p class="lede">Scripts and integrations call the API with a key (<code>X-API-Key</code>), shown once and stored as a hash. A key acts as one person, so the same role checks apply; revoking it stops it at once. Every caller is rate-limited, and the public website chat is limited per conversation and per address. Lists page and filter; exports come as CSV.</p>' +
          '<h3>Keys</h3><table><thead><tr><th>#</th><th>Prefix</th><th>Acts as</th><th>Label</th><th>Created by</th><th>Status</th></tr></thead><tbody>' +
          (SV.keys || []).map(function (k) { return "<tr><td>" + k.id + '</td><td><code class="mute">' + esc(k.prefix) + "…</code></td><td>" + esc(name(k.user_id)) + "</td><td>" + esc(k.label) + "</td><td>" + esc(name(k.created_by)) + '</td><td><span class="pill ' + (k.revoked_at ? "lock" : "ok") + '">' + (k.revoked_at ? "revoked" : "active") + "</span></td></tr>"; }).join("") + "</tbody></table>" +
          "<h3>Endpoints</h3><pre>" + esc([
            "POST /api/ask                         staff question (X-API-Key or X-User)",
            "POST /api/messages/{id}/feedback      helpful | not_helpful | outdated",
            "GET  /api/gaps?state=open&q=dog       paged, ranked by people waiting; owners see their own",
            "POST /api/gaps/{id}/{action}          assign | answer | publish | dismiss | reopen   (If-Match: version)",
            "GET  /api/reviews  POST /api/reviews/{id}/done",
            "GET  /api/insights/pages              page health with the evidence",
            "GET  /api/digest/{owner}              this week's digest; POST /api/digest/run",
            "GET  /api/questions?decision=unknown  question log (admins, auditor)",
            "GET  /api/export/{questions|gaps|tickets|audit}.csv",
            "POST /api/chat/{conversation}         public website chat (rate-limited)",
            "POST /slack/events                    Slack Events API, signed (v0)",
            "POST /api/webhooks/zendesk            Zendesk webhook, signed",
            "GET/POST/DELETE /api/subscriptions    outgoing webhooks",
            "GET/POST/DELETE /api/keys             API keys (knowledge admins)"].join("\n")) + "</pre>" +
          '<p class="small">Database schema version ' + esc(SV.schema_version) + ": ordered migrations, each applied once in its own transaction.</p>";
      } else if (sub === "settings") {
        var st = Object.assign({}, SV.settings, L.settings), ed = can(me, "settings.edit"), dis = ed ? "" : "disabled";
        b = '<p class="lede">Service settings live in the database; every change is audited. ' + (ed ? "" : "Only knowledge admins change them.") + "</p>" +
          '<div class="set"><div><b>Website assistant</b><p>Off: the chat says so and hands nothing over.</p></div><select data-sset="widget_enabled" ' + dis + "><option " + (st.widget_enabled ? "selected" : "") + ">true</option><option " + (!st.widget_enabled ? "selected" : "") + ">false</option></select></div>" +
          '<div class="set"><div><b>Urgent tickets go to</b><p>Slack channel for refunds, cancellations and complaints.</p></div><input data-sset="escalation_channel" value="' + esc(st.escalation_channel) + '" ' + dis + "></div>" +
          '<div class="set"><div><b>Reply target (hours)</b><p>What the assistant promises the customer.</p></div><input type="number" data-sset="reply_target_hours" value="' + st.reply_target_hours + '" ' + dis + "></div>" +
          '<div class="set"><div><b>Sync every (minutes)</b><p>How often sources are read for changes.</p></div><input type="number" data-sset="sync_every_minutes" value="' + st.sync_every_minutes + '" ' + dis + "></div>" +
          '<div class="set"><div><b>Website messages per minute</b><p>Per conversation and per address; protects the model budget.</p></div><input type="number" data-sset="chat_per_minute" value="' + st.chat_per_minute + '" ' + dis + "></div>" +
          '<div class="set"><div><b>Reactions before a page is judged</b><p>Page health needs this many reactions before it can flag a page.</p></div><input type="number" data-sset="health_min_feedback" value="' + st.health_min_feedback + '" ' + dis + "></div>" +
          '<div class="set"><div><b>Weekly digest</b><p>Day and hour (UTC) the owners\' digest goes out.</p></div><span>' + ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][st.digest_weekday] + " " + st.digest_hour + ":00</span></div>";
      } else {
        b = '<p class="lede">Structured logs, one JSON object per line, ready for CloudWatch, Datadog or Loki.</p><pre>' + SV.logs.map(function (l) { return esc(JSON.stringify(l)); }).join("\n") + "</pre>";
      }
      return '<div class="head"><h1>Operations</h1><span class="topic">A real run of the service, recorded by the build</span></div><div class="page">' + figs + '<nav class="subtabs">' + tabs.map(function (t) { return '<a href="#ops/' + t[0] + '" class="' + (sub === t[0] ? "on" : "") + '">' + t[1] + "</a>"; }).join("") + "</nav>" + b + "</div>";
    }

    function send(cid, text) {
      if (!text.trim()) return;
      var rec = SV.conversations.filter(function (c) { return c.id === cid; })[0];
      var c = L.chats[cid] || (rec ? JSON.parse(JSON.stringify(rec)) : { id: cid, page: "/help", turns: [], handoff: null, local: true });
      c.local = true;
      var r = reply(text);
      c.turns.push({ who: "customer", clean: r.clean, redacted: r.redacted });
      if (c.handoff && r.kind !== "close") r = Object.assign({}, r, { kind: "handoff", text: "I've added this to your ticket. Someone from support will reply by email." });
      c.turns.push({ who: "assistant", kind: r.kind, text: r.text, article: r.article });
      if (r.kind === "handoff" && !c.handoff) {
        c.handoff = { priority: r.priority, reason: r.reason };
        L.tickets[cid] = { id: null, session: cid, subject: c.turns[0].clean.slice(0, 80), priority: r.priority, reason: r.reason, requester: "visitor (no email given)", tags: ["assistant-handoff", r.priority], status: "open", replies: [],
          transcript: c.turns.map(function (t) { return { who: t.who, text: t.who === "customer" ? t.clean : t.text }; }), suggested_articles: [] };
      } else if (L.tickets[cid]) L.tickets[cid].transcript = c.turns.map(function (t) { return { who: t.who, text: t.who === "customer" ? t.clean : t.text }; });
      L.chats[cid] = c; save(); A.render();
      var wb = document.getElementById("wb"); if (wb) wb.scrollTop = wb.scrollHeight;
    }

    if (A && typeof document !== "undefined") {
    document.addEventListener("submit", function (e) {
      var f = e.target;
      if (f.dataset && f.dataset.chat) { e.preventDefault(); var q = document.getElementById("wq"); send(f.dataset.chat, q.value); }
      if (f.dataset && f.dataset.reply) {
        e.preventDefault(); var t = document.getElementById("rt").value.trim(); if (!t) return A.toast("Write the reply first.");
        var id = f.dataset.reply, k = /^\d+$/.test(id) ? "#" + id : id, base = SV.tickets.filter(function (x) { return String(x.id) === id; })[0];
        var cur = L.tickets[k] || { replies: (base ? base.replies : []).slice() };
        cur.replies = (cur.replies || []).concat([{ by: A.S.as, text: t }]); cur.status = "solved"; L.tickets[k] = cur;
        audit("ticket.replied", "ticket:" + id, { chars: t.length }); A.toast("Sent by email and solved."); A.render();
      }
    });
    document.addEventListener("click", function (e) {
      var a = e.target.closest && e.target.closest("[data-try],[data-newchat]");
      if (!a) return;
      e.preventDefault();
      if (a.dataset.newchat) { var id = "W-" + (200 + Object.keys(L.chats).length + 1); L.chats[id] = { id: id, page: "/help", turns: [], handoff: null, local: true }; save(); A.go("support/" + id); return; }
      var form = document.querySelector("form[data-chat]"); if (form) send(form.dataset.chat, a.dataset.try);
    });
    document.addEventListener("change", function (e) {
      var t = e.target; if (!t.dataset || !t.dataset.sset) return;
      if (!can(A.S.as, "settings.edit")) return A.toast("Only knowledge admins change settings.");
      var v = t.dataset.sset === "widget_enabled" ? t.value === "true" : t.type === "number" ? +t.value : t.value;
      audit("settings.changed", t.dataset.sset, JSON.stringify(SV.settings[t.dataset.sset]) + " → " + JSON.stringify(v)); L.settings[t.dataset.sset] = v; save(); A.toast("Saved and audited."); A.render();
    });
    }

    return { support: supportView, tickets: ticketsView, ops: opsView, reply: reply, redact: redact, open: function () { return SV.tickets.filter(function (t) { return t.status !== "solved"; }).length; } };
  }
  if (typeof module !== "undefined" && module.exports) module.exports = { make: make };
  else root.LanternSupport = { make: make };
})(this);
