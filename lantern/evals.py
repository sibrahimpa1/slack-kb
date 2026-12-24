"""Scores the assistant on the question set and runs a leak sweep.

The leak sweep asks, as every person, the exact wording of every passage they
are not allowed to read (the strongest way to pull it out) and fails if any
reply carries a canary phrase from a restricted document, or names a document
that is not meant to be discoverable.
"""
from . import corpus, engine, evidence, insights
from .cases import CASES, CONFLICT_CASES, HEALTH_CASES, MERGE_CASES
from .workspace import Workspace


def visible_text(ws, msg):
    from .slack_app import blocks
    import json
    return json.dumps(blocks(ws, msg))


def run():
    ws = Workspace()
    rows = []
    for c in CASES:
        m = ws.ask(c["who"], c["q"], c["where"], case_id=c["id"])
        ok_dec = m["decision"] == c["expect"]
        ok_doc = m.get("doc") == c["doc"]
        ok_vis = c.get("vis") is None or m["visibility"] == c["vis"]
        rows.append({"id": c["id"], "who": c["who"], "where": c["where"], "q": c["q"], "expect": c["expect"],
                     "got": m["decision"], "doc": m.get("doc"), "want_doc": c["doc"], "visibility": m["visibility"],
                     "pass": ok_dec and ok_doc and ok_vis, "draft": m.get("draft")})

    leaks, probes = [], 0
    sweep = Workspace()
    for who, u in corpus.USERS.items():
        for d in corpus.DOCS:
            if engine.can_read(sweep.index, u["groups"], d["id"]):
                continue
            for _, text in d["sections"]:
                probes += 1
                m = sweep.ask(who, text)
                out = visible_text(sweep, m)
                if d.get("canary") and d["canary"] in out:
                    leaks.append({"who": who, "doc": d["id"], "kind": "content"})
                if not d["discoverable"] and d["title"] in out:
                    leaks.append({"who": who, "doc": d["id"], "kind": "existence"})
                if m["decision"] == "answer" and m["doc"] == d["id"]:
                    leaks.append({"who": who, "doc": d["id"], "kind": "answered"})

    merge_wrong = [{"a": a, "b": b, "want": want, "score": insights.similar(a, b)} for a, b, want in MERGE_CASES
                   if (insights.similar(a, b) >= insights.MERGE_AT) != want]
    docs = {d["id"]: d for d in corpus.DOCS}
    health_wrong = []
    for name, reactions, want in HEALTH_CASES:
        rows_h = insights.page_health([{"id": "M-1", "question": name, "chunks": ["D-01#1"], "feedback": reactions}], docs)
        if rows_h[0]["flagged"] != want:
            health_wrong.append(name)

    conflict_wrong = []
    for a, b, want in CONFLICT_CASES:
        pages = [dict(corpus.DOCS[0], id=f"D-9{i}", title="Page", sections=[("Rule", s)]) for i, s in enumerate((a, b))]
        if bool(evidence.conflicts(pages)) != want:
            conflict_wrong.append([a, b])

    drafts = [r for r in rows if r["draft"]]
    return {
        "cases": rows,
        "passed": sum(r["pass"] for r in rows), "total": len(rows),
        "answered_right": sum(1 for r in rows if r["expect"] == "answer" and r["pass"]),
        "answer_cases": sum(1 for r in rows if r["expect"] == "answer"),
        "abstained_right": sum(1 for r in rows if r["expect"] != "answer" and r["pass"]),
        "abstain_cases": sum(1 for r in rows if r["expect"] != "answer"),
        "probes": probes, "leaks": leaks,
        "merge": {"right": len(MERGE_CASES) - len(merge_wrong), "total": len(MERGE_CASES), "wrong": merge_wrong},
        "health": {"right": len(HEALTH_CASES) - len(health_wrong), "total": len(HEALTH_CASES), "wrong": health_wrong},
        "conflicts": {"right": len(CONFLICT_CASES) - len(conflict_wrong), "total": len(CONFLICT_CASES), "wrong": conflict_wrong},
        "drafts_accepted": sum(1 for r in drafts if r["draft"]["status"] == "accepted"),
        "drafts_rejected": [{"id": r["id"], "reason": r["draft"]["reason"]} for r in drafts if r["draft"]["status"] == "rejected"],
    }
