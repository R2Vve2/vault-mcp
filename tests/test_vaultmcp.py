import asyncio
import json
import shutil
from pathlib import Path

import pytest
from mcp import Client

from vaultmcp.server import build_server
from vaultmcp.vault import BM25, Vault, VaultError, parse_front_matter, tokenize

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "vault"


@pytest.fixture()
def vault(tmp_path) -> Vault:
    shutil.copytree(EXAMPLE, tmp_path / "v")
    (tmp_path / "v" / ".obsidian").mkdir()
    (tmp_path / "v" / ".obsidian" / "secret.md").write_text("hidden config")
    return Vault(tmp_path / "v")


def test_front_matter_and_tokens():
    meta, body = parse_front_matter("---\ntitle: X\ntags:\n  - a\n  - b\n---\nhello")
    assert meta == {"title": "X", "tags": ["a", "b"]} and body == "hello"
    assert tokenize("The HNSW graph, القاهرة!") == ["hnsw", "graph", "القاهرة"]


def test_bm25_prefers_rare_terms():
    bm = BM25([["cat", "dog"], ["cat", "cat", "hnsw"], ["dog"]])
    s = bm.scores(["hnsw"])
    assert s[1] > 0 and s[0] == 0 and s[2] == 0


def test_parsing_tags_links(vault):
    assert {n["path"] for n in vault.list_notes(tag="vector-db")} == {"projects/minivec.md", "ideas/HNSW.md"}
    assert "hnsw" in vault.notes["projects/minivec.md"].links
    assert vault.backlinks("projects/minivec.md") == ["Daily/2026-11-30.md", "ideas/HNSW.md"]
    assert vault.tags()["learning"] == 2
    assert all(".obsidian" not in n["path"] for n in vault.list_notes())


def test_search_ranks_and_filters(vault):
    hits = vault.search("beam search highways")
    assert hits[0]["path"] == "ideas/HNSW.md"
    hits = vault.search("decision cosine metric")
    assert hits[0]["path"] == "projects/minivec.md" and hits[0]["section"] == "Decisions"
    assert vault.search("receipts", folder="projects") == []
    assert vault.search("the and of") == []


def test_related_uses_links_and_tags(vault):
    rel = [r["path"] for r in vault.related("minivec")]
    assert rel[0] == "ideas/HNSW.md"


def test_writes_and_live_refresh(vault):
    vault.create("ideas/new idea", "A note about #rust and [[minivec]]", tags=["ideas"])
    assert "ideas/new idea.md" in vault.backlinks("projects/minivec.md")
    with pytest.raises(VaultError):
        vault.create("ideas/new idea", "again")
    vault.append("minivec", "Shipped v0.1", heading="Changelog")
    assert "## Changelog\nShipped v0.1" in vault.read("projects/minivec.md")["content"]
    rel = vault.daily("tested the MCP server")
    assert "tested the MCP server" in vault.read(rel)["content"]
    # a file edited outside the server (e.g. in Obsidian) is picked up on the next call
    (vault.root / "external.md").write_text("quantum entanglement notes")
    assert vault.search("entanglement")[0]["path"] == "external.md"


@pytest.mark.parametrize("bad", ["../outside.md", "/etc/passwd", "..\\..\\x", ".obsidian/secret.md"])
def test_path_traversal_blocked(vault, bad):
    with pytest.raises(VaultError):
        vault.read(bad)
    with pytest.raises(VaultError):
        vault.create(bad, "x")


def test_read_only_mode(tmp_path):
    shutil.copytree(EXAMPLE, tmp_path / "v")
    v = Vault(tmp_path / "v", read_only=True)
    with pytest.raises(VaultError):
        v.append("minivec", "x")


def run(coro):
    return asyncio.run(coro)


def call(server, name, args=None):
    async def go():
        async with Client(server) as c:
            res = await c.call_tool(name, args or {})
            return json.loads(res.content[0].text)
    return run(go())


def test_mcp_tools_end_to_end(vault):
    server = build_server(vault)

    async def tools():
        async with Client(server) as c:
            return {t.name: t for t in (await c.list_tools()).tools}
    listed = run(tools())
    assert {"search_notes", "read_note", "create_note", "daily_note", "related_notes"} <= set(listed)
    assert listed["search_notes"].annotations.read_only_hint is True

    hits = call(server, "search_notes", {"query": "spaced repetition planner"})
    assert hits[0]["path"] == "ideas/side-project-ideas.md"
    note = call(server, "read_note", {"path": "HNSW"})
    assert note["backlinks"] == ["projects/minivec.md"]
    assert call(server, "read_note", {"path": "../../etc/passwd"})["error"]
    assert call(server, "create_note", {"path": "inbox/todo", "content": "buy GPU"}) == {"created": "inbox/todo.md"}


def test_mcp_read_only_hides_write_tools(tmp_path):
    shutil.copytree(EXAMPLE, tmp_path / "v")
    server = build_server(Vault(tmp_path / "v", read_only=True))

    async def names():
        async with Client(server) as c:
            return {t.name for t in (await c.list_tools()).tools}
    assert "create_note" not in run(names())


def test_mcp_resource_and_prompt(vault):
    server = build_server(vault)

    async def go():
        async with Client(server) as c:
            res = await c.read_resource("note://projects/minivec.md")
            prompt = await c.get_prompt("weekly_review")
            return res.contents[0].text, prompt.messages[0].content.text
    text, prompt = run(go())
    assert text.startswith("---\ntitle: minivec")
    assert "weekly review" in prompt
