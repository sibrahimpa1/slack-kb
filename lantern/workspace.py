"""The running assistant: questions, feedback, the knowledge-gap queue,
settings, permission changes and the audit log. Everything a Slack handler
or the admin console does goes through here, so the rules live in one place.
"""
import copy

from . import answer, corpus, corrections, engine, insights, publishing, routing, sharing, support

MAX_ANSWER = 5000
REVIEW_AGAIN = publishing.REVIEW_AGAIN


class Denied(Exception):
    pass


GAP_FLOW = {
    "open": {"answer", "assign", "dismiss"},
    "assigned": {"answer", "assign", "dismiss"},
    "answered": {"answer", "publish", "assign", "dismiss"},
    "published": {"retract"},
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
        self.rulings = {}  # conflict id -> who decided what (evidence.py)
        self.held = {}     # page -> a sharing change waiting for a person (sharing.py)
        self.dates = {}    # page -> review date set by its owner
        self.help = support.index()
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

    def close_review(self, review_id, actor, note="", still_correct=False):
        """still_correct: the owner has read the page and stands by it, so its review date moves."""
        r = next((x for x in self.reviews if x.get("id") == review_id), None)
        if r is None:
            raise KeyError(review_id)
        if r["state"] != "open":
            raise Denied(f"review {review_id} is already {r['state']}")
        if actor != r["owner"] and not self.is_admin(actor):
            raise Denied("only the page owner or a knowledge admin can close a review")
        r.update(state="done", closed_by=actor, note=note)
        if still_correct:
            self.index.docs[r["doc"]]["review_by"] = REVIEW_AGAIN
            self.dates[r["doc"]] = {"doc": r["doc"], "review_by": REVIEW_AGAIN, "by": actor}
            self.touched.add(("dates", r["doc"]))
            self.index.build()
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
        page_text = r.get("text")
        r = answer.compose(self.index, r, question, case_id, draft)
        if r.get("text") != page_text:
            r["basis"] = page_text  # what the page said, to tell later whether it still does
        msg = {"id": f"M-{len(self.messages) + 1:03d}", "asker": asker, "channel": channel, "question": question, **r,
               "feedback": []}
        self.messages.append(msg)
        self.touched.add(("messages", msg["id"]))
        if r["decision"] == "unknown":
            msg["owner"] = r["owner"] = routing.pick(self.index, question, self.gaps, self.users, asker) or r["owner"]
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
        doc = self.index.docs.get(msg.get("doc"))
        if kind == "outdated" and doc:  # an answer that was withdrawn since has no page left to review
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
        if action in ("answer", "publish", "retract") and not owner_or_admin:
            raise Denied("only the owner or a knowledge admin can do that")
        if action == "assign":
            if kw.get("to") not in {*self.users, support.SUPPORT_LEAD}:
                raise ValueError("assign it to someone in the directory")
            g["owner"] = kw["to"]
            g["state"] = "assigned"
            g["tried"] = []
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
            g["answered_by"] = actor
            g["state"] = "answered"
        elif action == "publish":
            found, why = self.publish_check(g), str(kw.get("override") or "").strip()[:500]
            if "leak" in found["blockers"]:
                raise Denied("the answer repeats a page its readers can't open; change the text or the readers")
            if found["blockers"] and not (why and self.is_admin(actor)):
                raise Denied(f"the check found a problem ({', '.join(found['blockers'])}); only a knowledge admin can publish anyway, with a reason")
            if found["blockers"]:
                g["override"] = {"by": actor, "reason": why, "found": found["blockers"]}
            else:
                g.pop("override", None)  # it belonged to an earlier version of the answer
            public = g["kind"] == "help center gap"
            doc = publishing.page(g, g["answer"], ["public"] if public else g["groups"])
            (self.help if public else self.index).add(doc)
            g["doc"] = doc["id"]
            g["state"] = "published"
            g["told"] = [] if public else [{"user": u} for u in sorted({a["asker"] for a in g["asks"]})
                                           if u in self.users and engine.can_read(self.index, self.users[u]["groups"], doc["id"])]
        elif action == "retract":
            ix = self.help if g["kind"] == "help center gap" else self.index
            ix.docs.pop(g["doc"], None)
            self.apply_rulings()
            ix.build()
            for r in self.reviews:
                if r["doc"] == g["doc"] and r["state"] == "open":
                    r.update(state="done", closed_by=actor, note="withdrawn")
                    self.touched.add(("reviews", r["id"]))
            g.pop("doc")
            g.pop("override", None)
            g["state"] = "answered"
        elif action == "dismiss":
            g["reason"] = str(kw.get("reason") or "")[:500]
            g["state"] = "dismissed"
        elif action == "reopen":
            g["state"] = "open"
        g["history"].append((g["state"], actor))
        self.touched.add(("gaps", gap_id))
        self.log(actor, f"gap {action}", {"gap": gap_id, "state": g["state"]})
        return g

    def publish_check(self, g, text=None, groups=None):
        text, groups = text if text is not None else g.get("answer") or "", groups or g.get("groups") or ["all_staff"]
        return publishing.check(self.index, g, text, groups, self.messages, self.settings, self.users, self.channels, self.help)

    def link_thread(self, gap_id, channel, ts):
        """The Slack thread where this question was asked; replies in it are kept with the gap."""
        g = self.gap(gap_id)
        g.setdefault("threads", []).append([channel, ts])
        self.touched.add(("gaps", gap_id))

    def thread_reply(self, channel, thread_ts, user, text, ts=None):
        """A person wrote in a thread. Kept if the thread belongs to an unanswered question, once per message."""
        g = next((g for g in self.gaps if [channel, thread_ts] in [list(t) for t in g.get("threads", [])]
                  and g["state"] in insights.OPEN_GAP), None)
        if g is None or any(ts and m.get("ts") == ts for m in g.get("thread", [])):
            return None
        return self.add_reply(g["id"], user, text, ts)

    def add_reply(self, gap_id, user, text, ts=None):
        g = self.gap(gap_id)
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_ANSWER:
            raise ValueError(f"write a reply of up to {MAX_ANSWER} characters")
        g.setdefault("thread", []).append({"by": user, "text": text.strip(), **({"ts": ts} if ts else {})})
        self.touched.add(("gaps", gap_id))
        return g

    def escalate(self, gap_id):
        """Nobody picked it up in time: the next person who may know gets it. None when everyone has had it."""
        g = self.gap(gap_id)
        tried = [*g.get("tried", []), g["owner"]]
        to = routing.pick(self.index, g["question"], self.gaps, self.users, g["asker"], tried)
        if to:
            g["tried"], g["owner"] = tried, to
            g["history"].append(("moved on", to))
            self.touched.add(("gaps", gap_id))
            self.log("system", "gap escalated", {"gap": gap_id, "to": to})
        return to

    # pages that disagree ------------------------------------------------
    def may_rule(self, user, c):
        reads = all(engine.can_read(self.index, self.users.get(user, {"groups": []})["groups"], c[s]["doc"]) for s in ("keep", "drop"))
        return reads and (user == c["decider"] or self.is_admin(user))

    def rule(self, actor, conflict_id, keep):
        """keep: the page that is right, or "both" when they describe different things."""
        c = next((c for c in self.index.conflicts() if c["id"] == conflict_id), None)
        if c is None:
            raise KeyError(conflict_id)
        if not self.may_rule(actor, c):
            raise Denied("only the person who answers for the topic, or a knowledge admin who can read both pages, can settle this")
        if keep not in (c["keep"]["doc"], c["drop"]["doc"], "both"):
            raise ValueError("keep one of the two pages, or both")
        win, lose = (c["keep"], c["drop"]) if keep in (c["keep"]["doc"], "both") else (c["drop"], c["keep"])
        self.rulings[conflict_id] = {"id": conflict_id, "by": actor, "both": keep == "both", "keep": win, "drop": lose}
        self.touched.add(("rulings", conflict_id))
        if keep != "both":
            self.add_review(lose["doc"], self.index.docs[lose["doc"]]["owner"], f"says {lose['value']}, {self.index.docs[win['doc']]['title']} says {win['value']}")
        self.apply_rulings()
        self.index.build()
        self.log(actor, "conflict settled", {"conflict": conflict_id, "keep": keep})
        return self.rulings[conflict_id]

    def undo_ruling(self, actor, conflict_id):
        r = self.rulings.get(conflict_id)
        if r is None:
            raise KeyError(conflict_id)
        if actor != r["by"] and not self.is_admin(actor):
            raise Denied("only the person who settled it or a knowledge admin can undo it")
        del self.rulings[conflict_id]
        self.touched.add(("rulings", conflict_id))
        self.apply_rulings()
        self.index.build()
        self.log(actor, "conflict reopened", {"conflict": conflict_id})

    def apply_rulings(self):
        """A ruling holds while both sentences are still on their pages; an edit brings the question back."""
        def there(s):
            d = self.index.docs.get(s["doc"])
            return d is not None and any(s["sentence"] in text for _, text in d["sections"])

        over, both = {}, set()
        for r in self.rulings.values():
            if there(r["keep"]) and there(r["drop"]):
                if r["both"]:
                    both.add(r["id"])
                else:
                    over.setdefault(r["drop"]["doc"], []).append(r["drop"]["sentence"])
        self.index.overruled, self.index.both_right = over, both

    # people who were told something that turned out wrong ---------------
    def corrections(self):
        return corrections.find(self.index, self.messages, self.gaps, self.rulings, self.users, self.channels)

    def may_correct(self, user, c):
        """The person who made the decision, or a knowledge admin who can read what it was about."""
        if c["kind"] == "answer":
            return user == self.gap(c["id"])["owner"] or self.is_admin(user)
        reads = all(engine.can_read(self.index, self.users.get(user, {"groups": []})["groups"], c[d]) for d in ("doc", "old_doc") if c[d] in self.index.docs)
        return reads and (user == self.rulings[c["id"]]["by"] or self.is_admin(user))

    def correct(self, actor, cause):
        """Everyone who was given the wrong answer gets one correction. Returns [(person, text)]; a second call finds nobody left."""
        c = next((c for c in self.corrections() if c["id"] == cause), None)
        if c is None or not self.may_correct(actor, c):  # one answer for both: the id names pages
            raise Denied("there is no correction here for you to send")
        owner = self.gap(cause)["owner"] if c["kind"] == "answer" else self.rulings[cause]["by"]
        ask = self.users.get(owner, {"name": owner})["name"]
        title = self.index.docs[c["doc"]]["title"] if c["doc"] else ""
        sent = []
        for p in c["people"]:
            knows = p["reads"] and c["now"] is not None
            note = {"text": c["sentence"] if knows else None, "chunks": [c["chunk"]] if knows or c["kind"] == "answer" else [],
                    "was": c["was"], "now": c["now"] if knows else None, "by": actor, "ask": owner}
            for i in p["ids"]:
                m = next((m for m in self.messages if m["id"] == i), None)
                if m is not None:
                    m.setdefault("corrected", []).append(dict(note))
                    self.touched.add(("messages", i))
                else:
                    g = self.gap(cause)
                    g["told"] = [t for t in g["told"] if t["user"] != p["asker"]]
                    self.touched.add(("gaps", cause))
            sent.append((p, corrections.message(c, p, title, ask)))
        self.log(actor, "correction sent", {"cause": cause, "people": len({p["asker"] for p in c["people"]})})
        return sent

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

    def source_change(self, source, doc_id, groups):
        """A connector reports new sharing on a page. What takes access away applies before the next question; what
        opens it further than sharing.assess() allows waits for a person. Returns the held change, or None."""
        doc, held = self.index.docs[doc_id], self.held.get(doc_id)
        now, added, why = sharing.assess(doc, groups)
        if held and held["state"] == "refused" and added == held["added"]:
            if now != doc["groups"]:
                self.permission_change(source, doc_id, now)
            return None  # the source still says so, and the answer is still no
        if now != doc["groups"]:
            self.permission_change(source, doc_id, now)
        if added:
            self.held[doc_id] = {"doc": doc_id, "groups": list(groups), "added": added, "why": why, "source": source, "state": "waiting"}
        elif held:
            del self.held[doc_id]  # put right at the source
        if added or held:
            self.touched.add(("held", doc_id))
        return self.held.get(doc_id)

    def may_share(self, user, doc_id):
        d = self.index.docs[doc_id]
        return user == d["owner"] or (self.is_admin(user) and engine.can_read(self.index, self.users[user]["groups"], doc_id))

    def decide_sharing(self, actor, doc_id, allow):
        h = self.held.get(doc_id)
        if h is None or h["state"] != "waiting":
            raise KeyError(doc_id)
        if not self.may_share(actor, doc_id):
            raise Denied("only the page owner, or a knowledge admin who can read the page, can decide this")
        if allow:
            self.permission_change(h["source"], doc_id, h["groups"])
            del self.held[doc_id]
        else:
            h.update(state="refused", by=actor)
        self.touched.add(("held", doc_id))
        self.log(actor, "sharing allowed" if allow else "sharing refused", {"doc": doc_id, "groups": h["groups"]})
        return h

    def permission_change(self, source, doc_id, groups):
        """Set who can read a page. Applied before the next question."""
        doc = self.index.docs[doc_id]
        old = doc["groups"]
        doc["groups"] = list(groups)
        self.index.build()
        self.log(f"sync:{source}", "permissions", {"doc": doc_id, "old": old, "new": list(groups)})
