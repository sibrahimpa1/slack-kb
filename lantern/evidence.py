"""When two pages say different things, code decides which one an answer may use, and how sure the answer is.

A claim is a sentence with a quantity in it: an amount, a percentage, a length of time, a time of day. Two claims
disagree when they are about the same thing (enough words in common, the same kind of quantity, the same audience)
and share no value. Who wins, in order: the page whose owner is responsible for the topic, then the page that is
within its review date. A newer date alone doesn't settle it: the answer then gives both values and says so.
A person's ruling ends the question for everyone: the sentence that lost is left out of search until its page changes.

web/engine.js ports this file; tests/test_parity.py requires the same conflicts and the same winners.
"""
import re

from . import corpus, engine

WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())}
MINUTES = {"minute": 1, "hour": 60, "day": 1440, "week": 10080, "month": 43830, "year": 525960}
MONEY = re.compile(r"\bEUR\s?([\d,]*\d)(?:\s+(?:per|a|each)\s+(\w+))?")
PERCENT = re.compile(r"\b(\d+)\s?(?:%|percent\b)")
CLOCK = re.compile(r"\b(\d\d):(\d\d)\b")
COUNT = re.compile(r"\b(\d+|" + "|".join(WORDS) + r")(?:st|nd|rd|th)?\s+(?:(working|approving)\s+)?(minute|hour|day|week|month|year|review)s?\b", re.I)
GENERIC = {"within", "every", "each", "least", "per", "eur", "more", "than", "only", "must", "need", "working", "approving", "first", "last", "next"} | set(WORDS)
UNITS = set(MINUTES) | {"review", "percent"}
SCOPES = {"berlin", "london", "paris", "zurich", "lisbon", "primary", "secondary", "sev1", "sev2", "sev3", "monday", "friday", "december",
          "starter", "growth", "enterprise", "l1", "l2", "l3", "l4", "l5"}
MIN_SHARED, MIN_OVERLAP = 2, 0.5
SAME = 0.04  # 30 days and one month are the same length for a policy


def quantities(sentence):
    """{kind: [(value, as written)]}"""
    out = {}
    for m in MONEY.finditer(sentence):
        out.setdefault("EUR" + (f"/{m.group(2).lower()}" if m.group(2) else ""), []).append((float(m.group(1).replace(",", "")), f"EUR {m.group(1)}"))
    for m in PERCENT.finditer(sentence):
        out.setdefault("%", []).append((float(m.group(1)), m.group(1) + "%"))
    for m in CLOCK.finditer(sentence):
        out.setdefault("clock", []).append((float(int(m.group(1)) * 60 + int(m.group(2))), m.group(0)))
    for m in COUNT.finditer(sentence):
        raw, how, unit = m.group(1).lower(), (m.group(2) or "").lower(), m.group(3).lower()
        n = float(WORDS[raw]) if raw in WORDS else float(raw)
        if unit == "review":
            out.setdefault("reviews", []).append((n, m.group(0)))
        elif how == "working":
            out.setdefault("working " + unit, []).append((n, m.group(0)))
        else:
            out.setdefault("time", []).append((n * MINUTES[unit], m.group(0)))
    return out


def about(sentence):
    """The words that say what the quantity is about."""
    return {t for t in engine.tokenize(sentence) if t not in GENERIC and t not in UNITS and not t[0].isdigit()}


def audience(title, heading, sentence):
    text = f"{title} {heading} {sentence}".lower()
    return "contractor" in text and "employee" not in sentence.lower()


def claims(docs, overruled=None):
    out = []
    for d in docs:
        if d.get("superseded_by"):
            continue
        for i, (heading, text) in enumerate(d["sections"], start=1):
            for s in engine.sentences(text):
                if s in (overruled or {}).get(d["id"], ()):
                    continue
                terms = about(s)
                for kind, values in sorted(quantities(s).items()):
                    out.append({"doc": d["id"], "chunk": f"{d['id']}#{i}", "sentence": s, "kind": kind, "values": values, "terms": terms,
                                "scope": terms & SCOPES, "contractors": audience(d["title"], heading, s)})
    return out


def disagree(a, b):
    if a["kind"] != b["kind"] or a["contractors"] != b["contractors"]:
        return False
    if a["scope"] and b["scope"] and not a["scope"] & b["scope"]:
        return False
    shared = len(a["terms"] & b["terms"])
    if shared < MIN_SHARED or shared < MIN_OVERLAP * min(len(a["terms"]), len(b["terms"])):
        return False
    return not any(abs(x - y) <= SAME * max(x, y) for x, _ in a["values"] for y, _ in b["values"])


def topic_of(terms):
    """The topic most of these words belong to, or None. Its owner is the authority on it."""
    best, most = None, 0
    for key, t in corpus.TOPICS.items():
        n = len(terms & set(engine.tokenize(t["words"])))
        if n > most:
            best, most = key, n
    return best


def settle(a, b, docs):
    """(winner, loser, rule, settled) for two claims that disagree."""
    da, db = docs[a["doc"]], docs[b["doc"]]
    topic = topic_of(a["terms"] | b["terms"])
    boss = corpus.TOPICS[topic]["owner"] if topic else None
    if (da["owner"] == boss) != (db["owner"] == boss):
        return (a, b, "owner", True) if da["owner"] == boss else (b, a, "owner", True)
    fresh_a, fresh_b = da["review_by"] >= corpus.NOW, db["review_by"] >= corpus.NOW
    if fresh_a != fresh_b:
        return (a, b, "in date", True) if fresh_a else (b, a, "in date", True)
    newer = (da["updated"], a["chunk"]) >= (db["updated"], b["chunk"])
    return (a, b, "newer", False) if newer else (b, a, "newer", False)


def side(c):
    return {"doc": c["doc"], "chunk": c["chunk"], "sentence": c["sentence"], "value": " or ".join(v for _, v in c["values"])}


def conflicts(docs, overruled=None, both_right=()):
    """Every pair of current pages that disagree. Claims are bucketed by kind and word, so only pairs with something in
    common are compared."""
    by_id = {d["id"]: d for d in docs}
    cs = claims(docs, overruled)
    buckets = {}
    for i, c in enumerate(cs):
        for t in c["terms"]:
            buckets.setdefault((c["kind"], t), []).append(i)
    pairs = {(i, j) for ids in buckets.values() for n, i in enumerate(ids) for j in ids[n + 1:] if cs[i]["doc"] != cs[j]["doc"]}
    out = {}
    for i, j in sorted(pairs):
        a, b = sorted((cs[i], cs[j]), key=lambda c: c["chunk"])
        if not disagree(a, b):
            continue
        cid = f"{a['chunk']}~{b['chunk']}~{a['kind']}".replace("#", ".").replace("/", "-").replace(" ", "-")
        if cid in both_right or cid in out:
            continue
        win, lose, rule, settled = settle(a, b, by_id)
        topic = topic_of(a["terms"] | b["terms"])
        out[cid] = {"id": cid, "kind": a["kind"], "topic": topic, "keep": side(win), "drop": side(lose), "rule": rule, "settled": settled,
                    "decider": corpus.TOPICS[topic]["owner"] if topic else by_id[win["doc"]]["owner"]}
    return [out[k] for k in sorted(out)]


def confidence(result, hit, settings):
    """high, medium or low, with the reasons a reader can check."""
    why = []
    if result.get("conflict"):
        why.append("settled conflict" if result["conflict"]["settled"] else "open conflict")
    if result["stale"]:
        why.append("past review")
    if hit["score"] < settings["answer_threshold"] * 1.25:
        why.append("weak match")
    level = "low" if "open conflict" in why else "medium" if why else "high"
    return level, why
