"""Local workspace and a separate signed GitHub receiver."""
from contextlib import closing
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
import re
import sqlite3
import time
import threading
from tempfile import TemporaryDirectory
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from agents import clean_fixture
from ci_inbox import clerk_auth, discovery, handoffs, monitor, reviews, workspaces
from ci_inbox.auth import DemoSessions, Session
from inbox import connect, read_incident, run_worker, submit


def field(obj, name):
    value = obj[name]
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise ValueError("Invalid identity field")
    return value


def github_event(db, headers, body, secret, now):
    signature = "sha256=" + hmac.new(secret.encode(), body, "sha256").hexdigest()
    received = headers.get("X-Hub-Signature-256", "")
    if not received.isascii() or not hmac.compare_digest(signature, received):
        return 401, "Invalid signature"
    delivery = headers.get("X-GitHub-Delivery", "")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,100}", delivery):
        return 400, "Missing or invalid delivery ID"
    kind = headers.get("X-GitHub-Event")
    if kind in ("pull_request", "push", "workflow_run"):
        try:
            return monitor.activity_event(db, kind, delivery, body, now)
        except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
            return 400, "Invalid GitHub activity"
    if kind != "workflow_job":
        return 204, ""
    return queue_job(db, delivery, body, now)


def queue_job(db, delivery, body, now, *, job_log=None, repair=None):
    try:
        payload = json.loads(body)
        if payload["action"] != "completed":
            return 204, ""
        job = payload["workflow_job"]
        attempt = job["run_attempt"]
        if any(type(value) is not int or value < 1 for value in (attempt, job["id"], job["run_id"])):
            raise ValueError("Invalid run identity")
        outcome = job["conclusion"]
        if outcome not in ("failure", "timed_out", "success") or (
                attempt == 1 and outcome == "success" and repair is None):
            return 204, ""
        identity = {
            "repository": field(payload["repository"], "full_name"),
            "workflow": field(job, "workflow_name"), "job": field(job, "name"),
            "run": job["run_id"], "job_id": job["id"],
        }
        if job.get("head_branch"):
            identity["branch"] = field(job, "head_branch")
        if isinstance(job.get("head_sha"), str) and handoffs.SHA.fullmatch(job["head_sha"]):
            identity["head_sha"] = job["head_sha"]
        key = [identity[name] for name in ("repository", "workflow", "run", "job")]
        case_id = "github:" + hashlib.sha256(json.dumps(key).encode()).hexdigest()
        if repair is not None:
            # Only the local watcher can link a different GitHub run to this incident.
            case_id, identity["repair_of"] = repair
        lines = [f"Job {identity['job']} concluded with {outcome}"]
        for step in job.get("steps", []):
            if step["conclusion"] in ("timed_out", "failure"):
                lines.append("Failed step: " + field(step, "name"))
        log = "\n".join(clean_fixture(" ".join(line.splitlines())) for line in lines)
        if job_log:
            identity["evidence_source"] = "job_log"
            log = job_log
    except (KeyError, ValueError, TypeError, RecursionError):
        return 400, "Invalid workflow job"
    metadata = {"source": "github", "identity": identity, "run_attempt": attempt,
                "log": log, "digest": hashlib.sha256(body).hexdigest()}
    fixture = "pass" if outcome == "success" else "job"
    try:
        added = submit(db, "github:" + delivery, case_id, "failure" if attempt == 1 and not repair else "rerun",
                       fixture, now, fixtures={"job": log, "pass": ""}, delivery=metadata)
    except ValueError:
        return 409, "Conflicting delivery"
    return (202, "Queued") if added else (200, "Duplicate ignored")


def import_jobs(db, name, run, *, following=False, log_reader=None):
    """Queue failed jobs and matching retries from an observed public run."""
    if not isinstance(run, str) or not re.fullmatch(r"[0-9]{1,20}", run):
        raise ValueError("Invalid workflow run.")
    repo = db.execute("""
        SELECT r.name, a.title,r.revision,a.branch,c.head FROM activity a JOIN repositories r ON r.name=a.repository
        LEFT JOIN activity_commits c ON c.repository=a.repository AND c.kind=a.kind AND c.ref=a.ref
        WHERE r.name=? AND r.sample=0 AND r.paused=0 AND a.kind='run' AND a.ref=?
        AND (a.status IN ('failure','timed_out') OR ?)
    """, (name, run, following)).fetchone()
    if not repo:
        raise ValueError("Choose a failed run in an active repository.")
    name, workflow, revision, branch, head = repo
    route = f"{name}/actions/runs/{run}/jobs?filter=all&per_page=100"
    response = monitor.github(route)
    total = response["total_count"]
    if total > 500:
        raise ValueError("More than 500 jobs. Use the signed workflow job receiver.")
    jobs = list(response["jobs"])
    for page in range(2, (total + 99) // 100 + 1):
        jobs.extend(monitor.github(route + "&page=" + str(page))["jobs"])
    if len({job["id"] for job in jobs if str(job["run_id"]) == run}) != total:
        raise ValueError("GitHub returned an incomplete job list. Retry after the run settles.")
    def check_active():
        if not db.execute("SELECT 1 FROM repositories WHERE name=? AND revision=? AND paused=0",
                          (name, revision)).fetchone() or (following and not db.execute(
                "SELECT 1 FROM ci_follow WHERE repository=? AND run=?", (name, run)).fetchone()):
            raise ValueError("Monitoring changed during import.")

    check_active()
    failed = {job["name"] for job in jobs if job["run_attempt"] == 1
              and job["conclusion"] in ("failure", "timed_out")}
    if not failed and (not following or not jobs):
        raise ValueError("GitHub returned no failed jobs for the first attempt.")
    count = 0
    log_budget = 3
    for job in sorted(jobs, key=lambda j: j["run_attempt"]):
        if job["name"] not in failed or str(job["run_id"]) != run or not job.get("conclusion"):
            continue
        if db.execute("SELECT 1 FROM events WHERE event_id=?", ("github:public:" + str(job["id"]),)).fetchone():
            continue
        job_log = None
        if log_budget and job["conclusion"] in ("failure","timed_out"):
            log_budget -= 1
            if log_reader is None:
                job_log = monitor.public_job_log(name, job["id"])
            else:
                job_log = monitor.sanitize_job_log(log_reader(name, job["id"]))
            check_active()
        job["workflow_name"] = job.get("workflow_name") or workflow
        job["head_branch"] = job.get("head_branch") or branch
        job["head_sha"] = job.get("head_sha") or head
        delivery = "public:" + str(job["id"])
        body = json.dumps({"repository": {"full_name": name}, "action": "completed",
                           "workflow_job": job}, sort_keys=True).encode()
        code, message = queue_job(db, delivery, body, time.time(), job_log=job_log)
        if code >= 400:
            raise ValueError(message)
        count += code == 202
    with db:
        db.execute("""INSERT INTO ci_follow(repository,run,imported,next_check) VALUES(?,?,1,?)
                      ON CONFLICT(repository,run) DO UPDATE SET
                      imported=1,next_check=excluded.next_check,error=NULL""", (name, run, time.time()+600))
    return count


def follow_next(db):
    """Poll a due PR failure or a previously imported job until its first rerun or deadline."""
    now = time.time()
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""
            SELECT f.repository,f.run FROM ci_follow f JOIN repositories r ON r.name=f.repository
            WHERE r.paused=0 AND r.sample=0 AND f.next_check<=? AND
              (f.imported=0 OR EXISTS (
                SELECT 1 FROM delivery d JOIN events e USING(event_id)
                LEFT JOIN incidents i USING(case_id)
                WHERE e.kind='failure' AND d.source='github'
                  AND json_extract(d.identity,'$.repository')=f.repository COLLATE NOCASE
                  AND CAST(json_extract(d.identity,'$.run') AS TEXT)=f.run
                  AND (e.done=0 OR (i.status='waiting' AND i.deadline>?))))
            ORDER BY f.next_check, f.run LIMIT 1
        """, (now, now)).fetchone()
        if not row:
            return
        db.execute("UPDATE ci_follow SET next_check=? WHERE repository=? AND run=?", (now+600,*row))
    try:
        import_jobs(db, *row, following=True)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "Unexpected GitHub job data."
        with db:
            db.execute("UPDATE ci_follow SET error=? WHERE repository=? AND run=?", (message,*row))


def summaries(db):
    rows = db.execute("""
        SELECT i.case_id, i.status, t.details, e.received
        FROM incidents i JOIN timeline t ON t.case_id=i.case_id
        LEFT JOIN events e ON e.event_id=json_extract(t.details,'$.event_id')
        WHERE t.step='waiting_for_rerun' ORDER BY e.received DESC, t.seq DESC
    """)
    for row in rows:
        details = json.loads(row["details"])
        yield {"case_id": row["case_id"], "status": row["status"], "received": row["received"],
               "identity": details.get("identity", {}), "source": details.get("source", "fixture"),
               "diagnosis": details["diagnosis"]["label"]}


ASSETS = {
    "/": ("home.html", "text/html"),
    "/clerk.js": ("clerk.js", "text/javascript"),
    "/signup": ("login.html", "text/html"),
    "/login": ("login.html", "text/html"),
    "/symbols.svg": ("symbols.svg", "image/svg+xml"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/select.svg": ("select.svg", "image/svg+xml"),
    "/instrument-sans.woff2": ("instrument-sans.woff2", "font/woff2"),
    "/jetbrains-mono.woff2": ("jetbrains-mono.woff2", "font/woff2"),
    "/space-grotesk.woff2": ("space-grotesk.woff2", "font/woff2"),
    "/favicon.ico": ("icon.svg", "image/svg+xml"),
    "/base.css": ("base.css", "text/css"),
    "/site.css": ("site.css", "text/css"),
    "/site.js": ("site.js", "text/javascript"),
    "/shared.js": ("shared.js", "text/javascript"),
    "/reviews.js": ("reviews.js", "text/javascript"),
    "/workspace.js": ("workspace.js", "text/javascript"),
    "/workspace.css": ("workspace.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
    "/geist.woff2": ("geist.woff2", "font/woff2"),
    "/geist-mono.woff2": ("geist-mono.woff2", "font/woff2"),
}


PAGES = {"/activity", "/overview", "/repositories", "/pulls", "/pushes", "/runs", "/settings", "/inbox"}


class Handler(BaseHTTPRequestHandler):
    @property
    def clerk(self):
        return getattr(self.server, "clerk", None)

    @property
    def local(self):
        return getattr(self.server, "local", False)

    def workspace_id(self, session):
        if self.local:
            return "local"
        return workspaces.personal(self.server.path, self.clerk.issuer, session.subject).stem

    def session(self):
        if self.local:
            with closing(sqlite3.connect(self.server.path, timeout=5)) as db:
                row = db.execute("SELECT handle FROM github_connection WHERE id=1").fetchone()
            return Session(row[0] if row else "", False, float("inf"))
        if self.clerk and self.headers.get("Authorization"):
            return self.clerk.verify(self.headers, "http://" + self.headers["Host"])
        session = self.server.sessions.resolve(self.headers)
        if self.clerk and session and not session.sample:
            return None
        return session

    def html(self, content, use_clerk):
        if self.local:
            content = content.replace(b'<body', b'<body data-local', 1)
        if self.clerk and use_clerk:
            content = content.replace(b'<script src="/shared.js"', self.clerk.scripts + b'<script src="/shared.js"')
            content = content.replace(b'<body', b'<body data-clerk', 1)
        return self.respond(200, content, "text/html")

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *args):
        pass

    def respond(self, code, data, mime="application/json", cookie=None):
        content = json.dumps(data).encode() if mime == "application/json" else data
        self.send_response(code)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Type", mime if mime.startswith("font/") else mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        policy = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        if self.clerk and mime == "text/html" and b"data-clerk" in content:
            policy += self.clerk.policy
        self.send_header("Content-Security-Policy", policy)
        self.end_headers()
        self.wfile.write(content)

    def redirect(self, target):
        self.send_response(303)
        self.send_header("Location", target)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def database(self, session):
        path = self.server.sample_path if session.sample else self.server.path
        if session.subject:
            path = workspaces.personal(path, self.clerk.issuer, session.subject)
            db = connect(path)
            db.executescript(monitor.SCHEMA)
            return db
        db = sqlite3.connect(path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def do_GET(self):
        try:
            return self.web_get()
        except clerk_auth.Unavailable as exc:
            return self.respond(503, {"error": str(exc)})

    def web_get(self):
        if self.server.secret or self.headers.get("Host") not in (
                f"localhost:{self.server.server_port}", f"127.0.0.1:{self.server.server_port}"):
            return self.respond(404, {})
        url = urlsplit(self.path)
        if url.path == "/" and "incident" in parse_qs(url.query):
            return self.redirect("/inbox?" + url.query)
        if self.local and url.path == "/":
            return self.redirect("/overview")
        if self.local and url.path in ("/login","/signup") and (
                not self.clerk or "sample" in parse_qs(url.query) or "next" in parse_qs(url.query)):
            return self.redirect("/overview")
        if url.path in ASSETS:
            asset, mime = ASSETS[url.path]
            if self.clerk and asset == "login.html" and not (url.path == "/login" and "sample" in parse_qs(url.query)):
                asset = "clerk-login.html"
            content = files("ci_inbox").joinpath(asset).read_bytes()
            if self.server.demo and asset == "login.html":
                content = content.replace(b'<body ', b'<body data-demo ')
            if mime == "text/html":
                sample = url.path == "/login" and "sample" in parse_qs(url.query)
                return self.html(content, not sample)
            return self.respond(200, content, mime)
        session = self.session()
        if url.path in PAGES:
            if not self.clerk and not session:
                return self.redirect("/login?next=" + quote(self.path, safe="/"))
            asset = "index.html" if url.path == "/inbox" else "workspace.html"
            # The local dashboard never loads third-party identity scripts.
            return self.html(files("ci_inbox").joinpath(asset).read_bytes(),
                             not self.local and (not session or not session.sample))
        if url.path == "/api/session":
            return self.respond(200, {"handle": session.handle, "sample": session.sample,
                                      "authenticated": bool(session.subject)} if session else {})
        if not session:
            return self.respond(401, {"error": "Please sign in again."})
        if url.path == "/api/github/repositories" and (session.subject or (self.local and session.handle)):
            try:
                return self.respond(200, {"names": monitor.public_repositories(session.handle)})
            except (ValueError, KeyError, AttributeError, TypeError):
                return self.respond(502, {"error": "Could not list GitHub repositories. You can still paste a URL."})
        try:
            with closing(self.database(session)) as db:
                db.execute("PRAGMA query_only=ON")
                if url.path == "/api/workspace":
                    db.execute("BEGIN")
                    result = monitor.workspace(db, session.handle)
                    can_manage = self.local or bool(session.subject)
                    result["reviews"] = reviews.history(db) if can_manage else []
                    result["providers"] = reviews.providers() if can_manage else {}
                    if self.local:
                        result.update(local=True, githubConfigured=bool(self.clerk),
                                      worker=self.server.worker.is_alive(), model=self.server.model)
                    if can_manage:
                        result["pairing"] = {
                            "workspace": self.workspace_id(session),
                            "links": handoffs.public_links(db),
                        }
                    result["queued"] = [json.loads(row[0]) for row in db.execute("""
                        SELECT d.identity FROM delivery d JOIN events e USING(event_id)
                        WHERE d.source='github' AND e.done=0 AND e.kind='failure'
                    """)]
                    result.update(handle=session.handle, sample=session.sample, authenticated=bool(session.subject),
                                  demoOnly=self.server.demo, incidents=list(summaries(db)))
                    return self.respond(200, result)
                if url.path == "/api/incidents":
                    return self.respond(200, {"demo": session.sample, "items": list(summaries(db))})
                if url.path == "/api/incident":
                    case = parse_qs(url.query).get("id", [""])[0]
                    result = read_incident(db, case)
                    if result:
                        result["repair"] = handoffs.describe(db, result, self.local or bool(session.subject))
                    return self.respond(200 if result else 404, result)
        except sqlite3.Error:
            return self.respond(503, {"error": "Database unavailable"})
        self.respond(404, {})

    def workspace_post(self):
        host = self.headers.get("Host")
        if (host not in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")
                or self.headers.get("Origin") != "http://" + host
                or self.headers.get_content_type() != "application/json"
                or self.headers.get("Transfer-Encoding")):
            return self.respond(403, {"error": "Use the local workspace to make changes."})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096:
                return self.respond(413, {"error": "Invalid request size."})
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object.")
            if self.local and self.path == "/api/github/link":
                if not self.clerk:
                    raise ValueError("Configure Clerk to link a GitHub account.")
                verified = self.clerk.verify(self.headers, "http://" + host, fresh=True)
                if not verified:
                    return self.respond(401, {"error": "Reconnect through Clerk."})
                if not verified.handle:
                    return self.respond(409, {"error": "Link GitHub in Connected accounts, then retry."})
                with closing(sqlite3.connect(self.server.path)) as db, db:
                    db.execute("INSERT OR REPLACE INTO github_connection VALUES(1,?)", (verified.handle,))
                return self.respond(200, {"handle": verified.handle})
            if self.local and self.path == "/api/github/unlink":
                with closing(sqlite3.connect(self.server.path)) as db, db:
                    db.execute("DELETE FROM github_connection")
                    db.execute("UPDATE repositories SET scope='all' WHERE scope!='all'")
                return self.respond(200, {"ok":True})
            if self.local and self.path in ("/api/login", "/api/logout"):
                return self.respond(404, {})
            if self.path == "/api/login":
                sample = self.server.demo or data.get("sample") is True
                if self.clerk and not sample:
                    return self.respond(403, {"error": "Sign in with Clerk to access your workspace."})
                cookie = self.server.sessions.login(data.get("handle"), sample)
                self.server.sessions.logout(self.headers)
                return self.respond(200, {"ok": True}, cookie=cookie)
            if self.path == "/api/logout":
                return self.respond(200, {"ok": True}, cookie=self.server.sessions.logout(self.headers))
            session = self.session()
            if not session:
                return self.respond(401, {"error": "Please sign in again."})
            if self.path == "/api/repair":
                if not (self.local or session.subject):
                    return self.respond(403, {"error": "Sign in to manage a coding session."})
                with closing(self.database(session)) as db:
                    if data.get("action") in ("discover", "pair"):
                        name = monitor.repository_name(data.get("name"))
                        workspace = self.workspace_id(session)
                        return self.respond(200, discovery.handle(db,workspace,name,data))
                    link = data.get("link")
                    if not isinstance(link, str) or not link:
                        raise ValueError("Choose a paired coding session.")
                    if data.get("action") == "unlink":
                        with db:
                            db.execute("DELETE FROM coding_sessions WHERE id=?", (link,))
                    elif data.get("action") == "send" and data.get("confirm") is True:
                        handoffs.request(db, data["case_id"], link)
                    else:
                        raise ValueError("Confirm the agent handoff.")
                return self.respond(200, {"ok": True})
            if self.path == "/api/pr-review":
                if not (self.local or session.subject):
                    return self.respond(403, {"error": "Sign in to review a public pull request."})
                with closing(self.database(session)) as db:
                    return self.respond(200, reviews.review(db, data))
            if self.path != "/api/repositories":
                return self.respond(404, {})
            if ((self.local or session.subject) and not session.handle and data.get("action") in ("scope", "connect")
                    and data.get("scope") != "all"):
                raise ValueError("Link GitHub to monitor your personal activity.")
            name = monitor.repository_name(data.get("name"))
            action = data.get("action")
            if action in ("watch","unwatch") and not (self.local or session.subject):
                return self.respond(403, {"error": "Sign in to monitor PR failures."})
            with closing(self.database(session)) as db:
                if action == "import" and not session.sample:
                    count = import_jobs(db, name, data.get("run"))
                    return self.respond(200, {"name": name, "count": count})
                if action == "connect":
                    if session.sample:
                        raise ValueError("Switch to the local workspace to connect a public repository.")
                    name = monitor.register(db, name, data.get("scope"))
                elif action == "sync":
                    monitor.sync(db, name)
                else:
                    monitor.update(db, name, action, data.get("scope"))
            return self.respond(200, {"name": name})
        except clerk_auth.Unavailable as exc:
            return self.respond(503, {"error": str(exc)})
        except ValueError as error:
            return self.respond(400, {"error": str(error)})
        except (KeyError, TypeError, AttributeError, RecursionError):
            return self.respond(400, {"error": "Could not read repository data."})
        except sqlite3.Error:
            return self.respond(503, {"error": "Workspace unavailable. Try again."})

    def do_POST(self):
        if not self.server.secret:
            return self.workspace_post()
        if not self.server.secret or self.path != "/github":
            return self.respond(404, {})
        try:
            size = int(self.headers.get("Content-Length", 0))
        except ValueError:
            size = 0
        if not 0 < size <= 1024 * 1024 or self.headers.get("Transfer-Encoding"):
            return self.respond(413, {})
        body = self.rfile.read(size)
        try:
            with closing(sqlite3.connect(self.server.path, timeout=4)) as db:
                now = time.time()
                code, message = github_event(db, self.headers, body, self.server.secret, now)
            if code in (200, 202, 204) and self.headers.get("X-GitHub-Event") in (
                    "push", "pull_request", "workflow_run", "workflow_job"):
                # Only public, signed events may fan out to users watching that repository.
                repo = json.loads(body).get("repository", {})
                if repo.get("private") is False:
                    for path in workspaces.saved(self.server.path):
                        with closing(sqlite3.connect(path, timeout=4)) as db:
                            if db.execute("SELECT 1 FROM repositories WHERE name=? AND paused=0",
                                          (repo["full_name"],)).fetchone():
                                status, result = github_event(db, self.headers, body, self.server.secret, now)
                                if status == 202 or status >= 400:
                                    code, message = status, result
        except (TypeError, ValueError, KeyError, AttributeError):
            return self.respond(400, {"error": "Invalid webhook payload"})
        except sqlite3.Error:
            return self.respond(503, {"error": "Database unavailable"})
        if code == 204:
            return self.respond(204, b"", "text/plain")
        self.respond(code, {"message": message})


def local_worker(path, model, stopped):
    with closing(connect(path)) as db:
        run_worker(db, 3600, model, stopped=stopped)


def serve(path, port, *, secret=None, demo=False, local=False, model=None):
    from ci_inbox.demo import seed

    with closing(connect(path)) as db:
        db.executescript(monitor.SCHEMA)
    with TemporaryDirectory(prefix="ci-examples-") as folder, ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        server.path = path
        server.secret = secret
        server.demo = demo
        server.sessions = DemoSessions()
        server.local = local and not (demo or secret)
        server.clerk = None if demo or secret else clerk_auth.configured(optional=server.local)
        stopped = threading.Event()
        if server.local:
            server.model = getattr(model, "model", "Local rules")
            server.worker = threading.Thread(target=local_worker, args=(path,model,stopped), daemon=True)
            server.worker.start()
        elif not secret:
            server.sample_path = path if demo else Path(folder) / "examples.sqlite"
            with closing(connect(server.sample_path)) as db:
                db.executescript(monitor.SCHEMA)
                if not demo:
                    seed(db, None, time.time())
                monitor.seed_activity(db, time.time())
        if not secret:
            threading.Thread(target=monitor.poll, args=(path, stopped, follow_next),
                             kwargs={"local":server.local}, daemon=True).start()
            if not demo:
                threading.Thread(target=handoffs.relay, args=(path, stopped),
                                 kwargs={"local":server.local}, daemon=True).start()
        route = "/github" if secret else "/"
        print(f"Listening on http://127.0.0.1:{port}{route}", flush=True)
        try:
            server.serve_forever()
        finally:
            stopped.set()
            if server.local:
                server.worker.join(timeout=2)
