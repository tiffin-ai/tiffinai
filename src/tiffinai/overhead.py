"""`tiffinai labs overhead`: what Tiffin AI itself adds to a session.

The first part says what it would add, from the project's rules and the MCP server's own answers. The
second part is what it did add, from Claude Code's transcripts. Tokens are estimated at 4 characters each.
"""

from __future__ import annotations

import asyncio
import json

from .compile import refresh_rules
from .index import Index
from .project import Project
from .report import OWN_TOOLS, ProjectReport, own_lines
from .route import MAP_SHARE, essentials
from .settings import map_with_prompts
from .text import estimate_tokens


def mcp_tokens(project: Project) -> dict:
    """The size of what the MCP server tells an agent about itself."""
    from .mcp_server import create_server

    server = create_server(project)
    tools = [t.model_dump(by_alias=True, exclude_none=True) for t in asyncio.run(server.list_tools())]
    definitions = {
        t["name"]: estimate_tokens(json.dumps({"name": OWN_TOOLS + t["name"], "description": t.get("description", ""), "input_schema": t["inputSchema"]}))
        for t in tools
    }
    names = "\n".join(OWN_TOOLS + t["name"] for t in tools)
    return {"instructions": estimate_tokens(server.instructions or ""), "names": estimate_tokens(names), "definitions": definitions}


def expected(project: Project) -> dict:
    """What a session gets, from the rules as they are now."""
    with Index(project.db_path) as index:
        refresh_rules(project, index)
        chunks = index.all_chunks()
        always = essentials(project, index, lambda _name, _text: False)
    some = [c for c in chunks if not c.enforced and c.scope != "global"]
    by_file, by_task = [c for c in some if c.paths], [c for c in some if not c.paths]
    return {
        "core": estimate_tokens(always.core), "project_rules": sum(p.chunk.tokens for p in always.picked),
        "rules_by_file": {"rules": len(by_file), "tokens": sum(c.tokens for c in by_file)},
        "rules_by_task": {"rules": len(by_task), "tokens": sum(c.tokens for c in by_task)},
        "map_with_prompts": map_with_prompts(project), "map_up_to": MAP_SHARE, "mcp": mcp_tokens(project),
    }


def render(expect: dict, measured: ProjectReport | None) -> str:
    mcp = expect["mcp"]
    start = expect["core"] + expect["project_rules"]
    by_file, by_task = expect["rules_by_file"], expect["rules_by_task"]
    lines = [
        "What Tiffin AI adds to a session (estimated tokens, 4 characters each):",
        f"  {start:>6,}  once, with the first prompt: core.md ({expect['core']:,}) and rules for the whole project ({expect['project_rules']:,}).",
        f"  {start:>6,}  once for each helper (subagent), except Explore, Plan and forks.",
        f"  {by_file['tokens']:>6,}  at most, for {by_file['rules']} rules that come when a file they are about is opened. Each comes once.",
        f"  {by_task['tokens']:>6,}  at most, for {by_task['rules']} rules that come with a prompt about their subject. Each comes once.",
        f"  {expect['map_up_to']:>6,}  at most, with every prompt, for the starting map (it is on)." if expect["map_with_prompts"]
        else f"  {0:>6}  for the starting map: it is off, and the agent can ask for it.",
        f"  {mcp['instructions'] + mcp['names']:>6,}  for the MCP server's instructions and tool names, from the start.",
        f"  {sum(mcp['definitions'].values()):>6,}  for the definitions of its {len(mcp['definitions'])} tools. Claude Code loads each when it is looked up, or all at the start if",
        "          its tool search is off.",
        "All of it stays in the conversation, and is read again (from the cache, at a lower price) on every later turn.",
    ]
    if measured is None:
        return "\n".join([*lines, "", "There are no Claude Code sessions of this project to measure."])
    measured_lines = own_lines(measured.own, measured.total_tokens)
    if not measured_lines:
        return "\n".join([*lines, "", f"In the {measured.sessions} sessions found, Tiffin AI added nothing."])
    measured_lines[1] = f"What it added to {measured.sessions} sessions and {measured.subagent_runs} helpers (estimated from the transcripts):"
    return "\n".join([
        *lines, *measured_lines, "Tool definitions are not in the transcripts, so they are not in these numbers.",
    ])
