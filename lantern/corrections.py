"""Answers that turned out wrong, and the people who were given them.

A ruling between two pages, or a published answer that is withdrawn or rewritten, makes some past answers wrong. find()
reads the stored answers and lists who was told what, by cause. Nobody is asked again and no model is involved: an answer
is wrong when it rests on the page that lost and states the figure that lost, or rests on a published answer that is gone or
says something else now. Whoever may not open the page that counts is told only that the old answer is wrong.

web/desk.js ports this file; tests/test_parity.py requires the same findings.
"""
from . import engine, evidence


def told(m):
    """What this person was last told: the answer, or the correction that came after it."""
    return (m.get("corrected") or [m])[-1]


def rests_on(t, doc_id):
    return any(c.split("#")[0] == doc_id for c in t.get("chunks") or [])


def states(text, claim, other):
    """The text gives a figure from this claim that the other claim doesn't give."""
    said, lost, kept = (evidence.quantities(s) for s in (text or "", claim["sentence"], other["sentence"]))
    return any(v in [x for x, _ in lost[k]] and v not in [x for x, _ in kept.get(k, [])]
               for k in lost for v, _ in said.get(k, []))


def _people(rows, new_doc, index, users, channels):
    """One correction per person and place, however often they asked."""
    out = {}
    for r in rows:
        if r["asker"] not in users:
            continue
        reads = new_doc is None or engine.can_read(index, users[r["asker"]]["groups"], new_doc)
        open_to_all = new_doc is None or (r["channel"] and engine.visible_to_all(index, channels[r["channel"]]["members"], new_doc, users))
        where = r["channel"] if r["channel"] and r["open"] and open_to_all else None
        p = out.setdefault((r["asker"], where), {"asker": r["asker"], "channel": where, "reads": reads, "ids": []})
        p["ids"].append(r["id"])
        p["question"] = r["question"]
    return list(out.values())


def find(index, messages, gaps, rulings, users, channels):
    """[{"id", "kind": "ruling" | "answer", "doc", "was", "now", "people"}]. id: the conflict, or the question. now is None
    when nothing has taken the old answer's place."""
    answers = [m for m in messages if m["decision"] == "answer"]
    row = lambda m: {"id": m["id"], "asker": m["asker"], "channel": m["channel"], "open": m["visibility"] == "channel", "question": m["question"]}  # noqa: E731
    out = []
    for cid in sorted(rulings):
        r = rulings[cid]
        win, lose = r["keep"], r["drop"]
        if r["both"] or not any(win["sentence"] in s[1] for s in index.docs.get(win["doc"], {"sections": []})["sections"]):
            continue
        rows = [row(m) for m in answers if rests_on(told(m), lose["doc"]) and states(told(m)["text"], lose, win)]
        if rows:
            out.append({"id": cid, "kind": "ruling", "doc": win["doc"], "chunk": win["chunk"], "was": lose["value"], "now": win["value"],
                        "sentence": win["sentence"], "old_doc": lose["doc"], "people": _people(rows, win["doc"], index, users, channels)})
    for g in sorted(gaps, key=lambda g: g["id"]):
        if g["kind"] == "help center gap":
            continue
        doc = f"FAQ-{g['id'][2:]}"
        page = index.docs.get(doc)
        now = page["sections"][0][1] if page else None

        def wrong(t):
            said = t.get("basis") or t["text"]
            return said is not None if now is None else said is None or any(s not in now for s in engine.sentences(said))

        rows = [row(m) for m in answers if (rests_on(told(m), doc)) and wrong(told(m))]
        if now is None:  # the people who asked got the answer sent when it was published
            rows += [{"id": f"{g['id']}:{t['user']}", "asker": t["user"], "channel": None, "open": False, "question": g["question"]} for t in g.get("told", [])]
        if rows:
            out.append({"id": g["id"], "kind": "answer", "doc": doc if page else None, "chunk": f"{doc}#1", "was": None, "now": now,
                        "sentence": now, "old_doc": doc, "people": _people(rows, doc if page else None, index, users, channels)})
    return out


def message(c, person, title, ask):
    """What the person reads, as plain text. title: the page that counts. ask: who to turn to."""
    lead = "Correction: " if person["question"] == "(not stored)" else f"Correction to “{person['question']}”\n"
    if c["now"] is None:
        return f"{lead}The answer you got has been withdrawn. {ask} can tell you more."
    if not person["reads"]:
        return f"{lead}{'The answer you got' if c['was'] is None else c['was'][:1].upper() + c['was'][1:]} is no longer right. Ask {ask}."
    if c["kind"] == "ruling":
        return f"{lead}{c['now'][:1].upper() + c['now'][1:]}, not {c['was']}.\n{c['sentence']}\nSource: {title}"
    return f"{lead}{c['now']}"
