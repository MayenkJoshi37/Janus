"""Integration tests for the strictly stdio MCP server (handshake + all 6 narrow tools)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from janus_wake.cli.init_cmd import initialize_brain
from janus_wake.core.paths import JanusPaths
from janus_wake.models.ledger import LedgerItem
from janus_wake.storage.ledger_store import LedgerStore

_EXPECTED_TOOLS = {
    "janus_get_briefing",
    "janus_search_memory",
    "janus_get_ledger",
    "janus_capture_note",
    "janus_resolve_loop",
    "janus_propose_core_update",
}


def _parse_tool_json(result: object) -> object:
    content = getattr(result, "content", [])
    assert content, f"Expected non-empty content, got {result!r}"
    text = content[0].text
    return json.loads(text)


async def _run_mcp_roundtrip(home: Path, ledger_id: str) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "janus_wake.mcp_server.server", "--home", str(home)],
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        init = await session.initialize()
        assert init.serverInfo.name == "janus"

        tools_resp = await session.list_tools()
        tool_names = {t.name for t in tools_resp.tools}
        assert tool_names == _EXPECTED_TOOLS

        # 1. Capture note with UTF-8 emoji and project tag.
        cap_res = await session.call_tool(
            "janus_capture_note",
            {
                "text": "Investigate Windows UTF-8 MCP stream 🚪",
                "project": "Janus",
                "tags": ["mcp", "utf8"],
                "priority": 4,
            },
        )
        assert not cap_res.isError
        cap_data = _parse_tool_json(cap_res)
        assert isinstance(cap_data, dict)
        assert cap_data["project"] == "Janus"

        # 2. Search memory with project filter (hit on Janus, miss on Other).
        search_hit = await session.call_tool(
            "janus_search_memory",
            {"query": "UTF-8", "project": "Janus"},
        )
        assert not search_hit.isError
        hit_data = _parse_tool_json(search_hit)
        assert isinstance(hit_data, dict)
        assert hit_data["count"] >= 1
        assert "🚪" in hit_data["results"][0]["title"]

        search_miss = await session.call_tool(
            "janus_search_memory",
            {"query": "UTF-8", "project": "Other"},
        )
        assert not search_miss.isError
        miss_data = _parse_tool_json(search_miss)
        assert isinstance(miss_data, dict)
        assert miss_data["count"] == 0
        assert miss_data["results"] == []

        # 3. Get briefing scoped to Janus project.
        brief_res = await session.call_tool("janus_get_briefing", {"project": "Janus"})
        assert not brief_res.isError
        brief_text = brief_res.content[0].text
        assert "Investigate Windows UTF-8 MCP stream" in brief_text
        assert "Janus" in brief_text

        # 4. Get ledger returns our seeded active loop.
        ledger_res = await session.call_tool("janus_get_ledger", {"project": "Janus"})
        assert not ledger_res.isError
        ledger_data = _parse_tool_json(ledger_res)
        assert isinstance(ledger_data, dict)
        assert any(row["id"] == ledger_id for row in ledger_data["items"])

        # 5. Propose core update -> writes to memory/proposals/, never touches core/.
        prop_ok = await session.call_tool(
            "janus_propose_core_update",
            {
                "target_path": "core/preferences.md",
                "reason": "Prefer stdio MCP without HTTP ports.",
                "proposed_patch": "+ - Always use stdio MCP locally.",
            },
        )
        assert not prop_ok.isError
        prop_data = _parse_tool_json(prop_ok)
        assert isinstance(prop_data, dict)
        assert prop_data["path"].startswith("memory/proposals/")

        # Invalid non-core target must fail.
        prop_bad = await session.call_tool(
            "janus_propose_core_update",
            {
                "target_path": "memory/semantic/escape.md",
                "reason": "Should fail",
                "proposed_patch": "+ nope",
            },
        )
        assert prop_bad.isError is True

        # 6. Resolve loop -> moves item from active/ to archive/.
        res_ok = await session.call_tool(
            "janus_resolve_loop",
            {
                "item_id": ledger_id,
                "summary": "Verified MCP round-trip cleanly.",
                "status": "done",
            },
        )
        assert not res_ok.isError
        resolved_data = _parse_tool_json(res_ok)
        assert isinstance(resolved_data, dict)
        assert resolved_data["status"] == "done"
        assert resolved_data["path"].startswith("state/ledger/archive/")


def test_mcp_stdio_handshake_and_all_six_tools(tmp_path: Path) -> None:
    home = tmp_path / ".janus"
    paths = JanusPaths(root=home)
    initialize_brain(paths, name="Mayenk", projects=["Janus"], init_git=False)
    original_prefs = paths.preferences_file.read_text(encoding="utf-8")

    item = LedgerItem(title="Verify MCP server", priority=4, project="Janus", source="manual")
    LedgerStore(paths).save(item)

    asyncio.run(_run_mcp_roundtrip(home, item.id))

    # core/preferences.md MUST be untouched!
    assert paths.preferences_file.read_text(encoding="utf-8") == original_prefs
    # Log file created under .index/ (never polluting stdout).
    assert (paths.index_dir / "janus-mcp.log").is_file()
    # Proposal created inside memory/proposals/.
    assert len(list(paths.proposals_dir.glob("*.md"))) == 1
    # Ledger item moved out of active/ into archive/.
    assert not (paths.ledger_active_dir / f"{item.id}.md").exists()
    assert (paths.ledger_archive_dir / f"{item.id}.md").is_file()
