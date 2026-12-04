"""The running service behind Slack, the website chat and the knowledge desk.

It wires the rules (engine.py for staff, support.py for customers, workspace.py for the gap queue)
to storage, background jobs, roles, an audit log and the integrations:

    source.sync (Confluence, Drive, Notion, Zendesk Guide) ──▶ index.rebuild
    Slack question ──▶ answer or gap ──▶ gap.notify (Slack DM to the owner)
    website chat ──▶ answer, or handoff ──▶ ticket.create (Zendesk, one per conversation) ──▶ slack.post
"""
from __future__ import annotations

import logging

from . import connectors, corpus, support
from .platform.adapters import Mock
from .platform.audit import Audit
from .platform.auth import Forbidden, Roles
from .platform.jobs import Jobs, Permanent
from .platform.store import Store
from .workspace import Denied, Workspace

log = logging.getLogger("lantern")

PERMISSIONS = {
    "question.ask": ["Employee", "Support agent", "Knowledge admin"],
    "ticket.read": ["Support agent", "Knowledge admin", "Auditor"],
    "ticket.reply": ["Support agent", "Knowledge admin"],
    "gap.manage": ["Knowledge admin"],
    "sources.sync": ["Knowledge admin"],
    "jobs.manage": ["Knowledge admin"],
    "settings.edit": ["Knowledge admin"],
    "audit.read": ["Knowledge admin", "Auditor"],
}

DEFAULT_SETTINGS = {"widget_enabled": True, "escalation_channel": "#support-escalations", "ticket_system": "zendesk",
                    "store_question_text": True, "sync_every_minutes": 30, "reply_target_hours": 4}

ENV = {"confluence": ["CONFLUENCE_URL", "CONFLUENCE_TOKEN"], "drive": ["GOOGLE_SERVICE_ACCOUNT_JSON"], "notion": ["NOTION_TOKEN"],
       "zendesk_guide": ["ZENDESK_SUBDOMAIN", "ZENDESK_TOKEN"], "zendesk": ["ZENDESK_SUBDOMAIN", "ZENDESK_TOKEN"],
       "slack": ["SLACK_BOT_TOKEN", "SLACK_SIGNING_SECRET"], "claude": ["ANTHROPIC_API_KEY"]}

CHANNELS_THAT_EXIST = {"#support-escalations", "#support", "#people-ops"}


def _clean(row):
    return {k: v for k, v in row.items() if not k.startswith("_")}


class Tickets(Mock):
    """Zendesk Support (or Freshdesk, Intercom). Creating is idempotent on the conversation id,
    like Zendesk's external_id lookup, so a retry or a second handover never opens a second ticket."""

    def __init__(self, name):
        super().__init__(name)
        self.by_key = {}

    def call(self, op, **kw):
        super().call(op, **kw)
        if op == "create":
            dup = kw["key"] in self.by_key
            if not dup:
                self.by_key[kw["key"]] = 4800 + len(self.by_key) + 1
            return {"ticket": self.by_key[kw["key"]], "duplicate": dup}
        return {"ok": True}


class Slack(Mock):
    def call(self, op, **kw):
        if op == "post" and kw.get("channel", "").startswith("#") and kw["channel"] not in CHANNELS_THAT_EXIST:
            super().call(op, **kw)
            raise Permanent(f"Slack: channel_not_found ({kw['channel']})")
        return super().call(op, **kw)


class Service:
    def __init__(self, store=None):
        self.s = store or Store()
        self.audit = Audit(self.s)
        self.jobs = Jobs(self.s, self.audit, base_delay=60)
        users = {k: {"name": u["name"], "role": "Knowledge admin" if k in corpus.ADMINS else "Employee"} for k, u in corpus.USERS.items()}
        users["sam"] = {"name": "Sam Rivera", "role": "Support agent"}
        users["ivy"] = {"name": "Ivy Chen", "role": "Auditor"}
        self.roles = Roles(users, PERMISSIONS)
        self.ws = Workspace()
        self.help = support.index()
        self.adapters = {
            "confluence": Mock("Confluence (HR, ENG, SALES)"), "drive": Mock("Google Drive (Finance, People, Leadership)"),
            "notion": Mock("Notion (Company handbook)"), "zendesk_guide": Mock("Zendesk Guide (help center)"),
            "zendesk": Tickets("Zendesk Support (tickets)"), "slack": Slack("Slack (bot and DMs)"), "claude": Mock("Claude drafts (replayed)"),
        }
        for k, v in DEFAULT_SETTINGS.items():
            if self.s.setting(k) is None:
                self.s.set_setting(k, v)
        self._handlers()

    # ---------- jobs ----------
    def _handlers(self):
        j = self.jobs

        @j.handler("source.sync")
        def sync(p, job):
            src = p["source"]
            self.adapters[src].call("list_changes", since=p.get("since"))
            if src == "zendesk_guide":
                res = {"docs": len(self.help.docs), "warnings": []}
            else:
                r = connectors.sync(src)
                res = {"docs": len(r["docs"]), "warnings": r["warnings"]}
            self.s.put("sources", src, {"source": src, **res, "synced_at": self.s.clock()}, status="ok")
            for w in res["warnings"]:
                self.audit.record("system", "source.unmapped_sharing", w["doc"], {"source": src, "principals": w["principals"]})
            self.jobs.enqueue("index.rebuild", {"after": src}, key=f"rebuild:{src}:{p.get('since')}")
            return res

        @j.handler("index.rebuild")
        def rebuild(p, job):
            self.ws.index.build()
            self.help.build()
            return {"chunks": len(self.ws.index.chunks), "help_chunks": len(self.help.chunks)}

        @j.handler("gap.notify")
        def notify(p, job):
            self.adapters["slack"].call("dm", user=p["owner"], text=f"A question for you in Lantern: {p['question']}")
            return {"dm": p["owner"]}

        @j.handler("ticket.create")
        def create(p, job):
            conv = self.s.get("conversations", p["session"])
            if conv is None:
                raise Permanent(f"{p['session']} is gone")
            t = support.ticket(p["session"], conv["turns"], conv["handoff"], conv.get("email"))
            r = self.adapters["zendesk"].call("create", key=p["session"], ticket=t)
            self.s.put("tickets", str(r["ticket"]), {"id": r["ticket"], **t, "replies": []}, status="open")
            if not r["duplicate"]:
                self.audit.record("system", "ticket.created", p["session"], {"ticket": r["ticket"], "priority": t["priority"]})
            if t["priority"] == "high":
                self.jobs.enqueue("slack.post", {"channel": self.s.setting("escalation_channel"), "ticket": r["ticket"],
                                                 "text": f"Urgent ticket #{r['ticket']}: {t['subject']}"}, key=f"post:{r['ticket']}")
            return r

        @j.handler("slack.post")
        def post(p, job):
            return self.adapters["slack"].call("post", channel=p["channel"], text=p["text"])

    # ---------- staff questions (Slack) ----------
    def ask(self, who, question, channel=None, case_id=None):
        self.roles.require(who, "question.ask")
        m = self.ws.ask(who, question, channel, case_id=case_id)
        self.s.put("messages", m["id"], {k: v for k, v in m.items() if k != "feedback"}, status=m["decision"])
        self.audit.record(who, "question", m["id"], {"decision": m["decision"], "visibility": m["visibility"],
                                                     "docs": sorted({c.split("#")[0] for c in m.get("chunks", [])}),
                                                     "question": question if self.s.setting("store_question_text") else "(not stored)"},
                          role=self.roles.user(who)["role"])
        if m["decision"] == "unknown":
            g = self.ws.gaps[-1]
            self.jobs.enqueue("gap.notify", {"gap": g["id"], "owner": g["owner"], "question": question}, key=f"gap:{g['id']}")
        return m

    def move_gap(self, who, gap_id, action, **kw):
        role = self.roles.user(who)["role"]
        try:
            g = self.ws.move(gap_id, who, action, **kw)
        except Denied as e:
            self.audit.record(who, "denied", gap_id, {"action": action, "why": str(e)}, role=role)
            raise
        self.audit.record(who, f"gap.{action}", gap_id, {"state": g["state"]}, role=role)
        return g

    # ---------- customers (website chat) ----------
    def widget(self, session_id, text, page="/", email=None):
        if not self.s.setting("widget_enabled"):
            raise Denied("the website assistant is switched off")
        row = self.s.get("conversations", session_id)
        conv = _clean(row) if row else {"id": session_id, "page": page, "email": email, "turns": [], "handoff": None}
        r = support.reply(self.help, text)
        conv["turns"].append({"who": "customer", "clean": r["clean"], "redacted": r["redacted"]})
        if conv["handoff"] and r["kind"] not in ("close",):
            r = {**r, "kind": "handoff", "priority": conv["handoff"]["priority"], "reason": conv["handoff"]["reason"],
                 "gap": False,
             "text": "I've added this to your ticket. Someone from support will reply by email."}
        conv["turns"].append({"who": "assistant", "kind": r["kind"], "text": r["text"], "article": r.get("article")})
        if r["kind"] == "handoff":
            conv["handoff"] = conv["handoff"] or {k: r[k] for k in ("priority", "reason")} | {"suggested": r.get("suggested", [])}
        self.s.put("conversations", session_id, conv, status=conv["handoff"] and "handed over" or "open")
        self.audit.record(f"visitor:{session_id}", "chat", session_id, {"kind": r["kind"], "redacted": r["redacted"],
                                                                         "article": r.get("article")}, role="Customer")
        if r["kind"] == "handoff":
            self.jobs.enqueue("ticket.create", {"session": session_id}, key=f"ticket:{session_id}")
            if r.get("gap"):
                self.ws.gaps.append({"id": f"G-{len(self.ws.gaps) + 1:02d}", "question": r["clean"], "asker": "website visitor",
                                     "channel": "website chat", "owner": support.SUPPORT_LEAD, "state": "open",
                                     "kind": "help center gap", "history": [("open", "website")]})
        return r

    def reply_ticket(self, who, ticket_id, text):
        self.roles.require(who, "ticket.reply")
        row = self.s.get("tickets", str(ticket_id))
        if row is None:
            raise KeyError(ticket_id)
        t = _clean(row)
        t["replies"].append({"by": who, "text": text})
        self.adapters["zendesk"].call("reply", ticket=ticket_id, text=text)
        self.s.put("tickets", str(ticket_id), t, status="solved")
        self.audit.record(who, "ticket.replied", f"ticket:{ticket_id}", {"chars": len(text)}, role=self.roles.user(who)["role"])
        return t

    # ---------- admin ----------
    def sync_all(self, who="system", since="2026-11-24T08:00"):
        if who != "system":
            self.roles.require(who, "sources.sync")
        out = [self.jobs.enqueue("source.sync", {"source": s, "since": since}, key=f"sync:{s}:{since}")
               for s in list(corpus.SOURCES) + ["zendesk_guide"]]
        self.audit.record(who, "sources.sync", "all", {"since": since})
        return out

    def update_setting(self, who, key, value):
        role = self.roles.user(who)["role"]
        try:
            self.roles.require(who, "settings.edit")
        except Forbidden as e:
            self.audit.record(who, "denied", f"setting:{key}", {"why": str(e)}, role=role)
            raise
        if key not in DEFAULT_SETTINGS:
            raise KeyError(key)
        old = self.s.setting(key)
        self.s.set_setting(key, value)
        self.audit.record(who, "settings.changed", key, {"old": old, "new": value}, role=role)

    def integrations(self):
        return [dict(a.status(), key=k, needs=ENV[k]) for k, a in self.adapters.items()]

    def snapshot(self):
        return {"jobs": self.jobs.list(limit=400), "job_counts": self.jobs.counts(), "audit": self.audit.entries(limit=400),
                "audit_ok": self.audit.verify(), "integrations": self.integrations(), "roles": self.roles.matrix(), "users": self.roles.users,
                "settings": {k: self.s.setting(k) for k in DEFAULT_SETTINGS},
                "sources": [_clean(r) for r in self.s.list("sources")],
                "conversations": [_clean(r) for r in sorted(self.s.list("conversations"), key=lambda r: r["id"])],
                "tickets": [dict(_clean(r), status=r["_status"]) for r in sorted(self.s.list("tickets"), key=lambda r: r["id"])],
                "help": support.HELP, "help_source": support.HELP_SOURCE,
                "gaps": [g for g in self.ws.gaps if g["kind"] == "help center gap"]}


def demo_run(path=":memory:"):
    """A morning of the service, used by the offline demo, the tests and the live page: a sync where
    Notion rate-limits once and recovers, staff questions in Slack, ten website conversations, a
    Zendesk outage that retries and still opens one ticket per conversation, an escalation channel
    that doesn't exist (parked for a person, fixed in settings, retried), a refused settings change
    and an agent's reply."""
    from .cases import CASES
    from .platform import logs
    logs.setup()
    clock = [1763971200.0]  # 2026-11-24 08:00 UTC
    svc = Service(Store(path, clock=lambda: clock[0]))
    tick = lambda s: clock.__setitem__(0, clock[0] + s)  # noqa: E731
    svc.adapters["notion"].fail_next(1, ConnectionError("Notion 429: rate limited"))
    svc.adapters["zendesk"].fail_next(2, ConnectionError("Zendesk 503: service unavailable"))
    svc.update_setting("ruth", "escalation_channel", "#support-urgent")  # a typo: this channel doesn't exist
    svc.sync_all("ruth")
    for _ in range(3):
        tick(70)
        svc.jobs.run_due()
    for c in CASES:
        svc.ask(c["who"], c["q"], c["where"], case_id=c["id"])
        tick(20)
    for sess in support.SESSIONS:
        for t in sess["turns"]:
            svc.widget(sess["id"], t, sess["page"], sess.get("email"))
            tick(15)
    for _ in range(4):
        tick(130)
        svc.jobs.run_due()
    try:
        svc.update_setting("maya", "widget_enabled", False)
    except Forbidden as e:
        log.info("settings change refused", extra={"ctx": {"who": "maya", "why": str(e)}})
    svc.update_setting("ruth", "escalation_channel", "#support-escalations")
    dead = [j for j in svc.jobs.list("dead") if j["kind"] == "slack.post"]
    for j in dead:
        svc.jobs.drop(j["id"], "ruth")
        svc.jobs.enqueue("slack.post", dict(j["payload"], channel="#support-escalations"), key=f"repost:{j['payload']['ticket']}")
    tick(60)
    svc.jobs.run_due()
    tid = next((r["id"] for r in svc.s.list("tickets") if r["session"] == "W-104"), None)
    if tid:
        svc.reply_ticket("sam", tid, "Hi Jo, your shipment FH-20931 left the Hamburg depot this morning and arrives tomorrow before noon.")
    return svc
