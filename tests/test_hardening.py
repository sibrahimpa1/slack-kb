"""Regression tests for the problems found in the security and reliability review."""
import json
import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from lantern import answer, corpus, engine, insights, slack_app
from lantern.platform.access import RateLimit, Webhooks, same
from lantern.platform.audit import Audit
from lantern.platform.auth import Forbidden
from lantern.platform.jobs import Jobs, Permanent
from lantern.platform.net import LiveWebhooks, check_url, public_ip
from lantern.platform.store import Store
from lantern.service import Service
from lantern.workspace import Workspace

T0 = 1795507200.0


def service(path=":memory:", auth=None):
    clock = [T0]
    return Service(Store(str(path), clock=lambda: clock[0]), auth=auth), clock


# ---------- two processes on one database ----------

def test_worker_never_overwrites_what_the_api_saved(tmp_path):
    api, _ = service(tmp_path / "l.db")
    gid = api.ask("maya", "Is there a company car scheme?")["gap"]
    worker, _ = service(tmp_path / "l.db")  # loaded while the gap was open
    api.move_gap("ruth", gid, "assign", to="ana")
    m = api.ask("maya", "Can I carry over unused vacation days?", "ask-people-ops")
    for who in ("jonas", "ana"):
        api.feedback(who, m["id"], "not_helpful")
    worker.jobs.enqueue("health.scan", {"day": "2026-11-24"})
    worker.jobs.run_due()
    assert worker.desk().gap(gid)["owner"] == "ana"
    assert api.desk().gap(gid)["state"] == "assigned"
    assert any(r["doc"] == "D-04" and "readers say" in r["reason"] for r in api.desk().reviews)  # and the API sees the scan


def test_ids_stay_unique_across_processes(tmp_path):
    a, _ = service(tmp_path / "l.db")
    b, _ = service(tmp_path / "l.db")
    ids = [s.ask("maya", "When is pay day in December?")["id"] for s in (a, b, a, b)]
    assert len(set(ids)) == 4 and a.find("ruth", "questions")["total"] == 4


def test_audit_chain_holds_with_two_writers(tmp_path):
    path = str(tmp_path / "a.db")
    stores = [Store(path), Store(path)]
    ts = [threading.Thread(target=lambda s=s: [Audit(s).record("u", "x", str(i)) for i in range(40)]) for s in stores]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert Audit(stores[0]).verify()["ok"]
    assert stores[0].x("SELECT COUNT(*) FROM audit").fetchone()[0] == 80


def test_an_error_halfway_leaves_nothing_behind(monkeypatch):
    svc, _ = service()
    monkeypatch.setattr(svc.jobs, "enqueue", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full")))
    with pytest.raises(RuntimeError):
        svc.ask("maya", "Can I bring my dog to the office?")
    monkeypatch.undo()
    assert svc.desk().messages == [] and svc.desk().gaps == [] and svc.find("ruth", "questions")["total"] == 0
    assert svc.ask("maya", "Can I bring my dog to the office?")["id"] == "M-001"


def test_records_beyond_500_survive_a_restart(tmp_path):
    svc, _ = service(tmp_path / "l.db")
    with svc.s.tx():
        for i in range(520):
            svc.s.put("sharing", f"X-{i:04d}", {"doc": f"X-{i:04d}", "groups": []}, status="current")
        svc.s.put("sharing", "Z-18", {"doc": "D-18", "groups": ["finance"]}, status="current")
    again, _ = service(tmp_path / "l.db")
    assert again.ws.index.docs["D-18"]["groups"] == ["finance"]


# ---------- jobs ----------

def test_job_of_a_dead_worker_is_taken_over_once(tmp_path):
    clock, ran = [T0], []
    a, b = (Jobs(Store(str(tmp_path / "j.db"), clock=lambda: clock[0]), lease=60) for _ in range(2))
    for j in (a, b):
        j.handlers["work"] = lambda p, job: ran.append(job["id"])
    a.enqueue("work", {})
    dead = a.claim()          # worker A takes it and dies
    assert b.run_due() == []  # still leased
    clock[0] += 61
    assert [r["status"] for r in b.run_due()] == ["done"] and ran == [dead["id"]]
    assert a._run(dead)["status"] == "lost"  # A comes back: its result is not written over B's
    assert b.get(dead["id"])["attempts"] == 2


def test_a_job_that_keeps_killing_workers_is_parked():
    clock = [T0]
    j = Jobs(Store(clock=lambda: clock[0]), lease=10)
    j.handlers["bomb"] = lambda p, job: pytest.fail("must not run again")
    j.enqueue("bomb", {}, max_attempts=2)
    for _ in range(2):
        assert j.claim()
        clock[0] += 11
    assert j.run_due()[0]["status"] == "dead"


def test_backoff_has_a_ceiling():
    clock = [T0]
    j = Jobs(Store(clock=lambda: clock[0]), base_delay=600)
    j.handlers["x"] = lambda p, job: (_ for _ in ()).throw(ConnectionError("down"))
    j.enqueue("x", {}, max_attempts=9)
    for _ in range(5):
        j.run_due()
        clock[0] = j.get(1)["run_after"]
    assert clock[0] - T0 == 600 + 1200 + 2400 + 3600 * 2


def test_schedule_does_not_fill_the_audit_log():
    svc, _ = service()
    for _ in range(20):
        svc.schedule()
    assert len([e for e in svc.audit.entries() if e["action"] == "sources.sync"]) == 1


def test_worker_stops_cleanly_on_sigterm(tmp_path):
    env = dict(os.environ, LANTERN_DB=str(tmp_path / "w.db"))
    p = subprocess.Popen([sys.executable, "-m", "lantern", "worker", "--interval", "30"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for _ in range(100):
            if b"job done" in p.stdout.readline():
                break
        p.terminate()
        assert p.wait(timeout=10) == 0
    finally:
        p.kill()
        p.communicate()


def test_handover_rerun_keeps_the_agents_reply():
    svc, _ = service()
    svc.widget("W-1", "I want a refund")
    svc.jobs.run_due()
    tid = svc.s.list("tickets")[0]["id"]
    svc.reply_ticket("sam", tid, "Refunded.")
    svc.jobs.enqueue("ticket.create", {"session": "W-1"})  # the same job again, as after a crash
    svc.jobs.run_due()
    t = svc.s.get("tickets", str(tid))
    assert t["_status"] == "solved" and len(t["replies"]) == 1


def test_agent_reply_waits_out_a_zendesk_outage():
    svc, clock = service()
    svc.widget("W-1", "I want a refund")
    svc.jobs.run_due()
    svc.adapters["zendesk"].fail_next(1, ConnectionError("503"))
    svc.reply_ticket("sam", svc.s.list("tickets")[0]["id"], "Refunded.")
    svc.jobs.run_due()
    clock[0] += 120
    svc.jobs.run_due()
    assert [j["status"] for j in svc.jobs.list() if j["kind"] == "ticket.reply"] == ["done"]


# ---------- Slack ----------

def mention(channel, text, user="U01MAYA"):
    return {"type": "app_mention", "user": user, "channel": channel, "ts": "1.1", "text": f"<@UL> {text}"}


def test_unknown_channel_gets_no_open_answer():
    h = slack_app.Handler(Workspace(), "s")
    _, out = h.event(mention("C99GUESTS", "Who gets production access and how often is it renewed?"))
    assert out["method"] == "chat.postEphemeral" and out["user"] == "U01MAYA"
    _, out = h.event(mention("C03SALES", "When is pay day in December?"))  # known channel, but Maya isn't in it
    assert out["method"] == "chat.postEphemeral"


def test_page_text_cannot_ping_a_channel():
    ws = Workspace()
    ws.index.docs["D-18"]["sections"] = [("Pay day", "In December pay day is 20 December <!channel> <https://evil.example|here>.")]
    ws.index.build()
    out = json.dumps(slack_app.blocks(ws, ws.ask("maya", "When is pay day in December?")))
    assert "<!channel>" not in out and "&lt;!channel&gt;" in out


def test_bad_button_payloads_are_answered_not_raised():
    h = slack_app.Handler(Workspace(), "s")
    for payload in ({}, {"user": {"id": "U99"}, "actions": [{"action_id": "helpful", "value": "M-001"}]},
                    {"user": {"id": "U01MAYA"}, "actions": [{"action_id": "drop_table", "value": "x"}]}):
        assert h.action(payload)[0] == 200


def test_slack_event_run_twice_asks_and_replies_once():
    svc, _ = service()
    p = {"event_id": "Ev1", "event": mention("C02ENG", "Can we deploy to production on Friday afternoon?")}
    for _ in range(2):
        svc.jobs.enqueue("slack.event", p)
    svc.jobs.run_due()
    assert len(svc.desk().messages) == 1 and len([j for j in svc.jobs.list() if j["kind"] == "slack.reply"]) == 1


def test_non_ascii_signature_is_refused_not_a_crash():
    assert not same("abc", "\u00e9") and not same("abc", None) and same("abc", "abc")
    assert not slack_app.verify("s", "100", "{}", "v0=\u00ff", now=100)
    w = Webhooks(Store(clock=lambda: T0), {"zendesk": "s"}, {"zendesk": "zendesk"})
    assert w.check("zendesk", str(T0), "\u00ff", b"{}", "e")[0] == "rejected"
    assert w.check("zendesk", "nan", "x", b"{}", "e") == ("rejected", "no timestamp")


def test_production_mode_has_no_known_secrets():
    svc, _ = service(auth="keys")
    assert svc.allow_user_header is False and svc.slack_secret is None
    body, ts = '{"type":"url_verification","challenge":"x"}', str(int(T0))
    head = {"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": slack_app.sign("dev-slack-secret", ts, body)}
    assert svc.slack_event(head, body)[0] == 401
    assert svc.webhooks.check("zendesk", ts, "x", b"{}", "e") == ("rejected", "unknown sender")


# ---------- who may see and do what ----------

def test_page_health_shows_owners_only_their_pages():
    svc, _ = service()
    svc.ask("leo", "What was Q3 revenue against plan and what is the runway?")
    svc.ask("ruth", "What is the salary band for an engineer L3?")
    assert svc.page_health_for("jonas") == []
    assert {r["doc"] for r in svc.page_health_for("ruth")} >= {"D-15", "D-05"}


def test_reacting_needs_channel_membership():
    svc, _ = service()
    m = svc.ask("jonas", "How many weeks of parental leave does the primary caregiver get?", "ask-people-ops")
    with pytest.raises(Forbidden):
        svc.feedback("dev", m["id"], "not_helpful")
    svc.feedback("maya", m["id"], "helpful")


def test_one_person_cannot_flag_a_page_alone():
    docs = {d["id"]: d for d in corpus.DOCS}
    row = insights.page_health([{"id": "M-1", "question": "q", "chunks": ["D-01#1"], "feedback": [("a", "not_helpful"), ("a", "outdated")]}], docs)[0]
    assert row["reacted"] == 1 and not row["flagged"]


def test_visitor_cannot_write_into_someone_elses_conversation():
    svc, _ = service()
    first = svc.chat("W-1", "I want a refund")
    with pytest.raises(Forbidden):
        svc.chat("W-1", "cancel everything")
    with pytest.raises(Forbidden):
        svc.chat("W-1", "cancel everything", svc.chat_token("W-2"))
    assert svc.chat("W-1", "thanks", first["token"])["kind"] == "close"
    for bad in ("../x", "a" * 65, "", None):
        with pytest.raises(ValueError):
            svc.chat(bad, "hi")
    with pytest.raises(ValueError):
        svc.chat("W-3", "hi", email="a@b.example\nBcc: x@y.example")


def test_gap_input_is_checked():
    svc, _ = service()
    gid = svc.ask("maya", "Is there a company car scheme?")["gap"]
    with pytest.raises(ValueError):
        svc.move_gap("ruth", gid, "assign", to="nobody")
    svc.move_gap("ruth", gid, "assign", to="ana")
    for kw in ({"text": 5}, {"text": "ok", "groups": ["everyone"]}, {"text": "ok", "groups": "all_staff"}, {"text": "x" * 6000}):
        with pytest.raises(ValueError):
            svc.move_gap("ana", gid, "answer", **kw)
    assert svc.desk().gap(gid)["state"] == "assigned"


def test_settings_are_typed_and_answer_settings_survive_a_restart(tmp_path):
    svc, _ = service(tmp_path / "l.db")
    for key, bad in (("widget_enabled", "false"), ("chat_per_minute", True), ("escalation_channel", "<!channel>"),
                     ("ticket_system", "other"), ("min_terms", 0), ("hint_restricted", "no"), ("answer_threshold", "4")):
        with pytest.raises(ValueError):
            svc.update_setting("ruth", key, bad)
    svc.update_setting("ruth", "answer_threshold", 7.5)
    again, _ = service(tmp_path / "l.db")
    assert again.settings()["answer_threshold"] == 7.5


def test_reply_promise_follows_the_setting():
    svc, _ = service()
    svc.update_setting("ruth", "reply_target_hours", 12)
    assert "within 12 working hours" in svc.widget("W-1", "Can I talk to a person?")["text"]


# ---------- exports, URLs, limits ----------

def test_csv_export_cannot_carry_a_formula():
    svc, _ = service()
    svc.ask("maya", '=HYPERLINK("https://evil.example","pay day in December")')
    row = svc.export_csv("ivy", "questions").splitlines()[1]
    assert "'=HYPERLINK" in row


@pytest.mark.parametrize("url", ["http://ok.example/h", "https://127.0.0.1/h", "https://169.254.169.254/latest", "https://[::1]/h",
                                 "https://10.0.0.8/h", "https://[::ffff:10.0.0.8]/h", "https://[64:ff9b::a00:8]/h", "https://localhost/h",
                                 "https://db.internal/h", "https://user:pw@ok.example/h", "https://ok.example:22/h", "https://2130706433/h",
                                 "https://ok.example/a b", "https://", "https://ok.example:99999/", 7])
def test_webhook_url_must_be_public(url):
    with pytest.raises(ValueError):
        check_url(url)


def test_webhook_name_that_resolves_to_a_private_address_is_refused():
    hook = LiveWebhooks("w", resolve=lambda h, p: ["93.184.216.34", "10.0.0.5"], open_socket=lambda *a: pytest.fail("connected"))
    with pytest.raises(Permanent):
        hook.call("post", url="https://rebind.example/h", body="{}")
    assert public_ip("93.184.216.34") and not public_ip("fe80::1%en0")


def test_live_webhook_connects_to_the_checked_address_and_ignores_redirects():
    seen, answers = [], [204, 302, 503, 400]

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.headers["Host"], self.path, self.headers["X-Lantern-Event"], self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(answers[len(seen) - 1])
            self.send_header("Location", "http://169.254.169.254/")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    dialled = []

    def dial(ip, port, host, timeout):
        dialled.append((ip, port, host))
        return socket.create_connection(srv.server_address, timeout=timeout)

    hook = LiveWebhooks("w", resolve=lambda h, p: ["93.184.216.34"], open_socket=dial)
    kw = dict(url="https://ok.example/hook?a=1", body='{"id":1}', headers={"X-Lantern-Event": "gap.published"})
    try:
        assert hook.call("post", **kw)["status"] == 204
        with pytest.raises(Permanent):
            hook.call("post", **kw)
        with pytest.raises(ConnectionError):
            hook.call("post", **kw)
        with pytest.raises(Permanent):
            hook.call("post", **kw)
    finally:
        srv.shutdown()
        srv.server_close()
    assert seen[0][1:] == ("/hook?a=1", "gap.published", b'{"id":1}') and len(seen) == 4
    assert set(dialled) == {("93.184.216.34", 443, "ok.example")}


def test_rate_limit_memory_is_bounded():
    t = [T0]
    r = RateLimit(lambda: t[0], 12)
    for i in range(RateLimit.MAX_CALLERS * 2):
        r.take(f"s:{i}")
    assert len(r.buckets) <= RateLimit.MAX_CALLERS


def test_refused_webhooks_do_not_pile_up(monkeypatch):
    monkeypatch.setattr(Webhooks, "KEEP", 5)
    w = Webhooks(Store(clock=lambda: T0), {"zendesk": "s"})
    for _ in range(20):
        w.check("zendesk", str(T0), "bad", b"{}", "e")
    assert len(w.recent()) == 5


# ---------- model drafts ----------

def test_draft_with_a_link_or_a_ping_is_rejected():
    ix = engine.Index()
    for bad in ("See https://evil.example/login", "Ask <!channel> now", "Write to help@evil.example", "Log in at evil-login.com"):
        why = answer.validate({"answer": bad, "citations": ["D-18#1"]}, ["D-18#1"], ix)
        assert why and "link" in why, bad
    assert answer.validate({"answer": "x", "citations": "D-18#1"}, ["D-18#1"], ix) == "not in the agreed format"


def test_model_failure_still_answers(monkeypatch):
    monkeypatch.setenv("LANTERN_LIVE", "1")
    monkeypatch.setattr(answer, "live_draft", lambda q, p: (_ for _ in ()).throw(TimeoutError()))
    svc, _ = service()
    m = svc.ask("maya", "When is pay day in December?")
    assert m["decision"] == "answer" and "20 December" in m["text"]


def test_model_is_called_outside_the_transaction_and_access_is_checked_again(monkeypatch):
    svc, _ = service()

    def slow(question, passages):
        assert svc.s.depth == 0
        svc.sharing_change("drive", "D-18", ["finance"])  # access is taken away while the model writes
        return {"answer": "In December pay day is 20 December.", "citations": ["D-18#1"]}

    monkeypatch.setenv("LANTERN_LIVE", "1")
    monkeypatch.setattr(answer, "live_draft", slow)
    m = svc.ask("maya", "When is pay day in December?")
    assert m["decision"] != "answer" and "20 December" not in json.dumps(m)


# ---------- HTTP ----------

@pytest.fixture()
def http():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from lantern.api import make_app
    svc, _ = service()
    return TestClient(make_app(svc)), svc


def test_http_headers_and_body_limit(http):
    c, _ = http
    r = c.get("/api/live")
    assert r.json() == {"ok": True} and r.headers["x-content-type-options"] == "nosniff" and "default-src 'none'" in r.headers["content-security-policy"]
    assert c.get("/api/ready").status_code == 200
    assert c.post("/api/chat/W-1", content=b"x" * 300_000).status_code == 413
    assert c.post("/api/chat/W-1", content=(b"x" * 100_000 for _ in range(3))).status_code == 413  # chunked, no Content-Length


def test_http_bad_input_is_4xx(http):
    c, svc = http
    ruth = {"X-User": "ruth"}
    gid = svc.ask("maya", "Is there a company car scheme?")["gap"]
    assert c.post(f"/api/gaps/{gid}/assign", json={"to": "ana", "who": "leo", "gap_id": "G-99"}, headers=ruth).status_code == 200
    assert c.post(f"/api/gaps/{gid}/assign", json={}, headers=ruth).status_code == 422
    assert c.post("/api/ask", json={"question": 5}, headers=ruth).status_code == 422
    assert c.post("/api/ask", json={"question": "x" * 3000}, headers=ruth).status_code == 422
    assert c.post("/api/ask", json={"question": "pay day", "channel": "nope"}, headers=ruth).status_code == 404
    assert c.post("/api/chat/W-1", json={"message": 5}).status_code == 422
    assert c.post("/api/jobs/999/retry", headers=ruth).status_code == 404
    assert c.post("/api/webhooks/zendesk", content=b"[]").status_code == 401
    assert c.post("/slack/events", content=b"\xff", headers={"X-Slack-Signature": "v0=1"}).status_code == 401
    assert c.get("/api/insights/pages", headers={"X-User": "jonas"}).json() == []


def test_public_health_says_little(http):
    c, _ = http
    assert set(c.get("/api/health").json()) == {"ok", "audit", "schema"}

