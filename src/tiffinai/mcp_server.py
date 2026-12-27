"""The MCP server: the tools an agent calls during a task."""

from __future__ import annotations

try:  # mcp 2.x renamed FastMCP to MCPServer; the parts used here are the same in both
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP

from .compile import RULE_CORE, for_agent, inspect_rules, refresh_rules, rule_files, rule_notices
from .contribution import make_plan, permission, run_plan, to_text
from .history import refresh, render_map, task_map
from .index import Index
from .project import CONTEXT_HEADER, Project
from .route import DEFAULT_BUDGET, build_context
from .settings import map_with_prompts

# Every call costs the agent a turn that re-reads its whole context, so it is told when not to call,
# too. With the map on, the prompt hook has usually sent it already. Without it the hooks send each rule
# once, so a later prompt often has no section at all: that must not look like a reason to call.
INSTRUCTIONS = (
    f'Tiffin AI sends the project\'s rules by itself, each once, in "{CONTEXT_HEADER.rstrip(":")}" sections. After the first '
    "one, don't call get_context for them. Call it if none came, or once you learn what the task really is, such as "
    "after reading a ticket. Call map_files only if you don't know where to look."
)
MAP_INSTRUCTIONS = (
    f'Tiffin AI gives you project context. A prompt with a "{CONTEXT_HEADER.rstrip(":")}" section already has the '
    "files and rules for what it asks, so don't call get_context for that. Call it when a task came without that "
    "section, or once you learn what the task really is, such as after reading a ticket."
)
CHECK_INSTRUCTIONS = " Call check before you finish, and fix every violation it reports."


def has_enforced_rules(project: Project) -> bool:
    return bool(inspect_rules(rule_files(project)).enforced)


def create_server(project: Project) -> FastMCP:
    """Advertise ``check`` without prompting agents to call it in projects without enforced rules."""
    enforced = has_enforced_rules(project)
    instructions = MAP_INSTRUCTIONS if map_with_prompts(project) else INSTRUCTIONS
    server = FastMCP("tiffinai", instructions=instructions + (CHECK_INSTRUCTIONS if enforced else ""))

    def index(fresh: bool = False) -> Index:
        if not project.has_rule_inputs:
            raise RuntimeError("No Tiffin AI index yet. Run `tiffinai init` first.")
        ix = Index(project.db_path)
        try:
            refresh_rules(project, ix)
            if fresh:
                refresh(project, ix)
        except Exception:
            ix.close()
            raise
        return ix

    def with_notices(ix: Index, text: str) -> str:
        notice = for_agent(rule_notices(project, ix))
        return "\n\n".join(part for part in (notice, text) if part)

    @server.tool()
    def get_context(task: str, files: list[str] | None = None, budget: int = DEFAULT_BUDGET) -> str:
        """The files most likely to matter for a task, and the project rules that apply. Not needed for
        what a "Context from Tiffin AI" section already told you."""
        with index(fresh=True) as ix:
            text = build_context(project, ix, task, files, budget).render()
            return with_notices(ix, text or "No context found for this task.")

    @server.tool()
    def map_files(task: str, k: int = 8) -> str:
        """Only the starting map: files and symbols similar past changes touched."""
        with index(fresh=True) as ix:
            text = render_map(task_map(project, ix, task, k=k))
            return with_notices(ix, text or "No similar past changes found.")

    @server.tool()
    def expand(chunk_id: str) -> str:
        """Full text of a rule or note, by id, plus one-line summaries of the chunks it links to."""
        with index() as ix:
            chunk = ix.get_chunk(chunk_id)
            if not chunk:
                return with_notices(ix, f"No chunk with id '{chunk_id}'.")
            linked = [ix.get_chunk(link) for link in chunk.links]
            text = f"[{chunk.id}] {chunk.render()}"
            if any(linked):
                text += "\n\nLinked:\n" + "\n".join(f"- {c.summary()}" for c in linked if c)
            return with_notices(ix, text)

    @server.tool()
    def search(query: str, k: int = 5) -> str:
        """Search the project's rules and notes."""
        with index() as ix:
            hits = ix.search_chunks(query, k)
            chunks = [ix.get_chunk(chunk_id) for chunk_id, _ in hits]
            text = "\n".join(f"- {c.summary()}" for c in chunks if c)
            return with_notices(ix, text or "Nothing found.")

    @server.tool()
    def check(files: list[str] | None = None, whole_files: bool = False) -> str:
        """Run the project's rules on what you changed since the main branch, in all files or the given ones.
        Fix every problem it lists. `whole_files` also looks at lines you did not change."""
        try:
            plan = make_plan(project, [project.rel(f) for f in files or []] or None, whole_files)
            return to_text(run_plan(plan, permission(plan, allow_commands=False)))
        except (ValueError, RuntimeError, OSError) as error:
            return f"Nothing was checked. {error}"

    @server.resource("context://core")
    def core() -> str:
        """The project's always-on core notes."""
        if not project.has_rule_inputs:
            return ""
        with index() as ix:
            return with_notices(ix, ix.get_meta(RULE_CORE) or "")

    return server


def serve(project: Project) -> None:
    from .plugin import in_use, started_by_plugin

    # The plugin starts this in every project. In one that doesn't use Tiffin AI, no tools and no instructions are sent.
    idle = started_by_plugin() and not in_use(project.root)
    (FastMCP("tiffinai") if idle else create_server(project)).run()  # stdio transport
