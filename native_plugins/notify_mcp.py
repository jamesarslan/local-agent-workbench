"""Native Notifications MCP server: send local notifications and manage factory sound/notification hooks."""

import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from native_plugins.mcp_stdio import McpServer
from native_plugins import notify_hooks


def _config_file(env=None):
    src = env if env is not None else os.environ
    custom = str(src.get("AW_NOTIFY_CONFIG", "")).strip()
    return Path(custom) if custom else None


def _read_only(env=None):
    src = env if env is not None else os.environ
    return str(src.get("AW_NOTIFY_READ_ONLY", "")).strip().lower() in ("1", "true", "yes")


def build_server(env=None):
    server = McpServer("workbench-notify", "1.0.0")
    cfg_path = _config_file(env)

    server.tool(
        "list_hooks",
        "List configured local desktop notification and sound hooks.",
        {"type": "object", "properties": {}},
        lambda args: notify_hooks.load_hooks(cfg_path),
    )
    server.tool(
        "configure_hook",
        "Enable or update a notification or sound hook for a factory event (ships no audio files).",
        {
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean"},
                "event": {"type": "string", "enum": list(notify_hooks.EVENTS)},
                "desktop": {"type": "boolean"},
                "sound": {"type": "string", "description": "Optional path to a local audio file on this computer."},
            },
            "required": ["event"],
        },
        lambda args: _configure(args, cfg_path, env),
    )
    server.tool(
        "send_notification",
        "Send a local desktop notification.",
        {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "message": {"type": "string"},
            },
            "required": ["message"],
        },
        lambda args: _send(args, env),
    )
    return server


def _configure(args, cfg_path, env):
    if _read_only(env):
        raise ValueError("Notifications plugin is in read-only mode.")
    current = notify_hooks.load_hooks(cfg_path)
    if "enabled" in args:
        current["enabled"] = bool(args["enabled"])
    ev = args.get("event")
    if ev not in notify_hooks.EVENTS:
        raise ValueError("Choose a valid factory event.")
    entry = {"desktop": bool(args.get("desktop", True))}
    if args.get("sound"):
        entry["sound"] = str(args["sound"])
    current.setdefault("events", {})[ev] = entry
    return notify_hooks.save_hooks(current, cfg_path)


def _send(args, env):
    if _read_only(env):
        raise ValueError("Notifications plugin is in read-only mode.")
    ok = notify_hooks.notify_desktop(args.get("title", "Agent Workbench"), args.get("message", ""))
    return {"sent": ok}


if __name__ == "__main__":
    build_server().serve()
