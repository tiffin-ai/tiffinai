"""The `tiffinai` command."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

import typer

from . import __version__
from .checks import run_checks
from .chunk import load_chunks
from .compile import BuildResult, build_rules
from .evaluate import score_map
from .export import TARGETS, export
from .history import learn as learn_history
from .history import refresh as refresh_history
from .history import render_map, task_map
from .hooks import install_claude_hooks, install_mcp_config, post_edit_hook, prompt_hook
from .importer import apply_import, expand_sources, plan_import
from .index import Index
from .project import Project
from .report import analyse, latest_transcript
from .route import DEFAULT_BUDGET, build_context
from .scaffold import init_project
from .text import estimate_tokens

app = typer.Typer(
    help="Tiffin AI: a starting map from git history, only the rules that apply, and checks as it goes.",
    no_args_is_help=True,
    add_completion=False,
)
hook_app = typer.Typer(help="Entry points for Claude Code hooks (called by Claude Code, not by you).")
app.add_typer(hook_app, name="hook", hidden=True)
eval_app = typer.Typer(help="Measure how well Tiffin AI works on this repo.", no_args_is_help=True)
app.add_typer(eval_app, name="eval")


def _project() -> Project:
    return Project.find()


def _index(project: Project, need_chunks: bool = False, need_history: bool = False, fresh: bool = False) -> Index:
    """Open the index. ``fresh`` first catches the learned git history up with any new commits."""
    if not project.db_path.exists():
        typer.secho("No index yet. Run `tiffinai init` (or `tiffinai build` and `tiffinai learn`).", fg="red", err=True)
        raise typer.Exit(1)
    index = Index(project.db_path)
    if fresh:
        n = refresh_history(project, index)
        if n:
            typer.secho(f"(read {n} commit{'s' if n != 1 else ''} from git history)", fg="cyan", err=True)
    if need_history and index.commit_count() == 0:
        typer.secho("No git history learned yet; run `tiffinai learn`. Using code search only.", fg="yellow", err=True)
    if need_chunks and not index.all_chunks():
        typer.secho("No rules indexed yet; run `tiffinai build`.", fg="yellow", err=True)
    return index


@app.command()
def version() -> None:
    """Show the version."""
    typer.echo(f"tiffinai {__version__}")


@app.command()
def init(
    hooks: bool = typer.Option(True, help="Add Claude Code hooks to .claude/settings.json."),
    mcp: bool = typer.Option(True, help="Register the MCP server in .mcp.json."),
    codeowner: Optional[str] = typer.Option(None, help="GitHub user or team that must review .context/ changes, e.g. @you."),
) -> None:
    """Set up .context/ with starter files, and connect Claude Code."""
    project = _project()
    notes = init_project(project, codeowner)
    if hooks and install_claude_hooks(project):
        notes.append("added Tiffin AI hooks to .claude/settings.json")
    if mcp and install_mcp_config(project):
        notes.append("registered the tiffinai MCP server in .mcp.json")
    for note in notes or ["already set up; nothing to change"]:
        typer.echo(f"  {note}")

    result = build_rules(project)
    if _report_build(result):
        typer.echo(f"  indexed {len(result.chunks)} rules")
    if project.is_git:
        with Index(project.db_path) as index:
            typer.echo(f"  learned from {learn_history(project, index)} commits of git history")
    typer.echo(
        "\nNext: run `tiffinai import` to bring in an existing CLAUDE.md or AGENTS.md, or edit .context/core.md.\n"
        "Run `tiffinai build` after you change rules. The git history keeps itself up to date."
    )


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
        typer.echo(line)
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
        "Next: review them (they are drafts: check each type, priority and paths), then run `tiffinai build`.\n"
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


@app.command()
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


@app.command()
def route(
    task: str = typer.Argument(..., help="What the agent is about to do."),
    file: List[str] = typer.Option([], "--file", "-f", help="A file the task touches (repeatable)."),
    budget: int = typer.Option(DEFAULT_BUDGET, help="Token budget for the whole context."),
    no_map: bool = typer.Option(False, "--no-map", help="Leave out the starting map."),
) -> None:
    """Print the full context a task would get: core, starting map and rules."""
    project = _project()
    with _index(project, fresh=True) as index:
        context = build_context(project, index, task, file, budget, with_map=not no_map)
    typer.echo(context.render())
    typer.secho(f"\n(~{context.tokens} tokens of {budget} budget)", fg="cyan", err=True)


@app.command()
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


@app.command()
def check(files: Optional[List[str]] = typer.Argument(None, help="Files to check (default: changed files).")) -> None:
    """Run the enforced rules (grep, lint, scripts) on changed files."""
    project = _project()
    with _index(project, need_chunks=True) as index:
        violations = run_checks(project, index.all_chunks(), files or None)
    if not violations:
        typer.secho("All checks passed.", fg="green")
        return
    for v in violations:
        typer.secho(f"  {v}", fg="red")
    typer.secho(f"{len(violations)} violation(s).", fg="red")
    raise typer.Exit(1)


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


@app.command()
def report(
    transcript: Optional[Path] = typer.Option(None, help="A Claude Code transcript (.jsonl). Default: this project's latest."),
) -> None:
    """Show where a Claude Code session's tokens went: file reads, search, command output, prompts."""
    project = _project()
    path = transcript or latest_transcript(project.root)
    if not path or not path.exists():
        typer.secho("No Claude Code transcript found for this project. Pass one with --transcript.", fg="red")
        raise typer.Exit(1)
    typer.echo(analyse(path).render())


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


@app.command()
def serve() -> None:
    """Run the MCP server over stdio (Claude Code starts this for you via .mcp.json)."""
    from .mcp_server import serve as run_server

    run_server(_project())


@hook_app.command("prompt")
def hook_prompt() -> None:
    """UserPromptSubmit hook."""
    raise typer.Exit(prompt_hook(sys.stdin, sys.stdout))


@hook_app.command("post-edit")
def hook_post_edit() -> None:
    """PostToolUse hook for edits."""
    raise typer.Exit(post_edit_hook(sys.stdin, sys.stderr))


def main() -> None:
    app()


if __name__ == "__main__":
    main()
