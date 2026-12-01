"""MCP server exposing a markdown vault to Claude (Desktop / Code), Cursor or any MCP client.

    python -m vaultmcp --vault "~/Documents/Obsidian/MyVault" [--read-only]
"""

from __future__ import annotations

import argparse
import json
import os

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .vault import Vault, VaultError

INSTRUCTIONS = """This server gives you the user's personal notes (a markdown / Obsidian vault).
Search before answering questions about the user's projects, ideas or past decisions, and cite
note paths. Prefer append_to_note or daily_note over create_note when a related note exists.
Never invent note contents: read a note before quoting it."""

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)


def build_server(vault: Vault) -> MCPServer:
    mcp = MCPServer("vault", instructions=INSTRUCTIONS, version="0.1.0")

    def safe(fn, *args, **kw) -> str:
        try:
            return json.dumps(fn(*args, **kw), ensure_ascii=False, indent=1)
        except VaultError as e:
            return json.dumps({"error": str(e)})

    @mcp.tool(annotations=READ)
    def search_notes(query: str, limit: int = 8, tag: str | None = None, folder: str | None = None) -> str:
        """Full-text search (BM25) over every note, ranked by relevance. Returns the best matching
        section of each note with a snippet. Optionally restrict to a #tag or a folder."""
        return safe(vault.search, query, max(1, min(limit, 30)), tag, folder)

    @mcp.tool(annotations=READ)
    def read_note(path: str) -> str:
        """Read a note's full markdown plus its tags, outgoing [[links]] and backlinks.
        `path` may be a relative path ("projects/idea.md") or just a note name ("idea")."""
        return safe(vault.read, path)

    @mcp.tool(annotations=READ)
    def list_notes(folder: str | None = None, tag: str | None = None) -> str:
        """List notes (path, title, tags), optionally inside a folder or with a tag."""
        return safe(vault.list_notes, folder, tag)

    @mcp.tool(annotations=READ)
    def recent_notes(limit: int = 10) -> str:
        """The most recently modified notes: what the user has been working on."""
        return safe(vault.recent, max(1, min(limit, 50)))

    @mcp.tool(annotations=READ)
    def related_notes(path: str, limit: int = 5) -> str:
        """Notes related to the given one via links, backlinks, shared tags and similar text."""
        return safe(vault.related, path, max(1, min(limit, 20)))

    @mcp.tool(annotations=READ)
    def list_tags() -> str:
        """Every tag in the vault with how many notes use it."""
        return safe(vault.tags)

    if not vault.read_only:
        @mcp.tool(annotations=WRITE)
        def create_note(path: str, content: str, tags: list[str] | None = None) -> str:
            """Create a new markdown note. Fails if it already exists (never overwrites)."""
            return safe(lambda: {"created": vault.create(path, content, tags)})

        @mcp.tool(annotations=WRITE)
        def append_to_note(path: str, text: str, heading: str | None = None) -> str:
            """Append text to the end of an existing note, optionally under a new ## heading."""
            return safe(lambda: {"updated": vault.append(path, text, heading)})

        @mcp.tool(annotations=WRITE)
        def daily_note(text: str) -> str:
            """Append a timestamped bullet to today's daily note (Daily/YYYY-MM-DD.md)."""
            return safe(lambda: {"updated": vault.daily(text)})

    @mcp.resource("note://{+path}", mime_type="text/markdown",
                  description="Raw markdown of a note, by relative path")
    def note_resource(path: str) -> str:
        return vault.read(path)["content"]

    @mcp.prompt()
    def weekly_review() -> str:
        """Summarise what changed in the vault recently and suggest next actions."""
        recent = vault.recent(15)
        listing = "\n".join(f"- {r['path']} (modified {r['modified']})" for r in recent)
        return ("Here are my most recently edited notes:\n" + listing +
                "\n\nRead the important ones with read_note, then write a short weekly review: "
                "what I worked on, open questions, and 3 concrete next actions. Cite note paths.")

    return mcp


def main(argv=None):
    ap = argparse.ArgumentParser(prog="vaultmcp", description="MCP server for a markdown/Obsidian vault")
    ap.add_argument("--vault", default=os.environ.get("VAULT_PATH"), help="folder containing your notes")
    ap.add_argument("--read-only", action="store_true", help="hide the create/append tools")
    ap.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    a = ap.parse_args(argv)
    if not a.vault:
        ap.error("--vault or VAULT_PATH is required")
    server = build_server(Vault(a.vault, read_only=a.read_only))
    server.run(transport=a.transport)


if __name__ == "__main__":
    main()
