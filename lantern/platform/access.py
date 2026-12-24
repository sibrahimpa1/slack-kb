"""Machine access: API keys, rate limits and signed webhooks.

API keys are shown once, stored as a SHA-256 hash and can be revoked; each key acts as one user, so the
same role checks apply to a script as to a person. Rate limits are a token bucket per caller. Webhooks
are signed with HMAC-SHA256 (each sender with its own secret and scheme), must be fresh (5 minutes) and
are accepted once per event id, so a replayed or forged push does nothing. Outgoing webhooks are signed
the same way, so a client's endpoint can check them."""
import base64
import hashlib
import hmac
import math
import secrets
import threading


def same(expected, given):
    """Constant-time comparison that also copes with a missing or non-ASCII header."""
    return hmac.compare_digest(expected.encode(), str(given or "").encode("utf-8", "replace"))


def _h(key):
    return hashlib.sha256(key.encode()).hexdigest()


class ApiKeys:
    def __init__(self, store, roles, token=None):
        self.s, self.roles = store, roles
        self.token = token or secrets.token_urlsafe  # the recorded demo passes a seeded one

    def create(self, user_id, label, created_by):
        self.roles.user(user_id)  # unknown users can't get keys
        key = "lk_" + self.token(24)
        cur = self.s.x("INSERT INTO api_keys (prefix, hash, user_id, label, created_by, created_at) VALUES (?,?,?,?,?,?)",
                       (key[:7], _h(key), user_id, label, created_by, self.s.clock()))
        return {"id": cur.lastrowid, "key": key, "user": user_id, "label": label}

    def verify(self, key):
        r = self.s.x("SELECT id, user_id, revoked_at FROM api_keys WHERE hash=?", (_h(key or ""),)).fetchone()
        if r is None or r["revoked_at"]:
            return None
        self.s.x("UPDATE api_keys SET last_used_at=? WHERE id=?", (self.s.clock(), r["id"]))
        return r["user_id"]

    def revoke(self, key_id):
        return self.s.x("UPDATE api_keys SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (self.s.clock(), key_id)).rowcount == 1

    def list(self):
        return [dict(r) for r in self.s.x("SELECT id, prefix, user_id, label, created_by, created_at, last_used_at, revoked_at FROM api_keys ORDER BY id")]


class RateLimit:
    """Token bucket: `per_minute` requests a minute per caller, with bursts up to the same number.
    Full buckets carry no information, so they are dropped once there are many (a visitor picks its own id)."""
    MAX_CALLERS = 5000

    def __init__(self, clock, per_minute=120):
        self.clock, self.per_minute, self.buckets, self.lock = clock, per_minute, {}, threading.Lock()

    def _prune(self, now):
        self.buckets = {k: v for k, v in self.buckets.items() if now - v[1] < 60}
        if len(self.buckets) >= self.MAX_CALLERS:  # all recent: keep the newest half
            keep = sorted(self.buckets.items(), key=lambda kv: kv[1][1])[-self.MAX_CALLERS // 2:]
            self.buckets = dict(keep)

    def take(self, who):
        with self.lock:
            return self._take(who)

    def _take(self, who):
        now = self.clock()
        if who not in self.buckets and len(self.buckets) >= self.MAX_CALLERS:
            self._prune(now)
        tokens, at = self.buckets.get(who, (float(self.per_minute), now))
        tokens = min(float(self.per_minute), tokens + (now - at) * self.per_minute / 60.0)
        if tokens < 1:
            self.buckets[who] = (tokens, now)
            return round((1 - tokens) * 60.0 / self.per_minute, 1)  # seconds to wait
        self.buckets[who] = (tokens - 1, now)
        return 0


def sign(secret, timestamp, body: bytes):
    return hmac.new(secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256).hexdigest()


def sign_zendesk(secret, timestamp, body: bytes):
    """Zendesk's scheme: base64(HMAC-SHA256(timestamp + body)) in X-Zendesk-Webhook-Signature."""
    return base64.b64encode(hmac.new(secret.encode(), str(timestamp).encode() + body, hashlib.sha256).digest()).decode()


def _epoch(timestamp):
    """Unix seconds, or Zendesk's ISO 8601 timestamp."""
    try:
        n = float(timestamp)
        if not math.isfinite(n):  # "nan" would pass every age check
            raise OverflowError
        return n
    except OverflowError:
        raise ValueError("not a time")
    except (TypeError, ValueError):
        import datetime
        return datetime.datetime.fromisoformat(str(timestamp).replace("Z", "+00:00")).timestamp()


class Webhooks:
    """Incoming webhooks from several senders, each with its own secret and signing scheme
    ("lantern": hex HMAC over "<ts>.<body>"; "zendesk": Zendesk's base64 scheme)."""
    WINDOW = 300
    KEEP = 2000

    def __init__(self, store, secrets_by_source, schemes=None):
        self.s, self.secrets, self.schemes = store, dict(secrets_by_source), dict(schemes or {})

    def expected(self, source, timestamp, body):
        secret = self.secrets[source]
        return sign_zendesk(secret, timestamp, body) if self.schemes.get(source) == "zendesk" else sign(secret, timestamp, body)

    def _log(self, source, event_id, outcome, reason=None):
        self.s.x("INSERT INTO webhook_events (at, source, event_id, outcome, reason) VALUES (?,?,?,?,?)", (self.s.clock(), source, event_id, outcome, reason))
        if outcome == "rejected":  # anyone can send rubbish: keep the recent refusals, not all of them
            self.s.x("DELETE FROM webhook_events WHERE outcome='rejected' AND seq <= (SELECT MAX(seq) FROM webhook_events) - ?", (self.KEEP,))

    def check(self, source, timestamp, signature, body: bytes, event_id):
        """accepted, duplicate or rejected (with the reason). Only an accepted event should start work."""
        if source not in self.secrets:
            self._log(source, event_id, "rejected", "unknown sender")
            return "rejected", "unknown sender"
        try:
            ts = _epoch(timestamp)
        except (TypeError, ValueError):
            self._log(source, event_id, "rejected", "no timestamp")
            return "rejected", "no timestamp"
        if abs(self.s.clock() - ts) > self.WINDOW:
            self._log(source, event_id, "rejected", "stale timestamp")
            return "rejected", "stale timestamp"
        if not signature or not same(self.expected(source, timestamp, body), signature):
            self._log(source, event_id, "rejected", "bad signature")
            return "rejected", "bad signature"
        if not event_id:
            self._log(source, event_id, "rejected", "no event id")
            return "rejected", "no event id"
        return self.once(source, event_id)

    def once(self, source, event_id):
        """accepted the first time an event id is seen from a sender, duplicate after that (survives restarts)."""
        with self.s.tx():
            if self.s.x("SELECT 1 FROM webhook_events WHERE source=? AND event_id=? AND outcome='accepted'", (source, event_id)).fetchone():
                self._log(source, event_id, "duplicate")
                return "duplicate", None
            self._log(source, event_id, "accepted")
            return "accepted", None

    def recent(self, limit=50):
        return [dict(r) for r in self.s.x("SELECT * FROM webhook_events ORDER BY seq DESC LIMIT ?", (limit,))]
