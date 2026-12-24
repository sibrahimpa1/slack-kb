"""Round 3: what customers write after the handover, withdrawn answers, repeated clicks and Slack edge cases."""
import json
from urllib.parse import quote

import pytest

from lantern import support
from lantern.platform.store import Store
from lantern.service import Service
from lantern.slack_app import sign
from lantern.workspace import Denied

CAR = "Is there a company car scheme?"


@pytest.fixture
def svc():
    clock = [1795507200.0]
    s = Service(Store(":memory:", clock=lambda: clock[0]))
    s.tick = lambda n: clock.__setitem__(0, clock[0] + n)
    return s


def publish(svc, text="No company cars; book rentals through the travel desk."):
    gid = svc.ask("maya", CAR)["gap"]
    svc.move_gap("ruth", gid, "answer", text=text, groups=["all_staff"])
    svc.move_gap("ruth", gid, "publish")
    return gid


def slack(svc, data, form=False):
    body = "payload=" + quote(json.dumps(data)) if form else json.dumps(data)
    ts = str(int(svc.s.clock()))
    return svc.slack_event({"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": sign(svc.slack_secret, ts, body),
                            "Content-Type": "application/x-www-form-urlencoded" if form else "application/json"}, body)


def drain(svc):
    for _ in range(8):
        svc.jobs.run_due()
        svc.tick(4000)


def calls(svc, adapter, op=None):
    return [c for c in svc.adapters[adapter].calls if op is None or c["op"] == op]


# ---------- customers after the handover ----------

def test_what_a_customer_adds_reaches_the_ticket(svc):
    first = svc.chat("w1", "Where is my shipment FH-1?")
    svc.jobs.run_due()
    svc.chat("w1", "It was the blue crate, mail me at jo@shop.example", first["token"])
    svc.jobs.run_due()
    t = svc.s.list("tickets")[0]
    assert [x["text"] for x in t["transcript"] if x["who"] == "customer"][-1] == "It was the blue crate, mail me at [email]"
    assert [c["text"] for c in calls(svc, "zendesk", "comment")] == ["It was the blue crate, mail me at [email]"]


def test_a_solved_ticket_opens_again_when_the_customer_writes(svc):
    first = svc.chat("w1", "Where is my shipment FH-1?")
    svc.jobs.run_due()
    tid = svc.s.list("tickets")[0]["id"]
    svc.reply_ticket("sam", tid, "It arrives today.")
    svc.chat("w1", "It never came", first["token"])
    t = svc.s.get("tickets", str(tid))
    assert t["_status"] == "open" and len(t["replies"]) == 1
    svc.reply_ticket("sam", tid, "Sorry, a new crate is on its way.")  # and can be answered again


def test_a_message_sent_while_the_ticket_is_being_created_is_not_lost(svc):
    first = svc.chat("w1", "Where is my shipment FH-1?")
    zendesk = svc.adapters["zendesk"]
    create = zendesk.call

    def slow(op, **kw):
        out = create(op, **kw)
        if op == "create":
            svc.chat("w1", "It was the blue crate", first["token"])
        return out
    zendesk.call = slow
    drain(svc)
    assert svc.s.list("tickets")[0]["transcript"][-2]["text"] == "It was the blue crate"
    assert [c["text"] for c in calls(svc, "zendesk", "comment")] == ["It was the blue crate"]


def test_a_refund_asked_for_later_makes_the_ticket_urgent(svc):
    first = svc.chat("w1", "Do you offer an on-premise installation?")
    svc.jobs.run_due()
    assert svc.s.list("tickets")[0]["priority"] == "low"
    assert svc.chat("w1", "We were charged twice, I want a refund", first["token"])["priority"] == "high"
    svc.jobs.run_due()
    assert svc.s.list("tickets")[0]["priority"] == "high"
    assert any("Urgent ticket" in c["text"] for c in calls(svc, "slack", "post"))


def test_asking_for_a_person_does_not_hide_a_refund():
    r = support.reply(support.index(), "I want a refund, let me speak to a person")
    assert r["priority"] == "high"


def test_someone_in_a_question_is_not_a_request_for_a_person():
    r = support.reply(support.index(), "Does the driver app work offline for someone without signal?")
    assert r.get("article") == "H-08"
    assert support.reply(support.index(), "Can I talk to someone?")["reason"] == "asked for a person"
    assert support.reply(support.index(), "I need someone to help me")["reason"] == "asked for a person"


@pytest.mark.parametrize("text", ["Exports from 2026-01-01 to 2026-12-31?", "routes 2026-01-01 2026-02-02", "the 2025-2026 report"])
def test_dates_are_not_phone_or_card_numbers(text):
    assert support.redact(text) == (text, [])


@pytest.mark.parametrize("text,clean", [
    ("call +49 151 23456789", "call [phone]"), ("card 4242 4242 4242 4242 on 2026-01-01", "card [card number] on 2026-01-01"),
    ("jo2026-01-01@shop.example", "[email]"), ("call 555 010 2030", "call [phone]")])
def test_numbers_that_identify_people_still_go(text, clean):
    assert support.redact(text)[0] == clean


def test_one_reply_per_open_ticket(svc):
    svc.chat("w1", "Where is my shipment FH-1?")
    svc.jobs.run_due()
    tid = svc.s.list("tickets")[0]["id"]
    svc.reply_ticket("sam", tid, "It arrives today.")
    with pytest.raises(Denied):
        svc.reply_ticket("ruth", tid, "It arrives today.")
    svc.jobs.run_due()
    assert len(calls(svc, "zendesk", "reply")) == 1


# ---------- withdrawn and corrected answers ----------

def test_a_reaction_to_a_withdrawn_answer_is_kept(svc):
    gid = publish(svc)
    m = svc.ask("leo", CAR)
    svc.move_gap("ruth", gid, "retract")
    assert svc.feedback("leo", m["id"], "outdated")["feedback"] == [("leo", "outdated")]


def test_withdrawing_an_answer_closes_its_review(svc):
    gid = publish(svc)
    svc.feedback("leo", svc.ask("leo", CAR)["id"], "outdated")
    svc.move_gap("ruth", gid, "retract")
    assert [r for r in svc.ws.reviews if r["doc"].startswith("FAQ") and r["state"] == "open"] == []


def test_subscribers_hear_of_the_corrected_answer(svc):
    svc.subscribe("ruth", "https://hooks.fernhill.example/x", ["gap.published"])
    gid = publish(svc)
    svc.move_gap("ruth", gid, "retract")
    svc.move_gap("ruth", gid, "publish")
    svc.jobs.run_due()
    ids = [json.loads(c["body"])["id"] for c in calls(svc, "webhooks")]
    assert ids[0] == f"gap.published:{gid}" and len(set(ids)) == 2


def test_a_draft_can_be_corrected_before_it_is_published(svc):
    gid = svc.ask("maya", CAR)["gap"]
    svc.move_gap("ruth", gid, "answer", text="No company carz.", groups=["all_staff"])
    svc.move_gap("ruth", gid, "answer", text="No company cars.", groups=["all_staff"])
    assert svc.ws.gap(gid)["answer"] == "No company cars."


def test_an_old_override_is_not_recorded_on_a_clean_answer(svc):
    gid = svc.ask("maya", CAR)["gap"]
    svc.move_gap("ruth", gid, "answer", text="Ask reception.", groups=["people_ops"])
    svc.ws.gap(gid)["override"] = {"by": "ruth", "reason": "agreed", "found": ["takes over"]}
    svc.move_gap("ruth", gid, "publish")
    assert "override" not in svc.ws.gap(gid)
    assert "override" not in svc.audit.entries(limit=1)[0]["detail"]


# ---------- people hear what they were told they would ----------

def test_a_question_handed_back_reaches_its_owner_again(svc):
    gid = svc.ask("maya", CAR)["gap"]
    for to in ("ana", "jonas", "ana", "ana"):  # the last one is a double click
        svc.move_gap("ruth", gid, "assign", to=to)
    drain_users = [c["user"] for c in (svc.jobs.run_due(), calls(svc, "slack", "dm"))[1]]
    assert drain_users[1:] == ["ana", "jonas", "ana"]


def test_not_helpful_reaches_the_owner(svc):
    m = svc.ask("maya", "What is the limit on a standard company card?")
    svc.feedback("maya", m["id"], "not_helpful")
    svc.jobs.run_due()
    assert [c["user"] for c in calls(svc, "slack", "dm")] == ["ana"]
    assert svc.ws.gaps[-1]["due"]


def mention(text, id="E1"):
    return {"type": "event_callback", "event_id": id, "event": {"type": "app_mention", "user": "U01MAYA", "channel": "C02ENG",
                                                                "ts": "1.1", "text": "<@U0LANTERN> " + text}}


@pytest.mark.parametrize("text", ["", "why " * 4000])
def test_slack_always_gets_a_reply(svc, text):
    slack(svc, mention(text))
    drain(svc)
    assert len(calls(svc, "slack", "chat.postEphemeral")) == 1
    assert "dead" not in svc.jobs.counts()


def test_a_button_on_an_answer_that_is_not_theirs(svc):
    m = svc.ask("ana", "What is the limit on a standard company card?")
    for mid in (m["id"], "M-999"):
        status, out = slack(svc, {"user": {"id": "U01MAYA"}, "actions": [{"action_id": "helpful", "value": mid}]}, form=True)
        assert (status, out["text"]) == (200, "I can't record that.")


def test_text_that_is_not_kept_is_gone_at_once(svc):
    svc.update_setting("ruth", "store_question_text", False)
    m = svc.ask("maya", "What is the limit on a standard company card?")
    assert m["question"].startswith("What is the limit")
    assert svc.desk().messages[-1]["question"] == "(not stored)"
