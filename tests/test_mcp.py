"""Offline tests for the stdio MCP server and JSON-RPC boundary."""

from __future__ import annotations

import io
import json

import pytest

from reddit_rail import mcp


@pytest.mark.parametrize("payload", [[], 123, "x", "hello", None, True])
def test_mcp_handle_rejects_non_object_json_rpc(payload):
    resp = mcp.handle(payload)
    assert resp == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32600, "message": "invalid request"},
    }


def test_mcp_handle_rejects_missing_or_non_string_method():
    resp = mcp.handle({"jsonrpc": "2.0", "id": 7, "method": 42})
    assert resp["id"] == 7
    assert resp["error"]["code"] == -32600


def test_mcp_tools_call_rejects_non_dict_params():
    resp = mcp.handle({"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": ["bad"]})
    assert resp["id"] == 8
    assert resp["error"]["code"] == -32602


def test_mcp_tools_call_rejects_non_dict_arguments():
    resp = mcp.handle(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": "reddit_search", "arguments": "bad"},
        }
    )
    assert resp["id"] == 9
    assert resp["error"]["code"] == -32602


def test_mcp_serve_handles_non_object_json_line():
    stdin = io.StringIO('[]\n123\n"x"\n{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
    stdout = io.StringIO()
    assert mcp.serve(stdin, stdout) == 0
    responses = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert [r["error"]["code"] for r in responses[:3]] == [-32600, -32600, -32600]
    assert responses[3]["result"] == {}


def test_mcp_thread_rejects_unparseable_ref_without_network():
    assert "Cannot parse" in mcp.tool_thread("!!!")
