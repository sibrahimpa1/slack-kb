"""HTTP API over service.Service (FastAPI).

Who is calling: an API key (`X-API-Key`, for scripts and integrations) or, in development, the `X-User`
header that stands in for SSO. The served app accepts keys only unless LANTERN_AUTH=dev. Every caller is
rate-limited; the public website chat is limited per conversation and per client address. Slack and Zendesk
post to their own signed endpoints. Request bodies are capped and every response carries security headers.

    LANTERN_SERVICE=1 uvicorn lantern.api:app
"""
import json
import os

try:
    from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request
    from fastapi.responses import Response
except ImportError:  # the core and the offline demo run without FastAPI
    FastAPI = None

from .platform.auth import Forbidden
from .platform.store import SCHEMA_VERSION, Conflict
from .service import Service
from .workspace import Denied


MAX_BODY = 256 * 1024
HEADERS = [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"), (b"referrer-policy", b"no-referrer"),
           (b"cache-control", b"no-store")]
CSP = (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'")


class Shield:
    """ASGI middleware: reads at most MAX_BODY of a request before the app sees it (whatever Content-Length says)
    and adds the security headers. /docs loads its own scripts, so it goes without the CSP."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        extra = HEADERS + ([] if scope["path"] in ("/docs", "/redoc") else [CSP])

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                message = dict(message, headers=[*message.get("headers", []), *extra])
            await send(message)

        body, more = b"", True
        while more:
            m = await receive()
            if m["type"] == "http.disconnect":
                return
            body, more = body + m.get("body", b""), m.get("more_body", False)
            if len(body) > MAX_BODY:
                out = json.dumps({"detail": "The request is too large."}).encode()
                await send_with_headers({"type": "http.response.start", "status": 413, "headers": [(b"content-type", b"application/json")]})
                return await send({"type": "http.response.body", "body": out})
        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send_with_headers)


def make_app(svc=None):
    from .platform.logs import RECENT

    svc = svc or Service()
    app = FastAPI(title="Lantern knowledge and support assistant", version="4.0")
    app.add_middleware(Shield)
    chain = {"at": None, "ok": True}

    def retry_after(wait):
        return {"Retry-After": str(max(1, int(wait + 0.999)))}

    def client(request):
        return request.client.host if request.client else "anon"

    def guard(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except Conflict as e:
            raise HTTPException(409, str(e))
        except Forbidden as e:
            raise HTTPException(403, str(e))
        except Denied as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(422, str(e))
        except KeyError:
            raise HTTPException(404, "Not found.")

    def need(user, perm):
        guard(svc.roles.require, user, perm)

    def identity(x_api_key: str = Header(None), x_user: str = Header(None)):
        who = svc.keys.verify(x_api_key) if x_api_key else (x_user if svc.allow_user_header else None)
        if not who:
            raise HTTPException(401, "Send a valid X-API-Key." if x_api_key or not svc.allow_user_header else "Send X-API-Key or X-User.")
        wait = svc.limits.take(who)
        if wait:
            raise HTTPException(429, f"Too many requests; try again in {wait} s.", headers=retry_after(wait))
        return who

    @app.get("/api/live")
    def live():
        """The process is up. A failure here means restart it."""
        return {"ok": True}

    @app.get("/api/ready")
    def ready():
        """It can take traffic: the database answers and has every migration."""
        try:
            ok = svc.s.schema_version() == SCHEMA_VERSION
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            raise HTTPException(503, "Not ready.")
        return {"ok": True}

    @app.get("/api/health")
    def health():
        """Public, so it says little. The audit chain is checked at most once a minute: the check reads every entry."""
        now = svc.s.clock()
        if chain["at"] is None or now - chain["at"] > 60:
            chain.update(at=now, ok=svc.audit.verify()["ok"])
        return {"ok": chain["ok"], "audit": {"ok": chain["ok"]}, "schema": svc.s.schema_version()}

    # ---------- staff ----------
    @app.post("/api/ask")
    def ask(body: dict = Body(...), who: str = Depends(identity)):
        m = guard(svc.ask, who, body.get("question", ""), body.get("channel"))
        return {k: m.get(k) for k in ("id", "decision", "visibility", "text", "chunks", "owner", "gap", "confidence", "why", "conflict")}

    @app.post("/api/messages/{message_id}/feedback")
    def feedback(message_id: str, kind: str = Body(..., embed=True), who: str = Depends(identity)):
        return guard(svc.feedback, who, message_id, kind)

    @app.get("/api/questions")
    def questions(q: str = None, decision: str = None, asker: str = None, channel: str = None, limit: int = 50, offset: int = 0,
                  who: str = Depends(identity)):
        return guard(svc.find, who, "questions", q=q, limit=limit, offset=max(0, offset), decision=decision, asker=asker, channel=channel)

    @app.get("/api/gaps")
    def gaps(q: str = None, state: str = None, owner: str = None, kind: str = None, limit: int = 50, offset: int = 0,
             who: str = Depends(identity)):
        return guard(svc.find, who, "gaps", q=q, limit=limit, offset=max(0, offset), state=state, owner=owner, kind=kind)

    @app.get("/api/gaps/{gap_id}/experts")
    def experts(gap_id: str, who: str = Depends(identity)):
        return guard(svc.experts, who, gap_id)

    @app.get("/api/gaps/{gap_id}/draft")
    def gap_draft(gap_id: str, who: str = Depends(identity)):
        return guard(svc.draft, who, gap_id)

    @app.post("/api/gaps/{gap_id}/thread")
    def gap_thread(gap_id: str, body: dict = Body(...), who: str = Depends(identity)):
        return guard(svc.thread_reply, who, gap_id, body.get("text", ""))

    @app.post("/api/gaps/{gap_id}/check")
    def gap_check(gap_id: str, body: dict = Body({}), who: str = Depends(identity)):
        return guard(svc.check, who, gap_id, body.get("text"), body.get("groups"))

    @app.get("/api/conflicts")
    def conflicts(who: str = Depends(identity)):
        return guard(svc.conflicts, who)

    @app.post("/api/conflicts/{conflict_id}/settle")
    def settle(conflict_id: str, keep: str = Body(..., embed=True), who: str = Depends(identity)):
        return guard(svc.settle, who, conflict_id, keep)

    @app.delete("/api/conflicts/{conflict_id}/settle")
    def reopen(conflict_id: str, who: str = Depends(identity)):
        guard(svc.reopen, who, conflict_id)
        return {"reopened": conflict_id}

    @app.get("/api/corrections")
    def corrections(who: str = Depends(identity)):
        return guard(svc.corrections, who)

    @app.post("/api/corrections/{cause}/send")
    def send_correction(cause: str, who: str = Depends(identity)):
        return guard(svc.correct, who, cause)

    @app.get("/api/access/held")
    def held(who: str = Depends(identity)):
        return guard(svc.held, who)

    @app.post("/api/access/trace")
    def trace(body: dict = Body(...), who: str = Depends(identity)):
        return guard(svc.trace, who, body.get("person"), body.get("question"), body.get("channel"))

    @app.get("/api/access/{doc_id}")
    def explain(doc_id: str, person: str = None, channel: str = None, who: str = Depends(identity)):
        return guard(svc.explain, who, doc_id, person, channel)

    @app.post("/api/access/{doc_id}/impact")
    def impact(doc_id: str, groups: list = Body(..., embed=True), who: str = Depends(identity)):
        return guard(svc.impact, who, doc_id, groups)

    @app.post("/api/access/{doc_id}/decide")
    def decide_sharing(doc_id: str, allow: bool = Body(..., embed=True), who: str = Depends(identity)):
        return guard(svc.decide_sharing, who, doc_id, allow)

    @app.post("/api/gaps/{gap_id}/{action}")
    def gap(gap_id: str, action: str, body: dict = Body({}), who: str = Depends(identity), if_match: int = Header(None)):
        if action not in ("assign", "answer", "publish", "retract", "dismiss", "reopen"):
            raise HTTPException(404, "No such action.")
        kw = {k: body[k] for k in ("to", "text", "groups", "reason", "override") if k in body}
        return guard(svc.move_gap, who, gap_id, action, expect_version=if_match, **kw)

    @app.get("/api/reviews")
    def reviews(state: str = None, owner: str = None, limit: int = 50, offset: int = 0, who: str = Depends(identity)):
        return guard(svc.find, who, "reviews", limit=limit, offset=max(0, offset), state=state, owner=owner)

    @app.post("/api/reviews/{review_id}/done")
    def review_done(review_id: str, note: str = Body("", embed=True), still_correct: bool = Body(False, embed=True), who: str = Depends(identity)):
        return guard(svc.close_review, who, review_id, note, still_correct)

    @app.get("/api/insights/pages")
    def pages(who: str = Depends(identity)):
        return guard(svc.page_health_for, who)

    @app.get("/api/digest/{owner}")
    def digest(owner: str, who: str = Depends(identity)):
        return guard(svc.digest_preview, who, owner) or {"owner": owner, "text": None}

    @app.post("/api/digest/run")
    def digest_run(who: str = Depends(identity)):
        return guard(svc.run_digest, who)

    # ---------- customers (public) ----------
    @app.post("/api/chat/{session_id}")
    def chat(session_id: str, request: Request, body: dict = Body(...), x_chat_token: str = Header(None)):
        wait = svc.chat_allowed(session_id[:64], client(request))
        if wait:
            raise HTTPException(429, "You're sending messages very fast; try again in a moment.", headers=retry_after(wait))
        message = body.get("message", "")
        if isinstance(message, str) and len(message) > 2000:
            raise HTTPException(413, "Please keep a message under 2,000 characters.")
        r = guard(svc.chat, session_id, message, x_chat_token, body.get("page", "/"), body.get("email"))
        return {k: r.get(k) for k in ("kind", "text", "article", "title", "priority", "token")}

    @app.get("/api/tickets")
    def tickets(q: str = None, status: str = None, priority: str = None, limit: int = 50, offset: int = 0, who: str = Depends(identity)):
        return guard(svc.find, who, "tickets", q=q, limit=limit, offset=max(0, offset), status=status, priority=priority)

    @app.post("/api/tickets/{ticket_id}/reply")
    def reply(ticket_id: int, body: dict = Body(...), who: str = Depends(identity)):
        return guard(svc.reply_ticket, who, ticket_id, body.get("text", ""))

    # ---------- signed incoming webhooks ----------
    async def raw(request: Request):
        return await request.body()

    @app.post("/slack/events")
    def slack_events(request: Request, body: bytes = Depends(raw)):
        status, out = guard(svc.slack_event, {"X-Slack-Request-Timestamp": request.headers.get("x-slack-request-timestamp"),
                                              "X-Slack-Signature": request.headers.get("x-slack-signature"),
                                              "Content-Type": request.headers.get("content-type", "")}, body.decode("utf-8", "replace"))
        if status == 401:
            raise HTTPException(401, "bad signature")
        return out or {"ok": True}

    @app.post("/api/webhooks/zendesk")
    def zendesk(body: bytes = Depends(raw), x_zendesk_webhook_signature: str = Header(None),
                x_zendesk_webhook_signature_timestamp: str = Header(None)):
        r = svc.zendesk_event(x_zendesk_webhook_signature_timestamp, x_zendesk_webhook_signature, body)
        if r["outcome"] == "rejected":
            raise HTTPException(401, r["reason"])
        return r

    @app.get("/api/webhooks/events")
    def webhook_log(who: str = Depends(identity)):
        need(who, "audit.read")
        return svc.webhooks.recent()

    # ---------- outgoing webhooks and keys ----------
    @app.get("/api/subscriptions")
    def subs(who: str = Depends(identity)):
        need(who, "webhooks.manage")
        return svc.subscriptions()

    @app.post("/api/subscriptions")
    def subscribe(url: str = Body(...), events: list = Body(...), who: str = Depends(identity)):
        return guard(svc.subscribe, who, url, events)

    @app.delete("/api/subscriptions/{sub_id}")
    def unsubscribe(sub_id: int, who: str = Depends(identity)):
        guard(svc.unsubscribe, who, sub_id)
        return {"removed": sub_id}

    @app.get("/api/keys")
    def keys(who: str = Depends(identity)):
        need(who, "keys.manage")
        return svc.keys.list()

    @app.post("/api/keys")
    def new_key(user: str = Body(...), label: str = Body(...), who: str = Depends(identity)):
        return guard(svc.create_key, who, user, label)

    @app.delete("/api/keys/{key_id}")
    def revoke_key(key_id: int, who: str = Depends(identity)):
        guard(svc.revoke_key, who, key_id)
        return {"revoked": key_id}

    # ---------- admin ----------
    @app.post("/api/sources/sync")
    def sync(who: str = Depends(identity)):
        return guard(svc.sync_all, who)

    @app.get("/api/jobs")
    def jobs(status: str = None, who: str = Depends(identity)):
        need(who, "audit.read")
        return {"counts": svc.jobs.counts(), "jobs": svc.jobs.list(status)}

    @app.post("/api/jobs/run")
    def run_jobs(who: str = Depends(identity)):
        need(who, "jobs.manage")
        return svc.jobs.run_due()

    @app.post("/api/jobs/{job_id}/{what}")
    def job_action(job_id: int, what: str, who: str = Depends(identity)):
        need(who, "jobs.manage")
        if what not in ("retry", "drop"):
            raise HTTPException(404, "retry or drop")
        if svc.jobs.get(job_id) is None:
            raise HTTPException(404, "No such job.")
        if not getattr(svc.jobs, what)(job_id, who):
            raise HTTPException(409, "The job's status doesn't allow that.")
        return svc.jobs.get(job_id)

    @app.get("/api/audit")
    def audit(target: str = None, limit: int = 50, offset: int = 0, who: str = Depends(identity)):
        need(who, "audit.read")
        entries = svc.audit.entries(target, limit=100000)
        return {"verify": svc.audit.verify(), "total": len(entries), "entries": entries[max(0, offset):max(0, offset) + min(max(1, limit), 200)]}

    @app.get("/api/export/{what}.csv")
    def export(what: str, state: str = None, status: str = None, decision: str = None, who: str = Depends(identity)):
        filters = {k: v for k, v in (("state", state), ("status", status), ("decision", decision)) if v}
        body = guard(svc.export_csv, who, what, **filters)
        return Response(body, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="lantern-{what}.csv"'})

    @app.get("/api/settings")
    def settings(who: str = Depends(identity)):
        need(who, "question.ask")
        return svc.settings()

    @app.put("/api/settings/{key}")
    def set_setting(key: str, value=Body(..., embed=True), who: str = Depends(identity)):
        guard(svc.update_setting, who, key, value)
        return {key: svc.settings()[key]}

    @app.get("/api/integrations")
    def integrations(who: str = Depends(identity)):
        need(who, "audit.read")
        return svc.integrations()

    @app.get("/api/logs")
    def logs(who: str = Depends(identity)):
        need(who, "jobs.manage")
        return list(RECENT)[-200:]

    app.state.service = svc
    return app


def _service():
    import sys

    from .platform import logs
    from .platform.store import Store

    logs.setup(stream=sys.stdout)
    svc = Service(Store(os.environ.get("LANTERN_DB", "var/lantern.db")), auth=os.environ.get("LANTERN_AUTH") or "keys")
    svc.schedule()
    svc.jobs.run_due()
    return make_app(svc)


app = _service() if FastAPI and os.environ.get("LANTERN_SERVICE") == "1" else None
