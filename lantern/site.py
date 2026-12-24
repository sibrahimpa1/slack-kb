"""Builds the self-contained live demo (site/index.html) from the Python
engine's own data and results, with the browser port of the engine inlined."""
import base64
import hashlib
import json
from pathlib import Path

from . import connectors, corpus, engine, evals, evidence, insights, publishing, routing, sharing, support
from .cases import CASES
from .workspace import REVIEW_AGAIN, Workspace

HELD_EXAMPLE = ["people_ops", "leadership", "all_staff"]  # someone shared the salary file with the whole company in Drive
WEB = Path(__file__).resolve().parent.parent / "web"


def ops_payload():
    """A recorded run of service.py for the Operations, website chat and support inbox views,
    plus a tamper drill on a copy of the audit log."""
    from .platform.audit import Audit
    from .platform.logs import RECENT
    from .platform.store import Store
    from .service import PERMISSIONS, demo_run

    RECENT.clear()
    svc = demo_run()
    snap = svc.snapshot()
    copy = Store()
    svc.s.db.backup(copy.db)
    edited = 6
    copy.x("UPDATE audit SET detail='{\"edited\": \"later\"}' WHERE seq=?", (edited,))
    snap["tamper"] = {"edited": edited, **Audit(copy).verify()}
    snap["perms"] = PERMISSIONS
    snap["logs"] = [{k: v for k, v in r.items() if k != "ts"} for r in RECENT if r.get("logger") in ("jobs", "lantern")][-60:]
    return snap


def rules():
    pats = {k: getattr(support, k.upper()).pattern for k in ("human", "urgent", "account", "inject", "thanks")}
    return {"patterns": pats, "redact": [[rx.pattern, label] for rx, label in support.REDACT], "dates": support.DATES.pattern, "words": support.WORDS,
            "settings": support.SETTINGS}


def engine_cfg():
    """Everything web/engine.js and web/desk.js need to decide what the Python code decides."""
    return {"stop": sorted(engine.STOP), "synonyms": engine.SYNONYMS, "defaults": engine.DEFAULTS, "now": corpus.NOW,
            "insights": {"merge_at": insights.MERGE_AT, "min_shared": insights.MIN_SHARED, "weak": sorted(insights.WEAK), "health": insights.HEALTH},
            "evidence": {"words": sorted(evidence.WORDS, key=evidence.WORDS.get), "minutes": evidence.MINUTES, "scopes": sorted(evidence.SCOPES),
                         "generic": sorted(evidence.GENERIC | evidence.UNITS), "min_shared": evidence.MIN_SHARED, "min_overlap": evidence.MIN_OVERLAP,
                         "same": evidence.SAME, "topics": corpus.TOPICS, "topic_order": list(corpus.TOPICS)},
            "sharing": {"confidential": sorted(sharing.CONFIDENTIAL), "wide": sorted(sharing.WIDE)},
            "routing": {"capacity": routing.CAPACITY, "near": routing.NEAR, "admins": routing.ADMINS_FIRST, "away": corpus.AWAY},
            "draft": {k: getattr(publishing, k.upper()).pattern for k in ("chatter", "unsure", "correction", "filler", "mention")},
            "review_again": REVIEW_AGAIN}


def payload():
    ws = Workspace()
    msgs = []
    for c in CASES:
        m = ws.ask(c["who"], c["q"], c["where"], case_id=c["id"])
        m["case"] = c["id"]
        msgs.append(m)
    # a little history on the knowledge desk so the queue is not empty
    ws.feedback(msgs[6]["id"], "ruth", "helpful")
    ws.feedback(msgs[10]["id"], "maya", "outdated")
    by_q = {g["question"]: g["id"] for g in ws.gaps}
    g = by_q["What was Q3 revenue against plan and what is the runway?"]
    ws.move(g, "leo", "dismiss", reason="Board figures are shared at the all-hands, not through Lantern")
    g = by_q["Is there a company car scheme?"]
    ws.move(g, "ruth", "assign", to="ana")
    ws.move(g, "ana", "answer", text="There is no company car scheme. Use the travel desk for rental cars on business trips.", groups=["all_staff"])
    g = by_q["What is the wifi password for guests?"]
    ws.move(g, "ruth", "assign", to="ruth")
    ws.move(g, "ruth", "answer", text="The guest wifi password is shown on the reception screen and changes every Monday.", groups=["all_staff", "contractors"])
    ws.move(g, "ruth", "publish")
    from .service import EXTRA_ASKS
    for who, q, ch in EXTRA_ASKS:  # the same unanswered questions from other people join the open gaps
        m = ws.ask(who, q, ch)
        msgs.append(m)
    carry = next(m for m in msgs if m.get("case") == "Q-03")
    for who, kind in (("jonas", "not_helpful"), ("ana", "outdated"), ("leo", "not_helpful")):
        ws.feedback(carry["id"], who, kind)
    ws.add_gap("Do you offer an on-premise installation?", "visitor:W-107", "website chat", support.SUPPORT_LEAD, "help center gap")
    for g in ws.gaps:
        for m in corpus.THREADS.get(g["question"], ()):
            ws.add_reply(g["id"], m["by"], m["text"])
        g["due"] = "2026-11-25" if g["state"] in ("open", "assigned") and g["kind"] != "help center gap" else None
    ws.source_change("drive", "D-05", HELD_EXAMPLE)
    ev = evals.run()
    return {
        "now": corpus.NOW, "company": corpus.COMPANY, "groups": corpus.GROUPS,
        "users": {**corpus.USERS, "sam": {"name": "Sam Rivera", "title": "Support lead", "groups": ["all_staff"], "slack": "U07SAM"}},
        "svc": ops_payload(), "support_rules": rules(),
        "admins": corpus.ADMINS, "channels": corpus.CHANNELS, "sources": corpus.SOURCES,
        "docs": list(ws.index.docs.values()), "cases": CASES, "messages": msgs, "gaps": ws.gaps, "reviews": ws.reviews,
        "held": list(ws.held.values()), "threads": corpus.THREADS, "acl": {d["id"]: connectors.native_acl(d) for d in corpus.DOCS},
        "mapping": connectors.MAPPING,
        "audit": ws.audit, "sync": connectors.sync_all(),
        "evals": {k: v for k, v in ev.items()},
        "engine": engine_cfg(),
    }


def csp_hash(text):
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def build(out="site/index.html"):
    """One file. The content security policy lists the hash of each script and of the stylesheet, so markup that slips
    into the page can't run anything, and the page can't send data anywhere."""
    html = (WEB / "index.html").read_text()
    data = json.dumps({**payload(), "icons": json.loads((WEB / "icons.json").read_text())}, separators=(",", ":")).replace("<", "\\u003c")
    font = base64.b64encode((WEB / "fonts" / "figtree.woff2").read_bytes()).decode()
    css = (WEB / "style.css").read_text().replace("/*FONT*/", "data:font/woff2;base64," + font)
    scripts = {"DATA": "window.LANTERN = " + data + ";", **{n.upper(): (WEB / f"{n}.js").read_text() for n in ("engine", "support", "desk", "app")}}
    policy = (f"default-src 'none'; script-src {' '.join(csp_hash(s) for s in scripts.values())}; style-src {csp_hash(css)}; "
              "font-src data:; img-src data:; base-uri 'none'; form-action 'none'")
    html = html.replace("/*CSP*/", policy).replace("/*CSS*/", css)
    for name, text in scripts.items():
        html = html.replace(f"/*{name}*/", text)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(html)
    return out
