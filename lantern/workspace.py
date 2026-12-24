"""The running assistant: questions, feedback, the knowledge-gap queue,
settings, permission changes and the audit log. Everything a Slack handler
or the admin console does goes through here, so the rules live in one place.
"""
import copy

from . import answer, corpus, engine, insights, support

MAX_ANSWER = 5000


class Denied(Exception):
    pass


GAP_FLOW = {
    "open": {"assign", "dismiss"},
    "assigned": {"answer", "assign", "dismiss"},
    "answered": {"publish", "assign"},
    "published": set(),
    "dismissed": {"reopen"},
}


class Workspace:
    def __init__(self, settings=None, docs=None):
        self.settings = {**engine.DEFAULTS, "log_question_text": True, **(settings or {})}
        self.index = engine.Index(copy.deepcopy(docs if docs is not None else corpus.DOCS))
        self.users = corpus.USERS
        self.channels = corpus.CHANNELS
        self.messages = []
        self.gaps = []
        self.reviews = []
        self.audit = []
        self.touched = set()  # (collection, id) changed since the service last stored them
        self.clock = 0
        for d in self.index.docs.values():
            if d["review_by"] < corpus.NOW and not d.get("superseded_by"):
                self.add_review(d["id"], d["owner"], f"review date {d['review_by']} has passed")

    # helpers -----------------------------------------------------------
    def tick(self):
        self.clock += 1
        return self.clock

    def log(self, actor, action, detail):
        self.audit.append({"seq": self.tick(), "actor": actor, "action": action, **detail})

    def is_admin(self, user):
        return user in corpus.ADMINS

    def add_review(self, doc_id, owner, reason):
        """One open review task per page: a second reason is added to the open one."""
        r = next((x for x in self.reviews if x["doc"] == doc_id and x["state"] == "open"), None)
        if r:
            if reason not in r["reason"]:
                r["reason"] += f"; {reason}"
                self.touched.add(("reviews", r["id"]))
            return r
        r = {"id": f"R-{len(self.reviews) + 1:02d}", "doc": doc_id, "owner": owner, "reason": reason, "state": "open"}
        self.reviews.append(r)
        self.touched.add(("reviews", r["id"]))
        return r

    def close_review(self, review_id, actor, note=""):
        r = next((x for x in self.reviews if x.get("id") == review_id), None)
        if r is None:
            raise KeyError(review_id)
        if r["state"] != "open":
            raise Denied(f"review {review_id} is already {r['state']}")
        if actor != r["owner"] and not self.is_admin(actor):
            raise Denied("only the page owner or a knowledge admin can close a review")
        r.update(state="done", closed_by=actor, note=note)
        self.touched.add(("reviews", r["id"]))
        self.log(actor, "review done", {"review": review_id, "doc": r["doc"]})
        return r

    def add_gap(self, question, asker, channel, owner, kind):
        """A question nobody could answer. If an open gap already asks the same thing, this ask joins it
        (its demand grows) instead of opening a second gap for the same owner."""
        public = kind == "help center gap"  # customers' gaps and staff gaps never mix
        g, score = insights.match_gap([x for x in self.gaps if (x["kind"] == "help center gap") == public], question)
        ask = {"asker": asker, "channel": channel, "question": question, "kind": kind}
        if g:
            g["asks"].append(dict(ask, similarity=score))
            g["history"].append(("asked again", asker))
            self.touched.add(("gaps", g["id"]))
            return g, True
        g = {"id": f"G-{len(self.gaps) + 1:02d}", "question": question, "asker": asker, "channel": channel, "owner": owner,
             "state": "open", "kind": kind, "history": [("open", asker)], "asks": [ask]}
        self.gaps.append(g)
        self.touched.add(("gaps", g["id"]))
        return g, False

    # questions ---------------------------------------------------------
    def decide(self, asker, question, channel=None):
        if channel and asker not in self.channels[channel]["members"]:
            raise Denied(f"{asker} is not in #{channel}")
        return engine.ask(self.index, question, asker, channel, self.settings, self.users, self.channels)

    def ask(self, asker, question, channel=None, case_id=None, draft=None, fetch=True):
        """draft: a model draft fetched beforehand (the service calls the model outside its transaction and passes
        fetch=False). It is checked here against what the asker may read now."""
        r = self.decide(asker, question, channel)
        if fetch and answer.live() and r["decision"] == "answer":
            draft = answer.draft_for(case_id, question, answer.passages(self.index, r))
        r = answer.compose(self.index, r, question, case_id, draft)
        msg = {"id": f"M-{len(self.messages) + 1:03d}", "asker": asker, "channel": channel, "question": question, **r,
               "feedback": []}
        self.messages.append(msg)
        self.touched.add(("messages", msg["id"]))
        if r["decision"] == "unknown":
            g, merged = self.add_gap(question, asker, channel, r["owner"], "no answer")
            msg["gap"], msg["gap_merged"] = g["id"], merged
        withheld = sum(1 for d in self.index.docs if not engine.can_read(self.index, self.users[asker]["groups"], d))
        self.log(asker, "question", {
            "message": msg["id"], "decision": r["decision"], "visibility": r["visibility"],
            "docs": sorted({c.split("#")[0] for c in r.get("chunks", [])}),
            "withheld_docs": withheld,
            "question": question if self.settings["log_question_text"] else "(not stored)",
            "draft": (r.get("draft") or {}).get("status"),
        })
        return msg

    def feedback(self, message_id, user, kind):
        msg = next((m for m in self.messages if m["id"] == message_id), None)
        if msg is None:
            raise KeyError(message_id)
        if kind not in ("helpful", "not_helpful", "outdated"):
            raise ValueError(kind)
        if any(tuple(f) == (user, kind) for f in msg["feedback"]):
            return msg  # the same reaction twice counts once
        msg["feedback"].append((user, kind))
        self.touched.add(("messages", message_id))
        if kind == "not_helpful":
            self.add_gap(msg["question"], user, msg["channel"], msg.get("owner") or "ruth", "answer not helpful")
        if kind == "outdated" and msg.get("doc"):
            doc = self.index.docs[msg["doc"]]
            self.add_review(doc["id"], doc["owner"], f"flagged outdated by {user}")
        self.log(user, "feedback", {"message": message_id, "kind": kind})
        return msg

    # gap queue ---------------------------------------------------------
    def gap(self, gap_id):
        g = next((g for g in self.gaps if g["id"] == gap_id), None)
        if g is None:
            raise KeyError(gap_id)
        return g

    def move(self, gap_id, actor, action, **kw):
        g = self.gap(gap_id)
        if action not in GAP_FLOW[g["state"]]:
            raise Denied(f"cannot {action} a gap that is {g['state']}")
        owner_or_admin = actor == g["owner"] or self.is_admin(actor)
        if action in ("assign", "dismiss", "reopen") and not self.is_admin(actor):
            raise Denied("only a knowledge admin can do that")
        if action in ("answer", "publish") and not owner_or_admin:
            raise Denied("only the owner or a knowledge admin can do that")
        if action == "assign":
            if kw.get("to") not in {*self.users, support.SUPPORT_LEAD}:
                raise ValueError("assign it to someone in the directory")
            g["owner"] = kw["to"]
            g["state"] = "assigned"
        elif action == "answer":
            text, groups = kw.get("text"), kw.get("groups") or ["all_staff"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("an answer needs text")
            if len(text) > MAX_ANSWER:
                raise ValueError(f"keep an answer under {MAX_ANSWER} characters")
            if not isinstance(groups, list) or not all(isinstance(x, str) and x in corpus.GROUPS for x in groups):
                raise ValueError(f"readers must be groups from the directory: {', '.join(corpus.GROUPS)}")
            g["answer"] = text.strip()
            g["groups"] = groups
            g["state"] = "answered"
        elif action == "publish":
            doc_id = f"FAQ-{gap_id[2:]}"
            self.index.add({
                "id": doc_id, "title": f"FAQ: {g['question']}", "source": "lantern", "path": "Lantern / Answered questions",
                "owner": g["owner"], "groups": g["groups"], "discoverable": True, "updated": corpus.NOW,
                "review_by": "2027-05-24", "sections": [("Answer", g["answer"])],
            })
            g["doc"] = doc_id
            g["state"] = "published"
        elif action == "dismiss":
            g["reason"] = str(kw.get("reason") or "")[:500]
            g["state"] = "dismissed"
        elif action == "reopen":
            g["state"] = "open"
        g["history"].append((g["state"], actor))
        self.touched.add(("gaps", gap_id))
        self.log(actor, f"gap {action}", {"gap": gap_id, "state": g["state"]})
        return g

    # settings and permissions -----------------------------------------
    def set_setting(self, actor, key, value):
        if not self.is_admin(actor):
            raise Denied("only a knowledge admin can change settings")
        if key not in self.settings:
            raise KeyError(key)
        if key in ("hint_restricted", "log_question_text"):
            if not isinstance(value, bool):
                raise ValueError(f"{key} is true or false")
        elif isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{key} must be a number")
        elif key == "answer_threshold" and not 1.0 <= value <= 12.0:
            raise ValueError("threshold must be between 1 and 12")
        elif key == "min_terms" and value not in (1, 2, 3, 4, 5):
            raise ValueError("min_terms must be a whole number from 1 to 5")
        old = self.settings[key]
        self.settings[key] = value
        self.log(actor, "setting", {"key": key, "old": old, "new": value})

    def permission_change(self, source, doc_id, groups):
        """A connector reports new sharing on a document. Applied before the next question."""
        doc = self.index.docs[doc_id]
        old = doc["groups"]
        doc["groups"] = list(groups)
        self.index.build()
        self.log(f"sync:{source}", "permissions", {"doc": doc_id, "old": old, "new": list(groups)})
