"""GitHub repository snapshots and signed activity events for one local workspace."""
from contextlib import closing
from datetime import datetime
from hashlib import sha256
from http.client import HTTPException
import json
import re
import sqlite3
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from agents import clean_fixture
from ci_inbox import handoffs, workspaces


SCHEMA = handoffs.SCHEMA + """
CREATE TABLE IF NOT EXISTS github_connection (
    id INTEGER PRIMARY KEY CHECK(id=1), handle TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS commit_checks (
    repository TEXT PRIMARY KEY COLLATE NOCASE, sha TEXT NOT NULL, checks TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS repositories (
    name TEXT PRIMARY KEY COLLATE NOCASE, branch TEXT NOT NULL,
    scope TEXT NOT NULL, paused INTEGER NOT NULL DEFAULT 0,
    synced REAL NOT NULL, checked REAL NOT NULL, error TEXT, sample INTEGER DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS activity (
    repository TEXT NOT NULL COLLATE NOCASE, kind TEXT NOT NULL, ref TEXT NOT NULL,
    title TEXT NOT NULL, actor TEXT NOT NULL, branch TEXT NOT NULL,
    status TEXT NOT NULL, occurred REAL NOT NULL,
    PRIMARY KEY(repository, kind, ref)
);
CREATE INDEX IF NOT EXISTS activity_time ON activity(occurred DESC);
CREATE TABLE IF NOT EXISTS activity_commits (
    repository TEXT NOT NULL COLLATE NOCASE, kind TEXT NOT NULL, ref TEXT NOT NULL,
    head TEXT NOT NULL, base TEXT NOT NULL, attempt INTEGER NOT NULL,
    PRIMARY KEY(repository, kind, ref)
);
CREATE INDEX IF NOT EXISTS activity_head ON activity_commits(repository, head, kind);
CREATE TABLE IF NOT EXISTS ci_watch (
    repository TEXT PRIMARY KEY COLLATE NOCASE, since REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS push_watch (
    repository TEXT COLLATE NOCASE, branch TEXT, state TEXT NOT NULL,
    PRIMARY KEY(repository,branch)
);
CREATE TABLE IF NOT EXISTS ci_follow (
    repository TEXT NOT NULL COLLATE NOCASE, run TEXT NOT NULL,
    imported INTEGER NOT NULL DEFAULT 0, next_check REAL NOT NULL DEFAULT 0,
    error TEXT, PRIMARY KEY(repository,run)
);
CREATE TABLE IF NOT EXISTS pr_reviews (
    repository TEXT NOT NULL COLLATE NOCASE, number INTEGER NOT NULL,
    provider TEXT NOT NULL, model TEXT NOT NULL, revision TEXT NOT NULL,
    created REAL NOT NULL, report TEXT NOT NULL,
    PRIMARY KEY (repository, number, provider, model, revision)
);
CREATE TABLE IF NOT EXISTS activity_deliveries (
    delivery_id TEXT PRIMARY KEY, digest TEXT NOT NULL
);
"""
SCOPES = ("all", "mine", "pull", "push")
HANDLE = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,37}[a-zA-Z0-9])?")
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100}")
INTERVAL = 900


def repository_name(value):
    if not isinstance(value, str):
        raise ValueError("Enter a GitHub repository.")
    name = value.strip().removeprefix("https://github.com/").rstrip("/").removesuffix(".git")
    if not NAME.fullmatch(name) or name.split("/")[1] in (".", ".."):
        raise ValueError("Use owner/repository or a public GitHub repository URL.")
    return name


class MissingResource(ValueError):
    pass


def public_repositories(handle):
    if not HANDLE.fullmatch(handle):
        raise ValueError("Connect a GitHub account to see your public repositories.")
    rows = github_request("users/" + handle + "/repos?type=owner&sort=pushed&per_page=100")
    return [repository_name(row["full_name"]) for row in rows if not row.get("private", True)]


def github(path):
    return github_request("repos/" + path)


def public_job_log(name, job_id):
    """Try a public Actions log without credentials. Keep original line numbers."""
    if type(job_id) is not int or job_id <= 0:
        return None
    url = f"https://api.github.com/repos/{repository_name(name)}/actions/jobs/{job_id}/logs"
    req = Request(url, headers={"User-Agent": "CI-Failure-Inbox"})
    try:
        with urlopen(req, timeout=6) as response:
            if response.headers.get_content_type() not in ("text/plain", "application/octet-stream"):
                return None
            raw = response.read(1048577)
        return sanitize_job_log(raw)
    except (OSError, ValueError, HTTPException):
        return None


def sanitize_job_log(raw):
    """Apply the same limits and redaction to public and operator-supplied logs."""
    try:
        if len(raw) > 1048576 or not raw.strip() or b"\x00" in raw or b"PRIVATE KEY-----" in raw:
            return None
        log = raw.decode("utf-8-sig")
        log = re.sub(r"\x1b\[[0-9;]*m", "", log)
        log = re.sub(r"(?m)^\d{4}-\d{2}-\d{2}T[\d:.]+Z ", "", log)
        log = re.sub(r"(?i)\b(?:sk-|gh[opusr]_|github_pat_|bearer +)[a-z0-9._-]{10,}", "[REDACTED]", log)
        return "\n".join(clean_fixture(line)[:400] for line in log.splitlines())
    except UnicodeDecodeError:
        return None


def github_request(path):
    request = Request("https://api.github.com/" + path, headers={
        "Accept": "application/vnd.github+json", "User-Agent": "CI-Failure-Inbox",
    })
    try:
        with urlopen(request, timeout=10) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code == 404:
            raise MissingResource("Repository unavailable. Check the name and public visibility.") from error
        if error.code in (403, 429):
            raise ValueError("GitHub limited this request. Try syncing again later.") from error
        raise ValueError("GitHub could not return this repository. Try again later.") from error
    except (OSError, ValueError) as error:
        raise ValueError("Could not reach GitHub. Check your connection and retry.") from error


def epoch(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def pull(pr):
    state = "merged" if pr.get("merged_at") else pr["state"]
    if state == "open" and pr.get("draft"):
        state = "draft"
    return ("pull", str(pr["number"]), pr["title"], pr["user"]["login"],
            pr["head"]["ref"], state, epoch(pr["updated_at"]),
            pr["head"].get("sha"), (pr.get("base") or {}).get("sha"), 0)


def push(data, actor, when):
    ref = data.get("ref") or ""
    head = data.get("after") or data.get("head")
    if not ref.startswith("refs/heads/") or not head or not head.strip("0"):
        return None
    branch = ref.removeprefix("refs/heads/")
    message = (data.get("head_commit") or {}).get("message") or f"Push to {branch}"
    return ("push", head + ":" + branch, message.splitlines()[0], actor, branch, "pushed", when)


def workflow(run):
    return ("run", str(run["id"]), run.get("name") or run.get("display_title") or "Workflow",
            (run.get("actor") or {}).get("login", "unknown"), run.get("head_branch") or "",
            run.get("conclusion") or run["status"], epoch(run["updated_at"]),
            run.get("head_sha"), "", run.get("run_attempt") or 1, run.get("event"))


def snapshot(name):
    pulls = github(name + "/pulls?state=all&sort=updated&direction=desc&per_page=50")
    events = github(name + "/events?per_page=100")
    try:
        runs = github(name + "/actions/runs?per_page=50")
    except MissingResource:
        # A public repository can have Actions disabled.
        runs = {"workflow_runs": []}
    rows = [pull(pr) for pr in pulls]
    for item in events:
        if item["type"] == "PushEvent":
            rows.append(push(item["payload"], item["actor"]["login"], epoch(item["created_at"])))
    rows.extend(workflow(run) for run in runs["workflow_runs"])
    return [row for row in rows if row]


def save_rows(db, name, rows):
    db.executemany("""
        INSERT INTO activity VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(repository,kind,ref) DO UPDATE SET
            title=CASE WHEN excluded.kind='push' AND excluded.title='Push to ' || excluded.branch
                       THEN activity.title ELSE excluded.title END,
            actor=excluded.actor,branch=excluded.branch,
            status=excluded.status,occurred=excluded.occurred
        WHERE excluded.occurred >= activity.occurred
    """, [(name, *row[:7]) for row in rows])
    for row in rows:
        if len(row) < 10:
            continue
        kind, ref, _, _, _, status, stamp, head, base, attempt = row[:10]
        # Preserve the same ordering rule as the activity upsert for late webhooks.
        saved = db.execute("""INSERT OR REPLACE INTO activity_commits
                      SELECT repository,kind,ref,?,?,? FROM activity
                      WHERE repository=? AND kind=? AND ref=? AND occurred=?""",
                   (head or "", base or "", attempt, name, kind, ref, stamp))
        if saved.rowcount and kind == "run" and status in ("failure", "timed_out", "success"):
            if row[10] == "pull_request" and (status != "success" or attempt > 1):
                db.execute("""INSERT OR IGNORE INTO ci_follow(repository,run)
                              SELECT repository,? FROM ci_watch WHERE repository=? AND since<=?""",
                           (ref, name, stamp))


def commit_checks(name, branch, rows):
    """Show status providers on the latest observed push when Actions has no runs."""
    if any(row[0] == "run" for row in rows):
        return None
    recent = max((row for row in rows if row[0] == "push" and row[4] == branch),
                 key=lambda row:row[6], default=None)
    if not recent:
        return None
    sha = recent[1].split(":")[0]
    if not handoffs.SHA.fullmatch(sha):
        return None
    try:
        response = github(f"{name}/commits/{sha}/status")
        if response["sha"] != sha:
            return None
        checks = [dict(name=item["context"][:100], status=item["state"], occurred=epoch(item["updated_at"]))
                  for item in response["statuses"][:10] if item["state"] in ("success","failure","pending","error")]
        if checks:
            return sha, checks
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        # An optional status provider cannot prevent core monitoring.
        return None


def save_snapshot(db, name, rows, checks):
    save_rows(db, name, rows)
    db.execute("DELETE FROM commit_checks WHERE repository=?", (name,))
    if checks:
        sha, items = checks
        db.execute("INSERT INTO commit_checks VALUES(?,?,?)", (name, sha, json.dumps(items)))


def register(db, name, scope):
    name = repository_name(name)
    if scope not in SCOPES:
        raise ValueError("Choose a monitoring scope.")
    if db.execute("SELECT 1 FROM repositories WHERE name=?", (name,)).fetchone():
        raise ValueError("This repository is already connected.")
    info = github(name)
    name = repository_name(info["full_name"])
    if info.get("private", True):
        raise ValueError("Only public GitHub repositories are supported.")
    rows = snapshot(name)
    checks = commit_checks(name, info["default_branch"], rows)
    now = time.time()
    with db:
        added = db.execute("""
            INSERT OR IGNORE INTO repositories(name,branch,scope,synced,checked) VALUES(?,?,?,?,?)
        """, (name, info["default_branch"], scope, now, now))
        if not added.rowcount:
            raise ValueError("This repository is already connected.")
        save_snapshot(db, name, rows, checks)
    return name


def update(db, name, action, scope=None):
    name = repository_name(name)
    with db:
        db.execute("BEGIN IMMEDIATE")
        repo = db.execute("SELECT * FROM repositories WHERE name=?", (name,)).fetchone()
        if not repo:
            raise ValueError("Repository no longer connected.")
        if action == "disconnect":
            db.execute("DELETE FROM push_watch WHERE repository=?", (name,))
            db.execute("DELETE FROM commit_checks WHERE repository=?", (name,))
            db.execute("DELETE FROM coding_sessions WHERE repository=?", (name,))
            db.execute("DELETE FROM session_starts WHERE repository=?", (name,))
            db.execute("DELETE FROM ci_follow WHERE repository=?", (name,))
            db.execute("DELETE FROM ci_watch WHERE repository=?", (name,))
            db.execute("DELETE FROM activity_commits WHERE repository=?", (name,))
            db.execute("DELETE FROM pr_reviews WHERE repository=?", (name,))
            db.execute("DELETE FROM activity WHERE repository=?", (name,))
            db.execute("DELETE FROM repositories WHERE name=?", (name,))
        elif action == "watch" and not repo["sample"] and not repo["paused"]:
            db.execute("INSERT OR IGNORE INTO ci_watch VALUES(?,?)", (name, time.time()))
        elif action == "unwatch":
            db.execute("DELETE FROM ci_watch WHERE repository=?", (name,))
            db.execute("DELETE FROM ci_follow WHERE repository=? AND imported=0", (name,))
        elif action in ("pause", "resume"):
            db.execute("UPDATE repositories SET paused=?,revision=revision+1,checked=0 WHERE name=?",
                       (action == "pause", name))
        elif action == "scope" and scope in SCOPES:
            db.execute("UPDATE repositories SET scope=? WHERE name=?", (scope, name))
        else:
            raise ValueError("Unknown monitoring setting.")


def sync(db, name, automatic=False):
    # Claim a refresh before the network calls. A pause or disconnect invalidates the result.
    now = time.time()
    with db:
        db.execute("BEGIN IMMEDIATE")
        repo = db.execute("SELECT * FROM repositories WHERE name=?", (name,)).fetchone()
        if not repo or repo["paused"] or repo["sample"]:
            raise ValueError("Only active GitHub repositories can sync.")
        if now - repo["checked"] < (INTERVAL if automatic else 30):
            if automatic:
                return
            raise ValueError("Wait 30 seconds between syncs.")
        db.execute("UPDATE repositories SET checked=? WHERE name=?", (now, name))
    try:
        rows = snapshot(repo["name"])
        checks = commit_checks(repo["name"], repo["branch"], rows)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        message = str(error) if isinstance(error, ValueError) else "Unexpected response from GitHub."
        with db:
            db.execute("UPDATE repositories SET error=? WHERE name=? AND checked=?", (message, name, now))
        raise ValueError(message) from error
    with db:
        result = db.execute("""
            UPDATE repositories SET synced=?,error=NULL
            WHERE name=? AND paused=0 AND revision=? AND checked=?
        """, (time.time(), name, repo["revision"], now))
        if result.rowcount:
            save_snapshot(db, repo["name"], rows, checks)


def poll(path, stopped, follow=None, *, local=False):
    while not stopped.wait(15):
        for target in ((path,) if local else (path, *workspaces.saved(path))):
            if stopped.is_set():
                return
            try:
                with closing(sqlite3.connect(target, timeout=10)) as db:
                    db.row_factory = sqlite3.Row
                    due = db.execute("""
                        SELECT name FROM repositories WHERE paused=0 AND sample=0 AND checked<=?
                        ORDER BY checked LIMIT 1
                    """, (time.time() - INTERVAL,)).fetchone()
                    if due:
                        sync(db, due["name"], automatic=True)
                    if follow and not stopped.is_set():
                        follow(db)
            except (ValueError, sqlite3.Error):
                # Failed syncs stay visible on the repository and retry on the next interval.
                continue


def activity_event(db, kind, delivery, body, now):
    payload = json.loads(body)
    name = repository_name(payload["repository"]["full_name"])
    if kind == "pull_request":
        row = pull(payload["pull_request"])
    elif kind == "push":
        row = push(payload, payload["sender"]["login"], now)
    else:
        row = workflow(payload["workflow_run"])
    if not row:
        return 204, ""
    digest = sha256(body).hexdigest()
    with db:
        db.execute("BEGIN IMMEDIATE")
        repo = db.execute("SELECT name FROM repositories WHERE name=? AND paused=0 AND sample=0",
                          (name,)).fetchone()
        if not repo:
            return 204, ""
        old = db.execute("SELECT digest FROM activity_deliveries WHERE delivery_id=?", (delivery,)).fetchone()
        if old:
            return (200, "Duplicate ignored") if old[0] == digest else (409, "Conflicting delivery")
        db.execute("INSERT INTO activity_deliveries VALUES(?,?)", (delivery, digest))
        save_rows(db, repo[0], [row])
    return 202, "Recorded"


def commit_runs(db, name, head):
    if not head:
        return []
    return [dict(row) for row in db.execute("""
        SELECT a.ref,a.title,a.status,a.occurred,c.attempt FROM activity_commits c
        JOIN activity a USING(repository,kind,ref)
        WHERE c.repository=? AND c.kind='run' AND c.head=?
        ORDER BY a.occurred DESC, a.ref DESC
    """, (name, head))]


def workspace(db, handle):
    repos = [dict(row) for row in db.execute("""
        SELECT r.*, w.since AS watching,
            (SELECT 'Run #' || run || ' · ' || error FROM ci_follow
             WHERE repository=r.name AND error IS NOT NULL ORDER BY next_check DESC LIMIT 1) AS watch_error
        FROM repositories r LEFT JOIN ci_watch w ON w.repository=r.name ORDER BY r.name
    """)]
    rows = db.execute("""
        SELECT a.*, c.head, c.base FROM activity a JOIN repositories r ON r.name=a.repository
        LEFT JOIN activity_commits c ON c.repository=a.repository AND c.kind=a.kind AND c.ref=a.ref
        WHERE r.scope='all' OR (lower(a.actor)=lower(?) AND (r.scope='mine' OR r.scope=a.kind))
        ORDER BY occurred DESC LIMIT 1000
    """, (handle,))
    activity = [dict(row) for row in rows]
    visible = {(row["repository"], row["ref"]) for row in activity if row["kind"] == "push"}
    checks = {row["repository"]:row for row in db.execute("SELECT * FROM commit_checks")}
    for repo in repos:
        check = checks.get(repo["name"])
        if check and (repo["name"], check["sha"]+":"+repo["branch"]) in visible:
            repo["checks"] = json.loads(check["checks"])
            repo["checkedCommit"] = check["sha"]
    for row in activity:
        if row["kind"] == "pull":
            row["runs"] = commit_runs(db, row["repository"], row["head"])
    return {"repositories": repos, "activity": activity}


def seed_activity(db, now):
    examples = [
        ("checkout-api", "Fix cart totals for discounted items", "feat/cart-totals", "alex-dev", "open", "failure"),
        ("storefront", "Update checkout button states", "main", "mia-chen", "merged", "success"),
        ("payments", "Round tax totals to the nearest cent", "fix/rounding", "alex-dev", "open", "failure"),
        ("gateway", "Retry idempotent requests", "feat/retry", "jay-park", "draft", "in_progress"),
        ("inventory", "Cache container layers", "dev", "alex-dev", "closed", "success"),
    ]
    with db:
        for i, (repo, title, branch, actor, state, result) in enumerate(examples):
            name = "acme/" + repo
            stamp = now - 360 - i * 680
            db.execute("""INSERT INTO repositories(name,branch,scope,synced,checked,sample)
                          VALUES(?, 'main', 'all', ?, ?, 1)""", (name, now, now))
            save_rows(db, name, [
                ("pull", str(438-i), title, actor, branch, state, stamp - 120),
                ("push", sha256(title.encode()).hexdigest()[:40], title, actor, branch, "pushed", stamp-60),
                ("run", str([2847, 2846, 2845, 2843, 2840][i]), "CI", actor, branch, result, stamp),
            ])
