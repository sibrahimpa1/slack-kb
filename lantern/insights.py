"""What the knowledge desk learns from its own traffic, decided in code:

- similar(): two questions ask the same thing, so they join one gap and its demand grows;
- page_health(): pages whose answers people keep marking not helpful or outdated, with the evidence;
- digest(): one weekly summary per owner, ranked by how many people are waiting.

All three are deterministic and tested, and web/app.js mirrors similar() for questions typed in the demo.
"""
from . import corpus, engine

MERGE_AT = 0.5      # Jaccard overlap of question words to join an open gap
MIN_SHARED = 2      # ...and at least this many words in common, so short questions don't collide
# Words that appear in many workplace questions count half: "company pension scheme" is not "company car scheme".
WEAK = {"company", "scheme", "office", "policy", "work", "team", "staff", "allowed", "new", "need", "use", "way"}
OPEN_GAP = ("open", "assigned", "answered")

HEALTH = {
    "min_feedback": 2,      # reactions on a page before it can be judged
    "bad_share": 0.5,       # share of not helpful + outdated reactions that flags it
}


def terms(question):
    return set(engine.tokenize(question))


def similar(a, b):
    """Weighted overlap of two questions after stop words, synonyms and stemming (0..1). 0 when fewer than
    MIN_SHARED words match or when every shared word is a weak one."""
    ta, tb = terms(a), terms(b)
    shared = ta & tb
    if len(shared) < MIN_SHARED or not (shared - WEAK):
        return 0.0
    w = lambda ts: sum(0.5 if t in WEAK else 1.0 for t in ts)  # noqa: E731
    return round(w(shared) / w(ta | tb), 3)


def match_gap(gaps, question):
    """The open gap this question belongs to, if any: highest overlap at or above MERGE_AT."""
    best, best_score = None, 0.0
    for g in gaps:
        if g["state"] not in OPEN_GAP:
            continue
        score = max(similar(question, a["question"]) for a in g.get("asks") or [{"question": g["question"]}])
        if score >= MERGE_AT and score > best_score:
            best, best_score = g, score
    return best, best_score


def demand(g):
    return len({a["asker"] for a in g.get("asks") or [{"asker": g["asker"]}]})


def ranked_gaps(gaps):
    """Open gaps, most people waiting first, then oldest first."""
    live = [g for g in gaps if g["state"] in OPEN_GAP]
    return sorted(live, key=lambda g: (-demand(g), g["id"]))


def page_health(messages, docs, settings=None):
    """Per page: answers given, reactions and a verdict. A page is flagged when enough people reacted and at
    least half of them said not helpful or outdated. One person pressing two buttons is still one person, so
    nobody can flag a page alone. Each flag lists the messages behind it."""
    cfg = {**HEALTH, **(settings or {})}
    out = {}
    for m in messages:
        doc_ids = sorted({c.split("#")[0] for c in m.get("chunks") or []})
        for d in doc_ids:
            p = out.setdefault(d, {"doc": d, "answers": 0, "helpful": 0, "not_helpful": 0, "outdated": 0, "evidence": [], "people": {}})
            p["answers"] += 1
            for who, kind in m.get("feedback") or []:
                p[kind] += 1
                p["people"][who] = p["people"].get(who, False) or kind != "helpful"
                if kind != "helpful":
                    p["evidence"].append({"message": m["id"], "by": who, "kind": kind, "question": m["question"]})
    rows = []
    for d, p in out.items():
        doc = docs.get(d)
        if doc is None:
            continue
        people = p.pop("people")
        reacted, bad = len(people), sum(people.values())
        stale = doc.get("review_by", "9999") < corpus.NOW and not doc.get("superseded_by")
        flagged = reacted >= cfg["min_feedback"] and bad / reacted >= cfg["bad_share"]
        rows.append({**p, "title": doc["title"], "owner": doc["owner"], "stale": stale, "reacted": reacted,
                     "bad_share": round(bad / reacted, 2) if reacted else 0.0, "flagged": flagged,
                     "why": (f"{bad} of {reacted} readers say not helpful or outdated" if flagged else
                             "past its review date" if stale else "")})
    return sorted(rows, key=lambda r: (not r["flagged"], not r["stale"], -r["bad_share"], -r["answers"], r["doc"]))


def digest(owner, gaps, reviews, health, users=None, week=None):
    """The weekly summary for one owner: their open gaps by demand, their review tasks and flagged pages.
    Empty sections are left out; an owner with nothing to do gets nothing (returns None)."""
    users = users or corpus.USERS
    mine = [g for g in ranked_gaps(gaps) if g["owner"] == owner]
    tasks = [r for r in reviews if r["owner"] == owner and r["state"] == "open"]
    pages = [h for h in health if h["owner"] == owner and h["flagged"]]
    if not (mine or tasks or pages):
        return None
    lines = [f"Lantern weekly digest for {users[owner]['name']}" + (f" ({week})" if week else "")]
    if mine:
        lines.append(f"Questions waiting for you: {len(mine)}")
        for g in mine[:5]:
            n = demand(g)
            lines.append(f"  {g['id']} {g['question']}" + (f" (asked by {n} people)" if n > 1 else "") + f" [{g['state']}]")
    if pages:
        lines.append("Pages people say are not helping:")
        for h in pages:
            lines.append(f"  {h['title']}: {h['why']}")
    if tasks:
        lines.append(f"Pages to review: {len(tasks)}")
        for r in tasks[:5]:
            lines.append(f"  {r['doc']}: {r['reason']}")
    return {"owner": owner, "week": week, "gaps": [g["id"] for g in mine], "reviews": [r.get("id") for r in tasks],
            "pages": [h["doc"] for h in pages], "text": "\n".join(lines)}
