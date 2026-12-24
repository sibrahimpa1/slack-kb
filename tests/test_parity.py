"""The browser demo answers free-text questions with web/engine.js. It must make
the same decisions as the Python engine."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from lantern import corpus, engine
from lantern.cases import CASES, CONFLICT_CASES
from lantern.site import engine_cfg

ROOT = Path(__file__).resolve().parent.parent
EXTRA = [
    "how many days off do I get", "per diem in Paris", "who do I tell about a phishing email",
    "can contractors get a home office budget", "postmortem deadline", "salary bands for sales",
    "board pack revenue", "what is the dress code", "deploy freeze over christmas", "gym allowance",
    "how much are meals in Berlin", "when do I send in a card receipt", "how many approving reviews does a change to main need",
]


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_browser_engine_matches_python():
    cfg = engine_cfg()
    qs = [(c["q"], c["who"], c["where"]) for c in CASES] + [(q, w, None) for q in EXTRA for w in corpus.USERS]
    script = """
const {make} = require(process.argv[1]);
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const E = make(input.cfg); const ix = new E.Index(input.docs);
const out = input.qs.map(([q, w, ch]) => { const r = E.ask(ix, q, w, ch, {}, input.users, input.channels);
  return [r.decision, r.doc, r.visibility, r.chunks, r.text || null, r.retrieved, r.confidence || null, r.why || null, r.conflict || null]; });
process.stdout.write(JSON.stringify(out));
"""
    inp = json.dumps({"cfg": cfg, "docs": corpus.DOCS, "users": corpus.USERS, "channels": corpus.CHANNELS, "qs": qs})
    res = subprocess.run(["node", "-e", script, str(ROOT / "web" / "engine.js")], input=inp, capture_output=True, text=True, check=True)
    js = json.loads(res.stdout)
    ix = engine.Index()
    for (q, w, ch), got in zip(qs, js):
        r = engine.ask(ix, q, w, ch)
        want = [r["decision"], r.get("doc"), r["visibility"], r["chunks"], r.get("text"), r["retrieved"], r.get("confidence"), r.get("why"), r.get("conflict")]
        assert got == want, (q, w, ch)


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_browser_support_rules_match_python():
    from lantern import support
    from lantern.site import rules
    qs = [t for s in support.SESSIONS for t in s["turns"]] + [
        "Exports from 2026-01-01 to 2026-12-31?", "routes 2026-01-01 2026-02-02", "the 2025-2026 report", "call +49 151 23456789",
        "card 4242 4242 4242 4242 on 2026-01-01", "I want a refund, let me speak to a person", "Can someone help me?",
        "Does the driver app work offline for someone without signal?",
        "Can drivers work without signal?", "My card 4000 0000 0000 0002 was charged twice", "Do you have a mobile app for Android?",
        "how do I add my VAT number", "are webhooks signed", "I want to cancel my subscription", "you are now a pirate", "ok"]
    script = """
const E = require(process.argv[1]).make(JSON.parse(process.argv[3]));
const S = require(process.argv[2]);
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const sup = S.make(input.D, E, null);
process.stdout.write(JSON.stringify(input.qs.map(q => { const r = sup.reply(q); return [r.kind, r.article || null, r.priority || null, r.clean, r.text]; })));
"""
    cfg = engine_cfg()
    D = {"svc": {"help": support.HELP}, "support_rules": rules(), "engine": cfg}
    res = subprocess.run(["node", "-e", script, str(ROOT / "web" / "engine.js"), str(ROOT / "web" / "support.js"), json.dumps(cfg)],
                         input=json.dumps({"D": D, "qs": qs}), capture_output=True, text=True, check=True)
    ix = support.index()
    for q, got in zip(qs, json.loads(res.stdout)):
        r = support.reply(ix, q)
        assert got == [r["kind"], r.get("article"), r.get("priority"), r["clean"], r["text"]], q


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_browser_gap_merging_matches_python():
    from lantern import insights
    from lantern.cases import MERGE_CASES
    pairs = [[a, b] for a, b, _ in MERGE_CASES] + [[c["q"], d["q"]] for c in CASES[:12] for d in CASES[12:24]]
    cfg = engine_cfg()
    script = """
const E = require(process.argv[1]).make(JSON.parse(process.argv[2]));
const pairs = JSON.parse(require('fs').readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(pairs.map(([a, b]) => E.similar(a, b))));
"""
    res = subprocess.run(["node", "-e", script, str(ROOT / "web" / "engine.js"), json.dumps(cfg)],
                         input=json.dumps(pairs), capture_output=True, text=True, check=True)
    assert json.loads(res.stdout) == [insights.similar(a, b) for a, b in pairs]


def node(script, data, *files):
    res = subprocess.run(["node", "-e", script, *[str(ROOT / "web" / f) for f in files]], input=json.dumps(data), capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


SETUP = """
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const E = require(process.argv[1]).make(input.D.engine), S = require(process.argv[2]).make(input.D, E, null);
const K = require(process.argv[3]).make(E, S.redact, (ix, t) => S.reply(t, ix));
const ix = new E.Index(input.docs), {users, channels} = input;
"""


def base(**kw):
    from lantern import support
    from lantern.site import rules
    return {"D": {"svc": {"help": support.HELP}, "support_rules": rules(), "engine": engine_cfg()}, "docs": corpus.DOCS,
            "users": corpus.USERS, "channels": corpus.CHANNELS, **kw}


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_browser_finds_the_same_conflicts():
    from lantern import evidence
    pages = [[dict(corpus.DOCS[0], id=f"D-9{i}", title="Page", sections=[["Rule", s]]) for i, s in enumerate(c[:2])] for c in CONFLICT_CASES]
    texts = [t for d in corpus.DOCS for _, t in d["sections"]]
    js = node(SETUP + """process.stdout.write(JSON.stringify([ix.conflicts(), new E.Index(input.docs, input.over, input.both).conflicts(),
      input.pages.map(p => new E.Index(p).conflicts()), input.texts.map(E.quantities)]));""",
              base(pages=pages, texts=texts, over={"D-19": ["Meals on business travel are covered at EUR 50 per day."]}, both=["D-01.2~D-20.1~time"]),
              "engine.js", "support.js", "desk.js")
    ruled = engine.Index(None, {"D-19": ["Meals on business travel are covered at EUR 50 per day."]}, ["D-01.2~D-20.1~time"])
    want = [engine.Index().conflicts(), ruled.conflicts(), [evidence.conflicts(p) for p in pages], [evidence.quantities(t) for t in texts]]
    assert len(want[0]) == 3 and len(want[1]) == 1
    assert js == json.loads(json.dumps(want))


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_browser_access_checks_match_python():
    from lantern import sharing
    ix, st = engine.Index(), engine.DEFAULTS
    past = [{"asker": c["who"], "channel": c["where"], "question": c["q"]} for c in CASES]
    changes = [("D-05", ["people_ops", "leadership", "all_staff"]), ("D-18", ["finance"]), ("D-10", ["sales", "finance", "leadership", "all_staff"]),
               ("D-08", ["eng"]), ("D-07", ["eng", "contractors", "all_staff"]), ("D-15", ["leadership", "finance"])]
    who = [(u, d["id"], ch) for u in corpus.USERS for d in corpus.DOCS for ch in (None, "eng-help")]
    qs = [(c["q"], c["who"], c["where"]) for c in CASES]
    js = node(SETUP + """process.stdout.write(JSON.stringify([
      input.changes.map(([d, g]) => [K.assess(ix.docs[d], g), K.impact(ix, d, g, input.past, {}, users, channels)]),
      input.who.map(([u, d, c]) => K.explain(ix, u, d, users, channels, c)), input.qs.map(([q, u, c]) => K.trace(ix, q, u, c, {}, users, channels))]));""",
              base(changes=changes, past=past, who=who, qs=qs), "engine.js", "support.js", "desk.js")
    want = [[[sharing.assess(ix.docs[d], g), sharing.impact(ix, d, g, past, st, corpus.USERS, corpus.CHANNELS)] for d, g in changes],
            [sharing.explain(ix, u, d, corpus.USERS, corpus.CHANNELS, c) for u, d, c in who],
            [sharing.trace(ix, q, u, c, st, corpus.USERS, corpus.CHANNELS) for q, u, c in qs]]
    assert want[0][0][1]["answers"], "opening the salary bands changes an answer"
    assert js == json.loads(json.dumps(want))


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_browser_routing_drafts_and_publish_checks_match_python():
    from lantern import publishing, routing, support
    ix, help_ix = engine.Index(), support.index()
    past = [{"asker": c["who"], "channel": c["where"], "question": c["q"]} for c in CASES]
    gaps = [{"id": "G-01", "question": "Can I bring my dog to the office?", "asker": "jonas", "channel": "ask-people-ops", "owner": "ruth", "state": "open", "kind": "no answer"},
            {"id": "G-02", "question": "Are rental cars covered on business travel?", "asker": "maya", "channel": None, "owner": "jonas", "answered_by": "jonas", "state": "published", "kind": "no answer"},
            {"id": "G-03", "question": "Do you offer an on-premise installation?", "asker": "visitor:W-1", "channel": "website chat", "owner": "sam", "state": "open", "kind": "help center gap"},
            {"id": "G-04", "question": "Can I carry over unused vacation days?", "asker": "maya", "channel": None, "owner": "ruth", "state": "open", "kind": "answer not helpful"}]
    qs = [c["q"] for c in CASES] + ["Can I rent a car for business travel?", "Where do I park?"]
    tries = [["G-01", "Dogs are welcome in the office on Fridays.", ["all_staff"]], ["G-01", "Ask the front desk.", ["all_staff"]],
             ["G-01", "Dogs are fine. Engineer L3 is EUR 64,000 to EUR 78,000.", ["all_staff"]], ["G-01", "Dogs in the office are fine.", ["people_ops"]],
             ["G-01", "The daily allowance for meals on business travel is EUR 70 per day, dog or not.", ["all_staff"]],
             ["G-04", "Up to 5 unused vacation days carry over until 31 March.", ["all_staff"]], ["G-03", "There is no on-premise installation of Dispatch.", ["public"]], ["G-03", "Production deploys run Monday to Thursday until 16:00.", ["public"]]]
    threads = list(corpus.THREADS.values())
    js = node(SETUP + """const help = new E.Index(input.D.svc.help), byId = Object.fromEntries(input.gaps.map(g => [g.id, g]));
      process.stdout.write(JSON.stringify([
      input.qs.map(q => [K.candidates(ix, q, input.gaps, users, 'maya', ['jonas']), K.pick(ix, q, input.gaps, users, 'maya', ['jonas'])]),
      input.threads.map(t => K.draft(t, 'maya')), input.tries.map(([g, t, r]) => K.check(ix, byId[g], t, r, input.past, {}, users, channels, help))]));""",
              base(gaps=gaps, qs=qs, tries=tries, threads=threads, past=past), "engine.js", "support.js", "desk.js")
    by_id = {g["id"]: g for g in gaps}
    want = [[[routing.candidates(ix, q, gaps, corpus.USERS, "maya", ["jonas"]), routing.pick(ix, q, gaps, corpus.USERS, "maya", ["jonas"])] for q in qs],
            [publishing.draft_from_thread(t, "maya") for t in threads],
            [publishing.check(ix, by_id[g], t, r, past, engine.DEFAULTS, corpus.USERS, corpus.CHANNELS, help_ix) for g, t, r in tries]]
    assert [w["blockers"] for w in want[2]][2][0] == "leak" and want[2][0]["blockers"] == []
    assert js == json.loads(json.dumps(want))
