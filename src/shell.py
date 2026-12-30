"""Minimal stdio MCP endpoint. This file runs only inside the project container."""

import json
import subprocess
import sys
import tempfile
from typing import Any

TOOL = {
    "name": "shell",
    "description": "Run Bash in /work. Files persist across calls. Use heredocs for edits. Timeout 180s.",
    "inputSchema": {
        "type": "object",
        "properties": {"command": {"type": "string"}},
        "required": ["command"],
        "additionalProperties": False,
    },
}


def handle(method: str, params: dict[str, Any]) -> dict[str, Any]:
    if method == "initialize":
        return {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "lab", "version": "0.2"},
        }
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "ping":
        return {}
    if method != "tools/call" or params["name"] != TOOL["name"]:
        raise ValueError("unsupported method")
    with tempfile.TemporaryFile() as output:
        process = subprocess.run(
            ["timeout", "-k", "3", "180", "bash", "-c", params["arguments"]["command"]],
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            check=False,
        )
        output.seek(0)
        text = output.read(48001).decode(errors="replace")
    if len(text) > 48000:
        text = text[:48000] + "\n[truncated]"
    return {
        "content": [{"type": "text", "text": f"exit {process.returncode}\n{text}"}],
        "isError": bool(process.returncode),
    }


if __name__ == "__main__":
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        response = {"jsonrpc": "2.0", "id": request["id"]}
        try:
            response["result"] = handle(request["method"], request.get("params", {}))
        except (ValueError, KeyError, TypeError, OSError) as exc:
            response["error"] = {"code": -32602, "message": str(exc)}
        print(json.dumps(response), flush=True)
