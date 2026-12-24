"""Contradictions, access and answered questions, end to end through the service."""
import json

import pytest

from lantern import corpus, engine, publishing, routing, slack_app
from lantern.platform.auth import Forbidden
from lantern.platform.store import Store
from lantern.service import Service
from lantern.workspace import Denied

T0 = 1795507200.0
MEALS = "D-01.1~D-19.1~EUR-day"
RECEIPTS = "D-01.2~D-20.1~time"
DOG = "Can I bring my dog to the office?"


def service(path=":memory:"):
    clock = [T0]
    return Service(Store(str(path), clock=lambda: clock[0])), clock


def dms(svc, user):
    svc.jobs.run_due()
    return [c["text"] for c in svc.adapters["slack"].calls if c["op"] == "dm" and c["user"] == user]


def page(id, text, **kw):
    return {**corpus.DOCS[0], "id": id, "title": id, "sections": [("Rule", text)], **kw}


# ---------- pages that disagree ----------

def test_the_responsible_owners_page_wins_even_when_another_matches_better():
    ix = engine.Index()
    r = engine.ask(ix, "How much are meals in Berlin on business travel?", "maya")
    assert ix.search("How much are meals in Berlin on business travel?", lambda d: True, engine.DEFAULTS)[1][0]["doc"] == "D-19"
    assert r["doc"] == "D-01" and "EUR 55" in r["text"] and "EUR 50" not in r["text"]
    assert (r["confidence"], r["conflict"]["rule"], r["conflict"]["other_value"]) == ("medium", "owner", "EUR 50")


def test_a_newer_date_alone_does_not_settle_it():
    svc, _ = service()
    m = svc.ask("maya", "How long do I have to submit receipts for expenses?")
    assert m["confidence"] == "low" and not m["conflict"]["settled"]
    out = json.dumps(slack_app.blocks(svc.ws, m))
    assert "30 days" in out and "14 days" in out and "Ana Costa decides" in out


def test_an_ordinary_answer_is_high_confidence():
    r = engine.ask(engine.Index(), "How many weeks of parental leave does the primary caregiver get?", "maya")
    assert r["confidence"] == "high" and r["conflict"] is None and r["why"] == []


def test_a_page_the_reader_cannot_open_is_never_mentioned_as_the_other_side():
    docs = [d for d in corpus.DOCS if d["id"] not in ("D-01", "D-02", "D-19")] + [
            page("D-91", "Meals on business travel are covered at EUR 55 per day.", owner="ruth"),
            page("D-92", "Meals on business travel are covered at EUR 70 per day.", groups=["finance"])]
    ix = engine.Index(docs)
    assert next(c for c in ix.conflicts() if c["drop"]["doc"] == "D-91")["keep"]["doc"] == "D-92"  # finance owns the topic
    staff, finance = (engine.ask(ix, "How much are meals on business travel?", u) for u in ("maya", "ana"))
    assert staff["doc"] == "D-91" and staff["conflict"] is None and "D-92" not in json.dumps(staff)
    assert finance["doc"] == "D-92"


def test_a_ruling_changes_the_next_answer_survives_a_restart_and_can_be_undone(tmp_path):
    svc, _ = service(tmp_path / "l.db")
    q = "How long do I have to submit receipts for expenses?"
    with pytest.raises(Denied):
        svc.settle("maya", RECEIPTS, "D-20")
    svc.settle("ana", RECEIPTS, "D-20")
    svc, _ = service(tmp_path / "l.db")
    m = svc.ask("maya", q)
    assert "30 days" not in m["text"] and m["conflict"] is None
    assert any(r["doc"] == "D-01" and "14 days" in r["reason"] for r in svc.desk().reviews)
    svc.reopen("ana", RECEIPTS)
    assert svc.ask("maya", q)["conflict"]["id"] == RECEIPTS
    assert [e["action"] for e in svc.audit.entries() if e["target"] == RECEIPTS] == ["conflict.reopened", "conflict.settled"]


def test_both_can_be_right():
    svc, _ = service()
    svc.settle("ana", RECEIPTS, "both")
    m = svc.ask("maya", "How long do I have to submit receipts for expenses?")
    assert m["conflict"] is None and "30 days" in m["text"]


def test_a_ruling_lapses_when_the_page_changes():
    svc, _ = service()
    svc.settle("ana", MEALS, "D-01")
    ws = svc.desk()
    ws.index.docs["D-19"]["sections"][0] = ("Visiting", "Meals on business travel are covered at EUR 60 per day.")
    ws.apply_rulings()
    ws.index.build()
    assert MEALS in {c["id"] for c in ws.index.conflicts()}


def test_conflicts_are_listed_only_to_people_who_can_read_both_pages():
    svc, _ = service()
    assert {c["id"] for c in svc.conflicts("dev")["open"]} == {"D-08.1~D-21.1~reviews"}
    assert {c["id"] for c in svc.conflicts("jonas")["open"]} == {MEALS, RECEIPTS}
    with pytest.raises(KeyError):
        svc.settle("ruth", "D-08.1~D-21.1~reviews", "D-08")  # an admin, but not of a page they can't open


def test_a_draft_that_cites_the_losing_page_is_replaced():
    from lantern import answer
    ix = engine.Index()
    q = "How much are meals in Berlin on business travel?"
    r = engine.ask(ix, q, "maya")
    m = answer.compose(ix, r, q, draft={"answer": "Meals are EUR 50.", "citations": ["D-01#1", "D-19#1"]})
    assert m["draft"]["status"] == "rejected" and "EUR 55" in m["text"]


# ---------- access ----------

def test_a_page_opened_at_the_source_waits_for_its_owner():
    svc, _ = service()
    q = "What is the salary band for an engineer L3?"
    svc.ask("maya", q)
    svc.source_acl["D-05"] = ["people@fernhill.example", "leadership@fernhill.example", "everyone@fernhill.example"]
    svc.sync_all("ruth")
    svc.jobs.run_due()
    assert svc.ask("maya", q)["decision"] == "restricted"
    assert [h["doc"] for h in svc.held("ruth")] == ["D-05"] and svc.held("maya") == []
    assert any("All employees" in t for t in dms(svc, "ruth"))
    r = svc.impact("ruth", "D-05", ["people_ops", "leadership", "all_staff"])
    assert r["gain"] == ["maya", "jonas", "ana"] and r["answers_total"] == 1 and r["answers"][0]["after"]["doc"] == "D-05"
    with pytest.raises(Denied):
        svc.decide_sharing("jonas", "D-05", True)
    svc.decide_sharing("ruth", "D-05", False)
    svc.sync_all("ruth", since="later")  # the source still says so; the answer is still no and nobody is asked again
    svc.jobs.run_due()
    assert svc.held("ruth") == [] and svc.ask("maya", q)["decision"] == "restricted"


def test_allowed_sharing_applies_and_a_correction_at_the_source_closes_the_question(tmp_path):
    svc, _ = service(tmp_path / "l.db")
    wide = ["people_ops", "leadership", "all_staff"]
    svc.sharing_change("drive", "D-05", wide)
    svc.sharing_change("drive", "D-05", ["people_ops", "leadership"])
    assert svc.held("ruth") == []
    svc.sharing_change("drive", "D-05", wide)
    svc, _ = service(tmp_path / "l.db")
    svc.decide_sharing("ruth", "D-05", True)
    svc, _ = service(tmp_path / "l.db")
    assert svc.ask("maya", "What is the salary band for an engineer L3?")["decision"] == "answer"


def test_taking_access_away_never_waits_even_when_other_groups_are_added():
    svc, _ = service()
    svc.sharing_change("confluence", "D-10", ["finance", "all_staff"])  # sales and leadership out, everyone in
    assert svc.desk().index.docs["D-10"]["groups"] == ["finance"]
    assert svc.held("ana")[0]["added"] == ["all_staff"]


def test_why_can_or_cant_someone_read_a_page():
    svc, _ = service()
    r = svc.explain("maya", "D-09", "maya", "eng-help")
    assert r["can"] and r["via"] == ["eng"] and r["blockers"] == ["dev"] and not r["in_channel"]
    assert svc.explain("ruth", "D-05", "maya")["can"] is False
    assert any(p["group"] is None for p in svc.explain("leo", "D-15", "ana")["at_source"])  # outside observer: no group, no access
    with pytest.raises(Forbidden):
        svc.explain("maya", "D-05", "jonas")
    for who in ("maya", "ruth"):  # not even a knowledge admin hears that the board pack exists
        with pytest.raises(KeyError):
            svc.explain(who, "D-15")


def test_trace_is_for_admins_and_hides_what_they_may_not_know():
    svc, _ = service()
    r = svc.trace("ruth", "maya", "What is the salary band for an engineer L3?")
    assert next(p["what"] for p in r["pages"] if p["doc"] == "D-05") == "not shared"
    r = svc.trace("ruth", "leo", "What was Q3 revenue against plan and what is the runway?")
    assert "D-15" not in json.dumps(r) and "4.2" not in json.dumps(r)
    assert svc.trace("leo", "leo", "What was Q3 revenue against plan and what is the runway?")["doc"] == "D-15"
    with pytest.raises(Forbidden):
        svc.trace("maya", "maya", "pay day")


def test_owner_sees_how_many_answers_change_but_not_whose():
    svc, _ = service()
    svc.ask("jonas", "When is pay day in December?")
    r = svc.impact("ana", "D-18", ["finance"])
    assert r["answers_total"] == 1 and r["answers"] == [] and "jonas" in r["lose"]
    assert svc.impact("ruth", "D-18", ["finance"])["answers"][0]["asker"] == "jonas"


# ---------- from question to page ----------

def test_question_goes_to_someone_who_may_know_and_not_to_the_asker_or_someone_away():
    ix, users = engine.Index(), corpus.USERS
    q = "Who reviews a change to the deploy script?"
    assert routing.pick(ix, q, [], users, away={}) == "maya"
    assert routing.pick(ix, q, [], users, away={"maya": "2026-12-01"}) != "maya"
    assert routing.pick(ix, q, [], users, asker="maya", away={}) != "maya"
    busy = [{"id": f"G-{i}", "question": "x", "owner": "maya", "state": "open"} for i in range(5)]
    assert next(c for c in routing.candidates(ix, q, busy, users, away={}) if c["user"] == "maya")["out"] == "at capacity"


def test_someone_who_answered_something_alike_is_preferred():
    answered = [{"id": "G-1", "question": "Are electric scooters allowed inside the building?", "owner": "jonas", "answered_by": "jonas", "state": "published"}]
    cs = routing.candidates(engine.Index(), "Are electric scooters allowed in the building garage?", answered, corpus.USERS)
    assert cs[0]["user"] == "jonas" and cs[0]["why"][0]["kind"] == "answered"


def test_routing_does_not_hint_at_a_hidden_page():
    svc, _ = service()
    m = svc.ask("maya", "Are the Platform and Data teams going to merge?")
    assert m["owner"] == "ruth"  # not Leo, who owns the draft nobody may know about


def test_unanswered_question_moves_on_and_stops_when_everyone_had_it():
    svc, clock = service()
    gid = svc.ask("jonas", DOG)["gap"]
    owners = [svc.desk().gap(gid)["owner"]]
    for _ in range(8):
        clock[0] += 25 * 3600
        svc.schedule()
        svc.jobs.run_due()
        o = svc.desk().gap(gid)["owner"]
        if o != owners[-1]:
            owners.append(o)
    assert owners == ["ruth", "leo"] and svc.desk().gap(gid)["due"] is None
    assert any(DOG in t for t in dms(svc, "leo"))


def test_slack_thread_becomes_a_page_and_the_askers_hear_back():
    svc, _ = service()
    h = slack_app.Handler(svc.slack_facade(event="E1"), "s")
    h.event({"type": "app_mention", "user": "U02JONAS", "channel": "C01PEOPLE", "ts": "9.1", "text": f"<@UL> {DOG}"})
    ids = {"ruth": "U03RUTH", "leo": "U06LEO", "maya": "U01MAYA", "jonas": "U02JONAS"}
    for i, m in enumerate(corpus.THREADS[DOG]):
        ev = {"type": "message", "user": ids[m["by"]], "channel": "C01PEOPLE", "channel_type": "channel", "thread_ts": "9.1", "ts": f"9.{i + 2}", "text": m["text"]}
        h.event(ev)
        h.event(ev)  # delivered twice, kept once
    h.event({"type": "message", "user": "U06LEO", "channel": "C01PEOPLE", "channel_type": "channel", "thread_ts": "5.5", "ts": "9.99", "text": "another thread"})
    gid = svc.desk().gaps[0]["id"]
    d = svc.draft("ruth", gid)
    assert len(d["thread"]) == len(corpus.THREADS[DOG])
    assert "3 dogs" in d["text"] and "4 dogs" not in d["text"] and "Thursday" not in d["text"] and "555" not in d["text"]
    assert {x["why"] for x in d["left_out"]} >= {"corrected later", "a guess", "a question", "chatter"}
    assert svc.check("ruth", gid, d["text"], ["all_staff"])["blockers"] == []
    svc.move_gap("ruth", gid, "answer", text=d["text"], groups=["all_staff"])
    svc.move_gap("ruth", gid, "publish")
    assert any("Fridays" in t for t in dms(svc, "jonas"))
    assert svc.ask("maya", DOG)["doc"] == f"FAQ-{gid[2:]}"
    svc.move_gap("ruth", gid, "retract")
    assert svc.ask("maya", DOG)["decision"] == "unknown"


def test_an_answer_that_repeats_a_closed_page_is_never_published():
    svc, _ = service()
    gid = svc.ask("jonas", DOG)["gap"]
    svc.move_gap("ruth", gid, "answer", text="Dogs are fine in the office. Engineer L3 is EUR 64,000 to EUR 78,000.")
    assert svc.check("ruth", gid)["leaks"][0]["doc"] == "D-05"
    with pytest.raises(Denied):
        svc.move_gap("ruth", gid, "publish", override="I know")
    svc.move_gap("ruth", gid, "assign", to="ruth")
    svc.move_gap("ruth", gid, "answer", text="Dogs are fine in the office.")
    assert svc.move_gap("ruth", gid, "publish")["state"] == "published"


def test_leak_warning_does_not_itself_leak():
    svc, _ = service()
    gid = svc.ask("jonas", DOG)["gap"]
    r = svc.check("ruth", gid, "Dogs are fine. We plan to merge the Platform and Data teams under one director.", ["all_staff"])
    assert r["blockers"] == ["leak"] and r["leaks"][0]["doc"] is None and r["leaks"][0]["source"] is None


def test_a_draft_nobody_would_find_needs_an_admin_and_a_reason():
    svc, _ = service()
    gid = svc.ask("jonas", DOG)["gap"]
    svc.move_gap("ruth", gid, "assign", to="ana")
    svc.move_gap("ana", gid, "answer", text="Ask reception.", groups=["people_ops"])
    svc.desk().gap(gid)["question"] = "x"  # the title alone would match
    svc.desk().gap(gid)["asks"][0]["question"] = "Is parking free on Sundays?"
    assert "not found" in svc.check("ana", gid)["blockers"]
    with pytest.raises(Denied):
        svc.move_gap("ana", gid, "publish", override="please")


def test_a_page_that_takes_over_someone_elses_answer_is_stopped():
    ix = engine.Index()
    past = [{"asker": "maya", "channel": None, "question": "When is pay day in December?"}]
    g = {"id": "G-1", "question": "When is pay day in December for bonuses?", "asker": "ana", "channel": None, "owner": "ana", "kind": "no answer"}
    r = publishing.check(ix, g, "December bonus pay day is with January pay. Pay day in December.", ["all_staff"], past, {}, corpus.USERS, corpus.CHANNELS)
    assert "takes over" in r["blockers"] and r["changed"][0]["before"]["doc"] == "D-18"


def test_an_unhelpful_answer_may_be_replaced():
    svc, _ = service()
    q = "Can I carry over unused vacation days?"
    m = svc.ask("maya", q)
    svc.feedback("maya", m["id"], "not_helpful")
    gid = svc.desk().gaps[0]["id"]
    svc.move_gap("ruth", gid, "answer", text="Up to 5 unused vacation days carry over to the next year until 31 March.")
    assert svc.check("ruth", gid)["blockers"] == []
    svc.move_gap("ruth", gid, "publish")
    assert svc.ask("jonas", q)["doc"] == f"FAQ-{gid[2:]}"


def test_a_customers_question_is_published_to_the_help_center_only():
    svc, _ = service()
    q = "Do you offer an on-premise installation?"
    svc.widget("W-1", q)
    g = svc.desk().gaps[0]
    svc.move_gap("ruth", g["id"], "answer", text="There is no on-premise installation of Dispatch. It is a hosted service.")
    svc.move_gap("ruth", g["id"], "publish")
    assert svc.widget("W-2", q)["article"] == f"FAQ-{g['id'][2:]}"
    assert f"FAQ-{g['id'][2:]}" not in svc.desk().index.docs


def test_only_the_owner_or_an_admin_works_on_a_question():
    svc, _ = service()
    gid = svc.ask("jonas", DOG)["gap"]
    for call in (lambda: svc.draft("maya", gid), lambda: svc.check("maya", gid), lambda: svc.experts("maya", gid), lambda: svc.thread_reply("maya", gid, "x")):
        with pytest.raises(Forbidden):
            call()


def test_confirming_a_page_moves_its_review_date(tmp_path):
    svc, _ = service(tmp_path / "l.db")
    r = next(x for x in svc.desk().reviews if x["doc"] == "D-04")
    assert svc.ask("maya", "Can I carry over unused vacation days?")["stale"]
    svc.close_review("ruth", r["id"], still_correct=True)
    svc, _ = service(tmp_path / "l.db")
    m = svc.ask("maya", "Can I carry over unused vacation days?")
    assert not m["stale"] and m["confidence"] == "high"


def test_http_routes():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from lantern.api import make_app
    svc, _ = service()
    c, h = TestClient(make_app(svc)), lambda u: {"X-User": u}
    gid = svc.ask("jonas", DOG)["gap"]
    assert len(c.get("/api/conflicts", headers=h("jonas")).json()["open"]) == 2
    assert c.post(f"/api/conflicts/{MEALS}/settle", json={"keep": "D-01"}, headers=h("maya")).status_code == 409
    assert c.post(f"/api/conflicts/{MEALS}/settle", json={"keep": "D-01"}, headers=h("ana")).status_code == 200
    assert c.delete(f"/api/conflicts/{MEALS}/settle", headers=h("ana")).status_code == 200
    assert c.get("/api/access/D-09?person=dev", headers=h("maya")).json()["can"] is False
    assert c.get("/api/access/D-15", headers=h("maya")).status_code == 404
    assert c.post("/api/access/D-18/impact", json={"groups": ["finance"]}, headers=h("ana")).status_code == 200
    assert c.post("/api/access/D-18/impact", json={"groups": ["nope"]}, headers=h("ana")).status_code == 422
    assert c.post("/api/access/trace", json={"person": "maya", "question": "pay day"}, headers=h("ruth")).status_code == 200
    svc.sharing_change("drive", "D-05", ["people_ops", "leadership", "all_staff"])
    assert len(c.get("/api/access/held", headers=h("ruth")).json()) == 1
    assert c.post("/api/access/D-05/decide", json={"allow": False}, headers=h("ruth")).status_code == 200
    assert c.post(f"/api/gaps/{gid}/thread", json={"text": "Dogs are welcome in the office on Fridays."}, headers=h("ruth")).status_code == 200
    d = c.get(f"/api/gaps/{gid}/draft", headers=h("ruth")).json()
    assert c.post(f"/api/gaps/{gid}/check", json={"text": d["text"]}, headers=h("ruth")).json()["blockers"] == []
    assert c.get(f"/api/gaps/{gid}/experts", headers=h("ruth")).json()[0]["user"] == "ruth"
    assert c.post("/api/ask", json={"question": "What is the per diem for meals when I travel?"}, headers=h("maya")).json()["confidence"] == "medium"
