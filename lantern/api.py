"""HTTP API over service.Service (FastAPI). X-User stands in for SSO: map your identity provider's
user to a role. The website chat endpoint is public and keyed by the conversation id.

    LANTERN_SERVICE=1 uvicorn lantern.api:app
"""
import os

try:
    from fastapi import Body, FastAPI, Header, HTTPException
except ImportError:  # the core and the offline demo run without FastAPI
    FastAPI = None

from .platform.auth import Forbidden
from .service import Service
from .workspace import Denied


def make_app(svc=None):
    from .platform.logs import RECENT

    svc = svc or Service()
    app = FastAPI(title="Lantern knowledge and support assistant", version="2.0")

    def guard(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except Forbidden as e:
            raise HTTPException(403, str(e))
        except Denied as e:
            raise HTTPException(409, str(e))
        except KeyError:
            raise HTTPException(404, "Not found.")

    def need(user, perm):
        guard(svc.roles.require, user, perm)

    @app.get("/api/health")
    def health():
        return {"ok": True, "jobs": svc.jobs.counts(), "audit": svc.audit.verify()}

    @app.post("/api/ask")
    def ask(body: dict = Body(...), x_user: str = Header(...)):
        m = guard(svc.ask, x_user, body.get("question", ""), body.get("channel"))
        return {k: m.get(k) for k in ("id", "decision", "visibility", "text", "chunks", "owner")}

    @app.post("/api/chat/{session_id}")
    def chat(session_id: str, body: dict = Body(...)):
        r = guard(svc.widget, session_id, body.get("message", ""), body.get("page", "/"), body.get("email"))
        return {k: r.get(k) for k in ("kind", "text", "article", "title", "priority")}

    @app.get("/api/tickets")
    def tickets(x_user: str = Header(...)):
        need(x_user, "ticket.read")
        return svc.snapshot()["tickets"]

    @app.post("/api/tickets/{ticket_id}/reply")
    def reply(ticket_id: int, body: dict = Body(...), x_user: str = Header(...)):
        return guard(svc.reply_ticket, x_user, ticket_id, body.get("text", ""))

    @app.get("/api/gaps")
    def gaps(x_user: str = Header(...)):
        need(x_user, "gap.manage")
        return svc.ws.gaps

    @app.post("/api/gaps/{gap_id}/{action}")
    def gap(gap_id: str, action: str, body: dict = Body({}), x_user: str = Header(...)):
        need(x_user, "question.ask")
        return guard(svc.move_gap, x_user, gap_id, action, **body)

    @app.post("/api/sources/sync")
    def sync(x_user: str = Header(...)):
        return guard(svc.sync_all, x_user)

    @app.get("/api/jobs")
    def jobs(status: str = None, x_user: str = Header(...)):
        need(x_user, "audit.read")
        return {"counts": svc.jobs.counts(), "jobs": svc.jobs.list(status)}

    @app.post("/api/jobs/run")
    def run_jobs(x_user: str = Header(...)):
        need(x_user, "jobs.manage")
        return svc.jobs.run_due()

    @app.post("/api/jobs/{job_id}/{what}")
    def job_action(job_id: int, what: str, x_user: str = Header(...)):
        need(x_user, "jobs.manage")
        if what not in ("retry", "drop"):
            raise HTTPException(404, "retry or drop")
        getattr(svc.jobs, what)(job_id, x_user)
        return svc.jobs.get(job_id)

    @app.get("/api/audit")
    def audit(target: str = None, x_user: str = Header(...)):
        need(x_user, "audit.read")
        return {"verify": svc.audit.verify(), "entries": svc.audit.entries(target)}

    @app.get("/api/settings")
    def settings(x_user: str = Header(...)):
        need(x_user, "question.ask")
        return svc.snapshot()["settings"]

    @app.put("/api/settings/{key}")
    def set_setting(key: str, value=Body(..., embed=True), x_user: str = Header(...)):
        guard(svc.update_setting, x_user, key, value)
        return {key: svc.s.setting(key)}

    @app.get("/api/integrations")
    def integrations(x_user: str = Header(...)):
        need(x_user, "audit.read")
        return svc.integrations()

    @app.get("/api/logs")
    def logs(x_user: str = Header(...)):
        need(x_user, "jobs.manage")
        return list(RECENT)[-200:]

    app.state.service = svc
    return app


def _service():
    import sys

    from .platform import logs
    from .platform.store import Store

    logs.setup(stream=sys.stdout)
    svc = Service(Store(os.environ.get("LANTERN_DB", "var/lantern.db")))
    svc.sync_all()
    svc.jobs.run_due()
    return make_app(svc)


app = _service() if FastAPI and os.environ.get("LANTERN_SERVICE") == "1" else None
