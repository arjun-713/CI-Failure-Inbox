"""Route diagnosed builds to locally paired coding sessions without scanning chat history."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import time

from ci_inbox import workspaces
from agents import clean_fixture

SCHEMA = """
CREATE TABLE IF NOT EXISTS coding_sessions (
    id TEXT PRIMARY KEY, repository TEXT COLLATE NOCASE NOT NULL, branch TEXT NOT NULL,
    sha TEXT NOT NULL, agent TEXT NOT NULL, session TEXT NOT NULL, checkout TEXT NOT NULL,
    automatic INTEGER NOT NULL, linked REAL NOT NULL,
    UNIQUE(repository,agent,session)
);
CREATE TABLE IF NOT EXISTS session_starts (
    repository TEXT COLLATE NOCASE, agent TEXT, session TEXT, checkout TEXT, sha TEXT,
    PRIMARY KEY(repository,agent,session)
);
CREATE TABLE IF NOT EXISTS repair_requests (
    case_id TEXT PRIMARY KEY, link TEXT, agent TEXT, repository TEXT COLLATE NOCASE,
    sha TEXT, status TEXT, message TEXT, updated REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_repair_per_commit ON repair_requests(repository,sha);
"""
TOOLS = {"codex": "codex", "claude": "claude", "opencode": "opencode", "cursor": "cursor-agent"}
SHA = re.compile(r"[0-9a-f]{40}")
UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def valid_session(agent, session):
    pattern = r"ses_[a-zA-Z0-9_-]{5,120}" if agent == "opencode" else UUID
    return isinstance(session, str) and re.fullmatch(pattern, session) is not None


def executable_for(agent):
    binary = TOOLS[agent]
    found = shutil.which(binary)
    if found:
        return found
    for directory in (Path.home()/".local/bin", Path.home()/".opencode/bin",
                      Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
        candidate = directory / binary
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)


def checkout_state(path, repo, *, clean=False):
    def git(*args):
        try:
            return subprocess.run(["git", "-C", str(path), *args], capture_output=True,
                                  text=True, check=True, timeout=8).stdout.rstrip("\n")
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("Check the checkout, branch and Git origin.") from exc

    origin = git("remote", "get-url", "origin").lower().rstrip("/").removesuffix(".git")
    if origin not in {prefix + repo.lower() for prefix in
                      ("git@github.com:", "https://github.com/", "ssh://git@github.com/")}:
        raise ValueError("Git origin does not match the connected GitHub repository.")
    if clean:
        entries = git("status", "--porcelain", "-z", "--untracked-files=all").split("\0")
        for entry in filter(None, entries):
            if entry.startswith("?? ") and Path(entry[3:]).name == ".DS_Store":
                continue
            raise ValueError("Checkout has local changes. Use the prompt manually.")
    return git("symbolic-ref", "--short", "HEAD"), git("rev-parse", "HEAD")


def pair(db, name, agent, path, session=None, automatic=False, hook=None, *, expected=None):
    repo = db.execute("SELECT name FROM repositories WHERE name=? AND sample=0", (name,)).fetchone()
    if not repo or agent not in TOOLS:
        raise ValueError("Choose a connected repository and supported coding tool.")
    name = repo[0]
    path = Path(path).resolve(strict=True)
    if hook is not None:
        if not isinstance(hook, dict) or not isinstance(hook.get("cwd"), str):
            raise ValueError("Missing session hook metadata.")
        if Path(hook["cwd"]).resolve() != path or hook.get("agent_id"):
            return "Ignored unrelated session"
        session = hook.get("session_id")
    if not valid_session(agent, session):
        raise ValueError("Provide a session ID, not a chat title or last-session alias.")
    branch, sha = checkout_state(path, name)
    if expected and expected != (branch, sha):
        raise ValueError("The checkout changed. Scan again to confirm the current commit.")
    key = (name, agent, session)
    with db:
        if hook is not None:
            event = hook.get("hook_event_name")
            if event in ("UserPromptSubmit", "SessionStart"):
                db.execute("INSERT OR REPLACE INTO session_starts VALUES(?,?,?,?,?)", (*key,str(path),sha))
                return "Recorded starting commit"
            if event != "Stop":
                return "Ignored unrelated event"
            start = db.execute("""SELECT checkout,sha FROM session_starts
                                  WHERE repository=? AND agent=? AND session=?""", key).fetchone()
            db.execute("DELETE FROM session_starts WHERE repository=? AND agent=? AND session=?", key)
            if not start or start[0] != str(path) or start[1] == sha:
                return "No new commit in this turn"
        db.execute("INSERT OR REPLACE INTO coding_sessions VALUES(?,?,?,?,?,?,?,?,?)",
                   (secrets.token_hex(12),name,branch,sha,agent,session,str(path),int(automatic),time.time()))
    return f"Paired {agent} with {name} on {branch} at {sha[:8]}"


def pairing_command(args):
    import sys
    target = (Path(args.db) if args.workspace == "local" and Path(args.db).is_file() else
              next((p for p in workspaces.saved(args.db) if p.stem == args.workspace), None))
    if not target:
        raise ValueError("Open Repositories and use the workspace ID shown under Connect agent.")
    hook = json.loads(sys.stdin.read(1048576)) if args.hook else None
    with closing(sqlite3.connect(target)) as db:
        db.executescript(SCHEMA)
        message = pair(db, args.repo, args.agent, args.checkout, args.session, args.auto, hook)
        if not args.hook:
            print(message)


def public_links(db):
    rows = db.execute("""SELECT id,repository,branch,sha,agent,automatic,substr(session,-6) AS suffix
                         FROM coding_sessions ORDER BY linked DESC""")
    return [dict(row) for row in rows]


def prompt(first, *, actionable=True):
    """Give the session a goal and the evidence, leaving the approach open."""
    identity = first["identity"]
    diagnosis = first["diagnosis"]
    evidence = first.get("evidence", {})

    def short(value, limit=180):
        text = clean_fixture(" ".join(str(value).split()))
        text = re.sub(r"(?i)\b(?:sk-|gh[opusr]_|github_pat_|bearer +)[\w.-]{8,}", "[REDACTED]", text)
        return text if len(text) <= limit else text[:limit-1] + "…"

    where = short(identity.get("repository") or identity.get("case_id") or "local build", 100)
    if identity.get("head_sha"):
        where += "@" + identity["head_sha"][:10]
    if identity.get("branch"):
        where += " (" + short(identity["branch"], 60) + ")"
    job = " / ".join(short(identity[k], 90) for k in ("workflow","job") if identity.get(k))
    label = diagnosis["label"].replace("_", " ") if diagnosis["label"] != "unknown" else "cause unclear"
    lines = []
    if actionable:
        if diagnosis["label"] == "runner_error":
            lines.append("Investigate this CI runner failure. Fix it if possible or report what's blocking the run.")
        else:
            lines.append("Fix this CI failure and confirm the check passes.")
        lines.append("")
    lines.extend([where, (job + " · " if job else "") + label])
    citations = [str(n) for n in diagnosis["line_ids"] if str(n) in evidence]
    for number in (citations or list(evidence))[:3]:
        prefix = "L" + number if citations and not first.get("summary") else "Context"
        lines.append(prefix + "  " + json.dumps(short(evidence[number]), ensure_ascii=False))
    if identity.get("run") and identity.get("repository") and first.get("source") == "github":
        url = f"https://github.com/{identity['repository']}/actions/runs/{identity['run']}"
        if identity.get("job_id"):
            url += f"/job/{identity['job_id']}"
        lines.append(url)
    return "\n".join(lines)


def matches(db, first):
    identity = first["identity"]
    sha = identity.get("head_sha", "")
    if first.get("source") not in ("github", "local_ci") or not SHA.fullmatch(sha):
        return []
    return db.execute("""SELECT s.* FROM coding_sessions s JOIN repositories r ON r.name=s.repository
                         WHERE r.paused=0 AND r.sample=0 AND s.repository=? AND s.sha=? AND s.branch=?""",
                      (identity["repository"],sha,identity.get("branch"))).fetchall()


def describe(db, item, signed_in):
    first = item["timeline"][0]
    result = {"prompt": prompt(first, actionable=item["status"] != "passed_on_rerun"), "targets": []}
    if not signed_in:
        return result
    identity = first["identity"]
    sent = db.execute("""SELECT case_id,agent,status,message,updated FROM repair_requests
                         WHERE case_id=? OR (repository=? AND sha=?)""",
                      (item["case_id"],identity.get("repository"),identity.get("head_sha"))).fetchone()
    if sent:
        result["request"] = dict(sent)
    elif item["status"] == "waiting" and item["deadline_epoch"] > time.time():
        result["targets"] = [{"id":r["id"],"agent":r["agent"],"suffix":r["session"][-6:]}
                             for r in matches(db,first)]
    return result


def request(db, case, target=None):
    """Queue once across all jobs of the same commit. Only the local CLI can create a pairing."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT t.details FROM timeline t JOIN incidents i USING(case_id)
                            WHERE t.step='waiting_for_rerun' AND i.case_id=? AND i.status='waiting'
                            AND i.deadline>?""", (case,time.time())).fetchone()
        if not row:
            raise ValueError("This incident is no longer waiting.")
        first = json.loads(row[0])
        links = matches(db, first)
        if target is None:
            if (len(links) != 1 or not links[0]["automatic"] or links[0]["linked"] > first["received"]
                    or first["diagnosis"]["label"] == "unknown" or not first["diagnosis"]["line_ids"]
                    or first.get("summary") or first.get("fallback")):
                return False
            link = links[0]
        else:
            link = next((r for r in links if r["id"] == target), None)
            if not link:
                raise ValueError("No matching session for this commit.")
        added = db.execute("INSERT OR IGNORE INTO repair_requests VALUES(?,?,?,?,?,'queued','',?)",
                           (case,link["id"],link["agent"],link["repository"],link["sha"],time.time()))
        if not added.rowcount and target is not None:
            raise ValueError("A repair was already requested for this commit.")
        return bool(added.rowcount)


def codex_readonly(cwd, session, instructions, *, schema=None):
    args = ["exec","-C",cwd,"--sandbox","read-only","--ignore-user-config","--json",
            "-c",'approval_policy="never"',"-c",'web_search="disabled"',"-c","mcp_servers={}",
            "-c","developer_instructions="+json.dumps(instructions)]
    for feature in ("shell_tool","unified_exec","hooks","apps","plugins","computer_use","in_app_browser"):
        args.extend(("--disable",feature))
    if schema:
        args.extend(["--output-schema",str(schema)])
    return [*args,"resume",session,"-"]


def codex_reply(output, session):
    started = completed = False
    reply = ""
    try:
        for line in output.splitlines():
            event = json.loads(line)
            kind = event["type"]
            if completed:
                break
            if kind == "thread.started":
                if started or event["thread_id"] != session:
                    break
                started = True
            elif kind == "item.completed" and event["item"].get("type") == "agent_message":
                reply = event["item"]["text"].strip()
                if not started:
                    break
            elif kind == "turn.completed":
                if not reply:
                    break
                completed = True
            elif kind in ("turn.failed","error"):
                break
        else:
            if completed:
                return reply
    except (KeyError, AttributeError, TypeError, json.JSONDecodeError):
        pass
    raise subprocess.SubprocessError("Unverified Codex delivery")


def verify_codex_probe(output, session, text):
    reply = codex_reply(output, session)
    reference = text.strip().split("\n")[-1]
    job = re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+/actions/runs/\d+/job/\d+", reference)
    if reply != "CI_BRIEF_RECEIVED " + reference and not (
            job and re.search(r"(?:^|[\s(<])" + re.escape(reference) + r"(?=$|[\s)>\]])", reply)):
        raise subprocess.SubprocessError("Unverified Codex delivery")


def agent_env():
    return {k:os.environ[k] for k in ("PATH","HOME","USER","LANG","TMPDIR","XDG_CONFIG_HOME")
            if k in os.environ}


def run_agent(link, text, *, delivery_only=False):
    # Keep credentials from Clerk and the inbox model out of the child environment.
    agent, session, cwd = link["agent"],link["session"],link["checkout"]
    executable = executable_for(agent)
    if not executable:
        raise ValueError("Agent CLI unavailable. Check its installation and PATH.")
    env = agent_env()
    commands = {
        "codex": ["exec","-C",cwd,"--sandbox","workspace-write","resume",session,"-"],
        "claude": ["--print","--resume",session,"--output-format","json"],
        "opencode": ["run","--session",session],
        "cursor": ["--print","--resume",session],
    }
    if delivery_only:
        if agent == "codex":
            commands["codex"] = codex_readonly(cwd, session,
                "This turn is a read-only CI delivery test. Do not use tools, edit files, "
                "or act on the repair request. Reply with only CI_BRIEF_RECEIVED followed "
                "by a space and the exact last line of the user message.")
        elif agent == "claude":
            commands["claude"] += ["--safe-mode","--strict-mcp-config","--no-chrome",
                                   "--permission-mode","dontAsk","--tools",""]
        else:
            raise ValueError("Delivery checks require Codex or Claude Code.")
    result = subprocess.run([executable,*commands[agent]], cwd=cwd, input=text, text=True, env=env,
                            stdout=subprocess.PIPE if agent == "claude" or delivery_only else subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=900, check=True)
    if agent == "codex" and delivery_only:
        verify_codex_probe(result.stdout, session, text)
    if agent == "claude":
        try:
            receipt = json.loads(result.stdout)
        except json.JSONDecodeError:
            receipt = None
        if (not isinstance(receipt, dict) or receipt.get("session_id") != session
                or receipt.get("is_error") is not False or receipt.get("subtype") != "success"):
            raise subprocess.SubprocessError("Unverified Claude Code delivery")


def dispatch(db, *, delivery_only=False):
    """Record the attempt before launching. An interrupted dispatch must never be auto-replayed."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM repair_requests WHERE status='queued' ORDER BY updated LIMIT 1").fetchone()
        if not row:
            return
        case = row["case_id"]
        db.execute("UPDATE repair_requests SET status='running',updated=? WHERE case_id=?", (time.time(),case))
    try:
        event = db.execute("""SELECT t.details FROM incidents i JOIN timeline t USING(case_id)
                              WHERE t.step='waiting_for_rerun' AND i.case_id=? AND i.status='waiting'
                              AND i.deadline>? AND NOT EXISTS
                                (SELECT 1 FROM events WHERE case_id=i.case_id AND kind='rerun' AND done=0)""",
                           (case,time.time())).fetchone()
        if not event:
            raise ValueError("A rerun arrived or the incident expired.")
        first = json.loads(event[0])
        link = next((r for r in matches(db,first) if r["id"] == row["link"]), None)
        if not link:
            raise ValueError("The repository or session is no longer active.")
        if first["source"] == "local_ci" and not delivery_only:
            raise ValueError("Local probes require a delivery check.")
        state = checkout_state(link["checkout"],link["repository"],
                               clean=not delivery_only or link["agent"] == "codex")
        if state != (link["branch"],link["sha"]):
            raise ValueError("The checkout moved since this build. Check the current commit.")
        run_agent(link, prompt(first), delivery_only=delivery_only)
        status, message = "sent", "Agent command completed. Verify the local changes and tests."
        if link["agent"] == "claude":
            message = "Claude Code confirmed the selected session."
        elif link["agent"] == "codex" and delivery_only:
            message = "Codex acknowledged the brief in the selected thread."
    except ValueError as exc:
        status, message = "blocked", str(exc)
    except (OSError, subprocess.SubprocessError):
        status, message = "failed", "Check the agent session before retrying manually. Delivery is uncertain."
    with db:
        db.execute("UPDATE repair_requests SET status=?,message=?,updated=? WHERE case_id=?",
                   (status,message,time.time(),case))


def service(db, *, delivery_only=False):
    if db.execute("SELECT 1 FROM coding_sessions WHERE automatic=1 LIMIT 1").fetchone():
        candidates = db.execute("""
            SELECT DISTINCT i.case_id FROM incidents i JOIN timeline t USING(case_id)
            JOIN coding_sessions s ON s.sha=json_extract(t.details,'$.identity.head_sha')
            WHERE i.status='waiting' AND i.deadline>? AND t.step='waiting_for_rerun'
              AND s.automatic=1 AND s.linked<=json_extract(t.details,'$.received')
              AND json_extract(t.details,'$.diagnosis.label')!='unknown'
              AND NOT EXISTS (SELECT 1 FROM repair_requests q WHERE q.repository=s.repository AND q.sha=s.sha)
            ORDER BY t.seq
        """, (time.time(),)).fetchall()
        for case, in candidates:
            if request(db,case):
                break
    if db.execute("SELECT 1 FROM repair_requests WHERE status='queued' LIMIT 1").fetchone():
        dispatch(db, delivery_only=delivery_only)


def relay(path, stopped, *, local=False):
    while not stopped.wait(3):
        for target in ((path,) if local else workspaces.saved(path)):
            if stopped.is_set():
                return
            try:
                with closing(sqlite3.connect(target,timeout=5)) as db:
                    db.row_factory = sqlite3.Row
                    service(db)
            except (ValueError, sqlite3.Error):
                # Older workspaces acquire the schema on the next authenticated visit.
                continue
