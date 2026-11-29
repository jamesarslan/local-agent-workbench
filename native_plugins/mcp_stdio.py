"""Minimal stdlib MCP JSON-RPC 2.0 stdio server shared by Agent Workbench native plugins."""

import json
import sys

PROTOCOL_VERSION = "2024-11-05"
MAX_LINE_BYTES = 2 * 1024 * 1024


class McpServer:
    """Line-delimited JSON-RPC 2.0 MCP server over stdin/stdout."""

    def __init__(self, name, version="1.0.0"):
        self.name = name
        self.version = version
        self.tools = {}

    def tool(self, name, description, schema, handler):
        self.tools[name] = {
            "name": name,
            "description": description,
            "inputSchema": schema,
            "handler": handler,
        }

    def list_tools(self):
        return [
            {
                "name": item["name"],
                "description": item["description"],
                "inputSchema": item["inputSchema"],
            }
            for item in self.tools.values()
        ]

    def call_tool(self, name, arguments):
        item = self.tools.get(name)
        if item is None:
            return {
                "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
                "isError": True,
            }
        args = arguments if isinstance(arguments, dict) else {}
        try:
            result = item["handler"](args)
            if isinstance(result, str):
                text = result
            else:
                text = json.dumps(result, ensure_ascii=False, indent=2)
            return {"content": [{"type": "text", "text": text}], "isError": False}
        except Exception as exc:
            return {"content": [{"type": "text", "text": str(exc)}], "isError": True}

    def handle(self, message):
        if not isinstance(message, dict):
            return None
        req_id = message.get("id")
        method = message.get("method")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        if method == "notifications/initialized":
            return None
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": self.name, "version": self.version},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.list_tools()}}
        if method == "tools/call":
            result = self.call_tool(params.get("name"), params.get("arguments"))
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        if req_id is None:
            return None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve(self, stdin=None, stdout=None):
        inp = stdin or sys.stdin.buffer
        out = stdout or sys.stdout.buffer
        while True:
            raw = inp.readline(MAX_LINE_BYTES + 1)
            if not raw:
                break
            if len(raw) > MAX_LINE_BYTES:
                continue
            line = raw.decode("utf8", "replace").strip()
            if not line:
                continue
            if line.lower().startswith("content-length:"):
                try:
                    length = int(line.split(":", 1)[1].strip())
                except ValueError:
                    continue
                if length <= 0 or length > MAX_LINE_BYTES:
                    continue
                while True:
                    hdr = inp.readline(4096)
                    if not hdr or hdr in (b"\r\n", b"\n"):
                        break
                body = inp.read(length).decode("utf8", "replace")
                line = body.strip()
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            reply = self.handle(msg)
            if reply is not None:
                data = (json.dumps(reply, ensure_ascii=False) + "\n").encode("utf8")
                out.write(data)
                out.flush()
