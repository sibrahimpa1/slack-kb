"""Round 2: state that survives a restart, migrations, version checks, keys, limits, signed webhooks in
and out, paging and exports, and the smart parts (merged gaps, page health, weekly digest)."""
import json
import time

import pytest

from lantern import insights
from lantern.platform.access import sign, sign_zendesk
from lantern.platform.auth import Forbidden
from lantern.platform.store import MIGRATIONS, Conflict, Store
from lantern.service import Service, demo_run
from lantern.slack_app import sign as slack_sign


@pytest.fixture(scope="module")
def run():
    return demo_run()


def clocked(path=":memory:", start=1795507200.0):
    clock = [start]
    return Service(Store(path, clock=lambda: clock[0])), clock


# ---------- state and schema ----------

def test_the_knowledge_desk_survives_a_restart(tmp_path):
    db = str(tmp_path / "lantern.db")
    svc, _ = clocked(db)
    m = svc.ask("maya", "Is there a company car scheme?")
    svc.ask("dev", "Do we get company cars?")
    gid = m["gap"]
    svc.move_gap("ruth", gid, "assign", to="ana")
    svc.move_gap("ana", gid, "answer", text="No company cars; book rentals through the travel desk.", groups=["all_staff"])
    svc.move_gap("ruth", gid, "publish")
    a = svc.ask("maya", "Can I carry over unused vacation days?", "ask-people-ops")
    svc.feedback("jonas", a["id"], "outdated")
    svc.sharing_change("drive", "D-05", ["people_ops", "leadership"])
    svc.s.db.close()

    again, _ = clocked(db)
    g = again.ws.gap(gid)
    assert g["state"] == "published" and len(g["asks"]) == 2
    assert again.ask("leo", "Is there a company car scheme?")["decision"] == "answer"  # the published answer is a source
    assert [tuple(f) for f in again.ws.messages[2]["feedback"]] == [("jonas", "outdated")]
    assert any(r["doc"] == "D-04" and "flagged outdated by jonas" in r["reason"] for r in again.ws.reviews)
    assert again.ws.index.docs["D-05"]["groups"] == ["people_ops", "leadership"]
    assert again.ask("ruth", "What is the salary band for an engineer L3?")["decision"] == "answer"
    assert again.ws.ask("ana", "What is the salary band for an engineer L3?")["decision"] != "answer"
    assert again.audit.verify()["ok"]


def test_migrations_run_once_and_in_order(tmp_path):
    db = str(tmp_path / "m.db")
    s = Store(db)
    assert s.schema_version() == MIGRATIONS[-1][0]
    assert Store(db).migrate() == []  # nothing left to apply
    old = Store(str(tmp_path / "old.db"))  # a round 1 database: tables but no migration history
    old.x("DROP TABLE migrations")
    old.x("DROP TABLE api_keys")
    assert old.migrate() == [v for v, _ in MIGRATIONS] and old.schema_version() == MIGRATIONS[-1][0]


def test_gap_actions_need_the_current_version():
    svc, _ = clocked()
    gid = svc.ask("maya", "Can I bring my dog to the office?")["gap"]
    v = svc._version("gaps", gid)
    svc.move_gap("ruth", gid, "assign", expect_version=v, to="ruth")
    with pytest.raises(Conflict):
        svc.move_gap("ruth", gid, "answer", expect_version=v, text="Dogs on Fridays.")
    assert svc.ws.gap(gid)["state"] == "assigned"


# ---------- smart parts ----------

def test_same_question_joins_the_open_gap_and_ranks_by_demand():
    assert insights.similar("Can I bring my dog to the office?", "Are dogs allowed in the office?") >= insights.MERGE_AT
    assert insights.similar("Is there a company car scheme?", "What is the guest wifi password?") == 0.0
    svc, _ = clocked()
    first = svc.ask("jonas", "Can I bring my dog to the office?", "ask-people-ops")
    svc.ask("ana", "Are dogs allowed in the office?", "ask-people-ops")
    svc.ask("leo", "Can I bring my dog to work?")
    svc.ask("maya", "Is there a company car scheme?")
    ranked = insights.ranked_gaps(svc.ws.gaps)
    assert ranked[0]["id"] == first["gap"] and insights.demand(ranked[0]) == 3
    dms = [j for j in svc.jobs.list() if j["kind"] == "gap.notify"]
    assert len(dms) == 2  # one DM per gap, not per ask
    assert any(e["action"] == "gap.asked_again" for e in svc.audit.entries())


def test_website_gaps_never_merge_into_staff_gaps():
    svc, _ = clocked()
    svc.ask("maya", "Is there an on-premise version of Dispatch?")
    svc.widget("W-77", "Is there an on-premise version of Dispatch?")
    kinds = sorted(g["kind"] for g in svc.ws.gaps)
    assert kinds == ["help center gap", "no answer"]


def test_page_health_flags_pages_people_say_are_not_helping():
    msgs = [{"id": "M-1", "question": "q", "chunks": ["D-04#1"], "feedback": [("a", "not_helpful"), ("b", "helpful")]},
            {"id": "M-2", "question": "q2", "chunks": ["D-04#2"], "feedback": [("c", "outdated")]},
            {"id": "M-3", "question": "q3", "chunks": ["D-01#1"], "feedback": [("a", "not_helpful")]}]
    from lantern import corpus
    docs = {d["id"]: d for d in corpus.DOCS}
    rows = {r["doc"]: r for r in insights.page_health(msgs, docs)}
    assert rows["D-04"]["flagged"] and rows["D-04"]["why"] == "2 of 3 readers say not helpful or outdated"
    assert {e["message"] for e in rows["D-04"]["evidence"]} == {"M-1", "M-2"}
    assert not rows["D-01"]["flagged"]  # one reaction is not enough to judge


def test_health_scan_tells_the_owner_once_a_day(run):
    flagged = [r for r in run.health() if r["flagged"]]
    assert [r["doc"] for r in flagged] == ["D-04"]
    dms = [c for c in run.adapters["slack"].calls if c["op"] == "dm" and "isn't helping" in c.get("text", "")]
    assert len(dms) == 1 and dms[0]["user"] == "ruth"
    again = run.jobs.enqueue("slack.dm", {}, key=f"health:D-04:{time.strftime('%Y-%m-%d', time.gmtime(run.s.clock()))}")
    assert again["duplicate"]


def test_weekly_digest_once_per_owner_per_week(run):
    sent = [d for d in run.snapshot()["digests"] if d["status"] == "sent"]
    owners = {d["owner"] for d in sent}
    assert {"ruth", "sam"} <= owners
    ruth = next(d for d in sent if d["owner"] == "ruth")
    assert "asked by 3 people" in ruth["text"] and "isn't" not in ruth["text"]
    assert run.run_digest("ruth")["duplicate"]
    assert insights.digest("dev", run.ws.gaps, run.ws.reviews, run.health()) is None  # nothing to do, nothing sent


# ---------- webhooks ----------

def test_outgoing_webhooks_are_signed_and_retried(run):
    d = [c for c in run.adapters["webhooks"].calls if c["headers"]["X-Lantern-Event"] == "gap.published"]
    assert len(d) == 2  # failed once, delivered on retry, same event id
    last = d[-1]
    secret = run.s.x("SELECT secret FROM subscriptions WHERE id=1").fetchone()[0]
    assert last["headers"]["X-Lantern-Signature"] == sign(secret, last["headers"]["X-Lantern-Timestamp"], last["body"].encode())
    assert json.loads(d[0]["body"])["id"] == json.loads(d[1]["body"])["id"]


def test_webhook_subscriptions_are_checked():
    svc, _ = clocked()
    with pytest.raises(ValueError):
        svc.subscribe("ruth", "http://plain.example/hook", ["gap.published"])
    with pytest.raises(ValueError):
        svc.subscribe("ruth", "https://ok.example/hook", ["everything"])
    with pytest.raises(Forbidden):
        svc.subscribe("maya", "https://ok.example/hook", ["gap.published"])
    sub = svc.subscribe("ruth", "https://ok.example/hook", ["page.flagged"])
    svc.emit("page.flagged", {"doc": "D-04"}, key="x")
    svc.unsubscribe("ruth", sub["id"])
    svc.jobs.run_due()
    assert [j["status"] for j in svc.jobs.list() if j["kind"] == "webhook.deliver"] == ["dead"]


def test_zendesk_webhook_closes_the_conversation_once(run):
    ev = [e for e in run.webhooks.recent() if e["source"] == "zendesk"]
    assert sorted(e["outcome"] for e in ev) == ["accepted", "duplicate", "rejected"]
    t = next(t for t in run.snapshot()["tickets"] if t["session"] == "W-104")
    assert t["status"] == "solved" and sum(1 for r in t["replies"] if r.get("via") == "zendesk") == 1
    assert run.s.get("conversations", "W-104")["_status"] == "closed"


def test_slack_event_is_answered_once_even_when_retried(run):
    replies = [j for j in run.jobs.list() if j["kind"] == "slack.reply"]
    assert len(replies) == 1 and replies[0]["status"] == "done"
    assert replies[0]["payload"]["payload"]["thread_ts"] == "1795510800.0001"


def test_numeric_settings_have_limits():
    svc, _ = clocked()
    with pytest.raises(ValueError):
        svc.update_setting("ruth", "chat_per_minute", 0)
    svc.update_setting("ruth", "chat_per_minute", 3)
    assert [svc.chat_allowed("W-9", "1.2.3.4") for _ in range(4)][-1] > 0


# ---------- API ----------

@pytest.fixture()
def client():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from lantern.api import make_app
    svc = demo_run()
    return TestClient(make_app(svc)), svc


def test_api_keys_roles_and_rate_limits(client, monkeypatch):
    c, svc = client
    assert c.get("/api/gaps").status_code == 401
    k = c.post("/api/keys", json={"user": "ivy", "label": "BI export"}, headers={"X-User": "ruth"}).json()
    assert c.get("/api/export/audit.csv", headers={"X-API-Key": k["key"]}).status_code == 200
    assert c.post("/api/keys", json={"user": "ivy", "label": "x"}, headers={"X-API-Key": k["key"]}).status_code == 403
    c.delete(f"/api/keys/{k['id']}", headers={"X-User": "ruth"})
    assert c.get("/api/export/audit.csv", headers={"X-API-Key": k["key"]}).status_code == 401
    svc.allow_user_header = False  # LANTERN_AUTH=keys
    assert c.get("/api/gaps", headers={"X-User": "ruth"}).status_code == 401
    svc.allow_user_header = True
    svc.update_setting("ruth", "chat_per_minute", 2)
    first = c.post("/api/chat/W-555", json={"message": "How do I reset my password?"})
    mine = {"X-Chat-Token": first.json()["token"]}
    codes = [c.post("/api/chat/W-555", json={"message": "How do I reset my password?"}, headers=mine).status_code for _ in range(2)]
    assert [first.status_code, *codes] == [200, 200, 429]


def test_api_lists_page_filter_and_scope(client):
    c, _ = client
    page = c.get("/api/gaps?limit=2", headers={"X-User": "ruth"}).json()
    assert page["total"] >= 6 and len(page["items"]) == 2 and page["items"][0]["demand"] == 3
    mine = c.get("/api/gaps", headers={"X-User": "sam"}).json()["items"]
    assert mine and all(g["owner"] == "sam" for g in mine)
    q = c.get("/api/questions?q=parental&decision=answer", headers={"X-User": "ivy"}).json()
    assert q["total"] >= 2 and all("parental" in i["question"].lower() for i in q["items"])
    assert c.get("/api/questions", headers={"X-User": "maya"}).status_code == 403
    csv_text = c.get("/api/export/gaps.csv?state=open", headers={"X-User": "ivy"}).text
    assert csv_text.splitlines()[0] == "id,state,kind,owner,demand,question,answer,doc"
    assert c.get("/api/export/gaps.csv", headers={"X-User": "maya"}).status_code == 403


def test_api_gap_versions_feedback_and_reviews(client):
    c, svc = client
    gid = next(g["id"] for g in svc.ws.gaps if g["question"].startswith("Can I bring my dog"))
    v = svc._version("gaps", gid)
    assert c.post(f"/api/gaps/{gid}/assign", json={"to": "ruth"}, headers={"X-User": "ruth", "If-Match": str(v - 1)}).status_code == 409
    ok = c.post(f"/api/gaps/{gid}/assign", json={"to": "ruth"}, headers={"X-User": "ruth", "If-Match": str(v)}).json()
    assert ok["state"] == "assigned" and ok["version"] == v + 1
    mid = svc.ws.messages[0]["id"]
    assert c.post(f"/api/messages/{mid}/feedback", json={"kind": "helpful"}, headers={"X-User": "jonas"}).status_code == 403  # a DM to someone else
    assert c.post(f"/api/messages/{mid}/feedback", json={"kind": "helpful"}, headers={"X-User": svc.ws.messages[0]["asker"]}).status_code == 200
    rid = next(r["id"] for r in svc.ws.reviews if r["doc"] == "D-04" and r["state"] == "open")
    assert c.post(f"/api/reviews/{rid}/done", json={"note": "updated"}, headers={"X-User": "maya"}).status_code == 409
    assert c.post(f"/api/reviews/{rid}/done", json={"note": "updated"}, headers={"X-User": "ruth"}).json()["state"] == "done"


def test_api_signed_webhooks(client):
    c, svc = client
    body = json.dumps({"type": "event_callback", "event_id": "Ev0API", "event": {
        "type": "message", "channel_type": "im", "user": "U02JONAS", "channel": "D02", "text": "When is pay day in December?"}})
    ts = str(int(svc.s.clock()))
    h = {"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": slack_sign(svc.slack_secret, ts, body), "Content-Type": "application/json"}
    assert c.post("/slack/events", content=body, headers=h).json() == {"ok": True}
    assert c.post("/slack/events", content=body, headers=h).json() == {"duplicate": True}
    assert c.post("/slack/events", content=body, headers=dict(h, **{"X-Slack-Signature": "v0=00"})).status_code == 401
    t = svc.snapshot()["tickets"][0]
    ev = json.dumps({"id": "zd-api-1", "ticket": t["id"], "status": "solved"}).encode()
    zts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(svc.s.clock()))
    zh = {"X-Zendesk-Webhook-Signature-Timestamp": zts, "X-Zendesk-Webhook-Signature": sign_zendesk(svc.webhooks.secrets["zendesk"], zts, ev)}
    assert c.post("/api/webhooks/zendesk", content=ev, headers=zh).json()["outcome"] == "accepted"
    assert c.post("/api/webhooks/zendesk", content=ev, headers=dict(zh, **{"X-Zendesk-Webhook-Signature": "AAAA"})).status_code == 401


def test_worker_schedule_runs_each_piece_once_per_period():
    svc, clock = clocked(start=1796025600.0)  # Monday 2026-11-30 08:00 UTC: digest day and hour
    first = svc.schedule()
    second = svc.schedule()
    assert not first["health"]["duplicate"] and second["health"]["duplicate"]
    assert not first["digest"]["duplicate"] and second["digest"]["duplicate"]
    assert all(j["duplicate"] for j in second["sync"])
    clock[0] += 31 * 60  # the next sync period
    assert not any(j["duplicate"] for j in svc.schedule()["sync"])


def test_slack_reply_says_the_question_joined_an_open_gap():
    from lantern.slack_app import blocks
    from lantern.workspace import Workspace
    ws = Workspace()
    ws.ask("jonas", "Can I bring my dog to the office?", "ask-people-ops")
    m = ws.ask("leo", "Can I bring my dog to work?")
    text = json.dumps(blocks(ws, m))
    assert m["gap_merged"] and "Others have asked this too" in text
