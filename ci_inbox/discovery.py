"""Read local project indexes. Never accept a checkout or CLI argument from a browser."""
from contextlib import closing
from dataclasses import dataclass
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
from urllib.parse import unquote, urlsplit

from ci_inbox import handoffs

_KEY = secrets.token_bytes(32)


def rows(index, query, args=()):
    if not index.is_file():
        return []
    try:
        uri = index.as_uri() + "?mode=ro"
        # An idle WAL database may need to create shared memory just to open.
        # Only read the main file directly when there is no outstanding WAL.
        wal = Path(str(index) + "-wal")
        if not wal.exists() and not Path(str(index) + "-shm").exists():
            uri += "&immutable=1"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as db:
            db.execute("PRAGMA query_only=ON")
            return db.execute(query, args).fetchall()
    except (sqlite3.Error, OSError):
        return []


def cursor_workspaces(home):
    for root in (home/"Library/Application Support/Cursor/User", home/".config/Cursor/User"):
        for config in (root/"workspaceStorage").glob("*/workspace.json"):
            try:
                folder = urlsplit(json.loads(config.read_text()).get("folder", ""))
                if folder.scheme == "file" and not folder.netloc:
                    yield Path(unquote(folder.path)), config.parent/"state.vscdb"
            except (OSError, ValueError, TypeError, AttributeError):
                continue


def roots(home):
    custom = os.getenv("INBOX_CHECKOUT_ROOTS", "")
    if custom:
        return [Path(p).expanduser() for p in custom.split(os.pathsep) if p]
    return [home / name for name in ("Projects","Developer","Code","src","Documents/GitHub","GitHub")] + [
        Path.cwd().parent, Path.cwd().parent.parent]


def local_paths(home, name, codex, opencode, cursor):
    owner, repo = name.split("/")
    for root in roots(home):
        yield root
        yield root / repo
        yield root / owner / repo
    # Index metadata can locate checkouts outside the standard project directories.
    for cwd, in rows(codex, """SELECT DISTINCT cwd FROM threads WHERE archived=0 AND
                     (lower(git_origin_url) IN (?,?,?) OR lower(rtrim(cwd,'/')) LIKE ?)
                     LIMIT 50""", (f"https://github.com/{name.lower()}", f"https://github.com/{name.lower()}.git",
                                    f"git@github.com:{name.lower()}.git", "%/" + repo.lower())):
        if isinstance(cwd, str):
            yield Path(cwd)
    for table in ("session_v2","session"):
        for cwd, in rows(opencode, f"""SELECT DISTINCT directory FROM {table}
                        WHERE lower(rtrim(directory,'/')) LIKE ? LIMIT 50""", ("%/"+repo.lower(),)):
            if isinstance(cwd, str):
                yield Path(cwd)
    for path, _ in cursor:
        if path.name.lower() == repo.lower():
            yield path


def indexed_sessions(path, codex, opencode, cursor, claude):
    directory = str(path)
    columns = {r[1] for r in rows(codex, "PRAGMA table_info(threads)")}
    extra = " AND agent_role IS NULL" if "agent_role" in columns else ""
    if "source" in columns:
        # Some desktop subagents have no agent_role. Their source is a JSON
        # object, while interactive threads use a plain string such as vscode.
        extra += """ AND CASE WHEN json_valid(source)
                     THEN json_type(source,'$.subagent') IS NULL ELSE 1 END"""
    if "attached_thread_parent_id" in columns:
        extra += " AND attached_thread_parent_id IS NULL"
    for sid, updated, branch, sha in rows(codex, f"""SELECT id,updated_at,git_branch,git_sha FROM threads
                WHERE cwd=? AND archived=0 {extra} ORDER BY updated_at DESC LIMIT 40""", (directory,)):
        yield "codex", sid, updated, branch, sha, None

    for table in ("session_v2", "session"):
        for sid, updated in rows(opencode, f"""SELECT id,time_updated FROM {table}
                WHERE directory=? AND parent_id IS NULL AND time_archived IS NULL
                ORDER BY time_updated DESC LIMIT 40""", (directory,)):
            yield "opencode", sid, updated, None, None, None

    # Claude filenames are session IDs. Do not open the JSONL transcripts.
    project = claude/"projects"/re.sub(r"[^a-zA-Z0-9]", "-", directory)
    if not project.is_symlink():
        for entry in project.glob("*.jsonl"):
            try:
                if not entry.is_symlink() and entry.is_file():
                    info = entry.stat()
                    yield "claude", entry.stem, info.st_mtime, None, None, getattr(info, "st_birthtime", None)
            except OSError:
                continue

    for folder, index in cursor:
        if folder != path:
            continue
        for key in ("selectedComposerIds","lastFocusedComposerIds"):
            for sid, in rows(index, f"""
                    SELECT item.value FROM ItemTable t, json_each(CAST(t.value AS TEXT),'$.{key}') item
                    WHERE t.key='composer.composerData' AND item.type='text' LIMIT 40"""):
                yield "cursor", sid, 0, None, None, None
        for sid, updated in rows(index, """
                SELECT json_extract(item.value,'$.composerId'),
                       coalesce(json_extract(item.value,'$.lastUpdatedAt'),json_extract(item.value,'$.createdAt'))
                FROM ItemTable t, json_each(CAST(t.value AS TEXT),'$.allComposers') item
                WHERE t.key='composer.composerData' AND NOT coalesce(json_extract(item.value,'$.isArchived'),0)
                ORDER BY 2 DESC LIMIT 40"""):
            yield "cursor", sid, updated, None, None, None


@dataclass(frozen=True)
class Match:
    agent: str
    session: str
    path: Path
    branch: str
    sha: str
    updated: float
    confidence: str
    recorded_branch: str | None
    recorded_sha: str | None

    def token(self, workspace, repo):
        # Recomputed on connection. Changing users, commits, directories or sessions invalidates it.
        body = json.dumps([workspace,repo,self.agent,self.session,str(self.path),self.branch,self.sha])
        return hmac.digest(_KEY,body.encode(),"sha256").hex()


def discover(repo, home=None):
    home = home or Path.home()
    codex_dir = Path(os.getenv("CODEX_HOME") or home/".codex").expanduser().absolute()
    versions = [p for p in codex_dir.glob("state_*.sqlite") if p.stem[6:].isdigit()]
    codex = max(versions, key=lambda p:int(p.stem[6:]), default=codex_dir/"state_5.sqlite")
    opencode = Path(os.getenv("XDG_DATA_HOME") or home/".local/share").expanduser().absolute()/"opencode/opencode.db"
    claude = Path(os.getenv("CLAUDE_CONFIG_DIR") or home/".claude")
    cursor = list(cursor_workspaces(home))
    checkouts, found = [], {}
    visited = set()
    for path in local_paths(home,repo,codex,opencode,cursor):
        try:
            if not path.is_absolute() or not (path/".git").exists():
                continue
            path = path.resolve(strict=True)
            if path in visited:
                continue
            visited.add(path)
            branch, sha = handoffs.checkout_state(path,repo)
            metadata = subprocess.check_output(
                ["git","-C",str(path),"log","-1","--format=%ct%n%P%n%(trailers:key=Co-authored-by,valueonly)",sha],
                stderr=subprocess.DEVNULL,timeout=4).decode(errors="replace").splitlines()
            if len(metadata)<2:
                continue
            stamp = int(metadata[0])
            parents = metadata[1].split()
            coauthors = {line.split()[0].lower() for line in metadata[2:] if line.strip()}
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            continue
        checkouts.append({"folder":path.name,"branch":branch,"commit":sha[:8]})
        for agent,sid,updated,recorded_branch,recorded_sha,created in indexed_sessions(path,codex,opencode,cursor,claude):
            if not handoffs.valid_session(agent,sid) or (recorded_branch and recorded_branch != branch):
                continue
            when = updated if isinstance(updated, (int,float)) else 0
            if when > 10**11:
                when /= 1000
            confidence = "folder"
            if recorded_sha == sha:
                confidence = "commit"
            elif (agent == "codex" and recorded_branch == branch and parents == [recorded_sha]
                  and abs(when-stamp) <= 300):
                confidence = "parent"
            elif not recorded_sha:
                nearby = abs(when-stamp) <= 1800
                spans_commit = created is not None and created <= stamp <= when
                if agent in coauthors and (nearby or spans_commit):
                    confidence = "coauthor"
                elif nearby:
                    confidence = "recent"
            found[agent,sid,path] = Match(agent,sid,path,branch,sha,when,confidence,
                                          recorded_branch,recorded_sha)
    order = {"commit":0,"coauthor":1,"parent":2,"recent":3,"folder":4}
    return checkouts, sorted(found.values(),key=lambda m:(order[m.confidence],-m.updated))[:40]


def recommended(matches, agent=None):
    """Suggest a unique match. Attribution never authorizes a send."""
    for signal in ("commit", "coauthor", "parent"):
        candidates = [m for m in matches if m.confidence == signal and (agent is None or m.agent == agent)]
        if candidates:
            return candidates[0] if len(candidates) == 1 else None


def handle(db, workspace, name, data):
    repo = db.execute("SELECT name FROM repositories WHERE name=? AND sample=0",(name,)).fetchone()
    if not repo:
        raise ValueError("Connect this repository before looking for local sessions.")
    name = repo[0]
    checkouts, matches = discover(name)
    if data["action"] == "discover":
        tools = {a:bool(handoffs.executable_for(a)) for a in handoffs.TOOLS}
        preferred = recommended(matches)
        by_agent = {agent: recommended(matches, agent) for agent in tools}
        return {"checkouts":checkouts, "tools":tools, "sessions":[
            dict(token=m.token(workspace,name),agent=m.agent,suffix=m.session[-6:],folder=m.path.name,
                 branch=m.branch,commit=m.sha[:8],updated=m.updated,match=m.confidence,
                 recommended=m == preferred, recommendedForAgent=m == by_agent[m.agent])
            for m in matches]}
    if data["action"] != "pair" or type(data.get("automatic")) is not bool or data.get("confirm") is not True:
        raise ValueError("Choose a session and confirm the handoff mode.")
    selected = next((m for m in matches if m.token(workspace,name) == data.get("token")), None)
    if not selected:
        raise ValueError("This session or commit changed. Scan again.")
    if not handoffs.executable_for(selected.agent):
        raise ValueError("This agent's CLI is unavailable. Install it and scan again.")
    handoffs.pair(db,name,selected.agent,selected.path,selected.session,data["automatic"],
                  expected=(selected.branch,selected.sha))
    return {"ok":True}
