"""Real stdio MCP integration: spawns `python -m zenmoney_mcp` and speaks JSON-RPC."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from .conftest import TOKEN, initial_state

ROOT = Path(__file__).resolve().parents[1]
VENV_PY = ROOT / ".venv" / "bin" / "python"
PY = str(VENV_PY if VENV_PY.exists() else sys.executable)

EXPECTED = {"sync_data", "get_accounts", "get_transactions", "get_categories", "get_budgets",
            "get_reminders", "suggest_category", "create_transaction", "update_transaction",
            "delete_transaction"}


class Rpc:
    def __init__(self, env_extra: dict[str, str]):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ZENMONEY_")}
        env.update(env_extra)
        self.proc = subprocess.Popen(
            [PY, "-m", "zenmoney_mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, env=env, cwd=str(ROOT),
        )
        self._id = 0

    def send(self, obj: dict) -> None:
        assert self.proc.stdin
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        self.send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}})
        assert self.proc.stdout
        while True:
            line = self.proc.stdout.readline()
            assert line, "server closed stdout; stderr=" + (self.proc.stderr.read() if self.proc.stderr else "")
            msg = json.loads(line)  # every stdout line must be valid JSON-RPC
            assert msg.get("jsonrpc") == "2.0"
            if msg.get("id") == self._id:
                return msg

    def handshake(self) -> dict:
        init = self.request("initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0"},
        })
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return init

    def close(self) -> str:
        assert self.proc.stdin
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        return self.proc.stderr.read() if self.proc.stderr else ""


@pytest.fixture
def rpc_no_token(tmp_path):
    r = Rpc({"ZENMONEY_TOKEN_FILE": str(tmp_path / "absent")})
    yield r
    r.close()


def test_stdio_handshake_and_tools_list(rpc_no_token):
    init = rpc_no_token.handshake()
    assert init["result"]["serverInfo"]["name"] == "zenmoney"
    assert "tools" in init["result"]["capabilities"]
    tools = rpc_no_token.request("tools/list")["result"]["tools"]
    assert {t["name"] for t in tools} == EXPECTED and len(tools) == 10
    for t in tools:
        schema = t["inputSchema"]
        assert schema["type"] == "object" and isinstance(schema.get("properties"), dict)
        assert t["description"]
        assert "readOnlyHint" in t["annotations"]
        for req in schema.get("required", []):
            assert req in schema["properties"]
    by = {t["name"]: t for t in tools}
    for name in ("sync_data", "get_accounts", "get_transactions", "get_categories", "get_budgets",
                 "get_reminders", "suggest_category"):
        assert by[name]["annotations"]["readOnlyHint"] is True
    for name in ("create_transaction", "update_transaction", "delete_transaction"):
        assert by[name]["annotations"]["readOnlyHint"] is False
    assert by["delete_transaction"]["annotations"]["destructiveHint"] is True
    assert by["create_transaction"]["annotations"]["destructiveHint"] is False
    ct = by["create_transaction"]["inputSchema"]["properties"]["type"]
    assert set(ct.get("enum", [])) == {"expense", "income", "transfer"}


def test_stdio_missing_token_gives_actionable_tool_error(rpc_no_token):
    rpc_no_token.handshake()
    res = rpc_no_token.request("tools/call", {"name": "get_accounts", "arguments": {}})["result"]
    assert res["isError"] is True
    text = res["content"][0]["text"]
    assert "token is not configured" in text and "ZENMONEY_ACCESS_TOKEN" in text


class _Handler(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):  # silence
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        _Handler.seen.append((self.path, self.headers.get("Authorization"), body))
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            self.send_response(401); self.end_headers(); return
        if self.path == "/v8/diff/":
            resp = dict(initial_state()) if not body.get("serverTimestamp") else {}
            resp["serverTimestamp"] = 2000
        else:
            resp = {"payee": "x", "tag": ["tag-cafe"], "merchant": "m1"}
        data = json.dumps(resp).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def test_stdio_end_to_end_against_local_http_server(tmp_path):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tokfile = tmp_path / "token"
    tokfile.write_text(TOKEN + "\n")
    r = Rpc({"ZENMONEY_API_URL": f"http://127.0.0.1:{srv.server_port}", "ZENMONEY_TOKEN_FILE": str(tokfile)})
    try:
        r.handshake()
        res = r.request("tools/call", {"name": "get_accounts", "arguments": {}})["result"]
        assert not res.get("isError")
        data = json.loads(res["content"][0]["text"])
        card = [a for a in data["accounts"] if a["title"] == "Credit card"][0]
        assert card["credit_limit"] == 100000
        res = r.request("tools/call", {"name": "sync_data", "arguments": {}})["result"]
        assert json.loads(res["content"][0]["text"])["server_timestamp"] == 2000
        res = r.request("tools/call", {"name": "suggest_category", "arguments": {"payee": "Cafe"}})["result"]
        assert json.loads(res["content"][0]["text"])["categories"][0]["title"] == "Cafe"
    finally:
        stderr = r.close()
        srv.shutdown()
    assert TOKEN not in stderr
    assert all(auth == f"Bearer {TOKEN}" for _, auth, _ in _Handler.seen)
