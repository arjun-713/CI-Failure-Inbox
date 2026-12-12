"""Single-worker, fixture-only incident orchestrator with a durable inbox."""
import argparse
import json
import sqlite3
import time
from contextlib import closing

from agents import Ollama, inspect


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


def submit(db, event_id, case_id, kind, fixture, now):
    if (kind, fixture) not in ({("failure", f) for f in FIXTURES if f != "pass"}
                              | {("rerun", f) for f in FIXTURES}):
        raise ValueError("Expected a simulated failed run or rerun fixture")
    with db:
        result = db.execute(
            "INSERT INTO events(event_id,case_id,kind,fixture,received) VALUES(?,?,?,?,?) "
            "ON CONFLICT(event_id) DO NOTHING", (event_id, case_id, kind, fixture, now))
        if result.rowcount:
            return True
        previous = db.execute(
            "SELECT case_id,kind,fixture FROM events WHERE event_id=?", (event_id,)
        ).fetchone()
        if tuple(previous) != (case_id, kind, fixture):
            raise ValueError("Event ID reused with a different payload")
        return False


def trace(db, case, step, details):
    db.execute("INSERT INTO timeline(case_id,step,details) VALUES(?,?,?)",
               (case, step, json.dumps(details)))


def tick(db, now, wait_seconds, model=None):
    # Only one worker is supported. Keep calls to the model outside write transactions.
    event = db.execute("SELECT * FROM events WHERE done=0 ORDER BY seq LIMIT 1").fetchone()
    if event is None:
        with db:
            due = db.execute("SELECT case_id FROM incidents WHERE status='waiting' AND deadline<=?",
                             (now,)).fetchall()
            for inc in due:
                case = inc["case_id"]
                db.execute("UPDATE incidents SET status='needs_review' WHERE case_id=?", (case,))
                trace(db, case, "rerun_timeout", {})
        return bool(due)
    case, kind, fixture = (event[k] for k in ("case_id", "kind", "fixture"))
    inc = db.execute("SELECT * FROM incidents WHERE case_id=?", (case,)).fetchone()
    before_deadline = inc and event["received"] < inc["deadline"]
    is_first = kind == "failure" and inc is None
    is_rerun = kind == "rerun" and inc and inc["status"] == "waiting" and before_deadline
    payload, fallback = (None, False)
    if is_first or (is_rerun and fixture != "pass"):
        payload, fallback = inspect(FIXTURES[fixture], model)

    # Event acknowledgement and incident/timeline mutations commit together.
    with db:
        if is_first:
            db.execute("INSERT INTO incidents VALUES(?,?,?,?,NULL)",
                       (case, "waiting", event["received"] + wait_seconds, json.dumps(payload)))
            trace(db, case, "waiting_for_rerun", {"event_id": event["event_id"], **payload,
                                                  "fallback": fallback})
        elif is_rerun:
            if fixture == "pass":
                status = "passed_on_rerun"
            else:
                old = json.loads(inc["original"])["diagnosis"]["label"]
                new = payload["diagnosis"]["label"]
                status = "repeated_failure" if old == new and old != "unknown" else "needs_review"
            db.execute("UPDATE incidents SET status=?, rerun=? WHERE case_id=?",
                       (status, json.dumps(payload or {"outcome": "pass"}), case))
            trace(db, case, "rerun_recorded", {"status": status, "event_id": event["event_id"],
                                              "analysis": payload, "fallback": fallback})
        else:
            trace(db, case, "ignored_event", {"event_id": event["event_id"],
                  "reason": "late_rerun" if inc and kind == "rerun" and not before_deadline
                  else "unexpected_event_for_state"})
        db.execute("UPDATE events SET done=1 WHERE seq=?", (event["seq"],))
    return True


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", default="inbox.sqlite")
    sub = p.add_subparsers(dest="command", required=True)
    e = sub.add_parser("event")
    e.add_argument("event_id")
    e.add_argument("case_id")
    e.add_argument("kind", choices=["failure", "rerun"])
    e.add_argument("fixture", choices=FIXTURES)
    w = sub.add_parser("worker")
    w.add_argument("--once", action="store_true", help="Drain queued events, then exit")
    w.add_argument("--wait-seconds", default=3600, type=float)
    w.add_argument("--ollama-model", help="Optional installed local model")
    s = sub.add_parser("show")
    s.add_argument("case_id")
    a = p.parse_args()
    with closing(connect(a.db)) as db:
        if a.command == "event":
            try:
                added = submit(db, a.event_id, a.case_id, a.kind, a.fixture, time.time())
            except ValueError as err:
                p.error(str(err))
            print("queued" if added else "duplicate ignored")
        elif a.command == "show":
            inc = db.execute("SELECT * FROM incidents WHERE case_id=?", (a.case_id,)).fetchone()
            if not inc:
                p.error("No incident yet. Run the worker.")
            entries = db.execute("SELECT step,details FROM timeline WHERE case_id=? ORDER BY seq",
                                 (a.case_id,)).fetchall()
            print(json.dumps({"case_id": a.case_id, "status": inc["status"],
                              "deadline_epoch": inc["deadline"],
                              "timeline": [{"step": row["step"], **json.loads(row["details"])}
                                           for row in entries]}, indent=2))
        else:
            if not 0 < a.wait_seconds <= 604800:
                p.error("--wait-seconds must be positive and at most one week")
            model = Ollama(a.ollama_model) if a.ollama_model else None
            try:
                while True:
                    worked = tick(db, time.time(), a.wait_seconds, model)
                    if not worked:
                        if a.once:
                            return
                        time.sleep(0.5)
            except KeyboardInterrupt:
                return


if __name__ == "__main__":
    main()
