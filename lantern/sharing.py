"""Who can read a page, why, and what a change to that would do.

Sources decide sharing, and people make mistakes there: one click opens a salary file to the company, and an assistant
then quotes it to anyone who asks. So a change that takes access away applies at once, but one that opens a confidential
page, or opens any page to everyone or to contractors, is held until its owner or a knowledge admin lets it through.
impact() replays the questions people really asked, so the decision is about answers and not about group names.

web/desk.js ports this file; tests/test_parity.py requires the same results.
"""
from . import engine

CONFIDENTIAL = {"people_ops", "finance", "leadership"}
WIDE = {"all_staff", "contractors"}


def confidential(doc):
    return not doc["discoverable"] or set(doc["groups"]) <= CONFIDENTIAL


def readers(users, groups):
    return [u for u in users if set(users[u]["groups"]) & set(groups)]


def assess(doc, groups):
    """(groups to apply now, groups to hold, why held) when the source reports these groups for the page."""
    old, new = doc["groups"], list(groups)
    added = [g for g in new if g not in old]
    if added and confidential(doc):
        return [g for g in new if g in old], added, "confidential page"
    if set(added) & WIDE and not set(old) & WIDE:
        return [g for g in new if g in old], added, "opened to everyone"
    return new, [], None


def past_questions(messages):
    """Each different (person, channel, question) once, in the order first asked."""
    seen, out = set(), []
    for m in messages:
        k = (m["asker"], m["channel"], m["question"])
        if k not in seen and m["question"] != "(not stored)":
            seen.add(k)
            out.append(k)
    return out


def replay(before, after, messages, settings, users, channels):
    """The past questions two versions of the knowledge base answer differently."""
    out = []
    for who, ch, q in past_questions(messages):
        a, b = (engine.ask(ix, q, who, ch, settings, users, channels) for ix in (before, after))
        ka, kb = ((r["decision"], r["doc"], r["visibility"]) for r in (a, b))
        if ka != kb:
            out.append({"asker": who, "channel": ch, "question": q,
                        "before": {"decision": ka[0], "doc": ka[1], "visibility": ka[2]}, "after": {"decision": kb[0], "doc": kb[1], "visibility": kb[2]}})
    return out


def with_groups(index, doc_id, groups):
    docs = [dict(d, groups=list(groups)) if d["id"] == doc_id else d for d in index.docs.values()]
    return engine.Index(docs, index.overruled, index.both_right)


def impact(index, doc_id, groups, messages, settings, users, channels):
    old = readers(users, index.docs[doc_id]["groups"])
    new = readers(users, groups)
    return {"gain": [u for u in new if u not in old], "lose": [u for u in old if u not in new],
            "open_in": [c for c in channels if all(m in new for m in channels[c]["members"]) and not all(m in old for m in channels[c]["members"])],
            "closed_in": [c for c in channels if all(m in old for m in channels[c]["members"]) and not all(m in new for m in channels[c]["members"])],
            "answers": replay(index, with_groups(index, doc_id, groups), messages, settings, users, channels)}


def explain(index, who, doc_id, users, channels, channel=None):
    """Why this person can or can't read this page, and what a channel changes."""
    doc, mine = index.docs[doc_id], users[who]["groups"]
    via = [g for g in doc["groups"] if g in mine]
    blockers = [m for m in channels[channel]["members"] if not engine.can_read(index, users[m]["groups"], doc_id)] if channel else []
    return {"can": bool(via), "via": via, "shared_with": list(doc["groups"]), "named": doc["discoverable"], "archived": bool(doc.get("superseded_by")),
            "in_channel": bool(channel) and not blockers, "blockers": blockers}


def trace(index, question, who, channel, settings, users, channels):
    """Every page that matches a question and what happened to it for this person. For admins only: it names pages
    the person can't see."""
    st = {**engine.DEFAULTS, **settings}
    r = engine.ask(index, question, who, channel, settings, users, channels)
    _, hits = index.search(question, lambda d: True, st)
    out, seen = [], set()
    for h in hits:
        d = index.docs[h["doc"]]
        if h["doc"] in seen or len(out) == 6:
            continue
        seen.add(h["doc"])
        e = explain(index, who, h["doc"], users, channels, channel)
        if any(c.split("#")[0] == h["doc"] for c in r["chunks"]):
            what = "used"
        elif d.get("superseded_by"):
            what = "archived"
        elif not e["can"]:
            what = "not shared" if e["named"] else "hidden"
        elif not engine.strong(h, st):
            what = "weak match"
        elif channel and e["blockers"]:
            what = "not for this channel"
        else:
            what = "another page matched better"
        out.append({"doc": h["doc"], "chunk": h["chunk"], "score": round(h["score"], 2), "what": what, "blockers": e["blockers"]})
    return {"decision": r["decision"], "visibility": r["visibility"], "doc": r["doc"], "text": r.get("text"), "pages": out}
