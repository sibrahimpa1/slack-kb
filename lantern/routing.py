"""Who should answer a question nobody has written down.

People are ranked by what they have shown they know: pages they own that come close, questions like this one they have
answered before, and the topics they are responsible for. Work already waiting for them counts against them; someone who
is away, at capacity or asking the question is left out. A question nobody picks up in time moves to the next person.

web/desk.js ports this file; tests/test_parity.py requires the same ranking.
"""
from . import corpus, engine, evidence, insights

CAPACITY = 5       # open questions one person can hold
NEAR = 0.25        # how alike an answered question must be to count as experience
ADMINS_FIRST = ["ruth", "leo"]


def candidates(index, question, gaps, users, asker=None, tried=(), away=None, today=None):
    """Best first. Each has points, the reasons behind them, the open questions they hold, and why they are out (or None)."""
    away, today = corpus.AWAY if away is None else away, today or corpus.NOW
    # A page nobody may hear about doesn't count: naming its owner to the asker would say that it exists.
    known = lambda d: index.docs[d]["discoverable"] and not index.docs[d].get("superseded_by")  # noqa: E731
    _, hits = index.search(question, known, engine.DEFAULTS)
    near = {}
    for h in hits:
        o = index.docs[h["doc"]]["owner"]
        if h["matched"] >= 2 and o not in near:
            near[o] = h
    topic = evidence.topic_of(set(engine.tokenize(question)))
    out = []
    for u in users:
        if "contractors" in users[u]["groups"]:
            continue
        why, points = [], 0.0
        if u in near:
            p = round(3 * min(1.0, near[u]["score"] / engine.DEFAULTS["answer_threshold"]), 2)
            points += p
            why.append({"kind": "owns", "doc": near[u]["doc"], "points": p})
        done = [(insights.similar(question, g["question"]), g["id"]) for g in gaps if g["state"] in ("answered", "published") and g.get("answered_by") == u]
        done = sorted((d for d in done if d[0] >= NEAR), key=lambda d: (-d[0], d[1]))
        if done:
            p = round(2 * min(1.0, sum(s for s, _ in done)), 2)
            points += p
            why.append({"kind": "answered", "gap": done[0][1], "n": len(done), "points": p})
        if topic and corpus.TOPICS[topic]["owner"] == u:
            points += 2
            why.append({"kind": "topic", "topic": topic, "points": 2})
        load = sum(1 for g in gaps if g["owner"] == u and g["state"] in ("open", "assigned"))
        points = round(points - 0.4 * load, 2) if why else 0.0
        out_of = ("asked it" if u == asker else "already had it" if u in tried else f"away until {away[u]}" if away.get(u, "") >= today
                  else "at capacity" if load >= CAPACITY else None)
        out.append({"user": u, "points": points, "why": why, "load": load, "out": out_of})
    return sorted(out, key=lambda c: (c["out"] is not None, not c["why"], -c["points"], c["user"]))


def pick(index, question, gaps, users, asker=None, tried=(), away=None, today=None):
    """The person to ask: the best candidate with a reason, else a knowledge admin who is free, else None."""
    cs = candidates(index, question, gaps, users, asker, tried, away, today)
    best = next((c["user"] for c in cs if c["why"] and not c["out"]), None)
    free = {c["user"] for c in cs if not c["out"]}
    return best or next((a for a in ADMINS_FIRST if a in free), None)
