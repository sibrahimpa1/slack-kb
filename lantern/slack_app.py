"""Slack side: request signing, event routing, Block Kit messages.

handle() takes the raw request Slack would send to the Events API, the /ask
slash command or an interactive button, and returns what to send back. It is
plain Python so it is fully tested; bolt_app() wires the same handlers into a
Slack Bolt app when you deploy with real tokens (SLACK_BOT_TOKEN,
SLACK_SIGNING_SECRET).
"""
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qs

from . import corpus
from .platform.access import same
from .platform.auth import Forbidden

HINT = "Ask me anything, for example: how many days of leave do I get?"
MAX_AGE = 300  # seconds; Slack's guidance against replayed requests


def sign(secret, ts, body):
    base = f"v0:{ts}:{body}".encode()
    return "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()


def verify(secret, ts, body, signature, now=None):
    now = time.time() if now is None else now
    try:
        if abs(now - int(ts)) > MAX_AGE:
            return False
    except (TypeError, ValueError):
        return False
    return same(sign(secret, ts, body), signature)


def mrkdwn(text):
    """Slack reads <!channel>, <@U123> and <url|label> in message text. Pages and questions are data, so their
    angle brackets are escaped: a page can't ping a channel or disguise a link."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


SLACK_TO_USER = {u["slack"]: k for k, u in corpus.USERS.items()}
CHANNEL_IDS = {"C01PEOPLE": "ask-people-ops", "C02ENG": "eng-help", "C03SALES": "sales-floor"}


def source_line(ws, chunks):
    out = []
    for c in chunks:
        doc = ws.index.docs[c.split("#")[0]]
        out.append(f"{mrkdwn(doc['title'])} ({corpus.SOURCES.get(doc['source'], {'name': 'Lantern'})['name']}, updated {doc['updated']})")
    return " · ".join(out)


def blocks(ws, msg):
    """The Block Kit payload for one assistant reply."""
    who = corpus.USERS
    if msg["decision"] == "answer":
        text = mrkdwn(msg["text"])
        b = [{"type": "section", "text": {"type": "mrkdwn", "text": text}},
             {"type": "context", "elements": [{"type": "mrkdwn", "text": "Sources: " + source_line(ws, msg["chunks"])}]}]
        c = msg.get("conflict")
        if c:
            other = mrkdwn(ws.index.docs[c["other"]]["title"])
            b.append({"type": "context", "elements": [{"type": "mrkdwn", "text": (
                f"{other} says {mrkdwn(c['other_value'])}. This is the page that counts." if c["settled"] else
                f"Not settled: {other} says {mrkdwn(c['other_value'])}. {who[c['decider']]['name']} decides which one is right.")}]})
        if msg.get("stale"):
            b.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"This page is past its review date. I've let {who[msg['owner']]['name']} know."}]})
        if msg.get("superseded_seen"):
            b.append({"type": "context", "elements": [{"type": "mrkdwn", "text": "An older version of this policy exists; I used the current one."}]})
        if msg.get("visibility") == "ephemeral":
            b.append({"type": "context", "elements": [{"type": "mrkdwn", "text": "Only you can see this: it uses a document not everyone here can read."}]})
        b.append({"type": "actions", "elements": [
            {"type": "button", "text": {"type": "plain_text", "text": "Helpful"}, "action_id": "helpful", "value": msg["id"]},
            {"type": "button", "text": {"type": "plain_text", "text": "Not helpful"}, "action_id": "not_helpful", "value": msg["id"]},
            {"type": "button", "text": {"type": "plain_text", "text": "Flag as outdated"}, "action_id": "outdated", "value": msg["id"]},
        ]})
        return b
    if msg["decision"] == "restricted":
        doc = ws.index.docs[msg["doc"]]
        return [{"type": "section", "text": {"type": "mrkdwn", "text": (
            f"There is a document on this, *{mrkdwn(doc['title'])}*, but it isn't shared with you, so I can't use it. "
            f"{who[msg['owner']]['name']} owns it and can tell you what you're able to know.")}}]
    if msg.get("gap_merged"):
        g = ws.gap(msg["gap"]) if hasattr(ws, "gap") else None
        owner = who.get(g["owner"], {"name": g["owner"]})["name"] if g else who[msg["owner"]]["name"]
        return [{"type": "section", "text": {"type": "mrkdwn", "text": (
            f"Others have asked this too and it isn't written down yet. I've added you to the question {owner} already has, "
            "and you'll get the answer when it's published.")}}]
    return [{"type": "section", "text": {"type": "mrkdwn", "text": (
        f"I couldn't find this written down anywhere I can read. I've asked {who[msg['owner']]['name']}, "
        "and the answer will be added so the next person gets it straight away.")}}]


def reply(ws, msg, channel_id, private=False):
    """private: send it to the asker alone, whatever was decided (a channel whose members we don't know)."""
    payload = {"channel": channel_id, "blocks": blocks(ws, msg), "text": mrkdwn(msg.get("text") or "Lantern reply")}
    if private or msg["visibility"] == "ephemeral":
        return {"method": "chat.postEphemeral", "user": corpus.USERS[msg["asker"]]["slack"], **payload}
    return {"method": "chat.postMessage", **payload}


class Handler:
    def __init__(self, ws, secret, once=None, defer=None):
        """once(event_id) -> True the first time an event is seen. The service passes one backed by the
        database, so a retry after a restart is still answered once. defer(event_id, event) queues the work and lets
        Slack have its answer at once; without it the event is handled here."""
        self.ws = ws
        self.secret = secret
        self.defer = defer
        self.seen = set()
        self.once = once or self._once

    def _once(self, event_id):
        if event_id in self.seen:
            return False
        self.seen.add(event_id)
        return True

    def handle(self, headers, body, now=None):
        if not self.secret or not verify(self.secret, headers.get("X-Slack-Request-Timestamp"), body,
                      headers.get("X-Slack-Signature"), now):
            return 401, {"error": "bad signature"}
        if headers.get("Content-Type", "").startswith("application/x-www-form-urlencoded"):
            form = {k: v[0] for k, v in parse_qs(body).items()}
            if "payload" in form:
                return self.action(json.loads(form["payload"]))
            return self.command(form)
        data = json.loads(body)
        if data.get("type") == "url_verification":
            return 200, {"challenge": data["challenge"]}
        if data.get("type") != "event_callback":
            return 200, {}
        if not self.once(data["event_id"]):  # Slack retries; answer once
            return 200, {"duplicate": True}
        if self.defer:
            self.defer(data["event_id"], data["event"])
            return 200, {}
        return self.event(data["event"])

    def event(self, ev):
        if ev.get("bot_id"):
            return 200, {}
        user = SLACK_TO_USER.get(ev.get("user"))
        if not user:
            return 200, {"ignored": "unknown user"}
        text = " ".join(w for w in ev.get("text", "").split() if not w.startswith("<@"))
        if ev["type"] == "app_mention":
            return 200, self.mention(user, text, ev)
        if ev["type"] == "message" and ev.get("thread_ts") and ev.get("channel_type") != "im" and not ev.get("subtype"):
            kept = self.ws.thread_reply(ev["channel"], ev["thread_ts"], user, text, ev.get("ts")) if text else None
            return 200, {"kept": kept["id"]} if kept else {}
        if ev["type"] == "message" and ev.get("channel_type") == "im":
            msg, sorry = self.question(user, text)
            if sorry:
                return 200, {"method": "chat.postMessage", "channel": ev["channel"], "text": sorry}
            return 200, reply(self.ws, msg, ev["channel"])
        return 200, {}

    def question(self, user, text, channel=None):
        """(message, None), or (None, what to tell the person) when there is nothing to answer."""
        if not text.strip():
            return None, HINT
        try:
            return self.ws.ask(user, text, channel), None
        except ValueError as e:  # too long: they hear why, and the job isn't tried again
            return None, f"I can't take that one: {e}."

    def mention(self, user, text, ev):
        """An open answer needs the channel's member list. In a channel Lantern doesn't know, or one the directory
        says the asker isn't in, the answer is personal, so only the asker gets it."""
        channel = CHANNEL_IDS.get(ev["channel"])
        known = channel is not None and user in corpus.CHANNELS[channel]["members"]
        msg, sorry = self.question(user, text, channel if known else None)
        if sorry:
            return {"method": "chat.postEphemeral", "user": corpus.USERS[user]["slack"], "channel": ev["channel"], "text": sorry,
                    "thread_ts": ev.get("ts")}
        if known and msg.get("gap") and ev.get("ts"):  # what people answer under the question is kept with it
            self.ws.link_thread(msg["gap"], ev["channel"], ev["ts"])
        out = reply(self.ws, msg, ev["channel"], private=not known)
        out["thread_ts"] = ev.get("ts")
        return out

    def command(self, form):
        user = SLACK_TO_USER.get(form.get("user_id"))
        if not user:
            return 200, {"response_type": "ephemeral", "text": "I don't know who you are yet."}
        msg, sorry = self.question(user, form.get("text", ""))  # slash commands answer privately
        if sorry:
            return 200, {"response_type": "ephemeral", "text": sorry}
        return 200, {"response_type": "ephemeral", "blocks": blocks(self.ws, msg)}

    def action(self, payload):
        user = SLACK_TO_USER.get((payload.get("user") or {}).get("id"))
        act = (payload.get("actions") or [{}])[0]
        if not user or act.get("action_id") not in ("helpful", "not_helpful", "outdated"):
            return 200, {"response_type": "ephemeral", "text": "I can't record that."}
        try:
            self.ws.feedback(act.get("value"), user, act["action_id"])
        except (KeyError, Forbidden):  # an answer that is gone, or one this person never saw
            return 200, {"response_type": "ephemeral", "text": "I can't record that."}
        thanks = {"helpful": "Thanks, noted.", "not_helpful": "Thanks. I've sent this to the page owner to improve.",
                  "outdated": "Thanks. The page owner has a review task now."}[act["action_id"]]
        return 200, {"response_type": "ephemeral", "replace_original": False, "text": thanks}


def bolt_app(ws):  # pragma: no cover - needs real Slack credentials
    import os

    from slack_bolt import App

    app = App(token=os.environ["SLACK_BOT_TOKEN"], signing_secret=os.environ["SLACK_SIGNING_SECRET"])
    h = Handler(ws, os.environ["SLACK_SIGNING_SECRET"])

    @app.event("app_mention")
    def mention(event, client):
        out = h.event({**event, "type": "app_mention"})[1]
        if "method" not in out:  # a bot, or someone who isn't in the directory
            return
        method = out.pop("method")
        getattr(client, method.replace(".", "_"))(**out)

    @app.event("message")
    def message(event, client):
        out = h.event({**event, "type": "message"})[1]
        if "method" in out:
            getattr(client, out.pop("method").replace(".", "_"))(**out)

    @app.command("/ask")
    def ask(ack, command, respond):
        ack()
        respond(h.command(command)[1])

    for action_id in ("helpful", "not_helpful", "outdated"):
        @app.action(action_id)
        def act(ack, body, respond):
            ack()
            respond(h.action(body)[1])

    return app
