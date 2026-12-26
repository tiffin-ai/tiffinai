"""`tiffinai labs engine`: Tiffin AI for an editor, over stdin and stdout.

JSON-RPC 2.0, one message per line (UTF-8 JSON, no line breaks inside), at most ``MAX_MESSAGE`` bytes. stdout carries
only protocol messages; anything for people goes to stderr. The client starts with ``initialize``, naming the
protocol version it speaks; a different major version is refused. Every answer comes from the same code as the
command line: the engine checks, routes and prices nothing on its own, so an editor can't drift from the CLI.

What an editor shows beyond that is in `editor.py` (rules and checks), `panels.py` (setup, suggestions, context and
insights) and `playground.py` (templates and trying a rule out). They are loaded when they are first asked for.

Requests are answered in order, except ``session/send`` and ``session/escalate``, which run alongside so that
``$/cancel`` can stop them. While one runs, the engine sends ``session/event`` notifications: the agent's words and tools as they come.
"""

from __future__ import annotations

import json
import sys
import threading
from dataclasses import asdict
from typing import Any, Callable, TextIO

from . import __version__
from .project import NoGit

PROTOCOL = "1.1"  # 1.1 added what the VS Code extension 0.4 shows; a client asks `methods` what there is
MAX_MESSAGE = 1_000_000
# JSON-RPC's own codes, and ours above -32000.
PARSE, INVALID, NO_METHOD, BAD_PARAMS, INTERNAL = -32700, -32600, -32601, -32602, -32603
NOT_READY, TOO_BIG, VERSION, CANCELLED, NOT_FOUND, OVER_BUDGET = -32001, -32002, -32003, -32004, -32005, -32006


# Method -> the module and function that answer it: ``function(project, params) -> dict``.
ELSEWHERE = {
    "rules/list": ("editor", "rules_list"), "rules/read": ("editor", "rules_read"), "rules/draft": ("editor", "rules_draft"),
    "rules/save": ("editor", "rules_save"), "rules/mode": ("editor", "rules_mode"), "rules/replay": ("editor", "rules_replay"),
    "rules/forFile": ("editor", "rules_for_file"), "check/file": ("editor", "check_file"), "check/changes": ("editor", "check_changes"),
    "approvals/list": ("editor", "approvals_list"),
    "init/preview": ("panels", "init_preview"), "context/preview": ("panels", "context_preview"), "insights/get": ("panels", "insights_get"),
    "suggest/brief": ("panels", "suggest_brief"), "suggest/test": ("panels", "suggest_test"), "suggest/add": ("panels", "suggest_add"),
    "templates/list": ("playground", "templates_list"), "playground/examples": ("playground", "examples_list"),
    "playground/test": ("playground", "playground_test"),
}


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
            "project/info": self.info, "rules/validate": self.validate, "route/recommend": self.route,
            "providers/list": self.providers, "doctor/run": self.doctor,
            "session/start": self.session_start, "session/send": self.session_send,
            "session/escalate": self.session_escalate, "session/close": self.session_close,
            **{method: self._elsewhere(*where) for method, where in ELSEWHERE.items()},
        }

    def _elsewhere(self, module: str, name: str) -> Callable[[dict], Any]:
        def answer(params: dict) -> Any:
            from importlib import import_module

            return getattr(import_module(f".{module}", __package__), name)(self.project, params)

        return answer

    # --- transport ---------------------------------------------------------------------------------
    def send(self, message: dict) -> None:
        line = json.dumps(message, ensure_ascii=False)
        try:
            line.encode("utf-8")
        except UnicodeEncodeError:  # half a character, such as in a file name that is not UTF-8: escaped, JSON can say it
            line = json.dumps(message)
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
        if len(line.encode("utf-8", "replace")) > MAX_MESSAGE:
            self.answer(_id_of(line), error=Failure(TOO_BIG, f"Messages are at most {MAX_MESSAGE} bytes."))
            return True
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            self.send({"jsonrpc": "2.0", "id": None, "error": {"code": PARSE, "message": "Not JSON."}})
            return True
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            self.answer(message.get("id") if isinstance(message, dict) else None, error=Failure(INVALID, "Not a JSON-RPC 2.0 request."))
            return True
        method, id_, params = message["method"], message.get("id"), message.get("params") or {}
        if not isinstance(params, dict):
            self.answer(id_, error=Failure(BAD_PARAMS, "params must be an object."))
            return True
        if method == "$/cancel":
            self.cancel(params)
            return True
        if method not in self.methods:
            self.answer(id_, error=Failure(NO_METHOD, f"No method {method}."))
            return True
        if not self.ready and method != "initialize":
            self.answer(id_, error=Failure(NOT_READY, "Call initialize first."))
            return True
        if method in ("session/send", "session/escalate"):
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
        try:
            git = self.project.is_git
        except NoGit:
            git = None
        return {
            "root": str(self.project.root), "set_up": self.project.has_rule_inputs,
            "initialized": self.project.context_dir.is_dir(), "git": git, "delivery": delivery(self.project),
            "map_with_prompts": map_with_prompts(self.project),
            "routing": {"mode": limits.mode, "max_model": limits.max_model, "max_effort": limits.max_effort},
        }

    def validate(self, params: dict) -> dict:
        from .compile import build_rules

        result = build_rules(self.project)
        return {"errors": [str(e) for e in result.errors], "warnings": [str(w) for w in getattr(result, "warnings", [])]}

    def route(self, params: dict) -> dict:
        from .complexity import assess, assess_in
        from .index import Index
        from .routing import read_limits, recommend

        task = str(params["task"])
        limits = read_limits(project=self.project)
        if self.project.has_rule_inputs:
            from .panels import to_look_at

            with to_look_at(self.project) as project, Index(project.db_path) as index:
                assessment = assess_in(project, index, task, limits.protected, use_map=bool(params.get("map", True)))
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

        from .complexity import assess, named_files
        from .managed import Session
        from .routing import learned_for, read_limits

        limits = read_limits(project=self.project)
        automatic = bool(params.get("auto")) and not params.get("model") and limits.mode != "locked"
        set_up = self.project.has_rule_inputs

        def size(task: str):
            """With the files the task names: one of them can be in a folder you called sensitive."""
            return assess(task, [f for f in named_files(task) if (self.project.root / f).is_file()], protected=limits.protected)

        session = Session(str(self.project.root), limits, size,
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
        prompt = str(params["prompt"])
        self._within_budget(params)
        return self._streamed(params, lambda s, show: s.ask(prompt, show, params.get("model"), params.get("effort")))

    def _within_budget(self, params: dict) -> None:
        from .routing import budget_left

        over = budget_left(self._session(params).limits)
        if over and not params.get("override"):
            raise Failure(OVER_BUDGET, " ".join(over) + " Send again with override to go on.")

    def session_escalate(self, params: dict) -> dict:
        self._within_budget(params)
        return self._streamed(params, lambda s, show: s.escalate(show))

    def session_close(self, params: dict) -> dict:
        session = self.sessions.pop(str(params.get("session")), None)
        return {"resume": session.session_id if session else None}

    def cancel(self, params: dict) -> None:
        request = params.get("id")
        if not isinstance(request, (int, str)):
            return
        self.cancelled.add(request)
        proc = self.running.get(request)
        if proc is not None:
            _stop(proc)


def start() -> None:
    """Serve the project of the current folder over this process's stdin and stdout."""
    from .project import Project

    # Protocol messages are UTF-8 whatever the console's code page; one per line, \n only.
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    Engine(Project.find(), sys.stdout, sys.stderr).serve(sys.stdin)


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
