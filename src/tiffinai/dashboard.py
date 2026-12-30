"""`tiffinai labs dashboard`: a local web page over the same engine the commands use.

Nothing here measures anything. Usage comes from `report`, experiments from `outcome`, so the page
and the commands always agree. This module finds the projects, remembers what `report` has read,
runs one experiment at a time, and serves one static page (dashboard.html).

It listens on this computer only, and sends nothing anywhere. Experiments spend the user's Claude
usage, so no other web page may start one: every API call needs the token from the address the
command prints, in a header other sites can't set, and the Host header must name this server.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from . import __version__, outcome, rework
from .chunk import load_chunks
from .project import CACHE_DIR, Project
from .report import FORMAT, ClaudeFolder, ProjectReport, SessionReport, analyse, analyse_all, claude_projects
from .settings import counting, map_with_prompts, set_counting

DEFAULT_PORT = 7717
MAX_BODY = 64 * 1024
LOG_LINES = 400
MODEL_NAME = re.compile(r"[A-Za-z0-9][\w.:/@\[\]-]{0,99}")
RUN_LIMITS = {"n": (1, 200), "repeats": (1, 20), "max_turns": (1, 500), "timeout_min": (1, 240)}


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class UsageCache:
    """What `report` read from each transcript, kept in SQLite: months of sessions take a while to
    read the first time, and a finished session never changes. An entry is dropped when its file or
    the report's format has changed."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.lock = threading.Lock()
        self.memory: dict[str, tuple[str, SessionReport]] = {}
        self.new = 0  # transcripts read from scratch since the server started
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS sessions (path TEXT PRIMARY KEY, stamp TEXT NOT NULL, data TEXT NOT NULL)")

    def _db(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=30)

    def read(self, transcript: Path) -> SessionReport:
        stat = transcript.stat()
        key, stamp = str(transcript), f"{FORMAT}:{stat.st_mtime_ns}:{stat.st_size}"
        with self.lock:
            known = self.memory.get(key)
            if known and known[0] == stamp:
                return known[1]
            db = self._db()
            try:
                row = db.execute("SELECT data FROM sessions WHERE path = ? AND stamp = ?", (key, stamp)).fetchone()
                if row:
                    report = SessionReport.from_dict(json.loads(row[0]))
                else:
                    report = analyse(transcript)
                    self.new += 1
                    with db:
                        db.execute("INSERT OR REPLACE INTO sessions VALUES (?, ?, ?)", (key, stamp, json.dumps(report.to_dict())))
            finally:
                db.close()
            self.memory[key] = (stamp, report)
            return report


@dataclass
class Entry:
    """A project the dashboard shows."""

    id: str
    root: Path
    folder: ClaudeFolder | None  # its Claude Code sessions, if it has any

    @property
    def uses_tiffin(self) -> bool:
        return (self.root / ".context").is_dir()

    def to_dict(self) -> dict:
        return {
            "id": self.id, "name": self.root.name or str(self.root), "path": str(self.root),
            "uses_tiffin": self.uses_tiffin, "is_git": (self.root / ".git").exists(),
            "sessions": self.folder.sessions if self.folder else 0,
        }


def project_id(root: Path) -> str:
    return hashlib.sha1(str(root).lower().encode()).hexdigest()[:10]


@dataclass
class Job:
    """The experiment that is running, or the last one that did."""

    project: Entry
    out_dir: Path
    runs: int
    started: float = field(default_factory=time.time)
    log: list[str] = field(default_factory=list)
    finished_runs: int = 0
    state: str = "running"  # running, stopping, done, failed
    error: str = ""
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    def note(self, message: str) -> None:
        if message.startswith(" "):  # the engine indents a run's result under its start line
            self.finished_runs += not message.strip().startswith("stopped")
        self.log.append(message)
        del self.log[:-LOG_LINES]

    @property
    def active(self) -> bool:
        return self.state in ("running", "stopping")

    def to_dict(self) -> dict:
        return {
            "project": self.project.to_dict(), "experiment": self.out_dir.name, "runs": self.runs,
            "finished_runs": self.finished_runs, "state": self.state, "error": self.error,
            "seconds": round(time.time() - self.started), "log": list(self.log),
        }


class Observatory:
    """Everything the API can do, without the HTTP."""

    def __init__(
        self,
        here: Project | None = None,
        home: Path | None = None,
        runner: outcome.Runner | None = None,
        cache: UsageCache | None = None,
    ):
        self.here = here
        self.home = home
        self.runner = runner
        self.cache = cache or UsageCache((home or Path.home()) / CACHE_DIR / "dashboard.db")
        self.job: Job | None = None
        self.job_lock = threading.Lock()

    # --- projects ---------------------------------------------------------------------------

    def entries(self) -> list[Entry]:
        found: dict[str, Entry] = {}
        if self.here:
            found[project_id(self.here.root)] = Entry(project_id(self.here.root), self.here.root, None)
        for folder in claude_projects(self.home):
            if folder.started_in.is_dir():
                key = project_id(folder.started_in)
                root = found[key].root if key in found else folder.started_in
                found[key] = Entry(key, root, folder)
        return sorted(found.values(), key=lambda e: (not e.uses_tiffin, e.root.name.lower()))

    def entry(self, key: str) -> Entry:
        for e in self.entries():
            if e.id == key:
                return e
        raise ApiError("No such project.", 404)

    # --- usage ------------------------------------------------------------------------------

    def usage(self, entries: list[Entry], days: int | None) -> ProjectReport:
        since = (date.today() - timedelta(days=days - 1)).isoformat() if days else None
        return analyse_all([e.folder for e in entries if e.folder], since=since, read=self.cache.read)

    def overview(self, days: int | None) -> dict:
        entries = self.entries()
        rows = []
        for e in entries:
            report = self.usage([e], days).to_dict()
            rows.append({**e.to_dict(), **{k: report[k] for k in ("sessions", "prompts", "prompts_with_map", "total_tokens", "turns", "last_seen")}})
        rows.sort(key=lambda r: -r["total_tokens"])
        return {"totals": self.usage(entries, days).to_dict(), "projects": rows, "experiments": self.experiments()[:5]}

    # --- the rules at work ------------------------------------------------------------------

    def rework(self, key: str, days: int | None) -> dict:
        """How the rules did in one project, or in the one with the most edits counted."""
        here = [e for e in self._roots() if rework.db_path(Project(e.root)).is_file() or e.uses_tiffin]
        reports = {e.id: self._rework_report(e, days) for e in here}
        chosen = key if key in reports else max(reports, key=lambda k: sum(r["edits"] for r in reports[k].rows), default="")
        return {
            "projects": [{**e.to_dict(), "has_numbers": bool(reports[e.id].rows)} for e in here], "project": chosen,
            "report": reports[chosen].to_dict() if chosen else None, "counting": counting(self.home),
        }

    def _rework_report(self, e: Entry, days: int | None) -> rework.Report:
        project = Project(e.root)
        since = (date.today() - timedelta(days=days - 1)).isoformat() if days else ""
        return rework.load(project, since, counting(self.home), load_chunks(project.context_dir, project.root)[0])

    def _roots(self) -> list[Entry]:
        """The projects by their top folder, each once: a session may have started in a subfolder."""
        found = {}
        for e in self.entries():
            project = Project.find(e.root)
            found.setdefault(project.root, self._entry_for(e, project))
        return list(found.values())

    def rework_stored(self, key: str) -> dict:
        return rework.stored(Project(self._root_entry(key).root))

    def rework_delete(self, data: dict) -> dict:
        return {"deleted": rework.delete(Project(self._root_entry(str(data.get("project"))).root))}

    def rework_counting(self, data: dict) -> dict:
        if not isinstance(data.get("on"), bool):
            raise ApiError("on must be true or false.")
        set_counting(data["on"], self.home)
        return {"counting": counting(self.home)}

    def overhead(self, key: str) -> dict:
        """What Tiffin AI would add to a session of one project."""
        from .overhead import expected  # it loads the MCP SDK, which takes a moment

        project = Project(self._root_entry(key).root)
        if not project.db_path.exists():
            raise ApiError("Tiffin AI is not set up in this project.", 404)
        return expected(project)

    # --- experiments --------------------------------------------------------------------------

    def experiments(self) -> list[dict]:
        found = []
        seen: set[Path] = set()
        for e in self.entries():
            project = Project.find(e.root)  # a session may have started in a subfolder
            if project.root in seen:
                continue
            seen.add(project.root)
            for folder in outcome.saved_evals(project):
                try:
                    report = outcome.load_report(folder)
                except (ValueError, KeyError, TypeError, OSError):
                    continue  # not one of ours, or half-written
                found.append(self._card(self._entry_for(e, project), folder, report))
        return sorted(found, key=lambda x: x["id"], reverse=True)

    @staticmethod
    def _entry_for(e: Entry, project: Project) -> Entry:
        return e if e.root == project.root else Entry(project_id(project.root), project.root, None)

    def _card(self, e: Entry, folder: Path, report: outcome.OutcomeReport) -> dict:
        return {
            "id": folder.name, "project": e.to_dict(), "conditions": report.conditions,
            "tasks": len(report.tasks) or len({c.hash for c in report.cases}),
            "repeats": int(report.options.get("repeats") or 1),
            "finished": len(report.paired()), "version": report.version, "stopped": report.stopped,
            "setups": report.setups(), "summary": [report.summary(n) for n in report.conditions],
            "runs_left": outcome.runs_left(report) if report.tasks else 0,
        }

    def _folder(self, e: Entry, experiment: str) -> Path:
        """One of the project's own saved evals: the name is matched against a listing, never joined to a path."""
        for folder in outcome.saved_evals(Project.find(e.root)):
            if folder.name == experiment:
                return folder
        raise ApiError("No such experiment.", 404)

    def _root_entry(self, key: str) -> Entry:
        for e in self.entries():
            project = Project.find(e.root)
            if key in (e.id, project_id(project.root)):
                return self._entry_for(e, project)
        raise ApiError("No such project.", 404)

    def experiment(self, key: str, experiment: str) -> dict:
        e = self._root_entry(key)
        folder = self._folder(e, experiment)
        report = outcome.load_report(folder)
        return {**json.loads(report.to_json()), "card": self._card(e, folder, report), "text": report.render()}

    def export(self, key: str, experiment: str, fmt: str) -> tuple[str, str]:
        report = outcome.load_report(self._folder(self._root_entry(key), experiment))
        writers = {"json": ("application/json", report.to_json), "csv": ("text/csv", report.to_csv), "html": ("text/html", report.to_html)}
        if fmt not in writers:
            raise ApiError("Export as json, csv or html.")
        kind, write = writers[fmt]
        return kind, write()

    def _options(self, data: dict) -> tuple[outcome.Options, int]:
        numbers = {}
        for name, (low, high) in RUN_LIMITS.items():
            value = data.get(name)
            if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
                raise ApiError(f"{name} must be a whole number from {low} to {high}.")
            numbers[name] = value
        conditions = data.get("conditions")
        if not isinstance(conditions, list) or not conditions or not all(isinstance(c, str) for c in conditions):
            raise ApiError("Choose at least one condition.")
        model = str(data.get("model") or "").strip()
        if model and not MODEL_NAME.fullmatch(model):  # it becomes a command-line argument
            raise ApiError("That doesn't look like a model name.")
        opts = outcome.Options(
            conditions=tuple(dict.fromkeys(conditions)), repeats=numbers["repeats"], max_turns=numbers["max_turns"],
            timeout_s=numbers["timeout_min"] * 60, model=model or None,
        )
        return opts, numbers["n"]

    def plan(self, data: dict) -> dict:
        project = Project.find(self._root_entry(str(data.get("project"))).root)
        opts, n = self._options(data)
        plan = outcome.plan_outcome(project, list(opts.conditions), n=n, repeats=opts.repeats)
        typical = outcome.typical_cost(project, opts.model)
        return {
            "tasks": [{"hash": t.hash[:7], "subject": t.subject, "files": t.files} for t in plan.tasks],
            "runs": plan.runs, "warnings": plan.warnings, "cost_per_run": typical,
            "cost": typical * plan.runs if typical else None,
        }

    def start(self, data: dict) -> dict:
        e = self._root_entry(str(data.get("project")))
        project = Project.find(e.root)
        opts, n = self._options(data)
        opts.map = map_with_prompts(project)
        plan = outcome.plan_outcome(project, list(opts.conditions), n=n, repeats=opts.repeats)
        out_dir = project.cache_dir / "eval" / time.strftime("outcome-%Y%m%d-%H%M%S")
        return self._launch(e, project, out_dir, plan.runs, plan.tasks, opts, None)

    def resume(self, data: dict) -> dict:
        e = self._root_entry(str(data.get("project")))
        project = Project.find(e.root)
        folder = self._folder(e, str(data.get("experiment")))
        saved = outcome.load_report(folder)
        outcome.check_resumable(project, saved)
        left = outcome.runs_left(saved)
        if not left:
            raise ApiError("That experiment is already complete.")
        return self._launch(e, project, folder, left, saved.tasks, outcome.options_of(saved), saved)

    def _launch(self, e: Entry, project: Project, out_dir: Path, runs: int, tasks: list, opts: outcome.Options, saved) -> dict:
        with self.job_lock:
            if self.job and self.job.active:
                raise ApiError("An experiment is already running. Runs go one at a time, so they don't slow each other down.", 409)
            found = outcome.find_claude("claude")
            if not found:
                raise ApiError("Claude Code's CLI (`claude`) was not found on this computer.")
            opts.claude = found
            job = Job(e, out_dir, runs)

            def work() -> None:
                try:
                    report = outcome.run_outcome(
                        project, tasks, opts, runner=self.runner or outcome.run_claude, out_dir=out_dir,
                        progress=job.note, resume=saved, stop=job.stop.is_set,
                    )
                    job.log.append(report.stopped or "Finished.")
                    job.state = "done"
                except Exception as exc:  # noqa: BLE001 - shown on the page
                    job.error, job.state = f"{type(exc).__name__}: {exc}", "failed"

            job.thread = threading.Thread(target=work, name="experiment", daemon=True)
            self.job = job
            job.thread.start()
        return job.to_dict()

    def stop(self) -> dict:
        if not self.job or not self.job.active:
            raise ApiError("No experiment is running.")
        self.job.state = "stopping"
        self.job.stop.set()
        return self.job.to_dict()


# --- HTTP ------------------------------------------------------------------------------------------


def page() -> bytes:
    return resources.files(__package__).joinpath("dashboard.html").read_bytes()


def _days(query: dict[str, list[str]]) -> int | None:
    raw = query.get("days", ["all"])[0]
    if raw == "all":
        return None
    if not raw.isdigit() or not 1 <= int(raw) <= 3650:
        raise ApiError("days must be a number, or all.")
    return int(raw)


def make_server(observatory: Observatory, port: int = DEFAULT_PORT, token: str | None = None) -> ThreadingHTTPServer:
    token = token or secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        server_version = f"tiffinai/{__version__}"
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args: Any) -> None:
            pass  # the terminal stays readable

        def _send(self, status: int, kind: str, body: bytes, extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for name, value in (extra or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: Any, status: int = 200) -> None:
            self._send(status, "application/json", json.dumps(data).encode())

        def _local(self) -> bool:
            """Refuse a site that points its own name at 127.0.0.1 to get around the browser's origin rules."""
            return self.headers.get("Host") in self.server.hosts  # type: ignore[attr-defined]

        def _handle(self, method: str) -> None:
            url = urlsplit(self.path)
            try:
                if not self._local():
                    raise ApiError("Open the dashboard at the address the command printed.", 403)
                if method == "GET" and url.path == "/":
                    csp = (
                        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; "
                        "img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
                    )
                    self._send(200, "text/html", page(), {"Content-Security-Policy": csp})
                    return
                if not secrets.compare_digest(self.headers.get("X-Tiffinai-Token", "").encode(), token.encode()):
                    raise ApiError("This page has lost its access. Open the address the command printed.", 401)
                routes = GET_ROUTES if method == "GET" else POST_ROUTES
                route = routes.get(url.path)
                if not route:
                    raise ApiError("Not found.", 404)
                if method == "GET":
                    result = route(observatory, parse_qs(url.query))
                else:
                    result = route(observatory, self._body())
                if isinstance(result, tuple):
                    self._send(200, result[0], result[1].encode("utf-8"))
                else:
                    self._json(result)
            except ApiError as exc:
                self._json({"error": str(exc)}, exc.status)
            except ValueError as exc:  # the engine's own messages, written for the user
                self._json({"error": str(exc)}, 400)
            except (BrokenPipeError, ConnectionError):
                pass  # the page was closed or reloaded
            except Exception as exc:  # noqa: BLE001 - one bad request must not end the server
                self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

        def _body(self) -> dict:
            size = self.headers.get("Content-Length", "")
            if not size.isdigit() or int(size) > MAX_BODY:
                self.close_connection = True
                raise ApiError("Bad request size.", 413)
            try:
                data = json.loads(self.rfile.read(int(size)) or b"{}")
            except ValueError:
                raise ApiError("The request is not valid JSON.")
            if not isinstance(data, dict):
                raise ApiError("The request must be a JSON object.")
            return data

        def do_GET(self) -> None:  # noqa: N802
            self._handle("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._handle("POST")

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    actual = server.server_address[1]
    server.hosts = {f"127.0.0.1:{actual}", f"localhost:{actual}"}  # type: ignore[attr-defined]
    # After the #, so the token never reaches a server log or another site.
    server.address = f"http://127.0.0.1:{actual}/#token={token}"  # type: ignore[attr-defined]
    return server


def _one(query: dict[str, list[str]], name: str) -> str:
    return query.get(name, [""])[0]


def _usage_route(o: Observatory, q: dict[str, list[str]]) -> dict:
    key = _one(q, "project")
    entries = [o.entry(key)] if key and key != "all" else o.entries()
    return o.usage(entries, _days(q)).to_dict()


GET_ROUTES: dict[str, Callable[[Observatory, dict], Any]] = {
    "/api/projects": lambda o, _q: {"projects": [e.to_dict() for e in o.entries()], "version": __version__},
    "/api/status": lambda o, _q: {"read": o.cache.new, "job": o.job.to_dict() if o.job else None},
    "/api/overview": lambda o, q: o.overview(_days(q)),
    "/api/usage": _usage_route,
    "/api/overhead": lambda o, q: o.overhead(_one(q, "project")),
    "/api/rework": lambda o, q: o.rework(_one(q, "project"), _days(q)),
    "/api/rework/stored": lambda o, q: o.rework_stored(_one(q, "project")),
    "/api/experiments": lambda o, _q: {"experiments": o.experiments()},
    "/api/experiment": lambda o, q: o.experiment(_one(q, "project"), _one(q, "id")),
    "/api/export": lambda o, q: o.export(_one(q, "project"), _one(q, "id"), _one(q, "format")),
}
POST_ROUTES: dict[str, Callable[[Observatory, dict], Any]] = {
    "/api/plan": lambda o, d: o.plan(d),
    "/api/start": lambda o, d: o.start(d),
    "/api/resume": lambda o, d: o.resume(d),
    "/api/stop": lambda o, _d: o.stop(),
    "/api/rework/counting": lambda o, d: o.rework_counting(d),
    "/api/rework/delete": lambda o, d: o.rework_delete(d),
}


def serve_dashboard(project: Project, port: int, announce: Callable[[str], None], open_page: Callable[[str], Any] | None) -> None:
    """Run until Ctrl+C. A running experiment finishes its current run first, so nothing is lost."""
    observatory = Observatory(project)
    server = make_server(observatory, port)
    announce(f"Dashboard: {server.address}")  # type: ignore[attr-defined]
    announce("It runs on this computer only. Press Ctrl+C to stop it.")
    if open_page:
        open_page(server.address)  # type: ignore[attr-defined]
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        job = observatory.job
        if job and job.active and job.thread:
            job.stop.set()
            announce("Waiting for the experiment's current run to finish (it can be resumed). Ctrl+C again quits now.")
            try:
                while job.thread.is_alive():
                    job.thread.join(0.5)
            except KeyboardInterrupt:
                pass
    finally:
        server.server_close()
