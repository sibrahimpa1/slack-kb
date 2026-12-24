"""The running service behind Slack, the website chat and the knowledge desk.

It wires the rules (engine.py for staff, support.py for customers, workspace.py for the gap queue)
to storage, background jobs, roles, an audit log and the integrations:

    source.sync (Confluence, Drive, Notion, Zendesk Guide) ──▶ index.rebuild
    Slack question ──▶ answer or gap ──▶ gap.notify (Slack DM to the owner)
    website chat ──▶ answer, or handoff ──▶ ticket.create (Zendesk, one per conversation) ──▶ slack.post
    Zendesk webhook (ticket solved) ──▶ conversation closed
    source.sync found wider sharing ──▶ held for the page owner; narrower sharing applies at once
    gaps.overdue (hourly) ──▶ the question moves to the next person who may know
    health.scan (daily) ──▶ review task + Slack DM to the page owner
    digest.weekly ──▶ digest.send (one Slack DM per owner per week)
    gap.published, ticket.created, page.flagged ──▶ webhook.deliver (signed, to the client's endpoints)

Everything the knowledge desk knows (questions, feedback, gaps, page reviews, published answers and
sharing changes) is stored. The API and the worker are separate processes with their own copy in memory, so
every change runs in tx(): take the database's write lock, reload if the other process has committed since,
change, store, queue the jobs that follow, commit. A crash or an error in the middle leaves none of it behind.
"""
from __future__ import annotations

import contextlib
import csv
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import time

from . import answer, connectors, corpus, engine, insights, publishing, routing, sharing, support
from .platform.access import ApiKeys, RateLimit, Webhooks, same, sign
from .platform.adapters import Mock, pick
from .platform.audit import Audit
from .platform.auth import Forbidden, Roles
from .platform.jobs import Jobs, Permanent
from .platform.net import LiveWebhooks, check_url
from .platform.store import Conflict, Store
from .slack_app import CHANNEL_IDS, Handler, mrkdwn
from .workspace import Denied, Workspace

MAX_QUESTION = 2000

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
    "export.read": ["Knowledge admin", "Auditor"],
    "keys.manage": ["Knowledge admin"],
    "webhooks.manage": ["Knowledge admin"],
}

EVENTS = ("gap.published", "ticket.created", "page.flagged", "sharing.held")

DEFAULT_SETTINGS = {"widget_enabled": True, "escalation_channel": "#support-escalations", "ticket_system": "zendesk",
                    "store_question_text": True, "sync_every_minutes": 30, "reply_target_hours": 4, "answer_within_hours": 24,
                    "digest_weekday": 0, "digest_hour": 8, "health_min_feedback": 2, "chat_per_minute": 12}

ENV = {"confluence": ["CONFLUENCE_URL", "CONFLUENCE_TOKEN"], "drive": ["GOOGLE_SERVICE_ACCOUNT_JSON"], "notion": ["NOTION_TOKEN"],
       "zendesk_guide": ["ZENDESK_SUBDOMAIN", "ZENDESK_TOKEN"], "zendesk": ["ZENDESK_SUBDOMAIN", "ZENDESK_TOKEN"],
       "slack": ["SLACK_BOT_TOKEN", "SLACK_SIGNING_SECRET"], "claude": ["ANTHROPIC_API_KEY"],
       "webhooks": ["LANTERN_WEBHOOK_SECRET"]}

INTEGER_SETTINGS = {"sync_every_minutes": (5, 1440), "chat_per_minute": (1, 600), "health_min_feedback": (1, 50),
                    "digest_hour": (0, 23), "digest_weekday": (0, 6), "reply_target_hours": (1, 168), "answer_within_hours": (1, 336)}
ANSWER_SETTINGS = ("answer_threshold", "min_terms", "hint_restricted")  # kept by the workspace
TICKET_STATES = ("open", "pending", "solved", "closed")
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]+(?:\.[\w-]+)+")

CHANNELS_THAT_EXIST = {"#support-escalations", "#support", "#people-ops"}


def _clean(row):
    return {k: v for k, v in row.items() if not k.startswith("_")}


def _cell(value):
    """A spreadsheet runs a cell that starts with one of these as a formula; a leading quote makes it text."""
    return "'" + value if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def _plain(obj):
    """What the object looks like after a trip through JSON (tuples become lists)."""
    return json.loads(json.dumps(obj))


def week_of(ts):
    import datetime
    y, w, _ = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isocalendar()
    return f"{y}-W{w:02d}"


class Outbound(Mock):
    """Outgoing webhooks (POST to the client's URLs). Mock: records each delivery; an URL can be told to fail."""

    def __init__(self, name):
        super().__init__(name)
        self.failing = {}

    def call(self, op, **kw):
        url = kw.get("url", "")
        if self.failing.get(url):
            self.failing[url] -= 1
            super().call(op, **kw)
            raise ConnectionError(f"{url} answered 502")
        return super().call(op, **kw)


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
    def __init__(self, store=None, auth=None):
        """auth "dev": the X-User header stands in for SSO and unset webhook secrets have known values. auth "keys":
        only API keys, and an endpoint whose secret isn't set refuses everything."""
        self.s = store or Store()
        dev = (auth or os.environ.get("LANTERN_AUTH") or "dev") != "keys"
        self.audit = Audit(self.s)
        self.jobs = Jobs(self.s, self.audit, base_delay=60)
        users = {k: {"name": u["name"], "role": "Knowledge admin" if k in corpus.ADMINS else "Employee"} for k, u in corpus.USERS.items()}
        users["sam"] = {"name": "Sam Rivera", "role": "Support agent"}
        users["ivy"] = {"name": "Ivy Chen", "role": "Auditor"}
        self.roles = Roles(users, PERMISSIONS)
        self.ws = Workspace()
        self.source_acl = {}  # the mock sources' own state: sharing edited there since the pages were written
        self.keys = ApiKeys(self.s, self.roles)
        self.limits = RateLimit(self.s.clock, per_minute=int(os.environ.get("LANTERN_RATE_PER_MINUTE") or 120))
        self.chat_limits = RateLimit(self.s.clock, per_minute=int(self.s.setting("chat_per_minute") or DEFAULT_SETTINGS["chat_per_minute"]))
        env = {"zendesk": os.environ.get("ZENDESK_WEBHOOK_SECRET") or (dev and "dev-zendesk-secret"),
               "lantern": os.environ.get("LANTERN_WEBHOOK_SECRET") or (dev and "dev-webhook-secret")}
        self.webhooks = Webhooks(self.s, {k: v for k, v in env.items() if v}, schemes={"zendesk": "zendesk"})
        self.slack_secret = os.environ.get("SLACK_SIGNING_SECRET") or ("dev-slack-secret" if dev else None)
        self.allow_user_header = dev
        self.adapters = {
            "confluence": Mock("Confluence (HR, ENG, SALES)"), "drive": Mock("Google Drive (Finance, People, Leadership)"),
            "notion": Mock("Notion (Company handbook)"), "zendesk_guide": Mock("Zendesk Guide (help center)"),
            "zendesk": Tickets("Zendesk Support (tickets)"), "slack": Slack("Slack (bot and DMs)"), "claude": Mock("Model drafts (sample text)"),
            "webhooks": pick("Outgoing webhooks (your endpoints)", (), Outbound("Outgoing webhooks (your endpoints)"), LiveWebhooks),
        }
        self._stale = False
        with self.s.tx():
            for k, v in DEFAULT_SETTINGS.items():
                if self.s.setting(k) is None:
                    self.s.set_setting(k, v)
            if self.s.setting("chat_secret") is None:
                self.s.set_setting("chat_secret", secrets.token_hex(32))
            self._load()
            self._save()
        self._handlers()

    # ---------- the knowledge desk's state ----------
    def _load(self):
        """Rebuild the workspace from the database: published answers and sharing changes first (they change
        the index), then questions, gaps and review tasks. A fresh database keeps the workspace's defaults."""
        ws, seen = Workspace(), self.s.data_version()
        for d in sorted(self.s.list("faq"), key=lambda r: r["id"]):
            (ws.help if d["groups"] == ["public"] else ws.index).docs[d["id"]] = _clean(d)
        for row in self.s.list("sharing"):
            if row["doc"] in ws.index.docs:
                ws.index.docs[row["doc"]]["groups"] = list(row["groups"])
        for coll in ("rulings", "held", "dates"):
            getattr(ws, coll).update({r["id"] if coll == "rulings" else r["doc"]: _clean(r) for r in self.s.list(coll)})
        for d, r in ws.dates.items():
            if d in ws.index.docs:
                ws.index.docs[d]["review_by"] = r["review_by"]
        ws.apply_rulings()
        ws.index.build()
        ws.help.build()
        num = lambda r: int(r["id"].split("-")[1])  # noqa: E731
        ws.messages = [_clean(r) for r in sorted(self.s.list("messages"), key=num)]
        stored = self.s.list("gaps")
        if stored:
            ws.gaps = [_clean(r) for r in sorted(stored, key=num)]
        stored = self.s.list("reviews")
        if stored:
            ws.reviews = [_clean(r) for r in sorted(stored, key=num)]
            ws.touched.clear()
        saved = self.s.setting("answer_settings")
        if saved:
            ws.settings.update(saved)
        self.ws, self._stale, self._seen = ws, False, seen

    def _save(self):
        """Write the messages, gaps and reviews that changed since they were last stored."""
        for coll, items, status in (("messages", self.ws.messages, "decision"), ("gaps", self.ws.gaps, "state"),
                                    ("reviews", self.ws.reviews, "state")):
            ids = {i for c, i in self.ws.touched if c == coll}
            for it in reversed(items) if ids else ():
                if it["id"] in ids:
                    data = _plain(it)
                    if coll == "messages" and not self.s.setting("store_question_text"):
                        data["question"] = "(not stored)"
                        self.ws.messages[self.ws.messages.index(it)] = data  # not in memory either; the caller keeps its copy
                    self.s.put(coll, it["id"], data, status=it[status])
                    ids.discard(it["id"])
                    if not ids:
                        break
        for coll, id in sorted(self.ws.touched):
            if coll in ("rulings", "held", "dates"):
                row = getattr(self.ws, coll).get(id)
                if row is None:
                    self.s.delete(coll, id)
                else:
                    self.s.put(coll, id, _plain(row), status=row.get("state", "current"))
        self.ws.touched.clear()

    @property
    def help(self):
        """The customers' index: help-center articles and answers published from customers' questions."""
        return self.ws.help

    @contextlib.contextmanager
    def tx(self):
        """One change to the knowledge desk: see the module's docstring. Nested calls join the outer one."""
        with self.s.tx():
            outer = self.s.depth == 1
            if outer:
                self._refresh()
            try:
                yield self.ws
                if outer:
                    self._save()
            except BaseException:
                self._stale = True  # what is in memory was rolled back in the database
                raise

    def _refresh(self):
        if self._stale or self.s.data_version() != self._seen:
            self._load()

    def desk(self):
        """The workspace for reading, up to date with what other processes stored."""
        with self.s.lock:
            self._refresh()
            return self.ws

    def _version(self, coll, id):
        row = self.s.get(coll, id)
        if row is None:
            raise KeyError(id)
        return row["_version"]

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
                r = connectors.sync(src, self.source_acl)
                res = {"docs": len(r["docs"]), "warnings": r["warnings"]}
            with self.tx():
                for d in r["docs"] if src != "zendesk_guide" else ():
                    if d["doc"] in self.source_acl:
                        self.sharing_change(src, d["doc"], d["groups"])
                self.s.put("sources", src, {"source": src, **res, "synced_at": self.s.clock()}, status="ok")
                for w in res["warnings"]:
                    self.audit.record("system", "source.unmapped_sharing", w["doc"], {"source": src, "principals": w["principals"]})
                self.jobs.enqueue("index.rebuild", {"after": src}, key=f"rebuild:{src}:{p.get('since')}")
            return res

        @j.handler("index.rebuild")
        def rebuild(p, job):
            with self.s.lock:
                self.desk().index.build()
                self.help.build()
            return {"chunks": len(self.ws.index.chunks), "help_chunks": len(self.help.chunks)}

        @j.handler("gap.notify")
        def notify(p, job):
            self.adapters["slack"].call("dm", user=p["owner"], text=f"A question for you in Lantern: {mrkdwn(p['question'])}")
            return {"dm": p["owner"]}

        @j.handler("ticket.create")
        def create(p, job):
            conv = self.s.get("conversations", p["session"])
            if conv is None:
                raise Permanent(f"{p['session']} is gone")
            t = support.ticket(p["session"], conv["turns"], conv["handoff"], conv.get("email"))
            r = self.adapters["zendesk"].call("create", key=p["session"], ticket=t)
            with self.tx():
                if self.s.get("tickets", str(r["ticket"])) is None:  # a rerun must not wipe replies or reopen a solved ticket
                    sent, conv = len(conv["turns"]), self.s.get("conversations", p["session"])
                    t = support.ticket(p["session"], conv["turns"], conv["handoff"], conv.get("email"))
                    for i in range(sent, len(conv["turns"])):  # written while Zendesk was creating the ticket
                        if conv["turns"][i]["who"] == "customer":
                            self._comment(r["ticket"], p["session"], i, conv["turns"][i]["clean"], t["priority"])
                    self.s.put("tickets", str(r["ticket"]), {"id": r["ticket"], **t, "replies": []}, status="open")
                    self.audit.record("system", "ticket.created", p["session"], {"ticket": r["ticket"], "priority": t["priority"]})
                    self.emit("ticket.created", {"ticket": r["ticket"], "priority": t["priority"], "reason": t.get("reason"), "session": p["session"]},
                              key=str(r["ticket"]))
                    if t["priority"] == "high":
                        self._post_urgent(r["ticket"], t["subject"])
            return r

        @j.handler("ticket.comment")
        def ticket_comment(p, job):
            return self.adapters["zendesk"].call("comment", ticket=p["ticket"], text=p["text"], priority=p["priority"], status="open")

        @j.handler("ticket.reply")
        def ticket_reply(p, job):
            return self.adapters["zendesk"].call("reply", ticket=p["ticket"], text=p["text"])

        @j.handler("slack.event")
        def slack_event(p, job):
            """Answer one Slack event. The stored question carries the event id and the reply has it as its key, so a
            worker that dies halfway and runs this again neither logs the question twice nor replies twice."""
            _, out = Handler(self.slack_facade(event=p["event_id"]), None).event(p["event"])
            method = out.pop("method", None)
            if method:
                self.jobs.enqueue("slack.reply", {"method": method, "payload": out}, key=f"slack.reply:{p['event_id']}")
            return {"method": method}

        @j.handler("slack.post")
        def post(p, job):
            return self.adapters["slack"].call("post", channel=p["channel"], text=p["text"])

        @j.handler("slack.reply")
        def slack_reply(p, job):
            return self.adapters["slack"].call(p["method"], **p["payload"])

        @j.handler("health.scan")
        def scan(p, job):
            with self.tx() as ws:
                rows = insights.page_health(ws.messages, ws.index.docs, {"min_feedback": self.s.setting("health_min_feedback")})
                flagged = [r for r in rows if r["flagged"]]
                for r in flagged:
                    t = ws.add_review(r["doc"], r["owner"], r["why"])
                    first = self.jobs.enqueue("slack.dm", {"user": r["owner"], "text": f"Lantern: people say {mrkdwn(r['title'])} isn't helping ({r['why']}). Review task {t['id']}."},
                                              key=f"health:{r['doc']}:{p['day']}")
                    if not first["duplicate"]:
                        self.audit.record("system", "page.flagged", r["doc"], {"why": r["why"], "review": t["id"], "evidence": [e["message"] for e in r["evidence"]]})
                        self.emit("page.flagged", {"doc": r["doc"], "title": r["title"], "owner": r["owner"], "why": r["why"]}, key=f"{r['doc']}:{p['day']}")
            return {"pages": len(rows), "flagged": [r["doc"] for r in flagged]}

        @j.handler("slack.dm")
        def dm(p, job):
            return self.adapters["slack"].call("dm", user=p["user"], text=p["text"])

        @j.handler("gaps.overdue")
        def overdue(p, job):
            moved = []
            with self.tx() as ws:
                now = self.s.clock()
                for g in ws.gaps:
                    if g["state"] not in ("open", "assigned") or not g.get("due") or g["due"] > now:
                        continue
                    was, to = g["owner"], ws.escalate(g["id"])
                    self._due(g, again=to is not None)
                    self.audit.record("system", "gap.escalated", g["id"], {"from": was, "to": to})
                    if to:
                        self.jobs.enqueue("gap.notify", {"gap": g["id"], "owner": to, "question": g["question"]}, key=f"gap:{g['id']}:{to}:{len(g['history'])}")
                        moved.append([g["id"], to])
            return {"moved": moved}

        @j.handler("digest.weekly")
        def weekly(p, job):
            health, ws = self.health(), self.desk()
            owners = sorted({g["owner"] for g in ws.gaps} | {r["owner"] for r in ws.reviews} | {h["owner"] for h in health})
            sent = []
            for o in owners:
                if o not in corpus.USERS and o != support.SUPPORT_LEAD:
                    continue
                d = insights.digest(o, ws.gaps, ws.reviews, health, users=self.roles.users, week=p["week"])
                if d:
                    with self.s.tx():
                        if not self.jobs.enqueue("digest.send", {"owner": o, "week": p["week"]}, key=f"digest:{o}:{p['week']}")["duplicate"]:
                            self.s.put("digests", f"{p['week']}:{o}", d, status="queued")
                    sent.append(o)
            return {"week": p["week"], "owners": sent}

        @j.handler("digest.send")
        def send_digest(p, job):
            d = self.s.get("digests", f"{p['week']}:{p['owner']}")
            r = self.adapters["slack"].call("dm", user=p["owner"], text=mrkdwn(d["text"]))
            self.s.put("digests", f"{p['week']}:{p['owner']}", _clean(d), status="sent")
            return r

        @j.handler("webhook.deliver")
        def deliver(p, job):
            sub = self.s.x("SELECT * FROM subscriptions WHERE id=?", (p["sub"],)).fetchone()
            if sub is None or sub["disabled_at"]:
                raise Permanent("subscription removed")
            body = json.dumps({"id": p["id"], "event": p["event"], "data": p["data"]}, sort_keys=True).encode()
            ts = str(int(self.s.clock()))
            return self.adapters["webhooks"].call("post", url=sub["url"], body=body.decode(), headers={
                "X-Lantern-Event": p["event"], "X-Lantern-Timestamp": ts, "X-Lantern-Signature": sign(sub["secret"], ts, body)})

    # ---------- staff questions (Slack) ----------
    def ask(self, who, question, channel=None, case_id=None, event=None, model=True):
        """event: the Slack event this question came from. model=False quotes the page instead of waiting for a draft."""
        self.roles.require(who, "question.ask")
        if not isinstance(question, str) or not question.strip():
            raise ValueError("ask a question")
        if len(question) > MAX_QUESTION:
            raise ValueError(f"keep a question under {MAX_QUESTION} characters")
        draft = None
        if model and answer.live():  # the model is slow: ask it before taking the write lock, check its draft inside
            with self.s.lock:
                r = self.desk().decide(who, question, channel)
                passages = answer.passages(self.ws.index, r) if r["decision"] == "answer" else None
            draft = answer.draft_for(case_id, question, passages) if passages else None
        with self.tx() as ws:
            again = next((m for m in ws.messages if event and m.get("event") == event), None)
            if again:
                return again
            m = ws.ask(who, question, channel, case_id=case_id, draft=draft, fetch=False)
            if event:
                m["event"] = event
            self.audit.record(who, "question", m["id"], {"decision": m["decision"], "visibility": m["visibility"],
                                                         "docs": sorted({c.split("#")[0] for c in m.get("chunks", [])}),
                                                         "question": question if self.s.setting("store_question_text") else "(not stored)"},
                              role=self.roles.user(who)["role"])
            if m["decision"] == "unknown":
                g = ws.gap(m["gap"])
                if m.get("gap_merged"):  # same question as an open gap: no second DM, the owner sees the demand
                    self.audit.record("system", "gap.asked_again", g["id"], {"message": m["id"], "demand": insights.demand(g)})
                else:
                    self._due(g)
                    self.jobs.enqueue("gap.notify", {"gap": g["id"], "owner": g["owner"], "question": question}, key=f"gap:{g['id']}")
        return m

    def feedback(self, who, message_id, kind):
        self.roles.require(who, "question.ask")
        with self.tx() as ws:
            m = next((x for x in ws.messages if x["id"] == message_id), None)
            if m is None:
                raise KeyError(message_id)
            in_channel = m.get("visibility") == "channel" and who in ws.channels.get(m["channel"], {"members": ()})["members"]
            if m["asker"] != who and not in_channel and not self.roles.can(who, "gap.manage"):
                raise Forbidden("you can react only to answers you could see")
            before, gaps = len(m["feedback"]), len(ws.gaps)
            ws.feedback(message_id, who, kind)
            for g in ws.gaps[gaps:]:  # the reader is told the owner gets it, so the owner gets it
                self._due(g)
                self.jobs.enqueue("gap.notify", {"gap": g["id"], "owner": g["owner"], "question": g["question"]}, key=f"gap:{g['id']}")
            if len(m["feedback"]) > before:
                self.audit.record(who, "feedback", message_id, {"kind": kind}, role=self.roles.user(who)["role"])
        return {"message": message_id, "feedback": m["feedback"]}

    def move_gap(self, who, gap_id, action, expect_version=None, **kw):
        role = self.roles.user(who)["role"]
        try:
            with self.tx() as ws:
                current = self._version("gaps", gap_id)
                if expect_version is not None and int(expect_version) != current:
                    raise Conflict(f"gap {gap_id} changed (version {current}, you had {expect_version}); reload it")
                doc_id, was = ws.gap(gap_id).get("doc"), (ws.gap(gap_id)["state"], ws.gap(gap_id)["owner"])
                g = ws.move(gap_id, who, action, **kw)
                if action in ("assign", "reopen"):
                    self._due(g)
                if action == "assign" and was != ("assigned", g["owner"]):  # a second click is not a second message
                    self.jobs.enqueue("gap.notify", {"gap": gap_id, "owner": g["owner"], "question": g["question"]},
                                      key=f"gap:{gap_id}:{g['owner']}:{len(g['history'])}")
                if action == "retract":
                    self.s.delete("faq", doc_id)
                if action == "publish":
                    doc = (ws.help if g["kind"] == "help center gap" else ws.index).docs[g["doc"]]
                    self.s.put("faq", doc["id"], _plain(doc), status="published")
                    self._tell_askers(ws, g)
                    times = sum(1 for h in g["history"] if h[0] == "published")  # a corrected answer is a new event
                    self.emit("gap.published", {"gap": gap_id, "doc": doc["id"], "title": doc["title"], "groups": doc["groups"], "owner": g["owner"]},
                              key=gap_id if times == 1 else f"{gap_id}:{times}")
                self._save()
                over = {"override": g["override"]} if action == "publish" and g.get("override") else {}
                self.audit.record(who, f"gap.{action}", gap_id, {"state": g["state"], **over}, role=role)
                return dict(g, version=self._version("gaps", gap_id))
        except Denied as e:  # recorded after the rollback, or the refusal would be undone with the change
            self.audit.record(who, "denied", gap_id, {"action": action, "why": str(e)}, role=role)
            raise

    def _due(self, g, again=True):
        """When the question moves on if nobody has answered. Customers' questions have their own ticket deadline."""
        g["due"] = self.s.clock() + self.s.setting("answer_within_hours") * 3600 if again and g["kind"] != "help center gap" else None
        self.ws.touched.add(("gaps", g["id"]))

    def _tell_askers(self, ws, g):
        """The people who were told they'd get the answer get it, if they are among its readers."""
        for u in (t["user"] for t in g["told"]):
            self.jobs.enqueue("slack.dm", {"user": u, "text": f"You asked: {mrkdwn(g['question'])}\n{mrkdwn(g['answer'])}"},
                              key=f"answered:{g['id']}:{u}:{len(g['history'])}")

    # ---------- answering a gap ----------
    def _gap_for(self, who, gap_id):
        ws = self.desk()
        g = ws.gap(gap_id)
        if who != g["owner"] and not self.roles.can(who, "gap.manage"):
            raise Forbidden("only the owner or a knowledge admin can see this question")
        return ws, g

    def experts(self, who, gap_id):
        self.roles.require(who, "gap.manage")  # the reasons name pages and colleagues' answers
        ws, g = self._gap_for(who, gap_id)
        cs = routing.candidates(ws.index, g["question"], ws.gaps, ws.users, g["asker"], g.get("tried", ()))
        for c in cs:  # a page this admin may not open is not named to them
            c["why"] = [w if "doc" not in w or self.knows(who, w["doc"]) else {"kind": "owns", "points": w["points"]} for w in c["why"]]
        return cs

    def thread_reply(self, who, gap_id, text):
        with self.tx() as ws:
            _, g = self._gap_for(who, gap_id)
            ws.add_reply(gap_id, who, text)
            self.audit.record(who, "gap.replied", gap_id, {"chars": len(text)}, role=self.roles.user(who)["role"])
        return g["thread"]

    def draft(self, who, gap_id):
        """An answer put together from what people wrote in the thread, each sentence with the message it is from."""
        _, g = self._gap_for(who, gap_id)
        return {"thread": g.get("thread", []), **publishing.draft_from_thread(g.get("thread", []), g["asker"])}

    def check(self, who, gap_id, text=None, groups=None):
        """What publishing would do. Colleagues' questions and pages the caller can't open are counted, not quoted."""
        ws, g = self._gap_for(who, gap_id)
        if text is not None and (not isinstance(text, str) or len(text) > 5000):
            raise ValueError("an answer is text of up to 5000 characters")
        if groups is not None and (not isinstance(groups, list) or any(not isinstance(x, str) or x not in corpus.GROUPS for x in groups)):
            raise ValueError("readers must be groups from the directory")
        r = _plain(ws.publish_check(g, text, groups))
        mine = corpus.USERS.get(who, {"groups": []})["groups"]
        sees = lambda d: d.startswith("FAQ-") or engine.can_read(ws.index, mine, d)  # noqa: E731
        for x in r["leaks"]:
            if not sees(x["doc"]):
                x.update(doc=None, source=None)
        r["conflicts"] = [c for c in r["conflicts"] if sees(c["keep"]["doc"]) and sees(c["drop"]["doc"])]
        r["changed_total"] = len(r["changed"])
        if not self.roles.can(who, "gap.manage"):
            r["changed"] = [c for c in r["changed"] if c["asker"] == who]
        r["changed"] = [c for c in r["changed"] if all(not c[s]["doc"] or sees(c[s]["doc"]) for s in ("before", "after"))]
        return r

    # ---------- pages that disagree ----------
    def conflicts(self, who):
        """Open and settled disagreements between pages this person can read."""
        self.roles.require(who, "question.ask")
        ws, mine = self.desk(), corpus.USERS.get(who, {"groups": []})["groups"]
        ok = lambda c: all(c[s]["doc"] in ws.index.docs and engine.can_read(ws.index, mine, c[s]["doc"]) for s in ("keep", "drop"))  # noqa: E731
        return {"open": [dict(c, may_settle=ws.may_rule(who, c)) for c in ws.index.conflicts() if ok(c)],
                "settled": [r for r in ws.rulings.values() if ok(r)]}

    def settle(self, who, conflict_id, keep):
        self.roles.require(who, "question.ask")
        if conflict_id not in {c["id"] for c in self.conflicts(who)["open"]}:
            raise KeyError(conflict_id)
        with self.tx() as ws:
            r = ws.rule(who, conflict_id, keep)
            self.audit.record(who, "conflict.settled", conflict_id, {"keep": keep}, role=self.roles.user(who)["role"])
            if not r["both"]:
                d = ws.index.docs[r["drop"]["doc"]]
                if d["owner"] != who:
                    self.jobs.enqueue("slack.dm", {"user": d["owner"], "text": f"Lantern: {mrkdwn(d['title'])} says {mrkdwn(r['drop']['value'])}, and that has been ruled wrong. Please correct the page."},
                                      key=f"conflict:{conflict_id}:{int(self.s.clock())}")
        return r

    def reopen(self, who, conflict_id):
        self.roles.require(who, "question.ask")
        if conflict_id not in {r["id"] for r in self.conflicts(who)["settled"]}:
            raise KeyError(conflict_id)
        with self.tx() as ws:
            ws.undo_ruling(who, conflict_id)
            self.audit.record(who, "conflict.reopened", conflict_id, role=self.roles.user(who)["role"])

    # ---------- people who were told something that turned out wrong ----------
    def corrections(self, who):
        """What this person may correct. Owners see how many people were told; admins see who and what they asked."""
        self.roles.require(who, "question.ask")
        ws = self.desk()
        out = [c for c in ws.corrections() if ws.may_correct(who, c)]
        for c in out:
            c["total"] = len({p["asker"] for p in c["people"]})
            if not self.roles.can(who, "gap.manage"):
                c["people"] = [p for p in c["people"] if p["asker"] == who]
        return out

    def correct(self, who, cause):
        """Send the corrections for one decision: in the channel where the answer was open, else in a direct message."""
        self.roles.require(who, "question.ask")
        with self.tx() as ws:
            sent = ws.correct(who, cause)
            for p, text in sent:
                # one key per thing said to a person, so a job that runs twice is one message
                key = f"correction:{cause}:{p['asker']}:{p['channel'] or 'dm'}:{ws.audit[-1]['seq']}:{int(self.s.clock())}"
                if p["channel"]:
                    channel = next(k for k, v in CHANNEL_IDS.items() if v == p["channel"])
                    self.jobs.enqueue("slack.reply", {"method": "chat.postMessage", "payload": {
                        "channel": channel, "text": f"<@{corpus.USERS[p['asker']]['slack']}> {mrkdwn(text)}"}}, key=key)
                else:
                    self.jobs.enqueue("slack.dm", {"user": p["asker"], "text": mrkdwn(text)}, key=key)
            people = len({p["asker"] for p, _ in sent})
            self.audit.record(who, "correction.sent", cause, {"people": people, "answers": sum(len(p["ids"]) for p, _ in sent)},
                              role=self.roles.user(who)["role"])
        return {"id": cause, "people": people}

    # ---------- who can read what, and why ----------
    def knows(self, who, doc_id):
        """May this person hear that the page exists?"""
        ws = self.ws
        d = ws.index.docs.get(doc_id)
        return d is not None and (d["discoverable"] or d["owner"] == who or engine.can_read(ws.index, corpus.USERS.get(who, {"groups": []})["groups"], doc_id))

    def _page_for(self, who, doc_id):
        self.roles.require(who, "question.ask")
        ws = self.desk()
        if not self.knows(who, doc_id):
            raise KeyError(doc_id)
        return ws, ws.index.docs[doc_id]

    def explain(self, who, doc_id, person=None, channel=None):
        """Why someone can or can't read a page. Anyone may ask about themselves, owners and admins about others."""
        ws, d = self._page_for(who, doc_id)
        person = person or who
        if person not in corpus.USERS or (channel is not None and channel not in corpus.CHANNELS):
            raise KeyError(person)
        if person != who and who != d["owner"] and not self.roles.can(who, "gap.manage"):
            raise Forbidden("only the page owner or a knowledge admin can check for someone else")
        if channel is not None and who not in corpus.CHANNELS[channel]["members"] and not self.roles.can(who, "gap.manage"):
            raise Forbidden("you are not in that channel")
        out = sharing.explain(ws.index, person, doc_id, ws.users, ws.channels, channel)
        if d["source"] in corpus.SOURCES:
            native = connectors.native_acl(d, self.source_acl) if d["id"] in {x["id"] for x in corpus.DOCS} else []
            if who == d["owner"] or self.roles.can(who, "gap.manage"):  # the list can name people outside the company
                out["at_source"] = [{"principal": p, "group": connectors.MAPPING[d["source"]].get(p)} for p in native]
        held = ws.held.get(doc_id)
        out["held"] = held if held and ws.may_share(who, doc_id) else None
        return out

    def trace(self, who, person, question, channel=None):
        """What a question would find for someone, page by page. Admins only, and without pages the admin may not hear of."""
        self.roles.require(who, "gap.manage")
        if person not in corpus.USERS or (channel is not None and channel not in corpus.CHANNELS):
            raise KeyError(person)
        if channel is not None and person not in corpus.CHANNELS[channel]["members"]:
            raise ValueError(f"{person} is not in #{channel}")
        if not isinstance(question, str) or not question.strip() or len(question) > MAX_QUESTION:
            raise ValueError("ask a question")
        ws = self.desk()
        r = sharing.trace(ws.index, question, person, channel, ws.settings, ws.users, ws.channels)
        r["pages"] = [p for p in r["pages"] if self.knows(who, p["doc"])]
        if r["doc"] and not self.knows(who, r["doc"]):
            return {"decision": "unknown", "visibility": r["visibility"], "doc": None, "text": None, "pages": r["pages"]}
        if r["doc"] and not engine.can_read(ws.index, corpus.USERS[who]["groups"], r["doc"]):
            r["text"] = None  # the admin learns which page answers, not what it says
        return r

    def impact(self, who, doc_id, groups):
        """Who and which past answers a sharing change would touch. Owners see counts; admins see the questions."""
        ws, d = self._page_for(who, doc_id)
        if who != d["owner"] and not self.roles.can(who, "gap.manage"):
            raise Forbidden("only the page owner or a knowledge admin can check this")
        if not isinstance(groups, list) or any(not isinstance(g, str) or g not in corpus.GROUPS for g in groups):
            raise ValueError("readers must be groups from the directory")
        r = sharing.impact(ws.index, doc_id, groups, ws.messages, ws.settings, ws.users, ws.channels)
        r["answers_total"] = len(r["answers"])
        if not self.roles.can(who, "gap.manage"):
            r["answers"] = []
        r["answers"] = [a for a in r["answers"] if all(not a[s]["doc"] or self.knows(who, a[s]["doc"]) for s in ("before", "after"))]
        return r

    def held(self, who):
        """Sharing changes waiting for this person."""
        self.roles.require(who, "question.ask")
        ws = self.desk()
        return [h for h in ws.held.values() if h["state"] == "waiting" and ws.may_share(who, h["doc"])]

    def decide_sharing(self, who, doc_id, allow):
        role = self.roles.user(who)["role"]
        if not isinstance(allow, bool):
            raise ValueError("allow is true or false")
        if not self.knows(who, doc_id):
            raise KeyError(doc_id)
        with self.tx() as ws:
            h = ws.decide_sharing(who, doc_id, allow)
            if allow:
                self.s.put("sharing", doc_id, {"doc": doc_id, "groups": h["groups"], "source": h["source"]}, status="current")
            self.audit.record(who, "sharing.allowed" if allow else "sharing.refused", doc_id, {"groups": h["groups"], "added": h["added"]}, role=role)
        return h

    def close_review(self, who, review_id, note="", still_correct=False):
        self.roles.require(who, "question.ask")
        with self.tx() as ws:
            r = ws.close_review(review_id, who, str(note)[:500], bool(still_correct))
            self.audit.record(who, "review.done", review_id, {"doc": r["doc"], "still_correct": bool(still_correct)}, role=self.roles.user(who)["role"])
        return r

    def sharing_change(self, source, doc_id, groups):
        """A connector reports new sharing on a page (pushed or found by a sync). The next question uses it."""
        with self.tx() as ws:
            if doc_id not in ws.index.docs:
                raise KeyError(doc_id)
            d = ws.index.docs[doc_id]
            old, waiting = list(d["groups"]), dict(ws.held.get(doc_id) or {})
            h = ws.source_change(source, doc_id, groups)
            if d["groups"] != old:
                self.s.put("sharing", doc_id, {"doc": doc_id, "groups": list(d["groups"]), "source": source}, status="current")
                self.audit.record(f"sync:{source}", "sharing.changed", doc_id, {"old": old, "new": list(d["groups"])})
            if h and h["state"] == "waiting" and h != waiting:
                self.audit.record(f"sync:{source}", "sharing.held", doc_id, {"added": h["added"], "why": h["why"]})
                names = " and ".join(corpus.GROUPS[g] for g in h["added"])
                self.jobs.enqueue("slack.dm", {"user": d["owner"], "text": f"Lantern: {mrkdwn(d['title'])} was shared with {names} at the source. Lantern waits for your OK."},
                                  key=f"held:{doc_id}:{','.join(h['groups'])}:{int(self.s.clock())}")
                # not the title: subscribers get the event whoever they are
                self.emit("sharing.held", {"doc": doc_id, "added": h["added"], "why": h["why"]}, key=f"{doc_id}:{int(self.s.clock())}")

    # ---------- customers (website chat) ----------
    def chat_token(self, session_id):
        return hmac.new(self.s.setting("chat_secret").encode(), session_id.encode(), hashlib.sha256).hexdigest()

    def chat(self, session_id, text, token=None, page="/", email=None):
        """What the public endpoint calls. The first message of a conversation gets a token back; every later one
        must carry it, so knowing or guessing an id doesn't let anyone write into another visitor's conversation."""
        if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
            raise ValueError("a conversation id is up to 64 letters, digits, - or _")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("write a message")
        if email is not None and (not isinstance(email, str) or not EMAIL.fullmatch(email)):
            raise ValueError("that doesn't look like an email address")
        with self.tx():
            if self.s.get("conversations", session_id) is not None and not same(self.chat_token(session_id), token):
                raise Forbidden("this conversation belongs to someone else")
            r = self.widget(session_id, text, str(page)[:200], email)
        return dict(r, token=self.chat_token(session_id))

    def widget(self, session_id, text, page="/", email=None):
        if not self.s.setting("widget_enabled"):
            raise Denied("the website assistant is switched off")
        with self.tx():
            return self._widget(session_id, text, page, email)

    def _widget(self, session_id, text, page, email):
        row = self.s.get("conversations", session_id)
        conv = _clean(row) if row else {"id": session_id, "page": page, "email": email, "turns": [], "handoff": None}
        r = support.reply(self.help, text, reply_hours=self.s.setting("reply_target_hours"))
        conv["turns"].append({"who": "customer", "clean": r["clean"], "redacted": r["redacted"]})
        added = conv["handoff"] and r["kind"] != "close"
        if added:
            if r.get("priority") == "high":
                conv["handoff"].update(priority="high", reason=r["reason"])
            r = {**r, "kind": "handoff", "priority": conv["handoff"]["priority"], "reason": conv["handoff"]["reason"],
                 "gap": False,
                 "text": "I've added this to your ticket. Someone from support will reply by email."}
        conv["turns"].append({"who": "assistant", "kind": r["kind"], "text": r["text"], "article": r.get("article")})
        if r["kind"] == "handoff":
            conv["handoff"] = conv["handoff"] or {k: r[k] for k in ("priority", "reason")} | {"suggested": r.get("suggested", [])}
        self.s.put("conversations", session_id, conv, status=conv["handoff"] and "handed over" or "open")
        if added:
            self._add_to_ticket(session_id, conv)
        self.audit.record(f"visitor:{session_id}", "chat", session_id, {"kind": r["kind"], "redacted": r["redacted"],
                                                                         "article": r.get("article")}, role="Customer")
        if r["kind"] == "handoff":
            self.jobs.enqueue("ticket.create", {"session": session_id}, key=f"ticket:{session_id}")
            if r.get("gap"):
                self.ws.add_gap(r["clean"], f"visitor:{session_id}", "website chat", support.SUPPORT_LEAD, "help center gap")
        return r

    def _add_to_ticket(self, session_id, conv):
        """What the customer writes after the handover: into the ticket, which opens again if it was solved. A ticket that
        isn't created yet gets the whole conversation when it is."""
        row = next((t for t in self.s.list("tickets") if t["session"] == session_id), None)
        if row is None:
            return
        t, at = _clean(row), len(conv["turns"]) - 2
        full = support.ticket(session_id, conv["turns"], conv["handoff"], conv.get("email"))
        urgent = full["priority"] == "high" and t["priority"] != "high"
        t.update({k: full[k] for k in ("transcript", "priority", "reason", "tags")})
        self.s.put("tickets", str(t["id"]), t, status="open")
        self._comment(t["id"], session_id, at, conv["turns"][at]["clean"], t["priority"])
        if row["_status"] in ("solved", "closed"):
            self.audit.record("system", "ticket.reopened", f"ticket:{t['id']}", {"why": "the customer wrote again"})
        if urgent:
            self._post_urgent(t["id"], t["subject"])

    def _comment(self, ticket_id, session_id, turn, text, priority):
        self.jobs.enqueue("ticket.comment", {"ticket": ticket_id, "text": text, "priority": priority}, key=f"comment:{session_id}:{turn}")

    def _post_urgent(self, ticket_id, subject):
        self.jobs.enqueue("slack.post", {"channel": self.s.setting("escalation_channel"), "ticket": ticket_id,
                                         "text": f"Urgent ticket #{ticket_id}: {mrkdwn(subject)}"}, key=f"post:{ticket_id}")

    def zendesk_event(self, timestamp, signature, body: bytes):
        """Zendesk's webhook when an agent solves a ticket: the conversation closes and the reply is kept.
        Signed with Zendesk's scheme, fresh, once per event id."""
        try:
            ev = json.loads(body or b"{}")
        except ValueError:
            ev = {}
        ev = ev if isinstance(ev, dict) else {}
        with self.tx():  # the event id and what it changes are stored together, so a crash can't swallow an event
            outcome, reason = self.webhooks.check("zendesk", timestamp, signature, body, ev.get("id"))
            if outcome != "accepted":
                return {"outcome": outcome, "reason": reason}
            row, status = self.s.get("tickets", str(ev.get("ticket"))), ev.get("status", "solved")
            if row is None or status not in TICKET_STATES:
                why = "unknown ticket" if row is None else "unknown status"
                self.audit.record("system", "webhook.ignored", f"ticket:{ev.get('ticket')}", {"why": why})
                return {"outcome": "ignored", "reason": why}
            t = _clean(row)
            if ev.get("comment"):
                t["replies"].append({"by": ev.get("agent", "zendesk"), "text": str(ev["comment"])[:5000], "via": "zendesk"})
            self.s.put("tickets", str(t["id"]), t, status=status)
            conv = self.s.get("conversations", t["session"])
            if conv and status in ("solved", "closed"):
                self.s.put("conversations", t["session"], _clean(conv), status="closed")
            self.audit.record("system", "ticket.updated", f"ticket:{t['id']}", {"status": status, "via": "zendesk webhook"})
            return {"outcome": "accepted", "ticket": t["id"]}

    def reply_ticket(self, who, ticket_id, text):
        self.roles.require(who, "ticket.reply")
        if not isinstance(text, str) or not text.strip() or len(text) > 5000:
            raise ValueError("write a reply of up to 5000 characters")
        with self.tx():
            row = self.s.get("tickets", str(ticket_id))
            if row is None:
                raise KeyError(ticket_id)
            if row["_status"] not in ("open", "pending"):  # a second click, or a colleague was faster
                raise Denied(f"ticket {ticket_id} is already {row['_status']}")
            t = _clean(row)
            t["replies"].append({"by": who, "text": text})
            self.s.put("tickets", str(ticket_id), t, status="solved")
            # sent as a job, so an outage at Zendesk delays the reply instead of losing it
            self.jobs.enqueue("ticket.reply", {"ticket": ticket_id, "text": text}, key=f"reply:{ticket_id}:{len(t['replies'])}")
            self.audit.record(who, "ticket.replied", f"ticket:{ticket_id}", {"chars": len(text)}, role=self.roles.user(who)["role"])
        return t

    # ---------- admin ----------
    def sync_all(self, who="system", since="2026-11-24T08:00"):
        if who != "system":
            self.roles.require(who, "sources.sync")
        out = [self.jobs.enqueue("source.sync", {"source": s, "since": since}, key=f"sync:{s}:{since}")
               for s in list(corpus.SOURCES) + ["zendesk_guide"]]
        if not all(j["duplicate"] for j in out):  # the worker asks every few seconds; only a new sync is news
            self.audit.record(who, "sources.sync", "all", {"since": since})
        return out

    def update_setting(self, who, key, value):
        role = self.roles.user(who)["role"]
        try:
            self.roles.require(who, "settings.edit")
        except Forbidden as e:
            self.audit.record(who, "denied", f"setting:{key}", {"why": str(e)}, role=role)
            raise
        if key in ANSWER_SETTINGS:
            with self.tx() as ws:
                old = ws.settings[key]
                ws.set_setting(who, key, value)
                self.s.set_setting("answer_settings", {k: ws.settings[k] for k in ANSWER_SETTINGS})
                self.audit.record(who, "settings.changed", key, {"old": old, "new": value}, role=role)
            return
        if key not in DEFAULT_SETTINGS:
            raise KeyError(key)
        if key in INTEGER_SETTINGS:
            low, high = INTEGER_SETTINGS[key]
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ValueError(f"{key} must be a whole number from {low} to {high}")
        elif key in ("widget_enabled", "store_question_text"):
            if not isinstance(value, bool):
                raise ValueError(f"{key} is true or false")
        elif key == "escalation_channel":
            if not isinstance(value, str) or not re.fullmatch(r"#[a-z0-9_-]{1,80}", value):
                raise ValueError("a Slack channel looks like #support")
        elif key == "ticket_system" and value != "zendesk":
            raise ValueError("the only ticket system here is zendesk")
        old = self.s.setting(key)
        self.s.set_setting(key, value)
        if key == "chat_per_minute":
            self.chat_limits.per_minute = value
        self.audit.record(who, "settings.changed", key, {"old": old, "new": value}, role=role)

    def settings(self):
        return {**{k: self.s.setting(k) for k in DEFAULT_SETTINGS}, **{k: self.desk().settings[k] for k in ANSWER_SETTINGS}}

    def slack_facade(self, event=None):
        """What slack_app.Handler needs, backed by the service, so Slack questions and button clicks are
        stored, audited and role-checked like any other."""
        svc = self

        class Facade:
            @property
            def index(self):
                return svc.ws.index

            def gap(self, gap_id):
                return svc.ws.gap(gap_id)

            def link_thread(self, gap_id, channel, ts):
                with svc.tx() as ws:
                    ws.link_thread(gap_id, channel, ts)

            def thread_reply(self, channel, thread_ts, user, text, ts=None):
                with svc.tx() as ws:
                    g = ws.thread_reply(channel, thread_ts, user, text, ts)
                    if g:
                        svc.audit.record(user, "gap.replied", g["id"], {"via": "Slack"}, role=svc.roles.user(user)["role"])
                    return g

            def ask(self, user, text, channel=None):
                return svc.ask(user, text, channel, event=event, model=event is not None)  # /ask must answer within 3 s

            def feedback(self, message_id, user, kind):
                svc.feedback(user, message_id, kind)

        return Facade()

    def slack_event(self, headers, body):
        """One signed request from Slack. An event is queued together with its id and answered by the worker, so Slack
        gets its reply within its three seconds however long the answer takes. (status, response)"""
        def defer(event_id, ev):
            self.jobs.enqueue("slack.event", {"event": ev, "event_id": event_id}, key=f"slack.event:{event_id}")

        h = Handler(self.slack_facade(), self.slack_secret, defer=defer,
                    once=lambda eid: self.webhooks.once("slack", eid)[0] == "accepted")
        with self.tx():
            status, out = h.handle(headers, body, now=self.s.clock())
            if status == 401:
                self.webhooks._log("slack", None, "rejected", "bad signature")
        return status, out

    def chat_allowed(self, session_id, client="anon"):
        """Seconds the website visitor must wait (0 = go). Limited per conversation and per client address."""
        return max(self.chat_limits.take(f"s:{session_id}"), self.chat_limits.take(f"c:{client}"))

    # ---------- outgoing webhooks ----------
    def subscribe(self, who, url, events):
        self.roles.require(who, "webhooks.manage")
        check_url(url)
        bad = [e for e in events if e not in EVENTS]
        if bad or not events:
            raise ValueError(f"unknown events {bad}; choose from {list(EVENTS)}")
        secret = "whsec_" + self.keys.token(18)
        cur = self.s.x("INSERT INTO subscriptions (url, events, secret, created_by, created_at) VALUES (?,?,?,?,?)",
                       (url, json.dumps(sorted(events)), secret, who, self.s.clock()))
        self.audit.record(who, "webhook.subscribed", f"subscription:{cur.lastrowid}", {"url": url, "events": sorted(events)})
        return {"id": cur.lastrowid, "url": url, "events": sorted(events), "secret": secret}

    def unsubscribe(self, who, sub_id):
        self.roles.require(who, "webhooks.manage")
        n = self.s.x("UPDATE subscriptions SET disabled_at=? WHERE id=? AND disabled_at IS NULL", (self.s.clock(), sub_id)).rowcount
        if not n:
            raise KeyError(sub_id)
        self.audit.record(who, "webhook.removed", f"subscription:{sub_id}")

    def subscriptions(self):
        return [dict(r, events=json.loads(r["events"]), secret=r["secret"][:9] + "…")
                for r in self.s.x("SELECT * FROM subscriptions ORDER BY id")]

    def emit(self, event, data, key):
        """Queue one signed delivery per active subscription; the key makes a repeat of the same event a no-op."""
        for sub in self.s.x("SELECT id, events FROM subscriptions WHERE disabled_at IS NULL").fetchall():
            if event in json.loads(sub["events"]):
                eid = f"{event}:{key}"
                self.jobs.enqueue("webhook.deliver", {"sub": sub["id"], "event": event, "id": eid, "data": data},
                                  key=f"wh:{sub['id']}:{eid}", max_attempts=5)

    # ---------- keys ----------
    def create_key(self, who, user, label):
        self.roles.require(who, "keys.manage")
        k = self.keys.create(user, label, who)
        self.audit.record(who, "key.created", f"key:{k['id']}", {"user": user, "label": label})
        return k

    def revoke_key(self, who, key_id):
        self.roles.require(who, "keys.manage")
        if not self.keys.revoke(key_id):
            raise KeyError(key_id)
        self.audit.record(who, "key.revoked", f"key:{key_id}")

    # ---------- schedule ----------
    def schedule(self, now=None):
        """What the worker asks every minute; the idempotency keys make each piece run once per period."""
        now = self.s.clock() if now is None else now
        every = max(5, int(self.s.setting("sync_every_minutes") or 30)) * 60
        since = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(now - now % every))
        out = {"sync": self.sync_all("system", since=since)}
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        out["health"] = self.jobs.enqueue("health.scan", {"day": day}, key=f"health:{day}")
        hour = time.strftime("%Y-%m-%dT%H", time.gmtime(now))
        out["overdue"] = self.jobs.enqueue("gaps.overdue", {"hour": hour}, key=f"overdue:{hour}")
        g = time.gmtime(now)
        if g.tm_wday == int(self.s.setting("digest_weekday")) and g.tm_hour >= int(self.s.setting("digest_hour")):
            out["digest"] = self.run_digest("system", now)
        return out

    def run_digest(self, who="system", now=None):
        if who != "system":
            self.roles.require(who, "gap.manage")
        week = week_of(self.s.clock() if now is None else now)
        r = self.jobs.enqueue("digest.weekly", {"week": week}, key=f"digest:{week}")
        if not r["duplicate"]:
            self.audit.record(who, "digest.queued", week)
        return r

    def digest_preview(self, who, owner):
        if who != owner:
            self.roles.require(who, "gap.manage")
        if owner not in self.roles.users:
            raise KeyError(owner)
        ws = self.desk()
        return insights.digest(owner, ws.gaps, ws.reviews, self.health(), users=self.roles.users)

    def health(self):
        ws = self.desk()
        return insights.page_health(ws.messages, ws.index.docs, {"min_feedback": self.s.setting("health_min_feedback")})

    def page_health_for(self, who):
        """Page health for one person: everything for a knowledge admin, their own pages for an owner. The evidence
        quotes colleagues' questions and the list names pages, so nobody else sees either."""
        self.roles.require(who, "question.ask")
        rows = self.health()
        return rows if self.roles.can(who, "gap.manage") else [r for r in rows if r["owner"] == who]

    # ---------- lists and exports ----------
    LISTS = {
        "questions": ("messages", ("decision", "asker", "channel", "visibility"), ("question", "text")),
        "gaps": ("gaps", ("state", "owner", "kind"), ("question", "answer")),
        "tickets": ("tickets", ("status", "priority", "reason"), ("subject",)),
        "reviews": ("reviews", ("state", "owner", "doc"), ("reason",)),
    }

    def find(self, who, what, q=None, limit=50, offset=0, sort=None, **filters):
        """Paged list with exact filters and a text search. Gaps sort by demand (most people waiting first)."""
        if what not in self.LISTS:
            raise KeyError(what)
        coll, keys, text = self.LISTS[what]
        perm = {"questions": "audit.read", "tickets": "ticket.read"}.get(what)
        if perm:
            self.roles.require(who, perm)
        elif not (self.roles.can(who, "question.ask") or self.roles.can(who, "audit.read")):
            self.roles.require(who, "question.ask")
        rows = [dict(_clean(r), status=r["_status"], version=r["_version"]) for r in self.s.list(coll)]
        if what in ("gaps", "reviews") and not self.roles.can(who, "gap.manage") and self.roles.user(who)["role"] != "Auditor":
            rows = [r for r in rows if r["owner"] == who]  # owners see their own
        for k, v in filters.items():
            if v not in (None, "") and k in keys + ("status",):
                rows = [r for r in rows if str(r.get(k)) == str(v)]
        if q:
            ql = q.lower()
            rows = [r for r in rows if any(ql in str(r.get(f) or "").lower() for f in text)]
        if what == "gaps":
            for r in rows:
                r["demand"] = insights.demand(r)
            rows.sort(key=lambda r: (r["state"] not in insights.OPEN_GAP, -r["demand"], r["id"]) if sort != "id" else r["id"])
        else:
            rows.sort(key=lambda r: str(r["id"]), reverse=what in ("questions", "tickets"))
        limit = max(1, min(int(limit), 200))
        return {"total": len(rows), "limit": limit, "offset": int(offset), "items": rows[int(offset):int(offset) + limit]}

    def export_csv(self, who, what, **filters):
        cols = {
            "questions": ["id", "asker", "channel", "decision", "visibility", "question", "doc", "owner", "gap"],
            "gaps": ["id", "state", "kind", "owner", "demand", "question", "answer", "doc"],
            "tickets": ["id", "status", "priority", "reason", "session", "subject"],
            "audit": ["seq", "at", "actor", "role", "action", "target", "detail", "hash"],
        }
        if what not in cols:
            raise KeyError(what)
        self.roles.require(who, "export.read")
        if what == "audit":
            rows = [dict(e, detail=json.dumps(e["detail"], sort_keys=True)) for e in reversed(self.audit.entries(limit=100000))]
        else:
            rows = self.find(who, what, limit=200, **filters)["items"]
            total = self.find(who, what, limit=1, **filters)["total"]
            off = len(rows)
            while off < total:
                rows += self.find(who, what, limit=200, offset=off, **filters)["items"]
                off = len(rows)
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols[what], extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: _cell(r.get(k, "")) for k in cols[what]})
        self.audit.record(who, "export", what, {k: v for k, v in filters.items() if v})
        return buf.getvalue()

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
                "gaps": [g for g in self.ws.gaps if g["kind"] == "help center gap"],
                "schema_version": self.s.schema_version(), "keys": self.keys.list(), "subscriptions": self.subscriptions(),
                "webhook_events": self.webhooks.recent(), "digests": [dict(_clean(r), status=r["_status"]) for r in self.s.list("digests")],
                "health": self.health(), "deliveries": list(getattr(self.adapters["webhooks"], "calls", []))}


def demo_run(path=":memory:"):
    """A morning of the service, used by the offline demo, the tests and the live page: a sync where
    Notion rate-limits once and recovers, staff questions in Slack, ten website conversations, a
    Zendesk outage that retries and still opens one ticket per conversation, an escalation channel
    that doesn't exist (parked for a person, fixed in settings, retried), a refused settings change
    and an agent's reply. Then the round 2 parts: the same question from several people joining one gap,
    feedback that flags a page, a published answer pushed to a signed webhook that fails once, API keys,
    a signed Slack event and its retry, Zendesk webhooks (good, forged, replayed) and the weekly digest."""
    from .cases import CASES
    from .platform import logs
    logs.setup()
    clock = [1795507200.0]  # 2026-11-24 08:00 UTC
    svc = Service(Store(path, clock=lambda: clock[0]))
    import base64
    import random
    rnd = random.Random(7)  # the recorded demo is rebuilt in CI and must come out the same
    svc.keys.token = lambda n: base64.urlsafe_b64encode(bytes(rnd.randrange(256) for _ in range(n))).rstrip(b"=").decode()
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
    round2(svc, tick)
    return svc


EXTRA_ASKS = [  # the same unanswered questions from other people: they join the open gap
    ("ana", "Are dogs allowed in the office?", "ask-people-ops"),
    ("leo", "Can I bring my dog to work?", None),
    ("dev", "Do we get company cars?", None),
    ("jonas", "Is there a company car scheme for sales?", None),
]


def round2(svc, tick):
    from .platform.access import sign_zendesk
    from .slack_app import sign as slack_sign

    # a client endpoint that hears about published answers, new tickets and flagged pages; it fails once
    hook = svc.subscribe("ruth", "https://hooks.fernhill.example/lantern", list(EVENTS))
    svc.adapters["webhooks"].failing[hook["url"]] = 1
    svc.create_key("ruth", "ivy", "Quarterly audit export")
    old = svc.create_key("ruth", "sam", "Zendesk sidebar app (old)")
    svc.revoke_key("ruth", old["id"])
    for who, q, ch in EXTRA_ASKS:
        svc.ask(who, q, ch)
        tick(25)
    # people react to the carry-over answer in #ask-people-ops
    m = next(x for x in svc.ws.messages if x.get("case") == "Q-03" or (x["question"].startswith("Can I carry over") and x["asker"] == "maya"))
    svc.feedback("jonas", m["id"], "not_helpful")
    svc.feedback("ana", m["id"], "outdated")
    svc.feedback("leo", m["id"], "not_helpful")
    tick(30)
    # the owner answers the company car gap, an admin publishes it (with the version she loaded)
    car = next(g for g in svc.ws.gaps if g["question"] == "Is there a company car scheme?")
    v = svc._version("gaps", car["id"])
    svc.move_gap("ruth", car["id"], "assign", expect_version=v, to="ana")
    try:
        svc.move_gap("ana", car["id"], "answer", expect_version=v, text="stale tab")
    except Conflict as e:
        log.info("gap action refused", extra={"ctx": {"gap": car["id"], "why": str(e)}})
    g = svc.move_gap("ana", car["id"], "answer", expect_version=svc._version("gaps", car["id"]),
                     text="There is no company car scheme. Book rental cars for business trips through the travel desk.", groups=["all_staff"])
    svc.move_gap("ruth", car["id"], "publish", expect_version=g["version"])
    tick(30)
    # Slack: a signed mention, then Slack's retry of the same event
    body = json.dumps({"type": "event_callback", "event_id": "Ev0DEMO1", "event": {
        "type": "app_mention", "user": "U01MAYA", "channel": "C02ENG", "ts": "1795510800.0001",
        "text": "<@U0LANTERN> can we deploy to production on Friday afternoon?"}})
    for _ in range(2):
        ts = str(int(svc.s.clock()))
        svc.slack_event({"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": slack_sign(svc.slack_secret, ts, body)}, body)
        tick(5)
    # Zendesk: the agent solves the ticket; a forged copy and a replay do nothing
    if any(r["session"] == "W-104" for r in svc.s.list("tickets")):
        t = next(r for r in svc.s.list("tickets") if r["session"] == "W-104")
        ev = json.dumps({"id": "zd-evt-7781", "ticket": t["id"], "status": "solved", "agent": "sam",
                         "comment": "Delivered this morning. Closing the ticket."}).encode()
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(svc.s.clock()))
        secret = svc.webhooks.secrets["zendesk"]
        svc.zendesk_event(ts, sign_zendesk(secret, ts, ev), ev)
        svc.zendesk_event(ts, sign_zendesk("guessed-secret", ts, ev), ev)
        svc.zendesk_event(ts, sign_zendesk(secret, ts, ev), ev)
    # someone opens the salary file to the whole company in Drive; the next sync holds it for its owner
    svc.source_acl["D-05"] = ["people@fernhill.example", "leadership@fernhill.example", "everyone@fernhill.example"]
    svc.sync_all("ruth", since="2026-11-24T09:00")
    # colleagues answer the dog question under it in Slack
    dog = next(g for g in svc.ws.gaps if g["question"] in corpus.THREADS)
    for m in corpus.THREADS[dog["question"]]:
        with svc.tx() as ws:
            ws.add_reply(dog["id"], m["by"], m["text"])
    # the worker's schedule: page health today, and the weekly digest (queued by an admin here)
    svc.schedule()
    svc.run_digest("ruth")
    for _ in range(4):
        tick(130)
        svc.jobs.run_due()
