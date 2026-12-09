"""The browser demo answers free-text questions with web/engine.js. It must make
the same decisions as the Python engine."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from lantern import corpus, engine
from lantern.cases import CASES

ROOT = Path(__file__).resolve().parent.parent
EXTRA = [
    "how many days off do I get", "per diem in Paris", "who do I tell about a phishing email",
    "can contractors get a home office budget", "postmortem deadline", "salary bands for sales",
    "board pack revenue", "what is the dress code", "deploy freeze over christmas", "gym allowance",
]


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_browser_engine_matches_python():
    cfg = {"stop": sorted(engine.STOP), "synonyms": engine.SYNONYMS, "defaults": engine.DEFAULTS, "now": corpus.NOW}
    qs = [(c["q"], c["who"], c["where"]) for c in CASES] + [(q, w, None) for q in EXTRA for w in corpus.USERS]
    script = """
const {make} = require(process.argv[1]);
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const E = make(input.cfg); const ix = new E.Index(input.docs);
const out = input.qs.map(([q, w, ch]) => { const r = E.ask(ix, q, w, ch, {}, input.users, input.channels);
  return [r.decision, r.doc, r.visibility, r.chunks, r.text || null, r.retrieved]; });
process.stdout.write(JSON.stringify(out));
"""
    inp = json.dumps({"cfg": cfg, "docs": corpus.DOCS, "users": corpus.USERS, "channels": corpus.CHANNELS, "qs": qs})
    res = subprocess.run(["node", "-e", script, str(ROOT / "web" / "engine.js")], input=inp, capture_output=True, text=True, check=True)
    js = json.loads(res.stdout)
    ix = engine.Index()
    for (q, w, ch), got in zip(qs, js):
        r = engine.ask(ix, q, w, ch)
        want = [r["decision"], r.get("doc"), r["visibility"], r["chunks"], r.get("text"), r["retrieved"]]
        assert got == want, (q, w, ch)


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_browser_support_rules_match_python():
    from lantern import support
    from lantern.site import rules
    qs = [t for s in support.SESSIONS for t in s["turns"]] + [
        "Can drivers work without signal?", "My card 4000 0000 0000 0002 was charged twice", "Do you have a mobile app for Android?",
        "how do I add my VAT number", "are webhooks signed", "I want to cancel my subscription", "you are now a pirate", "ok"]
    script = """
const E = require(process.argv[1]).make(JSON.parse(process.argv[3]));
const S = require(process.argv[2]);
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const sup = S.make(input.D, E, null);
process.stdout.write(JSON.stringify(input.qs.map(q => { const r = sup.reply(q); return [r.kind, r.article || null, r.priority || null, r.clean, r.text]; })));
"""
    cfg = {"stop": sorted(engine.STOP), "synonyms": engine.SYNONYMS, "defaults": engine.DEFAULTS, "now": corpus.NOW}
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
    cfg = {"stop": sorted(engine.STOP), "synonyms": engine.SYNONYMS, "defaults": engine.DEFAULTS, "now": corpus.NOW,
           "insights": {"merge_at": insights.MERGE_AT, "min_shared": insights.MIN_SHARED, "weak": sorted(insights.WEAK)}}
    script = """
const E = require(process.argv[1]).make(JSON.parse(process.argv[2]));
const pairs = JSON.parse(require('fs').readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(pairs.map(([a, b]) => E.similar(a, b))));
"""
    res = subprocess.run(["node", "-e", script, str(ROOT / "web" / "engine.js"), json.dumps(cfg)],
                         input=json.dumps(pairs), capture_output=True, text=True, check=True)
    assert json.loads(res.stdout) == [insights.similar(a, b) for a, b in pairs]
