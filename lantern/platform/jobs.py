"""Background jobs. Enqueue with an idempotency key and the same work is never queued twice.
A worker runs due jobs; a failure is retried with exponential backoff until max_attempts, then it
is parked as dead for a person to retry or drop from the admin view. Errors that can't succeed
on retry (bad input, permission) raise Permanent and go straight to dead.

A running job holds a lease. When a worker dies in the middle, the lease runs out and another worker
takes the job, so work runs at least once; effects are made idempotent by their own keys. A worker that
lost its lease can't write a result over the one that took over."""
import json
import logging
import secrets
import traceback

log = logging.getLogger("jobs")


class Permanent(Exception):
    """Retrying won't help."""


class Jobs:
    MAX_DELAY = 3600.0

    def __init__(self, store, audit=None, base_delay=30.0, lease=300.0):
        self.s, self.audit, self.base_delay, self.lease, self.handlers = store, audit, base_delay, lease, {}

    def handler(self, kind):
        def wrap(fn):
            self.handlers[kind] = fn
            return fn
        return wrap

    def enqueue(self, kind, payload, key=None, max_attempts=4, delay=0.0):
        now = self.s.clock()
        with self.s.tx():
            if key:
                row = self.s.x("SELECT id, status FROM jobs WHERE idempotency_key=?", (key,)).fetchone()
                if row:
                    return {"id": row["id"], "status": row["status"], "duplicate": True}
            cur = self.s.x("INSERT INTO jobs (kind, payload, idempotency_key, status, max_attempts, run_after, created_at) VALUES (?,?,?,?,?,?,?)",
                           (kind, json.dumps(payload), key, "queued", max_attempts, now + delay, now))
            return {"id": cur.lastrowid, "status": "queued", "duplicate": False}

    def get(self, job_id):
        r = self.s.x("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return None if r is None else self._row(r)

    def _row(self, r):
        d = dict(r)
        d["payload"] = json.loads(d["payload"])
        d["result"] = json.loads(d["result"]) if d["result"] else None
        return d

    def list(self, status=None, limit=200):
        q, a = "SELECT * FROM jobs", []
        if status:
            q, a = q + " WHERE status=?", [status]
        return [self._row(r) for r in self.s.x(q + " ORDER BY id DESC LIMIT ?", a + [limit]).fetchall()]

    def counts(self):
        return {r[0]: r[1] for r in self.s.x("SELECT status, COUNT(*) FROM jobs GROUP BY status")}

    def claim(self):
        """Take the next due job, or one whose worker stopped before finishing it. None when nothing is due."""
        with self.s.tx():
            now = self.s.clock()
            r = self.s.x("""SELECT j.*, l.until FROM jobs j LEFT JOIN job_leases l ON l.job_id=j.id
                            WHERE (j.status IN ('queued','retry') AND j.run_after<=?)
                               OR (j.status='running' AND COALESCE(l.until, 0)<=?)
                            ORDER BY j.run_after, j.id LIMIT 1""", (now, now)).fetchone()
            if not r:
                return None
            token = secrets.token_hex(8)
            self.s.x("UPDATE jobs SET status='running', attempts=attempts+1 WHERE id=?", (r["id"],))
            self.s.x("INSERT INTO job_leases VALUES (?,?,?) ON CONFLICT(job_id) DO UPDATE SET token=excluded.token, until=excluded.until",
                     (r["id"], token, now + self.lease))
            job = self._row(r)
            job["attempts"] += 1
            job["token"], job["abandoned"] = token, r["status"] == "running"
            return job

    def _finish(self, job, sql, args):
        """Write the outcome only while this worker still holds the lease."""
        with self.s.tx():
            held = self.s.x("SELECT 1 FROM job_leases WHERE job_id=? AND token=?", (job["id"], job["token"])).fetchone()
            if held:
                self.s.x(sql, args)
                self.s.x("DELETE FROM job_leases WHERE job_id=?", (job["id"],))
            return bool(held)

    def run_due(self, limit=100, stop=None):
        """Run every job that is due now. Returns what happened, for logs and tests. stop() ends the pass between jobs."""
        done = []
        for _ in range(limit):
            if stop and stop():
                break
            job = self.claim()
            if job is None:
                break
            done.append(self._run(job))
        return done

    def _run(self, job):
        fn = self.handlers.get(job["kind"])
        try:
            if fn is None:
                raise Permanent(f"no handler for {job['kind']}")
            if job["abandoned"] and job["attempts"] > job["max_attempts"]:
                raise Permanent("the worker stopped during the last attempt")
            result = fn(job["payload"], job)
            if not self._finish(job, "UPDATE jobs SET status='done', result=?, last_error=NULL, finished_at=? WHERE id=?",
                                (json.dumps(result), self.s.clock(), job["id"])):
                return {"id": job["id"], "status": "lost"}
            log.info("job done", extra={"ctx": {"job": job["id"], "kind": job["kind"], "attempt": job["attempts"]}})
            return {"id": job["id"], "status": "done"}
        except Exception as e:  # noqa: BLE001 - every failure is recorded on the job
            permanent = isinstance(e, Permanent) or job["attempts"] >= job["max_attempts"]
            status = "dead" if permanent else "retry"
            delay = min(self.MAX_DELAY, self.base_delay * (2 ** (job["attempts"] - 1)))
            if not self._finish(job, "UPDATE jobs SET status=?, last_error=?, run_after=? WHERE id=?",
                                (status, f"{type(e).__name__}: {e}", self.s.clock() + delay, job["id"])):
                return {"id": job["id"], "status": "lost"}
            log.warning("job failed", extra={"ctx": {"job": job["id"], "kind": job["kind"], "attempt": job["attempts"], "status": status, "error": str(e)}})
            if status == "dead" and self.audit:
                self.audit.record("system", "job.dead", f"job:{job['id']}", {"kind": job["kind"], "error": str(e)})
            if not isinstance(e, (Permanent, ConnectionError, TimeoutError, RuntimeError, ValueError, KeyError)):
                log.debug(traceback.format_exc())
            return {"id": job["id"], "status": status, "error": str(e)}

    def retry(self, job_id, actor="system"):
        return self._move(job_id, actor, "retry", "UPDATE jobs SET status='queued', run_after=?, attempts=0 WHERE id=? AND status='dead'")

    def drop(self, job_id, actor="system"):
        return self._move(job_id, actor, "drop", "UPDATE jobs SET status='dropped', finished_at=? WHERE id=? AND status IN ('dead','queued','retry')")

    def _move(self, job_id, actor, what, sql):
        """True when the job was in a state that allows it; only then is it audited."""
        with self.s.tx():
            moved = self.s.x(sql, (self.s.clock(), job_id)).rowcount == 1
            if moved and self.audit:
                self.audit.record(actor, f"job.{what}", f"job:{job_id}")
            return moved
