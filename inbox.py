"""Durable single-worker inbox for CI failures and reruns."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import sqlite3
import time

from agents import baseline_label, clean_fixture, inspect
from ci_inbox import workspaces
from ci_inbox.providers import add_model_options, model_from_args


SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, case_id TEXT NOT NULL,
    kind TEXT NOT NULL, fixture TEXT NOT NULL, received REAL NOT NULL, done INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS incidents (
    case_id TEXT PRIMARY KEY, status TEXT NOT NULL, deadline REAL NOT NULL,
    original TEXT NOT NULL, rerun TEXT
);
CREATE TABLE IF NOT EXISTS timeline (
    seq INTEGER PRIMARY KEY, case_id TEXT NOT NULL, step TEXT NOT NULL, details TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS delivery (
    event_id TEXT PRIMARY KEY, source TEXT NOT NULL, identity TEXT NOT NULL,
    run_attempt INTEGER NOT NULL, log TEXT, digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS processing (
    event_id TEXT NOT NULL, attempt INTEGER NOT NULL, started REAL NOT NULL, finished REAL,
    PRIMARY KEY(event_id, attempt)
);
CREATE INDEX IF NOT EXISTS pending ON events(done, seq);
CREATE INDEX IF NOT EXISTS case_events ON events(case_id, kind, done);
CREATE INDEX IF NOT EXISTS case_history ON timeline(case_id, seq);
CREATE INDEX IF NOT EXISTS deadlines ON incidents(status, deadline);
"""
FIXTURES = {
    "test": "setup complete\nAssertionError: expected 200, got 500\n1 test failed",
    "dependency": "installing dependencies\nModuleNotFoundError: No module named 'example'",
    "runner": "tests started\nrunner disconnected",
    "unclear": "step started\nexited",
    "pass": "tests started\nall tests passed",
}


def connect(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def submit(db, event_id, case_id, kind, fixture, now, *, fixtures=FIXTURES, delivery=None):
    if (kind not in ("failure", "rerun") or fixture not in fixtures
            or (kind == "failure" and fixture == "pass")):
        raise ValueError("Expected a failed run or rerun fixture")
    if (not delivery or delivery["source"] != "github") and (
            case_id.startswith("github:") or event_id.startswith("github:")):
        raise ValueError("The github: namespace is reserved for verified deliveries")
    with db:
        result = db.execute(
            "INSERT INTO events(event_id,case_id,kind,fixture,received) VALUES(?,?,?,?,?) "
            "ON CONFLICT(event_id) DO NOTHING", (event_id, case_id, kind, fixture, now))
        if result.rowcount:
            if delivery:
                db.execute("INSERT INTO delivery VALUES(?,?,?,?,?,?)",
                           (event_id, delivery["source"], json.dumps(delivery["identity"]),
                            delivery["run_attempt"], delivery["log"], delivery["digest"]))
            return True
        previous = db.execute(
            "SELECT case_id,kind,fixture,digest FROM events LEFT JOIN delivery USING(event_id) "
            "WHERE event_id=?", (event_id,)).fetchone()
        digest = delivery["digest"] if delivery else None
        if tuple(previous) != (case_id, kind, fixture, digest):
            raise ValueError("Event ID reused with a different payload")
        return False


def submit_file(db, args):
    with args.log_file.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if not raw.strip() or len(raw) > 1024 * 1024:
        raise ValueError("Provide a nonempty UTF-8 log up to 1 MiB")
    lines = raw.decode("utf-8").splitlines()
    log = "\n".join(clean_fixture(line)[:400] for line in lines)
    delivery = {
        "source": "file", "identity": {"case_id": args.case_id},
        "run_attempt": 1 if args.kind == "failure" else 2,
        "log": log, "digest": sha256(raw).hexdigest(),
    }
    return submit(db, args.event_id, args.case_id, args.kind, "file", time.time(),
                  fixtures={"file": log}, delivery=delivery)


def trace(db, case, step, details):
    db.execute("INSERT INTO timeline(case_id,step,details) VALUES(?,?,?)",
               (case, step, json.dumps(details)))


def expire(db, now):
    # Pending on-time reruns take precedence, even after an extended worker outage.
    with db:
        db.execute("BEGIN IMMEDIATE")
        due = db.execute("""
            SELECT case_id, deadline FROM incidents AS i
            WHERE status='waiting' AND deadline<=? AND NOT EXISTS (
                SELECT 1 FROM events AS e WHERE e.case_id=i.case_id AND e.done=0
                AND e.kind='rerun' AND e.received<i.deadline)
        """, (now,)).fetchall()
        for incident in due:
            case = incident["case_id"]
            db.execute("UPDATE incidents SET status='needs_review' WHERE case_id=?", (case,))
            trace(db, case, "rerun_timeout", {"received": incident["deadline"]})
    return bool(due)


def next_event(db, now):
    # A GitHub rerun may be delivered before its initial failure. Retain it for a day.
    return db.execute("""
        SELECT e.*, d.source, d.identity, d.run_attempt, d.log
        FROM events AS e LEFT JOIN delivery AS d USING(event_id)
        WHERE e.done=0 AND (e.kind='failure' OR d.source IS NULL OR d.source!='github'
            OR e.received<=? OR EXISTS (SELECT 1 FROM incidents i WHERE i.case_id=e.case_id))
        ORDER BY e.seq LIMIT 1
    """, (now - 86400,)).fetchone()


def start_attempt(db, event):
    # Persist before inference. A crash can repeat inference but cannot duplicate the outcome.
    with db:
        db.execute("BEGIN IMMEDIATE")
        key = event["event_id"]
        attempt = db.execute("SELECT COALESCE(MAX(attempt), 0)+1 FROM processing WHERE event_id=?",
                             (key,)).fetchone()[0]
        db.execute("INSERT INTO processing VALUES(?,?,?,NULL)", (key, attempt, time.time()))
    return attempt


def tick(db, now, wait_seconds, model=None, *, fixtures=FIXTURES, single_pass=False):
    event = next_event(db, now)
    if event is None:
        return expire(db, now)
    case, kind, fixture = (event[k] for k in ("case_id", "kind", "fixture"))
    inc = db.execute("SELECT * FROM incidents WHERE case_id=?", (case,)).fetchone()
    before_deadline = inc and event["received"] < inc["deadline"]
    is_first = kind == "failure" and inc is None
    is_rerun = kind == "rerun" and inc and inc["status"] == "waiting" and before_deadline
    attempt = start_attempt(db, event)
    details = {
        "event_id": event["event_id"], "received": event["received"],
        "processing_attempt": attempt, "source": event["source"] or "fixture",
        "run_attempt": event["run_attempt"] or (1 if kind == "failure" else 2),
        "identity": json.loads(event["identity"]) if event["identity"] else {"case_id": case},
    }
    payload, fallback = None, False
    if is_first or (is_rerun and fixture != "pass"):
        log = event["log"] if event["log"] is not None else fixtures[fixture]
        payload, fallback = inspect(log, model, single_pass=single_pass)
        if event["source"] == "github" and details["identity"].get("evidence_source") != "job_log":
            # GitHub job metadata lacks the underlying log. Keep the failed step visible
            # and require an explicit failure signature before asserting a root cause.
            payload["summary"] = True
            if not payload["evidence"]:
                payload["evidence"] = {i: line[:400] for i, line in enumerate(log.splitlines()[:3], 1)}
            diagnosis = payload["diagnosis"]
            supported = [i for i in diagnosis["line_ids"]
                         if baseline_label(payload["evidence"][i]) == diagnosis["label"]]
            if diagnosis["label"] != "unknown" and not supported:
                payload["diagnosis"] = {"label": "unknown", "line_ids": []}
        if fallback:
            print(f"Model fallback to rules ({payload['fallback_reason']})", file=sys.stderr)

    with db:
        db.execute("BEGIN IMMEDIATE")
        claimed = db.execute("UPDATE events SET done=1 WHERE seq=? AND done=0", (event["seq"],))
        if not claimed.rowcount:
            return True
        if is_first:
            db.execute("INSERT INTO incidents VALUES(?,?,?,?,NULL)",
                       (case, "waiting", event["received"] + wait_seconds, json.dumps(payload)))
            trace(db, case, "waiting_for_rerun", {**details, **payload, "fallback": fallback})
        elif is_rerun:
            if fixture == "pass":
                status = "passed_on_rerun"
            else:
                old = json.loads(inc["original"])["diagnosis"]["label"]
                new = payload["diagnosis"]["label"]
                status = "repeated_failure" if old == new and old != "unknown" else "needs_review"
            db.execute("UPDATE incidents SET status=?, rerun=? WHERE case_id=?",
                       (status, json.dumps(payload or {"outcome": "pass"}), case))
            trace(db, case, "rerun_recorded", {**details, "status": status,
                                              "analysis": payload, "fallback": fallback})
        else:
            reason = "unexpected_event_for_state"
            if inc and kind == "rerun" and not before_deadline:
                reason = "late_rerun"
            elif not inc and event["source"] == "github":
                reason = "missing_initial_failure"
            trace(db, case, "ignored_event", {**details, "reason": reason})
        db.execute("UPDATE processing SET finished=? WHERE event_id=? AND attempt=?",
                   (time.time(), event["event_id"], attempt))
    return True


def read_incident(db, case_id):
    rows = db.execute(
        "SELECT incidents.status, incidents.deadline, timeline.step, timeline.details "
        "FROM incidents LEFT JOIN timeline USING (case_id) "
        "WHERE incidents.case_id=? ORDER BY timeline.seq", (case_id,)).fetchall()
    if not rows:
        return None
    return {
        "case_id": case_id, "status": rows[0]["status"], "deadline_epoch": rows[0]["deadline"],
        "timeline": [{"step": row["step"], **json.loads(row["details"])}
                     for row in rows if row["step"] is not None],
    }


def run_worker(db, wait_seconds, model, once=False, path=None, *, single_pass=False, stopped=None):
    # One inference queue at a time. Visit each signed-in user's database fairly.
    databases = {}
    last_expiration = time.monotonic()
    try:
        while stopped is None or not stopped.is_set():
            if path:
                for target in workspaces.saved(path):
                    if target not in databases:
                        databases[target] = connect(target)
            sweep = time.monotonic() - last_expiration >= 1
            if sweep:
                last_expiration = time.monotonic()
            busy = False
            for current in (db, *databases.values()):
                if sweep:
                    expire(current, time.time())
                if tick(current, time.time(), wait_seconds, model, single_pass=single_pass):
                    busy = True
            if not busy:
                if once:
                    return
                if stopped is None:
                    time.sleep(0.5)
                else:
                    stopped.wait(0.5)
    finally:
        for current in databases.values():
            current.close()


def main(*, home=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=None)
    commands = parser.add_subparsers(dest="command", required=True)
    from ci_inbox import handoffs
    auto = commands.add_parser("autopilot", help="Watch a trusted push branch and publish a scoped Codex repair")
    auto.add_argument("--repo", required=True, help="Connected GitHub owner/repository")
    auto.add_argument("--branch", required=True, help="Exact non-default branch")
    auto.add_argument("--workflow", required=True, help="Workflow filename, e.g. tests.yml")
    auto.add_argument("--file", required=True, help="Only tracked source file Codex can change")
    auto.add_argument("--once", action="store_true", help="Stop after one repair cycle")
    pair = commands.add_parser("pair", help="Connect a trusted checkout and coding session")
    pair.add_argument("--workspace", required=True, help="Workspace identifier shown in Repositories")
    pair.add_argument("--repo", required=True)
    pair.add_argument("--checkout", required=True, type=Path)
    pair.add_argument("--agent", choices=handoffs.TOOLS, required=True)
    source = pair.add_mutually_exclusive_group(required=True)
    source.add_argument("--session", help="Exact local coding session ID")
    source.add_argument("--hook", action="store_true", help="Read session and commit hook metadata on stdin")
    pair.add_argument("--auto", action="store_true", help="Allow one unattended agent turn per matched commit")
    event = commands.add_parser("event", help="Queue a fixture or a failed job log")
    event.add_argument("event_id")
    event.add_argument("case_id")
    event.add_argument("kind", choices=["failure", "rerun"])
    event.add_argument("fixture", nargs="?", choices=FIXTURES)
    event.add_argument("--log-file", type=Path, help="UTF-8 failed job log, up to 1 MiB")
    worker = commands.add_parser("worker", help="Analyze failures and apply transitions")
    worker.add_argument("--once", action="store_true", help="Drain ready events, then exit")
    worker.add_argument("--wait-seconds", default=3600, type=float)
    worker.add_argument("--single-pass", action="store_true",
                        help="Diagnose and cite from the full log window in a single model request")
    add_model_options(worker)
    show = commands.add_parser("show", help="Print an incident and its timeline")
    show.add_argument("case_id")
    for command, description, port in [
        ("start", "Run the local dashboard, repository monitor and diagnosis worker", 8765),
        ("serve", "Serve the local workspace and monitor public GitHub repositories", 8765),
        ("webhook", "Receive signed GitHub workflow_job events", 8766),
        ("demo", "Open a separate, synthetic inbox", 8765),
    ]:
        sub = commands.add_parser(command, help=description)
        sub.add_argument("--port", type=int, default=port)
        if command in ("start", "demo"):
            add_model_options(sub)
    args = parser.parse_args()
    try:
        if home is not None:
            for key in ("db", "checkout", "log_file"):
                value = getattr(args, key, None)
                if value is not None:
                    setattr(args, key, value.expanduser().resolve())
            home.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chdir(home)
        args.db = args.db or Path("inbox.sqlite")
        if args.command == "autopilot":
            from ci_inbox.autopilot import watch
            with closing(connect(args.db)) as db:
                return watch(db, args)
        if args.command == "pair":
            return handoffs.pairing_command(args)
        if args.command in ("start", "serve", "demo", "webhook"):
            from ci_inbox.server import serve
            if not 1 <= args.port <= 65535:
                parser.error("Use a port from 1 to 65535")
            if args.command == "start":
                if args.llama_model:
                    os.environ.setdefault("INBOX_LOCAL_MODEL", args.llama_model)
                serve(args.db, args.port, local=True, model=model_from_args(args, parser))
            elif args.command == "demo":
                from ci_inbox.demo import demo
                demo(args.port, model_from_args(args, parser))
            else:
                secret = None
                if args.command == "webhook":
                    secret = os.environ.get("GITHUB_WEBHOOK_SECRET")
                    if not secret:
                        parser.error("Set GITHUB_WEBHOOK_SECRET before starting the receiver")
                serve(args.db, args.port, secret=secret)
            return
        with closing(connect(args.db)) as db:
            if args.command == "event":
                if (args.fixture is None) == (args.log_file is None):
                    parser.error("Choose a fixture or --log-file")
                if args.log_file:
                    added = submit_file(db, args)
                else:
                    added = submit(db, args.event_id, args.case_id, args.kind, args.fixture, time.time())
                print("queued" if added else "duplicate ignored")
            elif args.command == "show":
                incident = read_incident(db, args.case_id)
                if incident is None:
                    parser.error("No incident yet. Run the worker.")
                print(json.dumps(incident, indent=2))
            else:
                if not 0 < args.wait_seconds <= 604800:
                    parser.error("--wait-seconds must be positive and at most one week")
                run_worker(db, args.wait_seconds, model_from_args(args, parser), args.once, args.db,
                           single_pass=args.single_pass)
    except KeyboardInterrupt:
        return
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
