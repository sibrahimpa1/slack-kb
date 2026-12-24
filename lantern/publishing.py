"""From a Slack thread to a page Lantern cites, tested before it goes live.

draft_from_thread() keeps what the people in the thread stated: not the questions, the chatter, the guesses, or a
sentence someone corrected later. Every sentence keeps a link to the message it came from.

check() puts the draft into a copy of the knowledge base and replays the questions people have asked. It finds out
whether the people waiting now get an answer, whether other answers change, whether the draft contradicts a page, and
whether it repeats something its readers may not see.

web/desk.js ports this file; tests/test_parity.py requires the same drafts and the same findings.
"""
import re

from . import corpus, engine, evidence, sharing, support

CHATTER = re.compile(r"^(hi|hey|hello|thanks|thank you|thx|ok|okay|sure|great|good question|asking|let me|one moment|will check|no idea|haha|same here)\b", re.I)
UNSURE = re.compile(r"\b(i think|not sure|maybe|probably|i guess|if i remember|might be)\b", re.I)
CORRECTION = re.compile(r"^(correction|sorry|actually|scratch that|update)\b[:,.\s]*", re.I)
FILLER = re.compile(r"^(yes|no|yep|so|fyi|and|also)\b[,:]\s*", re.I)
MENTION = re.compile(r"<@[A-Z0-9]+>\s*|@\w+\s*")


REVIEW_AGAIN = "2027-05-24"  # six months from the demo's today: a page confirmed or published now is due again then


def split(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def tidy(s):
    s = FILLER.sub("", s).strip()
    s = s[:1].upper() + s[1:]
    return s if s.endswith(".") else s.rstrip("!") + "."


def draft_from_thread(thread, asker=None):
    """{"text", "used": [{"message", "sentence"}], "left_out": [{"message", "sentence", "why"}]}"""
    used, left = [], []
    for i, m in enumerate(thread):
        text, _ = support.redact(MENTION.sub("", m["text"]))
        fix = CORRECTION.match(text)
        for s in split(CORRECTION.sub("", text)):
            why = ("a question" if s.endswith("?") else "chatter" if CHATTER.match(s) else "a guess" if UNSURE.search(text) else
                   "from the person asking" if m["by"] == asker else None)
            if why:
                left.append({"message": i, "sentence": s, "why": why})
                continue
            clean = tidy(s)
            if fix:  # drop what the same person said before about the same thing
                kinds, terms = set(evidence.quantities(clean)), evidence.about(clean)
                for u in list(used):
                    shared = terms & evidence.about(u["sentence"])
                    figures = re.search(r"\d", clean) and re.search(r"\d", u["sentence"])
                    same = set(evidence.quantities(u["sentence"])) & kinds or len(shared) >= 2 or (shared and figures)
                    if thread[u["message"]]["by"] == m["by"] and u["message"] != i and same:
                        used.remove(u)
                        left.append({"message": u["message"], "sentence": u["sentence"], "why": "corrected later"})
            used.append({"message": i, "sentence": clean})
    left.sort(key=lambda x: x["message"])
    return {"text": " ".join(u["sentence"] for u in used), "used": used, "left_out": left}


def page(gap, text, groups):
    return {"id": f"FAQ-{gap['id'][2:]}", "title": f"FAQ: {gap['question']}", "source": "lantern", "path": "Lantern / Answered questions",
            "owner": gap["owner"], "groups": list(groups), "discoverable": True, "updated": corpus.NOW,
            "review_by": REVIEW_AGAIN, "sections": [["Answer", text]]}


def leaks(index, text, groups, users):
    """Sentences that repeat a page some of the chosen readers can't open. Customers ("public") can open none of them."""
    public = "public" in groups
    people = sharing.readers(users, groups)
    open_to_all = {d for d in index.docs if not public and all(engine.can_read(index, users[u]["groups"], d) for u in people)}
    out = []
    for s in engine.sentences(text):
        mine, values = set(engine.tokenize(s)), evidence.quantities(s)
        found = {}
        for d in index.docs.values():
            for _, body in d["sections"]:
                for t in engine.sentences(body):
                    theirs = set(engine.tokenize(t))
                    shared = mine & theirs
                    copied = len(shared) >= 4 and len(shared) >= 0.6 * len(mine)
                    figure = len(evidence.about(s) & evidence.about(t)) >= 2 and any(
                        v in [y for y, _ in evidence.quantities(t).get(k, [])] for k, vs in values.items() for v, _ in vs)
                    if copied or figure:
                        found[d["id"]] = t
        if found and not set(found) & open_to_all:  # already readable elsewhere: not a leak
            doc = sorted(found)[0]
            out.append({"sentence": s, "doc": doc, "source": found[doc]})
    return out


def check(index, gap, text, groups, messages, settings, users, channels, help_index=None):
    """What publishing this answer would do. blockers stop it (an admin may override all but "leak"); warnings don't."""
    asks = gap.get("asks") or [{"asker": gap["asker"], "channel": gap["channel"], "question": gap["question"]}]
    public = gap["kind"] == "help center gap"
    groups = ["public"] if public else list(groups)
    draft = page(gap, text, groups)
    new = draft["id"]
    if public:
        trial = engine.Index([d for d in help_index.docs.values() if d["id"] != new] + [draft])
        answers = []
        for a in asks:
            r = support.reply(trial, a["question"])
            answers.append({"asker": a["asker"], "question": a["question"], "found": r.get("article") == new, "readable": True})
        changed, disputes = [], []
    else:
        base = engine.Index([d for d in index.docs.values() if d["id"] != new], index.overruled, index.both_right)
        trial = engine.Index([*base.docs.values(), draft], index.overruled, index.both_right)
        answers = []
        for a in asks:
            mine = users[a["asker"]]["groups"]
            r = engine.decide(trial, a["question"], lambda d: d == new or engine.can_read(trial, mine, d), settings)
            answers.append({"asker": a["asker"], "question": a["question"], "found": r["doc"] == new and r["decision"] == "answer",
                            "readable": engine.can_read(trial, mine, new)})
        # an answer people called unhelpful is meant to be replaced; anyone else's is not
        meant = {a["question"] for a in asks} if gap["kind"] == "answer not helpful" else set()
        changed = [c for c in sharing.replay(base, trial, messages, settings, users, channels)
                   if c["before"]["decision"] == "answer" and c["before"]["doc"] != c["after"]["doc"] and c["question"] not in meant]
        disputes = [c for c in trial.conflicts() if new in (c["keep"]["doc"], c["drop"]["doc"])]
    found = leaks(index, text, groups, users)
    blockers = (["leak"] if found else []) + (["not found"] if not any(a["found"] for a in answers) else []) + (["takes over"] if changed else []) + \
               (["contradicts"] if any(c["settled"] and c["drop"]["doc"] == new for c in disputes) else [])
    warnings = (["some can't read it"] if any(a["found"] and not a["readable"] for a in answers) else []) + \
               (["some not answered"] if any(not a["found"] for a in answers) and "not found" not in blockers else []) + \
               (["disagrees"] if disputes and "contradicts" not in blockers else [])
    return {"answers": answers, "changed": changed, "conflicts": disputes, "leaks": found, "blockers": blockers, "warnings": warnings}
