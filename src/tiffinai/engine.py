"""`tiffinai labs engine`: Tiffin AI for an editor, over stdin and stdout.

JSON-RPC 2.0, one message per line (UTF-8 JSON, no line breaks inside), at most ``MAX_MESSAGE`` bytes. stdout carries
only protocol messages; anything for people goes to stderr. The client starts with ``initialize``, naming the
protocol version it speaks; a different major version is refused. Every answer comes from the same code as the
command line: the engine checks, routes and prices nothing on its own, so an editor can't drift from the CLI.

Requests are answered in order, except ``session/send``, which runs alongside so that ``$/cancel`` can stop it.
While it runs, the engine sends ``session/event`` notifications: the agent's words and tools as they come.
"""

from __future__ import annotations

import json
import sys
import threading
from dataclasses import asdict
from typing import Any, Callable, TextIO

from . import __version__

PROTOCOL = "1.0"
MAX_MESSAGE = 1_000_000
# JSON-RPC's own codes, and ours above -32000.
PARSE, INVALID, NO_METHOD, BAD_PARAMS, INTERNAL = -32700, -32600, -32601, -32602, -32603
NOT_READY, TOO_BIG, VERSION, CANCELLED, NOT_FOUND, OVER_BUDGET = -32001, -32002, -32003, -32004, -32005, -32006


class Failure(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class Engine:
    def __init__(self, project, out: TextIO = sys.stdout, err: TextIO = sys.stderr, runner=None):
        self.project = project
        self.out, self.err = out, err
        self.lock = threading.Lock()
        self.ready = False
        self.sessions: dict[str, Any] = {}
        self.running: dict[Any, Any] = {}  # request id -> process to stop
        self.cancelled: set[Any] = set()
        self.runner = runner  # for tests: stands in for starting Claude Code
        self.methods: dict[str, Callable[[dict], Any]] = {
            "initialize": self.initialize, "shutdown": self.shutdown,
            "project/info": self.info, "rules/list": self.rules, "rules/validate": self.validate,
            "rules/draft": self.rule_draft, "rules/save": self.rule_save,
            "check/file": self.check_file, "context/preview": self.context, "route/recommend": self.route,
            "providers/list": self.providers, "doctor/run": self.doctor,
            "session/start": self.session_start, "session/send": self.session_send,
            "session/escalate": self.session_escalate, "session/close": self.session_close,
        }

    # --- transport ---------------------------------------------------------------------------------
    def send(self, message: dict) -> None:
        line = json.dumps(message, ensure_ascii=False)
        with self.lock:
            self.out.write(line + "\n")
            self.out.flush()

    def answer(self, id_: Any, result: Any = None, error: Failure | None = None) -> None:
        if id_ is None:
            return  # a notification gets no answer
        if error:
            self.send({"jsonrpc": "2.0", "id": id_, "error": {"code": error.code, "message": str(error)}})
        else:
            self.send({"jsonrpc": "2.0", "id": id_, "result": result})

    def notify(self, method: str, params: dict) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def handle(self, line: str) -> bool:
        """One message. False once the client asked the engine to stop."""
        if len(line.encode("utf-8")) > MAX_MESSAGE:
            self.answer(_id_of(line), error=Failure(TOO_BIG, f"Messages are at most {MAX_MESSAGE} bytes."))
            return True
        try:
            message = json.loads(line)
        except ValueError:
            self.send({"jsonrpc": "2.0", "id": None, "error": {"code": PARSE, "message": "Not JSON."}})
            return True
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            self.answer(message.get("id") if isinstance(message, dict) else None, error=Failure(INVALID, "Not a JSON-RPC 2.0 request."))
            return True
        method, id_, params = message["method"], message.get("id"), message.get("params") or {}
        if method == "$/cancel":
            self.cancel(params)
            return True
        if not isinstance(params, dict):
            self.answer(id_, error=Failure(BAD_PARAMS, "params must be an object."))
            return True
        if method not in self.methods:
            self.answer(id_, error=Failure(NO_METHOD, f"No method {method}."))
            return True
        if not self.ready and method != "initialize":
            self.answer(id_, error=Failure(NOT_READY, "Call initialize first."))
            return True
        if method == "session/send":
            threading.Thread(target=self._call, args=(method, id_, params), daemon=True).start()
            return True
        self._call(method, id_, params)
        return method != "shutdown"

    def _call(self, method: str, id_: Any, params: dict) -> None:
        try:
            self.answer(id_, self.methods[method]({**params, "_id": id_}))
        except Failure as failure:
            self.answer(id_, error=failure)
        except (KeyError, TypeError, ValueError) as error:
            self.answer(id_, error=Failure(BAD_PARAMS, str(error)))
        except Exception as error:  # noqa: BLE001 - the engine must keep serving
            print(f"tiffinai engine: {method} failed: {error!r}", file=self.err)
            self.answer(id_, error=Failure(INTERNAL, f"{method} failed: {error}"))

    def serve(self, stream: TextIO = sys.stdin) -> None:
        for line in stream:
            if line.strip() and not self.handle(line.strip()):
                break

    # --- methods -----------------------------------------------------------------------------------
    def initialize(self, params: dict) -> dict:
        wanted = str(params.get("protocolVersion", PROTOCOL))
        if wanted.split(".")[0] != PROTOCOL.split(".")[0]:
            raise Failure(VERSION, f"This engine speaks protocol {PROTOCOL}; the client asked for {wanted}.")
        self.ready = True
        return {"protocolVersion": PROTOCOL, "engine": __version__, "methods": sorted(self.methods)}

    def shutdown(self, params: dict) -> None:
        for proc in list(self.running.values()):
            _stop(proc)
        return None

    def info(self, params: dict) -> dict:
        from .routing import read_limits
        from .settings import delivery, map_with_prompts

        limits = read_limits(project=self.project)
        return {
            "root": str(self.project.root), "set_up": self.project.has_rule_inputs, "delivery": delivery(self.project),
            "map_with_prompts": map_with_prompts(self.project),
            "routing": {"mode": limits.mode, "max_model": limits.max_model, "max_effort": limits.max_effort},
        }

    def rules(self, params: dict) -> dict:
        from .compile import inspect_rules, rule_files
        from .project import CONTEXT_DIR

        result = inspect_rules(rule_files(self.project))
        return {
            "rules": [{
                "id": c.id, "source": c.source, "kind": c.kind or "guidance",
                "mode": None if not c.enforced else "trial" if c.trial else "block", "paths": c.paths,
                "owner": c.owner if isinstance(c.owner, str) else None, "review_by": c.review_by if isinstance(c.review_by, str) else None,
                "why": c.why, "description": c.description, "priority": c.priority,
            } for c in result.chunks if c.source.startswith(f"{CONTEXT_DIR}/")],
            "broken": result.rejected,
        }

    def validate(self, params: dict) -> dict:
        from .compile import build_rules

        result = build_rules(self.project)
        return {"errors": [str(e) for e in result.errors], "warnings": [str(w) for w in getattr(result, "warnings", [])]}

    def _draft(self, params: dict):
        """A rule from an editor's answers, by the code `tiffinai rule add` uses: a literal is escaped and matched as
        a whole name, a pattern is checked, and new checks start on trial."""
        from .authoring import Draft, check_pattern, clean_paths, literal_pattern, suggest_id

        literal, pattern = str(params.get("literal") or ""), str(params.get("pattern") or "")
        if literal and not pattern:
            pattern = literal_pattern(literal)
        if pattern:
            pattern = check_pattern(pattern)
        message, why = str(params.get("message") or ""), str(params.get("why") or "")
        return Draft(
            id=str(params.get("id") or suggest_id(literal or pattern, str(params.get("instead") or ""))),
            description=str(params.get("description") or message or why)[:200], why=why, body=str(params.get("text") or message or why),
            paths=clean_paths([str(x) for x in params.get("paths") or []]), kind="grep" if pattern else "",
            pattern=pattern, message=message, trial=params.get("trial", True) is not False,
        )

    def rule_draft(self, params: dict) -> dict:
        from .authoring import DraftError, validate

        try:
            draft = self._draft(params)
            checked = validate(self.project, draft)
        except DraftError as error:
            return {"ok": False, "error": str(error)}
        return {"ok": True, "path": draft.rel, "text": draft.text(), "warnings": checked.warnings}

    def rule_save(self, params: dict) -> dict:
        """Write the rule; never over a file that exists."""
        from .authoring import DraftError, save, validate

        try:
            draft = self._draft(params)
            validate(self.project, draft)
            path = save(self.project, draft)
        except (DraftError, FileExistsError) as error:
            return {"ok": False, "error": str(error)}
        return {"ok": True, "path": self.project.rel(path)}

    def check_file(self, params: dict) -> dict:
        """What the rules find in the new lines of one file, as `tiffinai check <file>` does. No command runs."""
        from .contribution import CheckError, make_plan, run_plan, to_json

        rel = self.project.rel(str(params["path"]))
        try:
            report = run_plan(make_plan(self.project, [rel]), lambda _rule: False)
        except CheckError as error:
            return {"violations": [], "note": str(error)}
        return json.loads(to_json(report))

    def context(self, params: dict) -> dict:
        from .compile import refresh_rules
        from .index import Index
        from .route import DELIVERIES, build_context
        from .settings import delivery, map_with_prompts

        chosen = DELIVERIES[delivery(self.project)]
        with Index(self.project.db_path) as index:
            refresh_rules(self.project, index)
            ctx = build_context(self.project, index, str(params.get("task", "")), with_map=map_with_prompts(self.project),
                                guess_files=False, agent="claude", delivery=chosen)
        return {
            "delivery": chosen.name, "text": ctx.render(), "tokens": ctx.tokens, "budget": chosen.prompt,
            "rules": [{"id": p.chunk.id, "why": p.why} for p in ctx.picked],
            "left_out": [{"id": p.chunk.id, "why": "did not fit the budget"} for p in ctx.overflow],
            "map": [e.path for e in ctx.map],
        }

    def route(self, params: dict) -> dict:
        from .complexity import assess, assess_in
        from .index import Index
        from .routing import read_limits, recommend

        task = str(params["task"])
        limits = read_limits(project=self.project)
        if self.project.has_rule_inputs:
            with Index(self.project.db_path) as index:
                assessment = assess_in(self.project, index, task, limits.protected, use_map=bool(params.get("map", True)))
        else:
            assessment = assess(task, protected=limits.protected)
        return recommend(assessment, str(params.get("agent", "claude")), limits, params.get("model"), params.get("effort")).to_json()

    def providers(self, params: dict) -> list:
        from .providers import detect

        return [p.to_json() for p in detect()]

    def doctor(self, params: dict) -> Any:
        from .doctor import diagnose, to_json

        return json.loads(to_json(diagnose(self.project)))

    def session_start(self, params: dict) -> dict:
        import uuid

        from .complexity import assess
        from .managed import Session
        from .routing import learned_for, read_limits

        limits = read_limits(project=self.project)
        automatic = bool(params.get("auto")) and not params.get("model") and limits.mode != "locked"
        set_up = self.project.has_rule_inputs
        session = Session(str(self.project.root), limits, lambda task: assess(task, protected=limits.protected),
                          automatic=automatic, model=params.get("model"), effort=params.get("effort"),
                          verify=str(params["verify"]) if params.get("verify") else None,
                          auto_escalate=bool(params.get("autoEscalate")) and automatic,
                          project=self.project if set_up else None, learned=learned_for(self.project, limits) if set_up else {})
        if self.runner:
            session.run = self.runner
        key = uuid.uuid4().hex
        self.sessions[key] = session
        return {"session": key, "automatic": automatic}

    def _session(self, params: dict):
        session = self.sessions.get(str(params.get("session")))
        if session is None:
            raise Failure(NOT_FOUND, "No such session.")
        return session

    def _streamed(self, params: dict, ask: Callable) -> dict:
        session, key = self._session(params), str(params.get("session"))
        request = params.get("_id")
        original = session.run

        def tracked(cmd, cwd):
            if self.runner:
                yield from original(cmd, cwd)
                return
            import subprocess

            proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace")
            self.running[request] = proc
            try:
                yield from proc.stdout
            finally:
                proc.wait()
                self.running.pop(request, None)

        session.run = tracked
        try:
            turn = ask(session, lambda text: self.notify("session/event", {"session": key, "request": request, "text": text}))
        finally:
            session.run = original
        if turn is None:
            raise Failure(BAD_PARAMS, "Nothing to escalate: already tried once, or above your ceiling.")
        if request in self.cancelled:
            self.cancelled.discard(request)
            raise Failure(CANCELLED, "Cancelled.")
        data = asdict(turn)
        data["model_confirmed"] = turn.model_confirmed
        data["spent"] = session.spent()
        return data

    def session_send(self, params: dict) -> dict:
        from .routing import budget_left

        prompt = str(params["prompt"])
        over = budget_left(self._session(params).limits)
        if over and not params.get("override"):
            raise Failure(OVER_BUDGET, " ".join(over) + " Send again with override to go on.")
        return self._streamed(params, lambda s, show: s.ask(prompt, show, params.get("model"), params.get("effort")))

    def session_escalate(self, params: dict) -> dict:
        return self._streamed(params, lambda s, show: s.escalate(show))

    def session_close(self, params: dict) -> dict:
        session = self.sessions.pop(str(params.get("session")), None)
        return {"resume": session.session_id if session else None}

    def cancel(self, params: dict) -> None:
        self.cancelled.add(params.get("id"))
        proc = self.running.get(params.get("id"))
        if proc is not None:
            _stop(proc)


def _stop(proc) -> None:
    try:
        proc.terminate()
    except OSError:
        pass


def _id_of(line: str) -> Any:
    """The id of a message too big to read whole, if it says it near its start."""
    import re

    match = re.search(r'"id"\s*:\s*("[^"]{0,64}"|\d{1,18})', line[:200])
    return json.loads(match.group(1)) if match else None
