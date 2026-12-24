"""A decision that makes past answers wrong reaches the people who were given them, once, and where they may read it."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from lantern import corpus, corrections
from lantern.cases import CASES
from lantern.platform.store import Store
from lantern.service import Service
from lantern.workspace import Denied, Workspace

ROOT = Path(__file__).resolve().parent.parent
MEALS, RECEIPTS = "D-01.1~D-19.1~EUR-day", "D-01.2~D-20.1~time"
ASK_MEALS = "How much are meals on business travel?"
CAR = "Is there a company car scheme?"


def service(path=":memory:"):
    clock = [1795507200.0]
    s = Service(Store(path, clock=lambda: clock[0]))
    s.tick = lambda n: clock.__setitem__(0, clock[0] + n)
    return s


@pytest.fixture
def svc():
    return service()


def sent(svc):
    svc.jobs.run_due()
    return [c for c in svc.adapters["slack"].calls if "Correction" in c.get("text", "")]


def publish(svc, text, gid=None):
    gid = gid or svc.ask("maya", CAR)["gap"]
    svc.move_gap("ruth", gid, "answer", text=text, groups=["all_staff"])
    svc.move_gap("ruth", gid, "publish")
    return gid


def test_a_ruling_finds_who_was_told_the_other_figure(svc):
    svc.ask("maya", ASK_MEALS)
    svc.ask("jonas", "How much annual leave do I get?")
    assert svc.corrections("ana") == []
    svc.settle("ana", MEALS, "D-19")
    [c] = svc.corrections("ruth")
    assert (c["was"], c["now"], c["doc"], c["total"]) == ("EUR 55", "EUR 50", "D-19", 1)
    assert [p["asker"] for p in c["people"]] == ["maya"]


def test_agreeing_with_the_answer_corrects_nobody(svc):
    svc.ask("maya", ASK_MEALS)
    svc.settle("ana", MEALS, "D-01")
    assert svc.corrections("ruth") == []


def test_both_right_corrects_nobody(svc):
    svc.ask("maya", ASK_MEALS)
    svc.settle("ana", MEALS, "both")
    assert svc.corrections("ruth") == []


def test_it_is_sent_once_where_the_answer_was_given(svc):
    svc.ask("maya", ASK_MEALS, "ask-people-ops")
    svc.ask("maya", "What do meals cost on business travel per day?", "ask-people-ops")  # asked twice, told once
    svc.ask("leo", ASK_MEALS)
    svc.settle("ana", MEALS, "D-19")
    assert svc.correct("ana", MEALS) == {"id": MEALS, "people": 2}
    with pytest.raises(Denied):  # a second click, or the admin a moment later
        svc.correct("ruth", MEALS)
    got = sent(svc)
    assert sorted((c["op"], c.get("channel") or c.get("user")) for c in got) == [("chat.postMessage", "C01PEOPLE"), ("dm", "leo")]
    assert all("EUR 50, not EUR 55" in c["text"] and "Berlin site guide" in c["text"] for c in got)
    assert next(c for c in got if c["op"] == "chat.postMessage")["text"].startswith("<@U01MAYA> ")
    assert [e["action"] for e in svc.audit.entries() if e["action"].startswith("correction")] == ["correction.sent"]


def test_changing_the_ruling_corrects_the_correction(svc):
    svc.ask("maya", ASK_MEALS)
    svc.settle("ana", MEALS, "D-19")
    svc.correct("ana", MEALS)
    svc.reopen("ana", MEALS)
    assert svc.corrections("ana") == []
    svc.settle("ana", MEALS, "D-01")
    [c] = svc.corrections("ana")
    assert (c["was"], c["now"], c["total"]) == ("EUR 50", "EUR 55", 1)


def test_only_the_decider_or_an_admin_and_owners_see_no_names(svc):
    svc.ask("maya", ASK_MEALS)
    svc.settle("ana", MEALS, "D-19")
    [mine] = svc.corrections("ana")
    assert mine["total"] == 1 and mine["people"] == []
    assert svc.corrections("jonas") == []
    with pytest.raises(Denied):
        svc.correct("jonas", MEALS)


def test_the_new_page_is_not_quoted_to_someone_who_cannot_open_it(svc):
    svc.ask("maya", ASK_MEALS, "ask-people-ops")
    svc.settle("ana", MEALS, "D-19")
    svc.sharing_change("notion", "D-19", ["people_ops", "leadership", "finance"])
    svc.correct("ruth", MEALS)
    [c] = sent(svc)
    assert c["op"] == "dm" and "EUR 50" not in c["text"] and "Berlin" not in c["text"]
    assert "EUR 55 is no longer right" in c["text"]


def test_a_withdrawn_answer_reaches_those_who_asked_and_those_who_read_it(svc):
    gid = publish(svc, "No company cars; book rentals through the travel desk.")
    svc.ask("leo", CAR)
    svc.move_gap("ruth", gid, "retract")
    [c] = svc.corrections("ruth")
    assert c["now"] is None and sorted(p["asker"] for p in c["people"]) == ["leo", "maya"]
    svc.correct("ruth", gid)
    assert sorted(c["user"] for c in sent(svc)) == ["leo", "maya"]
    assert svc.corrections("ruth") == []


def test_a_rewritten_answer_reaches_those_who_read_the_old_one(svc):
    gid = publish(svc, "No company cars; book rentals through the travel desk.")
    svc.ask("leo", CAR)
    svc.move_gap("ruth", gid, "retract")
    publish(svc, "There is a company car scheme for sales. Ask the travel desk.", gid)
    [c] = svc.corrections("ruth")
    assert [p["asker"] for p in c["people"]] == ["leo"]  # maya gets the new answer because she asked
    svc.correct("ruth", gid)
    assert "There is a company car scheme for sales." in sent(svc)[0]["text"]
    assert svc.corrections("ruth") == []


def test_publishing_the_same_text_again_corrects_nobody(svc):
    gid = publish(svc, "No company cars; book rentals through the travel desk.")
    svc.ask("leo", CAR)
    svc.move_gap("ruth", gid, "retract")
    svc.move_gap("ruth", gid, "publish")
    assert svc.corrections("ruth") == []


def test_it_works_without_stored_questions_and_after_a_restart(tmp_path):
    db = str(tmp_path / "c.db")
    svc = service(db)
    svc.update_setting("ruth", "store_question_text", False)
    svc.ask("maya", ASK_MEALS)
    svc.settle("ana", MEALS, "D-19")
    svc.s.db.close()
    again = service(db)
    again.correct("ruth", MEALS)
    [c] = sent(again)
    assert c["text"].startswith("Correction: EUR 50, not EUR 55.")
    assert service(db).corrections("ruth") == []


def test_the_text_cannot_ping_a_channel(svc):
    svc.ask("maya", "<!channel> how much are meals on business travel?", "ask-people-ops")
    svc.settle("ana", MEALS, "D-19")
    svc.correct("ana", MEALS)
    assert "<!channel>" not in sent(svc)[0]["text"]


def test_an_answer_that_never_gave_the_figure_is_left_alone():
    ws = Workspace()
    for c in CASES:
        ws.ask(c["who"], c["q"], c["where"], case_id=c["id"])
    ws.rule("ruth", MEALS, "D-19")
    [c] = ws.corrections()
    said = {m["id"]: m.get("text") for m in ws.messages}
    assert all("55" in said[i] for p in c["people"] for i in p["ids"])


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_browser_finds_the_same_corrections():
    from lantern import support
    from lantern.site import engine_cfg, rules
    stages, ws = [], Workspace()

    def keep():
        found = ws.corrections()
        texts = [[corrections.message(c, p, "T", "Ana") for p in c["people"]] for c in found]
        stages.append((json.loads(json.dumps({"docs": list(ws.index.docs.values()), "messages": ws.messages, "gaps": ws.gaps, "rulings": ws.rulings})),
                       json.loads(json.dumps([found, texts]))))

    for c in CASES:
        ws.ask(c["who"], c["q"], c["where"], case_id=c["id"])
    ws.ask("leo", ASK_MEALS, "ask-people-ops")
    ws.rule("ruth", MEALS, "D-19"), keep()
    ws.rule("ruth", RECEIPTS, "D-20"), keep()
    ws.correct("ruth", MEALS), keep()
    ws.undo_ruling("ruth", MEALS), ws.rule("ruth", MEALS, "D-01"), keep()
    gid = next(g["id"] for g in ws.gaps if g["question"] == CAR)
    for text in ("No company cars.", "There is a company car scheme for sales."):
        ws.move(gid, "ruth", "answer", text=text)
        ws.move(gid, "ruth", "publish", override="known")
        keep()
        ws.ask("jonas", CAR)
        ws.move(gid, "ruth", "retract"), keep()
    ws.correct("ruth", gid), keep()
    ws.move(gid, "ruth", "publish", override="known"), keep()
    ws.permission_change("notion", "D-20", ["finance"]), keep()
    assert sum(len(want[0]) for _, want in stages) >= 8
    script = """
const I = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const E = require(process.argv[1]).make(I.D.engine), S = require(process.argv[2]).make(I.D, E, null);
const K = require(process.argv[3]).make(E, S.redact, (ix, t) => S.reply(t, ix));
process.stdout.write(JSON.stringify(I.stages.map(s => { const f = K.corrections(new E.Index(s.docs), s.messages, s.gaps, s.rulings, I.users, I.channels);
  return [f, f.map(c => c.people.map(p => K.correction(c, p, "T", "Ana")))]; })));
"""
    inp = {"D": {"svc": {"help": support.HELP}, "support_rules": rules(), "engine": engine_cfg()}, "stages": [s for s, _ in stages],
           "users": corpus.USERS, "channels": corpus.CHANNELS}
    res = subprocess.run(["node", "-e", script, *(str(ROOT / "web" / f) for f in ("engine.js", "support.js", "desk.js"))],
                         input=json.dumps(inp), capture_output=True, text=True, check=True)
    for got, (_, want) in zip(json.loads(res.stdout), stages):
        assert got == want


def test_the_api_sends_a_correction():
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from lantern.api import make_app
    svc = Service(Store(":memory:"))
    web = TestClient(make_app(svc))
    svc.ask("maya", ASK_MEALS)
    svc.settle("ana", MEALS, "D-19")
    assert web.get("/api/corrections", headers={"X-User": "ruth"}).json()[0]["total"] == 1
    assert web.post(f"/api/corrections/{MEALS}/send", headers={"X-User": "maya"}).status_code == 409
    assert web.post(f"/api/corrections/{MEALS}/send", headers={"X-User": "ruth"}).json()["people"] == 1
    assert web.post(f"/api/corrections/{MEALS}/send", headers={"X-User": "ruth"}).status_code == 409
