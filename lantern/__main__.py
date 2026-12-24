"""python -m lantern demo | ask "<question>" --as maya [--in eng-help] | eval | site | worker [--once] | key --as ruth"""
import argparse
import json
import sys

from . import corpus, evals, site
from .slack_app import blocks
from .workspace import Workspace


def show(ws, m):
    print(f"\n{corpus.USERS[m['asker']]['name']} in {('#' + m['channel']) if m['channel'] else 'a DM'}: {m['question']}")
    print(f"  -> {m['decision']} ({m['visibility']})")
    for b in blocks(ws, m):
        if b["type"] in ("section",):
            print("     " + b["text"]["text"])
        elif b["type"] == "context":
            print("     · " + b["elements"][0]["text"])
    if m.get("draft") and m["draft"]["status"] == "rejected":
        print(f"     ! model draft rejected: {m['draft']['reason']}")


def demo():
    ws = Workspace()
    picks = ["Q-02", "Q-13", "Q-17", "Q-21", "Q-25", "Q-28", "Q-30"]
    from .cases import CASES
    for c in CASES:
        if c["id"] in picks:
            show(ws, ws.ask(c["who"], c["q"], c["where"], case_id=c["id"]))
    g = next(x for x in ws.gaps if "dog" in x["question"])
    print(f"\nKnowledge gap {g['id']}: \"{g['question']}\" routed to {corpus.USERS[g['owner']]['name']}")
    ws.move(g["id"], "ruth", "assign", to="ruth")
    ws.move(g["id"], "ruth", "answer", text="Dogs are welcome in the Berlin office on Fridays if they are house-trained and stay off the kitchen floor.")
    ws.move(g["id"], "ruth", "publish")
    show(ws, ws.ask("maya", "Can I bring my dog to the office?"))
    r = evals.run()
    print(f"\nEvals: {r['passed']}/{r['total']} questions behave as expected; leak sweep: {r['probes']} probes, {len(r['leaks'])} leaks;"
          f" model drafts rejected by code: {len(r['drafts_rejected'])}.")
    print(f"Gap merging: {r['merge']['right']}/{r['merge']['total']} question pairs right; page health: {r['health']['right']}/{r['health']['total']} planted pages right; "
          f"contradictions: {r['conflicts']['right']}/{r['conflicts']['total']} sentence pairs right.")
    return 0 if ok(r) else 1


def ok(r):
    return r["passed"] == r["total"] and not r["leaks"] and not r["merge"]["wrong"] and not r["health"]["wrong"] and not r["conflicts"]["wrong"]


def worker(once=False, interval=5.0):
    """Runs next to the API on the same database: every pass asks the schedule what is due (source sync every
    sync_every_minutes, page health once a day, the digest once a week) and runs due jobs. The idempotency keys
    make each piece run once per period however often the worker asks. SIGTERM or SIGINT ends it after the job in
    hand; a pass that fails (a locked database, say) is logged and tried again."""
    import logging
    import os
    import signal
    import threading

    from .platform import logs
    from .platform.store import Store
    from .service import Service

    logs.setup(stream=sys.stdout)
    svc = Service(Store(os.environ.get("LANTERN_DB", "var/lantern.db")))
    if once:
        svc.schedule()
        ran = svc.jobs.run_due()
        print(json.dumps({"ran": len(ran), "jobs": svc.jobs.counts()}))
        return 0
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.is_set():
        try:
            svc.schedule()
            svc.jobs.run_due(stop=stop.is_set)
        except Exception as e:  # noqa: BLE001 - keep the worker alive; the next pass starts clean
            logging.getLogger("lantern").error("worker pass failed", extra={"ctx": {"error": f"{type(e).__name__}: {e}"}})
        stop.wait(interval)
    return 0


def new_key(who, label):
    """The first API key: with LANTERN_AUTH=keys nobody can call the API to make one."""
    import os

    from .platform.store import Store
    from .service import Service

    svc = Service(Store(os.environ.get("LANTERN_DB", "var/lantern.db")))
    print(svc.create_key("ruth", who, label)["key"])
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="lantern")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    a = sub.add_parser("ask")
    a.add_argument("question")
    a.add_argument("--as", dest="who", default="maya", choices=sorted(corpus.USERS))
    a.add_argument("--in", dest="channel", choices=sorted(corpus.CHANNELS))
    sub.add_parser("eval")
    w = sub.add_parser("worker")
    w.add_argument("--once", action="store_true", help="one pass, then exit")
    w.add_argument("--interval", type=float, default=5.0, help="seconds between passes")
    k = sub.add_parser("key", help="create an API key and print it once")
    k.add_argument("--as", dest="who", required=True)
    k.add_argument("--label", default="command line")
    s = sub.add_parser("site")
    s.add_argument("--out", default="site/index.html")
    args = p.parse_args(argv)
    if args.cmd == "demo":
        return demo()
    if args.cmd == "ask":
        ws = Workspace()
        show(ws, ws.ask(args.who, args.question, args.channel))
        return 0
    if args.cmd == "eval":
        r = evals.run()
        print(json.dumps({k: v for k, v in r.items() if k != "cases"}, indent=2))
        return 0 if ok(r) else 1
    if args.cmd == "worker":
        return worker(args.once, args.interval)
    if args.cmd == "key":
        return new_key(args.who, args.label)
    if args.cmd == "site":
        site.build(args.out)
        print(f"wrote {args.out}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
