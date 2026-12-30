"""The `tiffinai` command."""

from __future__ import annotations

import functools
import io
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import List, Optional

import typer

from . import __version__, bench, contribution, outcome, rework, savings, study
from .approval import Approvals, named_files, visible
from .chunk import Chunk, load_chunks
from .codex_usage import read_codex_ledger
from .compile import BuildResult, build_rules, refresh_rules, rule_notices
from .contribution import in_ci
from .doctor import count_rules, diagnose, integrations, rule_lines, worst
from .doctor import to_json as doctor_json
from .doctor import to_text as doctor_text
from .evaluate import score_map
from .export import TARGETS, export
from .history import learn as learn_history
from .history import refresh as refresh_history
from .history import render_map, task_map
from .hooks import file_hook, helper_hook, prompt_hook
from .importer import apply_import, expand_sources, names, plan_import
from .index import Index
from .install import install_claude_hooks, install_codex_hooks, install_codex_mcp, install_mcp_config
from .project import CACHE_DIR, CONTEXT_DIR, Project, run_git
from .mine import Mined, MineError, fetch, github_repo, group, load, parse, themes, write_drafts
from .replay import ReplayError, find_rule, pattern_rule, replay
from .report import analyse, analyse_all, claude_folders, claude_projects, latest_transcript
from .route import DEFAULT_BUDGET, build_context
from .scaffold import init_project
from .settings import (
    DELIVERY_NAMES, auto_import_enabled, configure_auto_import, counting, delivery, map_with_prompts, own_file, project_file,
    set_counting, set_delivery, set_map_with_prompts,
)
from .text import estimate_tokens

app = typer.Typer(
    help="Tiffin AI helps contributors get it right before maintainers have to ask. Start with: tiffinai check",
    no_args_is_help=True,
    add_completion=False,
)
hook_app = typer.Typer(help="Entry points for Claude Code hooks (called by Claude Code, not by you).")
app.add_typer(hook_app, name="hook", hidden=True)
labs_app = typer.Typer(
    help="Experimental: measuring usage, cost and results. These can change or go away between releases.",
    no_args_is_help=True,
)
app.add_typer(labs_app, name="labs")
eval_app = typer.Typer(help="Measure how well Tiffin AI works on this repo.", no_args_is_help=True)
bench_app = typer.Typer(
    help="Run the outcome eval on other people's repos, judged by their own tests in Docker.", no_args_is_help=True
)


def _moved(name: str) -> str:
    return f"`tiffinai {name}` is now `tiffinai labs {name}`; the old name will be removed in a later release."


def _moved_callback(name: str):
    def notice() -> None:
        typer.secho(_moved(name), err=True)

    return notice


def labs_command(name: str):
    """Put a command under `tiffinai labs`, and keep its old top-level name as a hidden alias that says so."""

    def register(fn):
        labs_app.command(name)(fn)

        @functools.wraps(fn)
        def alias(*args, **kwargs):
            typer.secho(_moved(name), err=True)
            return fn(*args, **kwargs)

        app.command(name, hidden=True)(alias)
        return fn

    return register


def _version_flag(show: bool) -> None:
    if show:
        typer.echo(f"tiffinai {__version__}")
        raise typer.Exit()


@app.callback()
def _main(
    version_flag: bool = typer.Option(
        False, "--version", callback=_version_flag, is_eager=True, help="Show the version and exit."
    ),
) -> None:
    pass


labs_app.add_typer(eval_app, name="eval")
app.add_typer(eval_app, name="eval", hidden=True, callback=_moved_callback("eval"))
labs_app.add_typer(bench_app, name="bench")
app.add_typer(bench_app, name="bench", hidden=True, callback=_moved_callback("bench"))
SUITE_OPTION = typer.Option(bench.DEFAULT_SUITE, "--suite", help="The suite file.")


def _project() -> Project:
    return Project.find()


def _index(project: Project, need_chunks: bool = False, need_history: bool = False, fresh: bool = False) -> Index:
    """Open the index. ``fresh`` first catches the learned git history up with any new commits."""
    if not project.has_rule_inputs:
        typer.secho("No index yet. Run `tiffinai init` (or `tiffinai build` and `tiffinai learn`).", fg="red", err=True)
        raise typer.Exit(1)
    index = Index(project.db_path)
    try:
        refresh_rules(project, index)
        if notice := rule_notices(project, index):
            typer.secho(notice, fg="yellow", err=True)
        if fresh:
            n = refresh_history(project, index)
            if n:
                typer.secho(f"(read {n} commit{'s' if n != 1 else ''} from git history)", fg="cyan", err=True)
        if need_history and index.commit_count() == 0:
            typer.secho("No git history learned yet; run `tiffinai learn`. Using code search only.", fg="yellow", err=True)
        if need_chunks and not index.all_chunks():
            typer.secho("No rules indexed yet; run `tiffinai build`.", fg="yellow", err=True)
    except Exception:
        index.close()
        raise
    return index


@app.command()
def version() -> None:
    """Show the version."""
    typer.echo(f"tiffinai {__version__}")


def _say():
    """Print with a style, or plain text when NO_COLOR is set or the output is not a terminal."""
    color = False if os.environ.get("NO_COLOR") else None

    def say(text: str = "", **style) -> None:
        typer.secho(text, color=color, **style)

    return say


@app.command()
def demo(
    keep: bool = typer.Option(False, "--keep", help="Keep the demo project, to look at its files afterwards."),
) -> None:
    """See rules catch mistakes on a throwaway project. Needs Git; no agent, model, network or setup, and nothing of yours changes."""
    from .demo import run as run_demo

    if code := run_demo(_say(), keep):
        raise typer.Exit(code)


@app.command()
def init(
    hooks: bool = typer.Option(True, help="Configure project hooks for Claude Code and Codex."),
    mcp: bool = typer.Option(True, help="Register the project MCP server for Claude Code and Codex."),
    codex: bool = typer.Option(True, help="Include the Codex project configuration."),
    auto_import: Optional[bool] = typer.Option(None, "--auto-import/--no-auto-import", help="Keep agent context in sync with existing instruction files."),
    codeowner: Optional[str] = typer.Option(None, help="GitHub user or team that must review .context/ changes, e.g. @you."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show which files it would create or change, and change nothing."),
) -> None:
    """Set up the project and connect Claude Code and Codex in one step. `tiffinai uninstall` takes it out again."""
    project = _project()
    if dry_run:
        from .footprint import preview_init

        try:
            lines = preview_init(project, hooks, mcp, codex, auto_import, codeowner)
        except (OSError, RuntimeError, ValueError) as error:
            typer.secho(f"`tiffinai init` would stop here: {error}", fg="red")
            raise typer.Exit(1) from None
        typer.echo(f"`tiffinai init` in {project.root} would:")
        for line in lines or ["change nothing: it is already set up"]:
            typer.echo(f"  {line}")
        typer.echo(f"  build a local index in {CACHE_DIR}/, which git ignores")
        typer.echo("Nothing was changed. Undo it later with `tiffinai uninstall`.")
        return
    try:
        notes = init_project(project, codeowner)
        configure_auto_import(project, auto_import)
        if hooks and install_claude_hooks(project):
            notes.append("added Claude Code hooks to .claude/settings.json")
        if mcp and install_mcp_config(project):
            notes.append("registered the tiffinai MCP server in .mcp.json")
        if codex and mcp and install_codex_mcp(project):
            notes.append("registered the tiffinai MCP server in .codex/config.toml")
        if codex and hooks and install_codex_hooks(project):
            notes.append("added Codex hooks to .codex/hooks.json")
    except (OSError, RuntimeError, ValueError) as error:
        typer.secho(f"Setup could not finish: {error}", fg="red")
        raise typer.Exit(1) from None
    for note in notes or ["already set up; nothing to change"]:
        typer.echo(f"  {note}")

    result = build_rules(project)
    if not _report_build(result):
        raise typer.Exit(1)
    _summary(project)


def _summary(project: Project) -> None:
    """What init leaves set up: the agents, and what agents are told apart from what is checked."""
    rules = count_rules(project)
    agents = [i for i in integrations(project).items if i.status != "note" or "PATH" in i.label]
    typer.echo("\nTiffin AI is ready.\n\nAgents")
    for item in agents or []:
        typer.secho(f"  {item.label:<26} {item.detail}", fg="yellow" if item.status in ("warn", "error") else None)
    if not agents:
        typer.echo("  none set up (--no-hooks --no-mcp)")
    typer.echo("\nRules")
    for label, status, detail, _fix in rule_lines(rules):
        typer.secho(f"  {label:<26} {detail}", fg="yellow" if status == "warn" else None)
    refresh = "on: instruction files and rules are read again when they change" if auto_import_enabled(project) else "off"
    typer.echo(f"  {'Automatic refresh':<26} {refresh}")
    typer.echo(f"\nNext: {_next_step(project, rules)}")
    if agents:
        typer.echo("Open an agent from this checkout, and approve its project hooks or server if it asks.")
    typer.echo("To take it out again: tiffinai uninstall (your rules stay).")


def _has_instructions(project: Project) -> bool:
    from .suggest import instruction_files

    return bool(instruction_files(project))


def _next_step(project: Project, rules) -> str:
    if rules.waiting:
        return "rules wait for you to allow their commands: read them, then run `tiffinai approve`."
    if rules.checks:
        return "run `tiffinai check` before you push, and add the GitHub Action to check pull requests."
    if _has_instructions(project):
        return ('ask your agent: "Run `tiffinai suggest` and follow it." It drafts checks from the rules you already wrote, '
                "and you pick which to keep.\nExpect a few: most rules need judgment, and stay guidance.")
    try:
        github_repo(project)
        return "run `tiffinai mine` to find review comments that keep coming back (it reads GitHub through `gh`)."
    except MineError:
        return "write your first check with `tiffinai rule add` (or `tiffinai demo` to see one work first)."


@app.command()
def uninstall(
    index: bool = typer.Option(False, "--index", help=f"Also delete the local index in {CACHE_DIR}/ and its .gitignore line."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what it would take out, and change nothing."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask first."),
) -> None:
    """Take Tiffin AI's hooks and MCP servers out of this project. Your rules stay, and so does the tiffinai package."""
    from .footprint import apply, plan_removal

    project = _project()
    plan = plan_removal(project, index)
    if not plan.done:
        typer.echo("Tiffin AI's hooks and MCP servers are not set up here: nothing to take out.")
    for line in plan.done:
        typer.echo(f"  {'would: ' if dry_run else ''}{line}")
    for line in plan.kept:
        typer.echo(f"  kept: {line}")
    if dry_run or not plan.done:
        if dry_run:
            typer.echo("Nothing was changed.")
        return
    if _interactive() and not yes and not typer.confirm("Take these out?", default=True):
        typer.echo("Nothing was changed.")
        return
    apply(project, plan)
    if index and (project.root / CACHE_DIR).exists():
        typer.secho(f"Some of {CACHE_DIR}/ is in use and was not deleted: close your agents and delete it.", fg="yellow")
    typer.echo("Done. Commands you allowed for this project are kept in your home folder: `tiffinai approve --revoke` takes them back.")
    typer.echo("To remove the program itself, use the name you installed it by: uv tool uninstall tiffinai, or uv tool uninstall tiffinboxai "
               "(`uv tool list` shows it). With pipx: pipx uninstall tiffinboxai.")


@app.command()
def doctor(
    output: str = typer.Option("text", "--format", help="text or json."),
) -> None:
    """Is Tiffin AI set up right in this project? Reads, and changes nothing."""
    if output not in ("text", "json"):
        typer.secho("--format must be text or json.", fg="red", err=True)
        raise typer.Exit(2)
    sections = diagnose(_project())
    typer.echo(doctor_json(sections) if output == "json" else doctor_text(sections))
    if worst(sections) != "ok":
        raise typer.Exit(1)


def _report_build(result: BuildResult) -> bool:
    """Print a build's warnings and errors; True if it succeeded."""
    for warning in result.warnings:
        typer.secho(f"  {warning}", fg="yellow")
    for error in result.errors:
        typer.secho(f"  {error}", fg="red")
    if result.errors:
        typer.secho(f"Build failed: {len(result.errors)} error(s); the rules were not indexed.", fg="red")
    return not result.errors


@app.command("import")
def import_cmd(
    sources: Optional[List[Path]] = typer.Argument(
        None, help="Files or folders to import. Default: CLAUDE.md, AGENTS.md, .cursorrules, .cursor/rules and .claude/rules in the repo."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be written, and write nothing."),
    force: bool = typer.Option(False, "--force", help="Overwrite chunks an earlier import wrote."),
) -> None:
    """Split an existing CLAUDE.md, AGENTS.md or rules folder into chunks for you to review."""
    project = _project()
    try:
        rels = expand_sources(project, sources) if sources else None
    except FileNotFoundError as exc:
        typer.secho(str(exc), fg="red")
        raise typer.Exit(1)
    plan = plan_import(project, rels, force=force)
    if not plan.sources:
        typer.secho("Nothing to import: no CLAUDE.md, AGENTS.md, .cursorrules or rules folder found. Name the files to import.", fg="red")
        raise typer.Exit(1)

    typer.echo(f"Sources: {', '.join(plan.sources)}")
    if plan.core:
        typer.echo(f"  core.md  ~{estimate_tokens(plan.core)} tokens, from: {'; '.join(plan.core_from)}")
    for d in plan.drafts:
        c = d.chunk
        mark = {"new": "+", "overwrite": "~", "exists": "="}[d.status]
        line = f"  {mark} {c.source}  {c.type}, {c.priority}, ~{c.tokens} tokens"
        if c.scope == "global":
            line += ", always sent"
        elif c.paths:
            line += f", paths: {', '.join(c.paths)}"
        elif d.mentions:
            line += f", no paths: names {names(d.mentions)}, but may not be about {'it' if len(d.mentions) == 1 else 'them'}"
        typer.echo(line)
    if unsure := sum(bool(d.mentions) for d in plan.drafts):
        typer.secho(
            f"{unsure} rule{' names' if unsure == 1 else 's name'} files {'it' if unsure == 1 else 'they'} may not be about, so no paths were set. "
            "Look at them: add paths, or scope: global for a rule that always applies.", fg="yellow",
        )
    if plan.duplicates:
        typer.secho(f"Skipped {len(plan.duplicates)} duplicate(s):", fg="yellow")
        for dup in plan.duplicates:
            typer.secho(f"  {dup}", fg="yellow")
    if plan.pointers:
        typer.secho(f"Skipped {len(plan.pointers)} line(s) that only point to an instruction file:", fg="yellow")
        for pointer in plan.pointers:
            typer.secho(f"  {pointer}", fg="yellow")
    kept = [d for d in plan.drafts if d.status == "exists"]
    if kept:
        typer.secho(f"Left {len(kept)} file(s) from an earlier import as they are (=); --force overwrites them.", fg="yellow")

    if dry_run:
        typer.echo("\nDry run: nothing written.")
        return
    written = apply_import(project, plan)
    if not written:
        typer.echo("\nNothing new to write.")
        return
    typer.secho(f"\nWrote {len(written)} file(s).", fg="green")
    typer.echo(
        "Next: review the drafts and run `tiffinai build` to check them.\n"
        f"Then cut the imported text from {', '.join(plan.sources)}, or the agent reads it twice."
    )


@app.command()
def build() -> None:
    """Validate the rule files, scan them for secrets and injection, and index them."""
    result = build_rules(_project())
    if not _report_build(result):
        raise typer.Exit(1)
    typer.secho(
        f"Indexed {len(result.chunks)} chunks ({result.enforced} enforced as code); core.md ~{result.core_tokens} tokens.",
        fg="green",
    )


@app.command(hidden=True)
def learn(max_commits: int = typer.Option(5000, help="How many recent commits to read.")) -> None:
    """Learn which files change together, and for what kind of task, from the git history."""
    project = _project()
    with Index(project.db_path) as index:
        try:
            n = learn_history(project, index, max_commits)
        except RuntimeError as exc:
            typer.secho(str(exc), fg="red")
            raise typer.Exit(1)
    typer.secho(f"Learned from {n} commits.", fg="green")


@app.command("map")
def map_cmd(
    task: str = typer.Argument(..., help="What the agent is about to do."),
    k: int = typer.Option(8, "-k", help="How many files to list."),
) -> None:
    """Show the starting map for a task: the files most likely to matter, and why."""
    project = _project()
    with _index(project, need_history=True, fresh=True) as index:
        entries = task_map(project, index, task, k=k)
    typer.echo(render_map(entries) or "No similar past changes or code matches found.")


@app.command(hidden=True)
def route(
    task: str = typer.Argument(..., help="What the agent is about to do."),
    file: List[str] = typer.Option([], "--file", "-f", help="A file the task touches (repeatable)."),
    budget: int = typer.Option(DEFAULT_BUDGET, help="Token budget for the whole context."),
    no_map: bool = typer.Option(False, "--no-map", help="Leave out the starting map."),
) -> None:
    """Print the full context a task would get: core, starting map and rules."""
    project = _project()
    with _index(project, fresh=not no_map) as index:
        context = build_context(project, index, task, file, budget, with_map=not no_map)
    typer.echo(context.render())
    typer.secho(f"\n(~{context.tokens} tokens of {budget} budget)", fg="cyan", err=True)


@app.command(hidden=True)
def explain(
    task: str = typer.Argument(..., help="What the agent is about to do."),
    file: List[str] = typer.Option([], "--file", "-f", help="A file the task touches (repeatable)."),
    budget: int = typer.Option(DEFAULT_BUDGET, help="Token budget for the whole context."),
) -> None:
    """Show why each file and rule was picked or left out."""
    project = _project()
    with _index(project, fresh=True) as index:
        context = build_context(project, index, task, file, budget)
    typer.secho("Starting map:", bold=True)
    for e in context.map:
        typer.echo(f"  {e.score:6.3f}  {e.path}  <- {'; '.join(e.reasons)}")
    typer.secho("Rules included:", bold=True)
    for p in context.picked:
        typer.echo(f"  {p.chunk.priority:<6} {p.score:6.2f}  {p.chunk.id}  <- {p.why} (~{p.chunk.tokens} tokens)")
    typer.secho("Left out (over budget):", bold=True)
    for p in context.overflow:
        typer.echo(f"  {p.chunk.priority:<6} {p.score:6.2f}  {p.chunk.id}  <- {p.why}")
    typer.echo(f"\nTotal ~{context.tokens} tokens of {budget}.")


def _interactive() -> bool:
    """Whether a person is there to answer a question."""
    return sys.stdin.isatty() and sys.stdout.isatty() and not in_ci()


def _ask_about_commands(approvals: Approvals, rules: List[Chunk]) -> None:
    """Show each command a project wants to run here, and save the ones you allow."""
    typer.echo("This project's rules run these commands on your computer. They come from the project, not from Tiffin AI.")
    allowed = []
    for rule in rules:
        again = " (changed since you allowed it)" if approvals.changed(rule) else ""
        typer.echo(f"\n  [{visible(rule.id)}] {visible(rule.description)}{again}\n    {visible(rule.command)}")
        if files := named_files(approvals.project, rule):
            typer.echo(f"    It uses {visible(', '.join(files))}: read {'it' if len(files) == 1 else 'them'} first if you don't know this project.")
        if typer.confirm("  Allow it?", default=False):
            allowed.append(rule)
    if allowed:
        approvals.approve(allowed)
        typer.echo("\nSaved. You are asked again if a command, or a file it names, changes.\n")


@app.command()
def check(
    files: Optional[List[str]] = typer.Argument(None, help="Only these files and folders. Default: everything that changed."),
    whole: bool = typer.Option(False, "--all", help="Check all of each file, not only the lines that are new."),
    base: Optional[str] = typer.Option(None, "--base", help="Branch or commit to compare with. Default: the project's main branch."),
    rules_from: str = typer.Option(
        contribution.HERE, "--rules-from", help="Whose rules: 'here' (this folder), 'base' (what a pull request is checked with), or a branch."
    ),
    trial: bool = typer.Option(False, "--trial", help="Report problems, but always succeed."),
    allow_commands: bool = typer.Option(False, "--allow-commands", help="In CI only: run the rules' commands without asking."),
    fail_if_empty: bool = typer.Option(
        False,
        "--fail-if-empty",
        help="Exit 2 when nothing was checked (no rule applied, or none could run). No changes at all still passes. --trial wins.",
    ),
    fail_if_unchecked: bool = typer.Option(
        False,
        "--fail-if-unchecked",
        help="Exit 2 when there are no rules, or the rules about the changed files could not run. A change no rule is about passes. --trial wins.",
    ),
    output: str = typer.Option("text", "--format", help="text, github (annotations on a pull request) or json."),
) -> None:
    """Check your changes against the project's rules. It changes nothing in the repository."""
    if output not in ("text", "github", "json"):
        raise typer.BadParameter("Use text, github or json.", param_hint="--format")
    project = _project()
    paths = [project.rel(Path.cwd() / f) for f in files or []] or None
    try:
        plan = contribution.make_plan(project, paths, whole, base, rules_from, trial)
        may_run = contribution.permission(plan, allow_commands)
        if output == "text" and _interactive():
            approvals = Approvals(project)
            if waiting := [rule for rule in plan.commands if not approvals.allows(rule)]:
                _ask_about_commands(approvals, waiting)
        report = contribution.run_plan(plan, may_run)
    except (ValueError, RuntimeError, OSError) as error:  # nothing was checked: never the exit code of a broken rule
        if output == "github":
            typer.echo(contribution.github_error(f"Nothing was checked. {error}"))
        else:
            typer.secho(f"Nothing was checked. {error}", fg="red", err=True)
        raise typer.Exit(2) from None
    if output == "json":
        typer.echo(contribution.to_json(report))
    elif output == "github":
        typer.echo(contribution.to_github(report))
        if page := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(page, "a", encoding="utf-8") as fh:
                fh.write(contribution.to_markdown(report))
    else:
        typer.secho(contribution.to_text(report), fg="red" if report.failed else None if report.nothing or report.result.elsewhere else "green")
        if not report.plan.enforced:
            if _has_instructions(project):
                typer.echo('Your instructions are guidance until a rule has a check. Ask your agent: "Run `tiffinai suggest` and follow it."')
            typer.echo("Try: tiffinai demo (see a rule work), or tiffinai rule add (write your first check).")
    if report.failed:
        raise typer.Exit(1)
    if not trial and report.nothing and not report.no_changes:
        if fail_if_empty or (fail_if_unchecked and not report.nothing_applies):
            raise typer.Exit(2)


@app.command()
def approve(
    revoke: bool = typer.Option(False, "--revoke", help="Take back every command you allowed for this project."),
) -> None:
    """Decide which of the project's commands its rules may run on your computer."""
    project = _project()
    approvals = Approvals(project)
    if revoke:
        n = approvals.forget()
        typer.echo(f"Took back {n} command(s)." if n else "No commands were allowed for this project.")
        return
    chunks, errors = load_chunks(project.context_dir, project.root)
    for error in errors:
        typer.secho(f"  {error}", fg="yellow")
    rules = [c for c in chunks if c.command]
    if not rules:
        typer.echo("None of this project's rules runs a command. There is nothing to allow.")
        return
    waiting = [rule for rule in rules if not approvals.allows(rule)]
    for rule in rules:
        if rule not in waiting:
            typer.echo(f"  allowed: [{visible(rule.id)}] {visible(rule.command)}")
    if not waiting:
        return
    if not _interactive():
        typer.secho("Run this in a terminal of your own: the question is for a person.", fg="red", err=True)
        for rule in waiting:
            typer.echo(f"  not allowed: [{visible(rule.id)}] {visible(rule.command)}")
        raise typer.Exit(2)
    _ask_about_commands(approvals, waiting)


@app.command("replay")
def replay_cmd(
    rule: Optional[str] = typer.Argument(None, help="A rule's id, or a rule file. Drafts (_name.md) work too."),
    pattern: Optional[str] = typer.Option(None, "--pattern", help="Try a pattern that is not in a rule yet."),
    paths: List[str] = typer.Option([], "--paths", help="With --pattern: which files it is about, e.g. 'src/**/*.py' (repeatable)."),
    n: int = typer.Option(200, "-n", min=1, help="How many past commits to look at."),
    branch: str = typer.Option("HEAD", "--branch", help="The branch whose history to look at."),
    as_json: bool = typer.Option(False, "--json", help="Print every commit as JSON."),
) -> None:
    """Show which past commits a rule would have flagged, before it can stop anyone."""
    project = _project()
    try:
        if bool(rule) == bool(pattern):
            raise ReplayError("Name a rule, or give a --pattern.")
        if paths and not pattern:
            raise ReplayError("--paths goes with --pattern. A rule brings its own.")
        if not project.is_git:
            raise ReplayError("This folder is not a git repository, so it has no past changes.")
        if branch.startswith("-"):
            raise ReplayError(f"{branch!r} is not a branch.")
        result = replay(project, pattern_rule(pattern, paths) if pattern else find_rule(project, rule or ""), n, branch)
    except (ReplayError, RuntimeError, OSError) as error:
        typer.secho(str(error), fg="red", err=True)
        raise typer.Exit(2) from None
    typer.echo(result.to_json() if as_json else result.render())


rule_app = typer.Typer(help="Write a rule step by step or from a template, and list the rules.", no_args_is_help=True)
app.add_typer(rule_app, name="rule")


def _choose(question: str, options: List[tuple]) -> str:
    typer.echo(question)
    for n, (_key, label) in enumerate(options, 1):
        typer.echo(f"  {n}. {label}")
    while not 1 <= (pick := typer.prompt("Choose", type=int, default=1)) <= len(options):
        typer.echo(f"Choose 1 to {len(options)}.")
    return options[pick - 1][0]


def _ask_pattern(question: str, optional: bool = False) -> str:
    from .authoring import DraftError, check_pattern

    while True:
        answer = typer.prompt(question, default="" if optional else None, show_default=False).strip()
        if not answer and optional:
            return ""
        try:
            return check_pattern(answer)
        except DraftError as error:
            typer.secho(str(error), fg="yellow")


@rule_app.command("add")
def rule_add(
    template: Optional[str] = typer.Argument(None, help="Start from a template; `tiffinai rule list --templates` lists them."),
    rule_id: Optional[str] = typer.Option(None, "--id", help="The rule's id, which is also its file name."),
    literal: Optional[str] = typer.Option(None, "--literal", help="Text to find as written, such as 'datetime.now()'."),
    pattern: Optional[str] = typer.Option(None, "--pattern", help="A Python regular expression to find instead of a literal."),
    paths: List[str] = typer.Option([], "--paths", help="Which files it is about, such as 'app/**/*.py' (repeatable)."),
    require: List[str] = typer.Option(
        [], "--require", help="Files that must change too when its files do, such as 'migrations/**' (repeatable): a change rule."
    ),
    instead: Optional[str] = typer.Option(None, "--instead", help="What to use instead; the message is made from it."),
    message: Optional[str] = typer.Option(None, "--message", help="What each finding says."),
    why: Optional[str] = typer.Option(None, "--why", help="Why the rule matters, shown with every finding."),
    description: Optional[str] = typer.Option(None, "--description", help="One line about the rule."),
    guidance: bool = typer.Option(False, "--guidance", help="Guidance for agents only: nothing is checked."),
    text: Optional[str] = typer.Option(None, "--text", help="What agents are told. Default: made from the other answers."),
    trial: Optional[bool] = typer.Option(None, "--trial/--block", help="Start on trial, reporting without blocking (the default), or block."),
    owner: Optional[str] = typer.Option(None, "--owner", help='Who answers for the rule, such as "@ana" or a team.'),
    review_by: Optional[str] = typer.Option(None, "--review-by", help="When to look at the rule again, YYYY-MM-DD."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the rule file, and save nothing."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Ask nothing: use the options given, and save."),
    replay_n: int = typer.Option(200, "--replay", min=0, help="Replay the new rule on this many past commits; 0 to skip."),
) -> None:
    """Write a rule without learning its format. Asks what it needs in a terminal; in a script, give the options."""
    from . import templates as library
    from .authoring import Draft, DraftError, clean_paths, save, validate

    project = _project()
    ask = _interactive() and not yes

    def stop(problem: str) -> None:
        typer.secho(problem, fg="red", err=True)
        raise typer.Exit(2)

    try:
        given_paths = clean_paths(paths)
        given_require = clean_paths(require)
        if literal and pattern:
            stop("Give --literal or --pattern, not both.")
        kind = "guidance" if guidance else "change" if given_require else "pattern" if pattern else "literal" if literal else ""
        if template is None and not kind:
            if not ask:
                stop("Say what the rule checks: --literal, --pattern, --require or --guidance, or name a template. "
                     "Run it in a terminal to be asked instead.")
            kind = _choose("What should the rule do?", [
                ("literal", "Stop a call or a piece of text, such as datetime.now()"),
                ("pattern", "Stop anything that matches a regular expression"),
                ("change", "Ask for another file to change too: a migration, a test, a changelog entry"),
                ("guidance", "Guide agents only: nothing is checked"),
                ("template", "Start from a template"),
            ])
            if kind == "template":
                template = _choose("Which template?", [(t.id, f"{t.id}: {t.description}") for t in library.TEMPLATES])
        if template:
            found = library.find(template)
            if not found:
                stop(f"There is no template called {template!r}. See them with: tiffinai rule list --templates")
            draft = Draft.from_template(found)
            draft.trial = True
            if given_paths:
                draft.paths = given_paths
            elif ask:
                draft.paths = clean_paths([typer.prompt("Where should this apply?", default=", ".join(draft.paths))])
        else:
            draft = _draft_from_answers(
                ask, kind, literal, pattern, given_paths, given_require, instead, message, why, description, text,
            )
        if rule_id:
            draft.id = rule_id
        elif ask and not template:
            draft.id = typer.prompt("Rule id (also its file name)", default=draft.id)
        if owner is not None:
            draft.owner = owner
        elif ask:
            draft.owner = typer.prompt('Owner, such as "@ana" (Enter to skip)', default="", show_default=False).strip()
        if review_by is not None:
            draft.review_by = review_by
        elif ask:
            draft.review_by = typer.prompt("Look at it again by, YYYY-MM-DD (Enter to skip)", default="", show_default=False).strip()
        if not draft.kind:
            draft.trial = False
        elif trial is not None:
            draft.trial = trial
        elif ask:
            draft.trial = typer.confirm("Start on trial (report, never block)?", default=True)
        while True:
            try:
                checked = validate(project, draft)
                break
            except DraftError as error:
                if not (ask and "id" in str(error) and not rule_id):
                    raise
                typer.secho(str(error), fg="yellow")
                draft.id = typer.prompt("Rule id", default=f"{draft.id}-2")
    except DraftError as error:
        stop(str(error))

    typer.echo(f"\n{draft.rel}:\n")
    typer.secho(draft.text(), dim=True)
    if literal:
        typer.echo(f"The pattern finds {literal.strip()} as written" + (", with any arguments" if literal.strip().endswith("()") else "") + ".")
    for warning in checked.warnings:
        typer.secho(f"Warning: {warning}", fg="yellow")
    what = "guidance: agents are told, nothing is checked" if not draft.kind else (
        "on trial: findings are reported and block nothing" if draft.trial else "blocking: a finding fails the check"
    )
    typer.echo(f"This rule is {what}.")
    if dry_run:
        typer.echo("Dry run: nothing was saved.")
        return
    if ask and not yes and not typer.confirm(f"Save {draft.rel}?", default=True):
        typer.echo("Nothing was saved.")
        return
    try:
        save(project, draft)
    except DraftError as error:
        stop(str(error))
    typer.secho(f"Saved {draft.rel}.", fg="green")
    if draft.kind and replay_n and project.is_git and run_git(project.root, "rev-parse", "--verify", "-q", "HEAD").strip():
        if not ask or yes or typer.confirm(f"Replay it on the last {replay_n} commits to see how often it would have fired?", default=True):
            try:
                typer.echo(replay(project, checked.chunk, replay_n).render())
            except (ReplayError, RuntimeError, OSError) as error:
                typer.secho(f"Could not replay it: {error}", fg="yellow")
    if draft.kind:
        mode = " Take `mode: trial` out of the file when you trust it." if draft.trial else ""
        typer.echo(f"Next: commit the file, and `tiffinai check` checks what each change adds.{mode}")
    else:
        typer.echo("Next: commit the file. Agents get it when they work on its files.")


@rule_app.command("list")
def rule_list(
    show_templates: bool = typer.Option(False, "--templates", help="List the templates `tiffinai rule add <name>` starts from."),
    as_json: bool = typer.Option(False, "--json", help="Print JSON."),
) -> None:
    """The project's rules in .context/rules/: what each checks, and whether it blocks. Reads, and changes nothing."""
    from .compile import inspect_rules, rule_files
    from .templates import TEMPLATES

    if show_templates:
        if as_json:
            typer.echo(json.dumps([t.to_json() for t in TEMPLATES], indent=2))
            return
        for t in TEMPLATES:
            mode = ", on trial" if t.mode else ""
            typer.echo(f"  {t.id:<30} {t.kind}{mode:<10} {', '.join(t.stacks):<22} {t.description}")
        typer.echo("\nAdd one with: tiffinai rule add <name>. It starts on trial, and asks where it applies.")
        return
    project = _project()
    result = inspect_rules(rule_files(project))
    rules = [c for c in result.chunks if c.source.startswith(f"{CONTEXT_DIR}/")]
    if as_json:
        typer.echo(json.dumps({
            "rules": [{
                "id": c.id, "source": c.source, "kind": c.kind or "guidance",
                "mode": None if not c.enforced else "trial" if c.trial else "block",
                "paths": c.paths, "owner": c.owner if isinstance(c.owner, str) else None,
            } for c in rules],
            "broken": result.rejected,
        }, indent=2))
        return
    for c in rules:
        what = "guidance" if not c.enforced else f"{c.kind}, {'on trial' if c.trial else 'blocks'}"
        owner = f"  owner {visible(str(c.owner))}" if isinstance(c.owner, str) and c.owner else ""
        typer.echo(f"  {visible(c.id):<30} {what:<18} {visible(', '.join(c.paths) or 'every file')}{owner}")
    for source, reason in result.rejected.items():
        typer.secho(f"  broken: {visible(source)}: {visible(reason)}", fg="yellow")
    if not rules and not result.rejected:
        typer.echo("No rules in .context/rules/ yet.\n\nTry:\n  tiffinai demo         # see a rule catch a mistake\n"
                   "  tiffinai rule add     # write one, step by step\n  tiffinai rule list --templates")
    elif not any(c.enforced for c in rules):
        typer.echo("\nNone of these is checked: they guide agents only. Add a check with: tiffinai rule add")
        if _has_instructions(project):
            typer.echo('Or ask your agent: "Run `tiffinai suggest` and follow it."')


@app.command("suggest")
def suggest_cmd(
    drafts: Optional[str] = typer.Option(None, "--drafts", help="Test the drafts in this JSON file ('-' reads them from stdin). Saves nothing."),
    add: List[str] = typer.Option([], "--add", help="With --drafts: save the draft with this id, on trial (repeatable)."),
    n: int = typer.Option(200, "-n", min=0, help="With --drafts: how many past commits to try them on; 0 for none."),
) -> None:
    """Turn the rules in your CLAUDE.md or AGENTS.md into checks: your agent drafts them, you pick. Ask it to run this."""
    from .suggest import SuggestError, brief, instruction_files, render, test_drafts
    from .suggest import add as add_drafts

    project = _project()
    try:
        if drafts is None:
            if add:
                raise SuggestError("--add goes with --drafts, the file with the drafts.")
            if not (files := instruction_files(project)):
                typer.echo("This project has no instructions for agents (CLAUDE.md, AGENTS.md, Cursor or Copilot rules) to take rules from.\n"
                           "Write a check with: tiffinai rule add")
                return
            typer.echo(brief(project, files))
            return
        text = sys.stdin.read() if drafts == "-" else Path(drafts).read_text(encoding="utf-8-sig")
        if not add:
            typer.echo(render(test_drafts(project, text, n), drafts))
            return
        for path in add_drafts(project, text, add):
            typer.secho(f"Saved {project.rel(path)}, on trial: it reports and blocks nothing.", fg="green")
    except (SuggestError, RuntimeError, OSError, UnicodeDecodeError) as error:
        typer.secho(str(error), fg="red", err=True)
        raise typer.Exit(2) from None
    typer.echo("Next: read the files and commit them. `tiffinai check` now checks what each change adds. "
               "Take `mode: trial` out of a file when you trust its rule.")


def _draft_from_answers(ask, kind, literal, pattern, paths, require, instead, message, why, description, text):
    """A rule of ``kind`` (literal, pattern, change or guidance) written from options, and from questions for
    whatever they left out."""
    from .authoring import Draft, DraftError, check_pattern, clean_paths, literal_pattern, suggest_id

    def need(value, question, flag, default=None):
        if value:
            return value.strip()
        if not ask:
            raise DraftError(f"Give {flag}, or run it in a terminal to be asked.")
        return typer.prompt(question, default=default).strip()

    def where(required: bool, question: str) -> list:
        if paths or not ask:
            if required and not paths:
                raise DraftError("Give --paths: which files the rule is about.")
            return paths
        answer = typer.prompt(question, default="" if not required else None, show_default=False)
        return clean_paths([answer])

    found = ""
    if kind == "literal":
        literal = need(literal, "What would you like to prevent?", "--literal")
        found = literal_pattern(literal)
        paths = where(False, "Where should this apply? Globs such as app/**/*.py (Enter for every file)")
        if instead is None and ask and not message:
            instead = typer.prompt("What should contributors use instead? (Enter to skip)", default="", show_default=False).strip()
        message = message or (f"Use {instead} instead of {literal}." if instead else f"Avoid {literal}.")
        description = description or (f"Use {instead}, not {literal}" if instead else f"No {literal}")
        new_id = suggest_id(literal, instead or "")
    elif kind == "pattern":
        found = check_pattern(pattern) if pattern else _ask_pattern("Which regular expression should be stopped?") if ask else ""
        if not found:
            raise DraftError("Give --pattern, or run it in a terminal to be asked.")
        paths = where(False, "Where should this apply? Globs such as app/**/*.py (Enter for every file)")
        message = need(message, "What should each finding say?", "--message")
        description = description or message
        new_id = suggest_id(found)
    elif kind == "change":
        paths = where(True, "When files matching these change (globs such as app/models/**)")
        if not require:
            if not ask:
                raise DraftError("Give --require: which files must change too.")
            require = clean_paths([typer.prompt("...which files must change too? (such as app/migrations/**)")])
        if literal:
            found = literal_pattern(literal)
        elif pattern:
            found = check_pattern(pattern)
        elif ask:
            found = _ask_pattern("Only when a new line matches this regular expression (Enter for any change)", optional=True)
        message = need(message, "What should each finding say?", "--message", default=f"Changed {', '.join(paths)}? Change {', '.join(require)} too.")
        description = description or message
        new_id = f"{slug_of(paths[0])}-needs-{slug_of(require[0])}"
    else:
        paths = where(False, "Which files is it about? Globs such as app/billing/** (Enter for every file)")
        text = need(text, "What should agents be told?", "--text")
        description = description or text.splitlines()[0][:80]
        new_id = slug_of(description) or "guidance"
    why = need(why, "Why does this matter?", "--why")
    return Draft(
        id=new_id, description=description, why=why, body=text or message, paths=list(paths),
        kind="" if kind == "guidance" else "change" if kind == "change" else "grep", pattern=found,
        require=list(require), message=message or "",
    )


def slug_of(glob: str) -> str:
    from .authoring import slug

    words = [w for w in re.split(r"[/*{},.]+", glob) if w and w not in ("py", "ts", "js")]
    return slug(words[-1] if words else glob) or "files"


def _github_repo_or_none(project: Project) -> str | None:
    try:
        return github_repo(project).lower()
    except MineError:
        return None


@app.command("mine")
def mine_cmd(
    repo: Optional[str] = typer.Option(None, "--repo", help="owner/name on GitHub. Default: this clone's upstream, else origin."),
    source: Optional[Path] = typer.Option(None, "--from", help="Read review comments saved from the GitHub API instead of asking GitHub."),
    limit: int = typer.Option(1000, "--limit", min=1, help="How many of the newest review comments to read."),
    least: int = typer.Option(2, "--min-prs", min=1, help="How many pull requests a comment must come back in."),
    top: int = typer.Option(10, "--top", min=1, help="How many findings to show, and how many themes."),
    everyone: bool = typer.Option(False, "--everyone", help="Count comments by anyone, not only maintainers."),
    n: int = typer.Option(200, "-n", min=1, help="How many past commits to replay each pattern on."),
    no_replay: bool = typer.Option(False, "--no-replay", help="Don't replay the patterns on this clone's history."),
    write: bool = typer.Option(False, "--write", help="Save each finding with a pattern as a draft rule, .context/rules/_<id>.md."),
    as_json: bool = typer.Option(False, "--json", help="Print the findings and themes as JSON."),
) -> None:
    """Find the review comments that keep coming back, and draft a rule for each that names code, with its evidence."""
    project = _project()
    try:
        if source:
            raw, where = load(source), str(source)
        else:
            where = repo or github_repo(project)
            raw = fetch(where, limit)
        comments, read = parse(raw[:limit], everyone)
        findings, about = group(comments, least)
        lines = themes(comments, least, findings)[:top]
        findings = findings[:top]
        # Replay on this clone's history only when the comments are about this clone's project.
        here = source is not None or repo is None or repo.lower() == _github_repo_or_none(project)
        if not no_replay and project.is_git and here:
            for f in findings:
                r = replay(project, pattern_rule(f.pattern, f.paths), n)
                f.replay = {"commits": r.commits, "flagged": len(r.flagged), "today": r.today}
    except (MineError, ReplayError, RuntimeError, OSError, json.JSONDecodeError) as error:
        typer.secho(str(error), fg="red", err=True)
        raise typer.Exit(2) from None
    result = Mined(where, read, len(comments), about, findings, lines, least, limit)
    typer.echo(result.to_json() if as_json else result.render())
    if write and findings:
        written, skipped = write_drafts(project, findings)
        for path in written:
            typer.secho(f"wrote {path.relative_to(project.root).as_posix()}", fg="green", err=True)
        for path in skipped:
            typer.secho(f"left {path.relative_to(project.root).as_posix()} alone: a rule of that name exists", fg="yellow", err=True)
    elif write:
        typer.secho("wrote nothing: no finding names code, so there is no pattern to draft", fg="yellow", err=True)


@app.command("export")
def export_cmd(
    target: List[str] = typer.Option(["claude"], "--target", "-t", help=f"One or more of: {', '.join(TARGETS)}, all."),
) -> None:
    """Write the rules in each tool's native format, so they work without Tiffin AI too."""
    project = _project()
    chunks, errors = load_chunks(project.context_dir, project.root)
    if errors:
        for e in errors:
            typer.secho(f"  {e}", fg="red")
        raise typer.Exit(1)
    targets = list(TARGETS) if "all" in target else target
    try:
        written = export(project, chunks, targets)
    except ValueError as exc:
        typer.secho(str(exc), fg="red")
        raise typer.Exit(1)
    typer.secho(f"Wrote {len(written)} file(s).", fg="green")


@labs_command("report")
def report(
    transcript: Optional[Path] = typer.Option(None, help="A Claude Code transcript (.jsonl). Default: this project's latest."),
    all_sessions: bool = typer.Option(
        False,
        "--all",
        help="Add up every Claude Code session for this project, and compare the work before Claude's first edit "
        "with and without Tiffin AI's map.",
    ),
    include_parents: bool = typer.Option(
        False, "--include-parents", help="With --all, also count sessions started in a folder above this one."
    ),
    days: Optional[int] = typer.Option(None, "--days", min=1, help="With --all, only count the last N days, today included."),
    as_json: bool = typer.Option(False, "--json", help="With --all, print the numbers as JSON."),
) -> None:
    """Show where Claude Code's tokens went: file reads, search, command output, prompts."""
    project = _project()
    if all_sessions:
        if transcript:
            typer.secho("Use --all or --transcript, not both.", fg="red")
            raise typer.Exit(1)
        folders = claude_folders(project.root, parents=True)
        counted = [f for f in folders if include_parents or f.started_in == project.root]
        left_out = [f for f in folders if f not in counted]
        if not counted:
            typer.secho("No Claude Code sessions were started in this folder.", fg="red")
            for f in left_out:
                typer.echo(f"  {f.sessions} were started in {f.started_in}, above it: add --include-parents to count them.")
            raise typer.Exit(1)
        since = (date.today() - timedelta(days=days - 1)).isoformat() if days else None
        result = analyse_all(counted, left_out, since)
        typer.echo(json.dumps(result.to_dict(), indent=2) if as_json else result.render())
        return
    if days or as_json:
        typer.secho("--days and --json go with --all.", fg="red")
        raise typer.Exit(1)
    path = transcript or latest_transcript(project.root)
    if not path or not path.exists():
        typer.secho("No Claude Code transcript found for this project. Pass one with --transcript.", fg="red")
        raise typer.Exit(1)
    typer.echo(analyse(path).render())


@labs_command("savings")
def savings_cmd(
    days: int = typer.Option(30, "--days", min=1, help="How many days of work to look at, today included."),
    as_json: bool = typer.Option(False, "--json", help="Print the numbers as JSON."),
) -> None:
    """Where the money for Claude Code and Codex went, and which settings would have cost less."""
    today = date.today()
    since = (today - timedelta(days=days - 1)).isoformat()
    windows = savings.windows_set()
    ledger = savings.read_ledger(claude_projects(), since)
    claude = savings.find_savings(ledger, windows, since)
    claude.from_env = "CLAUDE_CODE_AUTO_COMPACT_WINDOW" in os.environ
    memory = Path.home() / CACHE_DIR / "savings.json"
    runs = savings.load_runs(memory)
    if claude.requests:
        runs = savings.note_run(runs, today.isoformat(), windows, claude.forecast())
        try:
            memory.parent.mkdir(parents=True, exist_ok=True)
            memory.write_text(json.dumps({"runs": runs}, indent=2), encoding="utf-8")
        except OSError as error:
            _to_stderr(f"Could not remember this run, so a later one can't check the forecast: {error}")
    claude.change = savings.last_change(runs, ledger)
    codex = savings.find_savings(read_codex_ledger(since=since), {}, since, agent=savings.CODEX)
    found = [r for r in (claude, codex) if r.requests or r.unknown]
    if as_json:
        typer.echo(json.dumps({r.agent: r.to_dict() for r in found}, indent=2))
    elif found:
        typer.echo("\n\n".join([*(r.render() for r in found), savings.FOOTER]))
    else:
        typer.echo(f"No Claude Code or Codex requests found on this computer since {since}.")


@app.command("rework")
def rework_cmd(
    days: int = typer.Option(30, "--days", min=1, help="How many days to look at, today included."),
    as_json: bool = typer.Option(False, "--json", help="Print the numbers as JSON."),
    stored: bool = typer.Option(False, "--stored", help="Show everything that is kept for this project, as it is."),
    delete: bool = typer.Option(False, "--delete", help="Delete everything that is kept for this project."),
    yes: bool = typer.Option(False, "--yes", "-y", help="With --delete: don't ask first."),
) -> None:
    """How often agents break this project's rules, and whether they put it right in the same request."""
    project = _project()
    if stored:
        typer.echo(json.dumps(rework.stored(project), indent=2))
        return
    if delete:
        if not rework.db_path(project).exists() and not rework.skipped_path(project).exists():
            typer.echo("Nothing is kept for this project.")
            return
        if not yes:
            typer.confirm(f"Delete every number in {rework.db_path(project)}?", abort=True)
        rework.delete(project)
        typer.echo("Deleted." + (" New edits are still counted. To stop that: tiffinai settings rework off" if counting() else ""))
        return
    since = (date.today() - timedelta(days=days - 1)).isoformat()
    found = rework.load(project, since, counting(), load_chunks(project.context_dir, project.root)[0])
    typer.echo(json.dumps(found.to_dict(), indent=2) if as_json else found.render())


@labs_command("overhead")
def overhead(
    days: int = typer.Option(30, "--days", min=1, help="How many days of sessions to measure, today included."),
    as_json: bool = typer.Option(False, "--json", help="Print the numbers as JSON."),
) -> None:
    """How many tokens Tiffin AI itself adds to your sessions (estimated)."""
    from . import overhead as own

    project = _project()
    _index(project, need_chunks=False).close()
    expect = own.expected(project)
    folders = claude_folders(project.root)
    measured = analyse_all(folders, since=(date.today() - timedelta(days=days - 1)).isoformat()) if folders else None
    if as_json:
        typer.echo(json.dumps({"expected": expect, "measured": measured.to_dict()["own"] if measured else None}, indent=2))
    else:
        typer.echo(own.render(expect, measured))


profile_app = typer.Typer(help="How long the hooks take on this project, and where the time goes.", no_args_is_help=True)
labs_app.add_typer(profile_app, name="profile")


@profile_app.command("hooks")
def profile_hooks_command(
    runs: int = typer.Option(10, "--runs", "-n", min=1, max=500, help="Runs of each hook."),
    prompt: str = typer.Option("", "--prompt", help="The task for the prompt hook. Not shown in the report."),
    file: str = typer.Option("", "--file", help="The file the read and edit hooks get, from the project root. Default: one a rule covers."),
    as_json: bool = typer.Option(False, "--json", help="Print every number as JSON."),
) -> None:
    """Run each hook as Claude Code does, as new processes, and time its steps.

    A run is a short session: a prompt, reading a file, an edit that changes nothing, and stopping. Its session
    files are removed afterwards. The report has times, counts and sizes, never the prompt, paths or rules."""
    from .perf import DEFAULT_PROMPT, profile_hooks, to_text

    project = _project()
    _index(project, need_chunks=False).close()
    rel = project.rel(file) if file else None
    if rel is not None and not (project.root / rel).is_file():
        typer.secho(f"No such file in the project: {file}", fg="red", err=True)
        raise typer.Exit(1)
    result = profile_hooks(project, runs, prompt or DEFAULT_PROMPT, rel)
    typer.echo(json.dumps(result.to_json(), indent=2) if as_json else to_text(result))


@profile_app.command("startup")
def profile_startup_command(
    top: int = typer.Option(12, "--top", min=1, help="How many modules to list."),
    as_json: bool = typer.Option(False, "--json", help="Print the numbers as JSON."),
) -> None:
    """What the hooks load as they start, slowest first (python -X importtime)."""
    from .perf import import_times, python_start, summary

    rows = import_times()
    start = summary(python_start(sys.executable, 5)).get("median", 0)
    total = next((cum for name, _own, cum in rows if name == "tiffinai.hooks"), 0)
    if as_json:
        typer.echo(json.dumps({"python_start_ms": start, "hooks_import_us": total, "modules": [
            {"module": n, "self_us": s, "cumulative_us": c} for n, s, c in rows[:top]]}, indent=2))
        return
    typer.echo(f"Starting Python: {start:.0f} ms. Loading the hooks' code (tiffinai.hooks): {total / 1000:.0f} ms.")
    typer.echo(f"\n  {'module':48}{'itself':>9}{'with imports':>14}")
    for name, own_us, cum in rows[:top]:
        typer.echo(f"  {name[:47]:48}{own_us / 1000:>7.1f}ms{cum / 1000:>12.1f}ms")


routing_app = typer.Typer(help="Your routing limits, and what shadow routing recorded.", no_args_is_help=True)
labs_app.add_typer(routing_app, name="routing")


@labs_app.command("route")
def route_command(
    task: str = typer.Argument(..., help="The task, as you would give it to the agent."),
    agent: str = typer.Option("claude", "--agent", help="The agent that would do it: claude, or another name for advice only."),
    model: Optional[str] = typer.Option(None, "--model", help="The model you selected, to show what would be kept."),
    effort: Optional[str] = typer.Option(None, "--effort", help="The effort you selected."),
    use_map: bool = typer.Option(True, "--map/--no-map", help="Use the map's guesses as the task's files."),
    as_json: bool = typer.Option(False, "--json", help="Print the recommendation as JSON."),
) -> None:
    """Which model and effort a task needs, within your limits. Worked out on this computer; nothing is changed."""
    from .complexity import assess, assess_in
    from .routing import read_limits, recommend
    from .routing import to_text as routing_text

    project = _project()
    limits = read_limits(project=project)
    if project.has_rule_inputs:
        with _index(project, need_chunks=False) as index:
            assessment = assess_in(project, index, task, limits.protected, use_map=use_map)
    else:
        assessment = assess(task, protected=limits.protected)
    result = recommend(assessment, agent, limits, model, effort)
    typer.echo(json.dumps(result.to_json(), indent=2) if as_json else routing_text(result, limits))


@labs_app.command("providers")
def providers_command(as_json: bool = typer.Option(False, "--json", help="Print it as JSON.")) -> None:
    """Which coding agents are installed here, and what Tiffin AI knows about giving each a model and effort."""
    from .providers import detect, to_text as providers_text

    found = detect()
    typer.echo(json.dumps([p.to_json() for p in found], indent=2) if as_json else providers_text(found))


def _route_for(project, task: str):
    from .complexity import assess, assess_in
    from .routing import read_limits

    limits = read_limits(project=project)
    if project.has_rule_inputs:
        with _index(project, need_chunks=False) as index:
            return limits, assess_in(project, index, task, limits.protected)
    return limits, assess(task, protected=limits.protected)


@labs_app.command("launch")
def launch_command_cli(
    task: str = typer.Argument("", help="The task to start with. Leave it out to choose the model for a session you describe later."),
    agent: str = typer.Option("claude", "--agent", help="claude, codex, copilot or opencode. Options checked against each one's --help."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Start without asking."),
) -> None:
    """Start the agent as usual, with the model and effort the task needs. Everything after that is the agent's own."""
    import shutil
    import subprocess as sp

    from .managed import launch_command
    from .routing import AGENTS, recommend
    from .routing import to_text as routing_text

    if agent not in AGENTS:
        raise typer.BadParameter(f"launch knows {', '.join(AGENTS)}")
    project = _project()
    limits, assessment = _route_for(project, task or "start a session")
    rec = recommend(assessment, agent, limits)
    spec = AGENTS[agent]
    cmd = launch_command(rec.model, rec.effort_value, task, spec.command, agent)
    typer.echo(routing_text(rec, limits).replace("  Recommendation only: nothing was changed.", ""))
    typer.echo("  Will run: " + " ".join(c if " " not in c else f'"{c}"' for c in cmd))
    if not shutil.which(spec.command):
        typer.secho(f"{spec.label} is not installed here ({spec.command} is not on the PATH).", fg="red", err=True)
        raise typer.Exit(1)
    if not yes and limits.mode != "automatic" and not typer.confirm("Start it?", default=True):
        raise typer.Exit(0)
    raise typer.Exit(sp.call(cmd, cwd=project.root))


@labs_app.command("session")
def session_command(
    auto: bool = typer.Option(False, "--auto", help="Choose the model for each request without asking (or set mode automatic)."),
    model: Optional[str] = typer.Option(None, "--model", help="Lock this model for every request."),
    effort: Optional[str] = typer.Option(None, "--effort", help="Lock this effort."),
    budget: Optional[float] = typer.Option(None, "--budget-usd", min=0, help="Ask before going on once the conversation has cost this much at API prices."),
    verify: Optional[str] = typer.Option(None, "--verify", help="Your check, run after each request, such as \"pytest -q\". A failure that is the agent's can be tried again higher."),
    auto_escalate: bool = typer.Option(False, "--auto-escalate", help="After a failed check that is the agent's, try once more one tier up, within your ceiling."),
) -> None:
    """A Claude Code conversation where each request can get the model it needs. Experimental.

    Each request runs `claude -p`, and the next goes on with the same conversation (`--resume`). Claude Code's
    permissions apply: anything that would ask is refused and listed. Commands: /escalate, /model <name>,
    /auto, /usage, /quit."""
    import shutil

    from .complexity import assess, assess_in
    from .managed import Session
    from .routing import read_limits

    if not shutil.which("claude"):
        typer.secho("Claude Code is not installed here (claude is not on the PATH).", fg="red", err=True)
        raise typer.Exit(1)
    project = _project()
    limits = read_limits(project=project)
    index = _index(project, need_chunks=False) if project.has_rule_inputs else None

    def assessor(task: str):
        return assess_in(project, index, task, limits.protected) if index else assess(task, protected=limits.protected)

    from .routing import budget_left, learned_for

    automatic = (auto or limits.mode == "automatic") and not model and limits.mode != "locked"
    session = Session(str(project.root), limits, assessor, automatic=automatic, model=model, effort=effort, verify=verify,
                      auto_escalate=auto_escalate and automatic, project=project if project.has_rule_inputs else None,
                      learned=learned_for(project, limits) if project.has_rule_inputs else {})
    typer.echo(f"Tiffin AI session with Claude Code. Routing: {'automatic' if automatic else 'asks before changing' if not model else 'locked to ' + model}. /quit to end.")
    try:
        while True:
            try:
                prompt = input("\n> ").strip()
            except EOFError:
                break
            if not prompt:
                continue
            if prompt in ("/quit", "/exit"):
                break
            if prompt == "/usage":
                typer.echo(f"{len(session.turns)} requests, ${session.spent():.3f} at API list prices (estimated, as Claude Code reports it).")
                continue
            if prompt == "/auto":
                session.automatic = not session.automatic
                typer.echo(f"Automatic routing {'on' if session.automatic else 'off'}.")
                continue
            if prompt.startswith("/model "):
                session.model, session.automatic = prompt.split(None, 1)[1], False
                typer.echo(f"Locked to {session.model}.")
                continue
            over = budget_left(limits)
            if over and not typer.confirm(" ".join(over) + " Go on anyway?", default=False):
                break
            if budget is not None and session.spent() >= budget and not typer.confirm(
                f"This conversation has cost ${session.spent():.2f} at API prices, over your ${budget:.2f}. Go on?", default=False):
                break
            if prompt == "/escalate":
                turn = session.escalate(lambda text: typer.echo(text))
                if turn is None:
                    typer.echo("No escalation: already tried once, or the next tier is above your ceiling.")
                    continue
            else:
                rec, chosen, chosen_effort = session.plan(prompt)
                if rec is not None and not automatic and chosen != session.model and session.turns:
                    if not typer.confirm(f"{rec.complexity.tier} task: switch to {chosen} at {chosen_effort} effort? (a switch re-reads the conversation)", default=True):
                        chosen, chosen_effort = session.model, session.effort
                if rec is not None:
                    typer.echo(f"Tiffin AI: {rec.complexity.tier} task -> {chosen or 'your default model'}{f', {chosen_effort} effort' if chosen_effort else ''}.")
                turn = session.ask(prompt, lambda text: typer.echo(text), model=chosen, effort=chosen_effort)
            facts = [f"model {turn.observed_model or 'unknown'}" + (" (as asked)" if turn.model_confirmed else "")]
            if turn.cost is not None:
                facts.append(f"${session.spent():.3f} so far at API prices")
            if turn.denied:
                facts.append("refused, needs your permission: " + ", ".join(dict.fromkeys(turn.denied)))
            if turn.error:
                facts.append(f"error: {turn.error}")
            if turn.verified is not None:
                facts.append("check passed" if turn.verified else f"check failed ({turn.outcome})")
            typer.echo("(" + "; ".join(facts) + ")")
    finally:
        if index is not None:
            index.close()
    if session.session_id:
        typer.echo(f"\nTo go on in Claude Code itself: claude --resume {session.session_id}")


@labs_app.command("engine")
def engine_command() -> None:
    """Serve Tiffin AI to an editor over stdin and stdout (JSON-RPC 2.0, one message per line). For the VS Code extension."""
    from .engine import start

    start()  # `main` comes here by itself, without loading this file; this is for the help


@routing_app.command("show")
def routing_show(as_json: bool = typer.Option(False, "--json")) -> None:
    """Your routing limits (from your home folder) and the paths treated as sensitive."""
    from .routing import read_limits

    limits = read_limits(project=_project())
    data = {"mode": limits.mode, "max_model": limits.max_model, "max_effort": limits.max_effort, "protected_paths": limits.protected,
            "budget_daily": limits.budget_daily, "budget_monthly": limits.budget_monthly, "learning": limits.learning}
    if as_json:
        typer.echo(json.dumps(data, indent=2))
        return
    money = lambda v: f"${v:.2f} at API prices" if v is not None else "none"  # noqa: E731
    typer.echo(f"mode        {limits.mode}\nmax model   {limits.max_model}\nmax effort  {limits.max_effort}\nprotected   {', '.join(limits.protected)}")
    typer.echo(f"budgets     {money(limits.budget_daily)} a day, {money(limits.budget_monthly)} a month (sessions Tiffin AI starts)\nlearning    {'on' if limits.learning else 'off'}")
    typer.echo(f"\nKept in {own_file()}. A project can add protected paths in .context/settings.json, nothing else.")


@routing_app.command("set")
def routing_set(
    key: str = typer.Argument(..., help="mode, max-model, max-effort, budget-daily, budget-monthly or learning."),
    value: str = typer.Argument(..., help="mode: off, advisory, shadow, automatic or locked; max-model: economy, standard, advanced or maximum; max-effort: minimal to max; budgets: US dollars or off; learning: on or off."),
) -> None:
    """Change one of your routing limits. They are yours: kept in your home folder, for every project."""
    from .routing import set_limit

    try:
        set_limit(key.replace("-", "_"), value)
    except ValueError as error:
        typer.secho(str(error), fg="red", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"{key} is now {value}.")


@routing_app.command("report")
def routing_report(
    days: int = typer.Option(30, "--days", min=1, help="How many days back."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """What shadow and advisory routing recorded in this project: counts only, never the prompts."""
    from .routing import report, report_text

    data = report(_project(), days)
    typer.echo(json.dumps(data, indent=2) if as_json else report_text(data))


@routing_app.command("reset")
def routing_reset() -> None:
    """Delete what routing recorded in this project."""
    from .routing import forget

    forget(_project())
    typer.echo("Routing records deleted.")


@app.command()
def settings(
    name: Optional[str] = typer.Argument(None, help="map, rework or delivery. Leave it out to see all three."),
    value: Optional[str] = typer.Argument(None, help="on or off; for delivery, one of " + ", ".join(DELIVERY_NAMES) + "."),
) -> None:
    """See or change the settings: the map with every prompt, how much guidance the hooks send, and the counting of edits."""
    project = _project()
    known = {
        "map": ("Send the starting map with every prompt", lambda: map_with_prompts(project), lambda on: set_map_with_prompts(project, on), project_file(project), "this project"),
        "delivery": ("How much guidance the hooks send by themselves", lambda: delivery(project), lambda v: set_delivery(project, v), project_file(project), "this project"),
        "rework": ("Count edits and broken rules for `tiffinai rework`", counting, set_counting, own_file(), "all projects on this computer"),
    }
    allowed = DELIVERY_NAMES if name == "delivery" else ("on", "off")
    if name is not None and name not in known or (value is not None and value not in allowed):
        raise typer.BadParameter(
            "Use: tiffinai settings map on|off, tiffinai settings rework on|off, or: tiffinai settings delivery "
            + "|".join(DELIVERY_NAMES)
        )
    if name and value:
        try:
            known[name][2](value if name == "delivery" else value == "on")
        except (ValueError, OSError) as error:
            typer.secho(str(error), fg="red", err=True)
            raise typer.Exit(1) from None
    for key, (what, read, _set, path, scope) in known.items():
        if name in (None, key):
            shown = read() if key == "delivery" else ("on" if read() else "off")
            typer.echo(f"{key:<8} {shown:<4} {what} ({scope}; {path})")


@eval_app.command("map")
def eval_map(
    n: int = typer.Option(40, "-n", help="How many recent changes to score."),
    k: int = typer.Option(8, "-k", help="How many files the map lists."),
    max_files: int = typer.Option(15, help="Skip changes that touched more files than this (refactors, formatting)."),
    full_message: bool = typer.Option(
        False, "--full-message", help="Use the whole commit message as the task, not just the subject (an easier test)."
    ),
    as_json: bool = typer.Option(False, "--json", help="Print every case as JSON."),
) -> None:
    """Score the starting map on this repo's own history: did it list the files each past change edited?"""
    project = _project()
    if not project.is_git:
        typer.secho("This folder is not a git repository, so there is no history to score against.", fg="red")
        raise typer.Exit(1)
    with _index(project, fresh=True) as index:
        if index.commit_count() == 0:
            typer.secho("No git history learned yet; run `tiffinai learn` first.", fg="red")
            raise typer.Exit(1)
        score = score_map(project, index, n=n, k=k, max_files=max_files, full_message=full_message)
    if not score.cases:
        typer.secho("No past changes to score: the history has no commits that edited existing files.", fg="yellow")
        raise typer.Exit(1)
    typer.echo(score.to_json() if as_json else score.render())


@eval_app.command("routing")
def eval_routing(
    cases: List[Path] = typer.Option([], "--cases", help="JSON-lines files of labelled tasks. Default: benchmarks/routing/*.jsonl here."),
    only: Optional[str] = typer.Option(None, "--set", help="Only the cases from this file, such as dev or heldout."),
    in_repo: bool = typer.Option(False, "--in-repo", help="Add this repository's map guesses to each task, as `labs route` does."),
    as_json: bool = typer.Option(False, "--json", help="Print every case as JSON."),
) -> None:
    """Score model routing against hand-labelled tasks: acceptable tiers, over- and underclassification, sensitive
    tasks kept, unclear tasks abstained on. Local; no model is asked."""
    from . import routing_eval

    project = _project()
    paths = list(cases) or sorted((project.root / "benchmarks" / "routing").glob("*.jsonl"))
    if not paths:
        typer.secho("No labelled tasks: pass --cases, or run this where benchmarks/routing/ is.", fg="red")
        raise typer.Exit(1)
    loaded = [c for c in routing_eval.load(paths) if not only or c.source == only]
    if in_repo:
        if not project.has_rule_inputs:
            typer.secho("--in-repo needs a project Tiffin AI knows (run `tiffinai init`).", fg="red")
            raise typer.Exit(1)
        with _index(project, need_chunks=False) as index:
            loaded = routing_eval.with_map(loaded, project, index)
    results = routing_eval.run(loaded)
    title = ", ".join(filter(None, [only, f"map of {project.root.name}" if in_repo else ""]))
    typer.echo(routing_eval.to_json(results) if as_json else routing_eval.render(results, title))


@eval_app.command("outcome")
def eval_outcome(
    n: int = typer.Option(20, "-n", help="How many recent changes to replay."),
    condition: List[str] = typer.Option(
        list(outcome.DEFAULT_CONDITIONS),
        "--condition",
        "-c",
        help="Repeatable. full: the repo's own CLAUDE.md/AGENTS.md (the baseline). tiffin: those removed, Tiffin AI "
        "instead. full+tiffin: both. none: neither.",
    ),
    repeat: int = typer.Option(
        1, "--repeat", "-r", min=1, help="Run each task this many times per condition. 3 or more shows how much runs vary."
    ),
    resume: Optional[Path] = typer.Option(
        None, "--resume", help="Carry on with a stopped eval: its folder under .tiffinai/eval/. Uses that eval's own tasks and options."
    ),
    commit: List[str] = typer.Option([], "--commit", help="Replay these commits instead of the latest ones (repeatable)."),
    max_files: int = typer.Option(15, help="Skip changes that touched more files than this (refactors, formatting)."),
    full_message: bool = typer.Option(
        False, "--full-message", help="Give the agent the whole commit message, not just the subject (an easier test)."
    ),
    model: Optional[str] = typer.Option(None, help="Model for Claude Code. A full name, not an alias like sonnet, keeps it the same over time. Default: Claude Code's own."),
    max_turns: int = typer.Option(40, help="Stop a run after this many model turns."),
    timeout: int = typer.Option(20, help="Stop a run after this many minutes."),
    allow_bash: bool = typer.Option(
        False, "--allow-bash", help="Let the agent run shell commands in its copy of the repo (blocked by default)."
    ),
    setup: Optional[str] = typer.Option(None, help="Command run in each copy before the agent starts, e.g. 'uv sync'."),
    test: Optional[str] = typer.Option(None, help="Command run in each copy after the agent; exit code 0 counts as passed."),
    with_map: Optional[bool] = typer.Option(None, "--map/--no-map", help="Whether Tiffin AI sends its map with the prompt. Default: as set for this project."),
    claude: str = typer.Option("claude", help="The Claude Code command, if it is not on PATH as `claude`."),
    dry_run: bool = typer.Option(False, "--dry-run", help="List the tasks and what each condition gets, and run nothing."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Start without asking first."),
    as_json: bool = typer.Option(False, "--json", help="Print every run as JSON."),
) -> None:
    """Replay recent changes with Claude Code, with and without Tiffin AI: cost, time, tool calls, right files."""
    project = _project()
    say = lambda msg="": typer.echo(msg, err=as_json)  # noqa: E731 - keep stdout clean for --json
    if resume:
        _resume_outcome(project, resume, claude, dry_run, yes, as_json)
        return
    names = list(dict.fromkeys(condition))
    try:
        plan = outcome.plan_outcome(project, names, n, repeat, max_files, full_message, commit or None)
    except ValueError as exc:
        typer.secho(str(exc), fg="red")
        raise typer.Exit(1)
    tasks, conditions, runs = plan.tasks, plan.conditions, plan.runs
    with_map = map_with_prompts(project) if with_map is None else with_map

    say(f"Tasks ({len(tasks)}): each starts from the commit's parent; the agent gets the commit's {'message' if full_message else 'subject'}.")
    for t in tasks:
        more = f" (+{len(t.files) - 3} more)" if len(t.files) > 3 else ""
        say(f"  {t.hash[:7]} {t.subject[:60]}  -> {', '.join(t.files[:3])}{more}")
    say("Conditions:")
    for c in conditions:
        files = "the repo's CLAUDE.md, AGENTS.md and rule folders as they were" if c.instructions else "no CLAUDE.md, AGENTS.md or rule folders"
        extra = (
            f"; Tiffin AI with your current .context/ ({plan.rules} rules), history up to the parent, hooks and MCP server, {'the map with the prompt' if with_map else 'no map with the prompt'}"
            if c.tiffin
            else ""
        )
        say(f"  {c.name} ({c.design}, {c.label}): {files}{extra}")
    for warning in plan.warnings:
        typer.secho(f"  Warning: {warning}", fg="yellow", err=as_json)
    if dry_run:
        say(f"\nDry run: {runs} Claude Code runs would start; nothing was run.")
        return

    times = f" x {repeat} repeats" if repeat > 1 else ""
    found = _ready_to_run(
        claude, yes, f"Start {runs} Claude Code runs ({len(tasks)} tasks x {len(conditions)} conditions{times}, up to {max_turns} turns each)?"
    )
    opts = outcome.Options(
        conditions=tuple(names),
        repeats=repeat,
        max_turns=max_turns,
        model=model,
        timeout_s=timeout * 60,
        allow_bash=allow_bash,
        setup_cmd=setup,
        test_cmd=test,
        claude=found,
        map=with_map,
    )
    _show_outcome(outcome.run_outcome(project, tasks, opts, runner=outcome.run_claude, progress=_to_stderr), as_json)


def _to_stderr(message: str) -> None:
    typer.echo(message, err=True)


def _ready_to_run(claude: str, yes: bool, question: str) -> str:
    """The path to Claude Code, once the user has agreed to spend their usage on the runs."""
    found = outcome.find_claude(claude)
    if not found:
        typer.secho(f"Claude Code's CLI ({claude!r}) was not found. Install Claude Code, or pass its path with --claude.", fg="red")
        raise typer.Exit(1)
    if not yes:
        typer.confirm(f"\n{question} They use your Claude account's usage.", abort=True, err=True)
    return found


def _resume_outcome(project: Project, folder: Path, claude: str, dry_run: bool, yes: bool, as_json: bool) -> None:
    try:
        saved = outcome.load_report(folder.resolve())
        outcome.check_resumable(project, saved)
    except ValueError as exc:
        typer.secho(str(exc), fg="red")
        raise typer.Exit(1)
    left = outcome.runs_left(saved)
    if not left:
        typer.echo("That eval is already complete.", err=as_json)
        _show_outcome(saved, as_json)
        return
    if dry_run:
        typer.echo(f"Dry run: {left} Claude Code runs are left; nothing was run.", err=as_json)
        return
    opts = outcome.options_of(saved)
    opts.claude = _ready_to_run(claude, yes, f"Start the {left} Claude Code runs that are left?")
    _show_outcome(
        outcome.run_outcome(project, saved.tasks, opts, runner=outcome.run_claude, progress=_to_stderr, resume=saved), as_json
    )


def _show_outcome(result: outcome.OutcomeReport, as_json: bool) -> None:
    typer.echo(result.to_json() if as_json else "\n" + result.render())
    if result.stopped:
        _to_stderr(f"\nTo carry on later: tiffinai labs eval outcome --resume \"{result.results_dir}\"")


def _bench_repos(suite: Path, names: Optional[List[str]] = None) -> List[bench.Repo]:
    repos = bench.load_suite(suite)
    unknown = set(names or []) - {r.name for r in repos}
    if unknown:
        raise bench.BenchError(f"Not in the suite: {', '.join(sorted(unknown))}. It has: {', '.join(r.name for r in repos)}.")
    return [r for r in repos if not names or r.name in names]


def _bench_errors(command):
    """Print the benchmark's own errors plainly instead of as a traceback."""

    @functools.wraps(command)
    def wrapped(*args, **kwargs):
        try:
            return command(*args, **kwargs)
        except ValueError as exc:
            typer.secho(str(exc), fg="red", err=True)
            raise typer.Exit(1)

    return wrapped


@bench_app.command("list")
@_bench_errors
def bench_list(suite: Path = SUITE_OPTION) -> None:
    """Show the suite's repos, and how many tasks each has."""
    for repo in _bench_repos(suite):
        n = len(repo.tasks())
        typer.echo(f"  {repo.name}  ({repo.kind})  {n} verified task{'s' if n != 1 else ''}  {repo.url}")


@bench_app.command("verify")
@_bench_errors
def bench_verify(
    repos: List[str] = typer.Argument(..., help="Repos of the suite."),
    n: int = typer.Option(10, "-n", min=1, help="How many good tasks to find, newest first. They replace the ones there are."),
    commit: List[str] = typer.Option([], "--commit", help="Verify this commit instead, and add it to the tasks there are. Repeatable; with one repo."),
    suite: Path = SUITE_OPTION,
) -> None:
    """Find tasks whose tests fail before the real change and pass after it. Uses Docker, not Claude."""
    chosen = _bench_repos(suite, repos)
    if commit and len(chosen) != 1:
        raise bench.BenchError("--commit goes with one repo.")
    bench.check_docker()
    for repo in chosen:
        typer.echo(f"{repo.name}: downloading the history and building the test image, if needed ...")
        project = bench.clone(repo)
        image = bench.build_image(repo, project)
        picked = bench.chosen_tasks(repo, project, commit) if commit else None
        good = [v for v in bench.verify(repo, project, image, len(picked or []) or n, typer.echo, picked) if v.ok]
        if not good:
            raise bench.BenchError(f"{repo.name}: no commit made a usable task.")
        bench.save_tasks(repo, good, add=bool(commit))
        typer.secho(f"{repo.name}: {len(good)} tasks saved to {repo.tasks_file}", fg="green")


@bench_app.command("rules")
@_bench_errors
def bench_rules(
    repo: str = typer.Argument(..., help="A repo of the suite with a rules.yaml."),
    n: int = typer.Option(50, "-n", min=1, help="How many past commits to look at."),
    suite: Path = SUITE_OPTION,
) -> None:
    """Show how often the repo's own commits break each scored rule. One they often break is not fair to score."""
    chosen = _bench_repos(suite, [repo])[0]
    checks = bench.load_rule_checks(chosen)
    if not checks:
        raise bench.BenchError(f"{repo} has no rules.yaml in {chosen.folder}.")
    project = bench.clone(chosen)
    commits = bench.candidates(chosen, project, n)
    broken = [bench.broken_rules(checks, bench.change_in_commit(project, t.hash)) for t in commits]
    typer.echo(f"{len(commits)} past commits of {repo}, by its own authors:")
    for check in checks:
        times = sum(any(b.startswith(check.id + " (") for b in found) for found in broken)
        typer.echo(f"  {check.id:22} broken in {times:3}  ({times / len(commits):.0%})  {check.says}")


@bench_app.command("run")
@_bench_errors
def bench_run(
    repos: List[str] = typer.Argument(..., help="Repos of the suite."),
    n: int = typer.Option(5, "-n", min=1, help="Tasks per repo."),
    repeat: int = typer.Option(3, "--repeat", "-r", min=1, help="Run each task this many times per condition."),
    condition: List[str] = typer.Option(
        [], "--condition", "-c",
        help=f"Repeatable; the first is the baseline. Default: full, and full+checks where every repo has rules to check, or else full+map. All: {', '.join(outcome.CONDITIONS)}.",
    ),
    model: Optional[str] = typer.Option(None, help="Full model name. Required for a new run, so results can be compared."),
    effort: Optional[str] = typer.Option(None, help="Claude Code's effort level, the same for every run: low, medium, high, xhigh or max. Default: the model's own."),
    max_turns: int = typer.Option(40, help="Stop a run after this many turns."),
    timeout: int = typer.Option(20, help="Stop a run after this many minutes."),
    max_usd_per_run: Optional[float] = typer.Option(None, min=0.01, help="Stop a run after the request that takes it past this many dollars."),
    max_tokens_per_run: Optional[int] = typer.Option(None, min=1000, help="The same for tokens, those read from the cache included."),
    max_spend: Optional[float] = typer.Option(None, min=0.01, help="Start no run that is likely to take all of them together past this many dollars, going by earlier runs; with --max-usd-per-run, none that could. Required with --yes."),
    seed: int = typer.Option(0, help="Draws which condition goes first on each task."),
    resume: bool = typer.Option(False, "--resume", help="Finish each repo's newest unfinished benchmark instead, with its own settings. Give --max-spend again: it is for one command."),
    redo_failed: bool = typer.Option(False, "--redo-failed", help="With --resume: also do again, in every condition, the tasks where a run failed through no doing of the agent."),
    with_map: bool = typer.Option(False, "--map/--no-map", help="Let Tiffin AI send its map with the prompt. It is off unless a project turns it on."),
    overhead: bool = typer.Option(False, "--overhead", help="Allow a condition in which Tiffin AI has nothing to send or check: it measures only what its hooks and tools cost."),
    claude: str = typer.Option("claude", help="The Claude Code command, if it is not on PATH as `claude`."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would run and what it would cost, and run nothing."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Start without asking first."),
    suite: Path = SUITE_OPTION,
) -> None:
    """Run Claude Code on the verified tasks, with and without Tiffin AI, and test its work in Docker."""
    chosen = _bench_repos(suite, repos)
    names = list(dict.fromkeys(condition)) or bench.default_conditions(chosen)
    unknown = [c for c in names if c not in outcome.CONDITIONS]
    if unknown:
        raise bench.BenchError(f"Unknown condition(s): {', '.join(unknown)}. Use: {', '.join(outcome.CONDITIONS)}.")
    if not resume and not model:
        raise bench.BenchError("Pass --model with a full model name, such as claude-sonnet-5-5. A benchmark must say what it measured.")
    if yes and not dry_run and max_spend is None:
        raise bench.BenchError("Pass --max-spend with --yes: nobody is asked, so say how many dollars the runs may cost in all.")
    if redo_failed and not resume:
        raise bench.BenchError("--redo-failed goes with --resume.")
    if not dry_run:
        bench.check_docker()
    plans = []
    for repo in chosen:
        project = bench.clone(repo)
        saved = bench.latest(project, unfinished=True, failed=redo_failed) if resume else None
        if resume:
            if not saved:
                typer.echo(f"{repo.name}: nothing to resume.")
                continue
            outcome.check_resumable(project, saved)
            again = outcome.drop_infrastructure_failures(saved) if redo_failed else 0
            opts, tasks, runs = outcome.options_of(saved), saved.tasks, outcome.runs_left(saved)
            if opts.image != bench.image_name(repo) or opts.protocol != bench.fingerprint(repo, tasks):
                raise bench.BenchError(f"{repo.name}: its Dockerfile, pinned commit, tests or rules changed since that benchmark started. Start a new one.")
            if again:
                typer.echo(f"{repo.name}: {again} tasks had a run that failed through no doing of the agent. All their runs are done again; the old ones stay in the results.")
        else:
            tasks = bench.verified_tasks(repo, project, n)
            bench.needs_checks(repo, names)
            opts = outcome.Options(
                conditions=tuple(names), repeats=repeat, max_turns=max_turns, model=model, timeout_s=timeout * 60,
                external=True, image=bench.image_name(repo), map=with_map,
                checks=bench.live_checks(repo), effort=effort, max_usd=max_usd_per_run, max_tokens=max_tokens_per_run, seed=seed,
                protocol=bench.fingerprint(repo, tasks),
            )
            runs = len(tasks) * len(names) * repeat
        plans.append((repo, project, tasks, opts, saved, runs))
        typer.echo(f"{repo.name}: {len(tasks)} tasks x {len(opts.conditions)} conditions ({', '.join(opts.conditions)}) x {opts.repeats} repeats, {runs} runs to do, {opts.model}")
        idle = []
        for name in [c for c in opts.conditions if outcome.CONDITIONS[c].tiffin and runs]:
            kind = outcome.CONDITIONS[name]
            checks = len(opts.checks) if kind.enforce else 0
            maps = opts.map if kind.map is None else kind.map
            sent = 0 if kind.delivery == "enforcement-only" else bench.sent_tokens(project, tasks[0], name, opts)
            idle += [] if sent or checks or maps else [name]
            gets = [f"about {sent:,} tokens of guidance on the first task"] if sent else []
            gets += ["the starting map"] if maps else []
            gets += [f"{checks} rules checked as it works"] if checks else []
            typer.echo(f"  {name}: the agent gets {' and '.join(gets) or 'nothing from Tiffin AI but its tools, and waits for its hooks'}.")
        if idle and not (overhead or dry_run or saved):
            raise bench.BenchError(
                f"{repo.name}: in {', '.join(idle)}, Tiffin AI has nothing to send or check, so its runs would be the baseline under another name. "
                "Use full+checks where there are rules to check, or full+map; or pass --overhead to measure just what its hooks and tools cost."
            )
        if dry_run:
            for t in tasks:
                typer.echo(f"  {t.hash[:9]}  {' '.join(t.subject.split())[:80]}" + (f"  ({t.issue})" if t.issue else ""))
    total = sum(p[-1] for p in plans)
    judged_again = any(r.error_type == "judge" for p in plans if p[4] for c in p[4].cases for r in c.runs.values())
    if not total and not judged_again:
        typer.echo("Nothing to run.")
        return
    others = [bench.clone(r) for r in _bench_repos(suite) if (bench.home_dir() / "repos" / r.name / ".git").exists()]
    cost = study.estimate([study.Planned(p[1], p[-1], p[3].model or "", p[3].max_usd) for p in plans], others, max_spend)
    typer.echo(f"\n{cost.render()}\nAt the prices of the API. On a Claude subscription the runs count against your usage limits instead.")
    if dry_run:
        typer.echo(f"Dry run: {total} Claude Code runs would start, one at a time; nothing was run.")
        return
    if max_spend is not None and cost.typical is None and not all(p[3].max_usd for p in plans):
        raise bench.BenchError("Pass --max-usd-per-run too: no run with this model has been made here, so nothing says what the first one may cost.")
    found = _ready_to_run(claude, yes, f"Start {total} Claude Code runs?")
    installed = outcome.claude_version(found)
    for repo, _project, _tasks, _opts, saved, _runs in plans:
        used = {v for _m, v in saved.setups() if v} if saved else set()
        if installed and used and used != {installed}:
            raise bench.BenchError(
                f"{repo.name}: that benchmark ran with Claude Code {', '.join(sorted(used))}; this is {installed}, and the two can't be compared. "
                f"Install that version again (claude install {min(used)}), or start a new benchmark."
            )
    reports = {}
    # For this command: what an earlier one spent on the same benchmark is not counted again.
    budget = outcome.Budget(max_spend, likely=cost.dearest) if max_spend is not None else None
    for at, (repo, project, tasks, opts, saved, _runs) in enumerate(plans):
        image = bench.build_image(repo, project)
        opts.claude = found
        run = functools.partial(outcome.run_claude, max_tokens=opts.max_tokens) if opts.max_tokens else outcome.run_claude
        report = outcome.run_outcome(
            project, tasks, opts, runner=run, progress=_to_stderr, resume=saved, judge=bench.make_judge(repo, project, image),
            review=bench.make_review(repo), budget=budget,
        )
        reports[repo.name] = report
        if report.stopped:
            _to_stderr(f"\nStopped: {report.stopped} To carry on later: tiffinai labs bench run {' '.join(p[0].name for p in plans[: at + 1])} --resume" + (" --max-spend <dollars>" if budget else ""))
            if not_started := [p[0].name for p in plans[at + 1 :] if not p[4]]:
                _to_stderr(f"Not started: {', '.join(not_started)}. Run them with the options of this command, not --resume.")
            break
    typer.echo("\n" + bench.render_suite(reports))


@bench_app.command("report")
@_bench_errors
def bench_report(
    repos: Optional[List[str]] = typer.Argument(None, help="Repos of the suite. Default: every one with results."),
    baseline: Optional[str] = typer.Option(None, help="Compare with this condition instead of the first one."),
    suite: Path = SUITE_OPTION,
) -> None:
    """Show the newest results of each repo, and all of them together if they were run alike."""
    reports, _projects = _bench_reports(suite, repos, baseline)
    typer.echo(bench.render_suite(reports))


def _bench_reports(suite: Path, repos: Optional[List[str]], baseline: Optional[str]) -> tuple:
    reports, projects = {}, {}
    for repo in _bench_repos(suite, repos):
        if (bench.home_dir() / "repos" / repo.name / ".git").exists():
            projects[repo.name] = bench.clone(repo)
            report = bench.latest(projects[repo.name])
            if report:
                reports[repo.name] = report
    if not reports:
        raise bench.BenchError("No benchmark results yet. Start with `tiffinai labs bench run`.")
    if baseline:
        study.baseline_first(reports, baseline)
    return reports, projects


@bench_app.command("export")
@_bench_errors
def bench_export(
    folder: Path = typer.Argument(..., help="A new or empty folder."),
    repos: Optional[List[str]] = typer.Argument(None, help="Repos of the suite. Default: every one with results."),
    baseline: Optional[str] = typer.Option(None, help="Compare with this condition instead of the first one."),
    suite: Path = SUITE_OPTION,
) -> None:
    """Write the newest results as files to publish: tasks, a CSV, a chart and every transcript, without this computer's names."""
    reports, projects = _bench_reports(suite, repos, baseline)
    who = [run_git(p.root, "config", key).strip() for p in list(projects.values())[:1] for key in ("user.name", "user.email")]
    try:
        written, ordinary = study.export(_bench_repos(suite), reports, projects, folder, who)
    except study.Leak as exc:
        raise bench.BenchError(str(exc))
    for name in written:
        typer.echo(f"  {folder / name}")
    if ordinary:
        typer.echo(f"{', '.join(ordinary)} could be a word of the code, so it was only taken out of folders. Search the files for it.")
    typer.echo("Read it before you publish it: transcripts hold whatever the agent read and wrote.")


@app.command(hidden=True)
def serve() -> None:
    """Run the MCP server over stdio (Claude Code starts this for you via .mcp.json)."""
    from .mcp_server import serve as run_server

    run_server(_project())


@labs_command("dashboard")
def dashboard(
    port: int = typer.Option(7717, help="Port on this computer. 0 picks a free one."),
    no_open: bool = typer.Option(False, "--no-open", help="Don't open the browser."),
) -> None:
    """Open a local web page with your usage, and run and compare experiments from it."""
    import webbrowser

    from .dashboard import serve_dashboard

    try:
        serve_dashboard(_project(), port, typer.echo, None if no_open else webbrowser.open)
    except OSError as exc:
        typer.secho(f"Could not use port {port} ({exc.strerror or exc}). Is the dashboard already open? Try --port 0.", fg="red")
        raise typer.Exit(1)


@hook_app.command("prompt")
def hook_prompt() -> None:
    """UserPromptSubmit hook."""
    raise typer.Exit(prompt_hook(sys.stdin, sys.stdout))


@hook_app.command("codex-prompt")
def hook_codex_prompt() -> None:
    """UserPromptSubmit hook for Codex."""
    raise typer.Exit(prompt_hook(sys.stdin, sys.stdout, agent="codex"))


@hook_app.command("stop")
def hook_stop() -> None:
    """Stop hook for Claude Code."""
    from .hooks import stop_hook

    raise typer.Exit(stop_hook(sys.stdin, sys.stderr))


@hook_app.command("codex-stop")
def hook_codex_stop() -> None:
    """Stop hook for Codex."""
    from .hooks import codex_stop_hook

    raise typer.Exit(codex_stop_hook(sys.stdin, sys.stdout))


@hook_app.command("subagent-start")
def hook_subagent_start() -> None:
    """SubagentStart hook."""
    raise typer.Exit(helper_hook(sys.stdin, sys.stdout))


@hook_app.command("post-edit")
def hook_post_edit() -> None:
    """PostToolUse hook for opening and editing files."""
    raise typer.Exit(file_hook(sys.stdin, sys.stderr, sys.stdout))


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):  # a letter the console can't show must not end the command
            stream.reconfigure(errors="backslashreplace")
    # On Windows, Click turns src/**/*.py into file names itself, quoted or not. A replay needs the pattern.
    app(windows_expand_args=sys.argv[1:2] not in (["replay"], ["rule"]))


if __name__ == "__main__":
    main()
