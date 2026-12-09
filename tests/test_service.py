import pytest

from lantern import corpus, support
from lantern.platform.auth import Forbidden
from lantern.service import Service, demo_run
from lantern.workspace import Denied


@pytest.fixture(scope="module")
def run():
    return demo_run()


def test_every_conversation_behaves_as_expected():
    ix = support.index()
    for s in support.SESSIONS:
        for text, want in zip(s["turns"], s["expect"]):
            assert support.matches(support.reply(ix, text), want), (s["id"], text)


def test_customer_index_never_holds_an_internal_page():
    ix = support.index()
    assert all(d["groups"] == ["public"] for d in ix.docs.values())
    for d in corpus.DOCS:  # ask the widget the exact wording of every internal page
        for heading, text in d["sections"]:
            r = support.reply(ix, text)
            shown = r.get("text", "")
            assert text not in shown and d["title"] not in shown


def test_redaction_before_anything_is_stored():
    clean, found = support.redact("card 4242 4242 4242 4242, mail jo@x.example, call +49 30 1234 5678")
    assert "4242" not in clean and "jo@" not in clean and "1234" not in clean
    assert found == ["email", "card number", "phone"]


def test_one_ticket_per_conversation_despite_outage_and_second_handover(run):
    tickets = run.snapshot()["tickets"]
    sessions = [t["session"] for t in tickets]
    assert len(sessions) == len(set(sessions))
    assert {"W-104", "W-105", "W-107", "W-110"} == set(sessions)
    retried = [j for j in run.jobs.list() if j["kind"] == "ticket.create" and j["attempts"] > 1]
    assert retried and all(j["status"] == "done" for j in retried)


def test_ticket_carries_redacted_transcript_and_priority(run):
    t = next(t for t in run.snapshot()["tickets"] if t["session"] == "W-105")
    assert t["priority"] == "high" and "[card number]" in t["transcript"][0]["text"]
    assert all("4242" not in x["text"] for x in t["transcript"])


def test_missing_channel_is_parked_then_fixed(run):
    posts = [j for j in run.jobs.list() if j["kind"] == "slack.post"]
    assert any(j["status"] == "dropped" and "channel_not_found" in j["last_error"] for j in posts)
    assert any(j["status"] == "done" and j["payload"]["channel"] == "#support-escalations" for j in posts)


def test_roles_and_denials_are_audited(run):
    acts = [(e["actor"], e["action"]) for e in run.audit.entries(limit=500)]
    assert ("maya", "denied") in acts and ("sam", "ticket.replied") in acts
    with pytest.raises(Forbidden):
        run.reply_ticket("maya", 4801, "hi")
    assert run.audit.verify()["ok"]


def test_help_center_gap_goes_to_the_support_lead(run):
    g = [x for x in run.ws.gaps if x["kind"] == "help center gap"]
    assert len(g) == 1 and g[0]["owner"] == "sam" and "on-premise" in g[0]["question"]


def test_widget_can_be_switched_off():
    svc = Service()
    svc.update_setting("ruth", "widget_enabled", False)
    with pytest.raises(Denied):
        svc.widget("W-1", "How do I reset my password?")


def test_api():
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from lantern.api import make_app
    del fastapi
    c = TestClient(make_app(demo_run()))
    assert c.get("/api/health").json()["audit"]["ok"]
    r = c.post("/api/chat/W-900", json={"message": "What is the API rate limit?"}).json()
    assert r["kind"] == "answer" and r["article"] == "H-05"
    assert c.get("/api/tickets", headers={"X-User": "maya"}).status_code == 403
    assert c.get("/api/tickets", headers={"X-User": "sam"}).json()["total"] == 4
    assert c.put("/api/settings/widget_enabled", json={"value": False}, headers={"X-User": "jonas"}).status_code == 403
    a = c.post("/api/ask", json={"question": "How much annual leave do I get?"}, headers={"X-User": "maya"}).json()
    assert a["decision"] in ("answer", "unknown", "restricted")
