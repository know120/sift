"""Unit and subprocess stdio integration tests for the Sift MCP server (mcp/server.py)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from mcp.server import SiftMCPServer
from sift.sample_data import create_sample_workspace


def test_mcp_protocol_tools_and_resources(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SIFT_DATA_DIR", str(tmp_path / "data"))
    workspace = create_sample_workspace(tmp_path / "sample_ws")
    srv = SiftMCPServer(db_path=tmp_path / "mcp.db")
    try:
        # 1. Initialize handshake
        init = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            }
        )
        assert init["result"]["protocolVersion"] == "2025-11-25"
        assert init["result"]["serverInfo"]["name"] == "sift-mcp"

        # Notifications produce no response
        assert srv.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

        # Ping
        assert srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"] == {}

        # 2. List tools
        tools_resp = srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
        assert {
            "search_files",
            "get_file_preview",
            "list_folders",
            "add_folder",
            "index_folders",
            "get_index_stats",
            "open_file",
            "reveal_in_folder",
        }.issubset(tool_names)

        # 3. Add and index sample folder
        add_resp = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "add_folder",
                    "arguments": {"path": str(workspace), "label": "Samples", "index_now": True},
                },
            }
        )
        assert add_resp["result"]["isError"] is False
        add_payload = json.loads(add_resp["result"]["content"][0]["text"])
        assert add_payload["index_counts"]["indexed"] >= 10

        # 4. Search by description
        search_resp = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "search_files",
                    "arguments": {"query": "blue revenue chart screenshot", "limit": 5},
                },
            }
        )
        assert search_resp["result"]["isError"] is False
        search_payload = json.loads(search_resp["result"]["content"][0]["text"])
        assert search_payload["total"] >= 1
        top = search_payload["results"][0]
        assert top["name"] == "revenue_chart_screenshot.png"

        # 5. Preview local file
        prev_resp = srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "get_file_preview", "arguments": {"file_id": top["id"]}},
            }
        )
        assert prev_resp["result"]["isError"] is False
        prev_payload = json.loads(prev_resp["result"]["content"][0]["text"])
        assert prev_payload["metadata"]["width"] == 1280

        # 6. Resources
        res_list = srv.handle_message({"jsonrpc": "2.0", "id": 7, "method": "resources/list"})
        uris = {r["uri"] for r in res_list["result"]["resources"]}
        assert {"sift://stats", "sift://folders"} == uris

        stats_res = srv.handle_message(
            {"jsonrpc": "2.0", "id": 8, "method": "resources/read", "params": {"uri": "sift://stats"}}
        )
        stats_data = json.loads(stats_res["result"]["contents"][0]["text"])
        assert stats_data["stats"]["total_files"] >= 10

        # 7. Error handling for unknown tool & missing resource
        bad_tool = srv.handle_message(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "nope", "arguments": {}}}
        )
        assert bad_tool["result"]["isError"] is True

        bad_res = srv.handle_message(
            {"jsonrpc": "2.0", "id": 10, "method": "resources/read", "params": {"uri": "sift://missing"}}
        )
        assert "error" in bad_res
    finally:
        srv.close()


def test_mcp_stdio_subprocess(tmp_path: Path):
    script = Path(__file__).resolve().parent.parent / "mcp" / "server.py"
    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "sub", "version": "1"}},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_index_stats", "arguments": {}}},
    ]
    stdin_data = "\n".join(json.dumps(m) for m in messages) + "\n"
    proc = subprocess.run(
        [sys.executable, str(script), "--data-dir", str(tmp_path / "stdio_data")],
        input=stdin_data,
        text=True,
        capture_output=True,
        timeout=15,
        check=True,
    )
    # Every line on stdout must be valid JSON-RPC
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(lines) == 3
    parsed = [json.loads(ln) for ln in lines]
    assert [p["id"] for p in parsed] == [1, 2, 3]
    assert parsed[0]["result"]["protocolVersion"] == "2024-11-05"
    assert any(t["name"] == "search_files" for t in parsed[1]["result"]["tools"])
    stats = json.loads(parsed[2]["result"]["content"][0]["text"])
    assert stats["stats"]["total_files"] == 0
