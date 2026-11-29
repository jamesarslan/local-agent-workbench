"""Plugins: MCP service catalogue, named accounts with secrets in the system vault, launch delivery."""

import asyncio
import base64
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
from secrets import token_bytes, token_hex
import sys
import tempfile
import threading
import time
import traceback
import unicodedata
from urllib.parse import urlsplit

from filelock import FileLock, Timeout

import paths
import runtime

ROOT = Path(__file__).resolve().parent
CATALOG_FILE = ROOT / "integrations_catalog.json"
DATA = runtime.DATA
STORE = "integrations.json"
VAULT = "Agent Workbench"
EXPORT_SCHEMA = "agent-workbench/integrations@1"
ENCRYPTED_EXPORT_SCHEMA = "agent-workbench/integrations-encrypted@1"
HARNESSES = ("claude", "codex", "omp", "opencode", "pi", "hermes")
HARNESS_NAMES = {
    "Claude Code": "claude",
    "Codex": "codex",
    "OMP": "omp",
    "opencode": "opencode",
    "Pi": "pi",
    "Hermes": "hermes",
}
HARNESS_LABELS = {ident: name for name, ident in HARNESS_NAMES.items()}
SERVICE_ID = r"[a-z0-9]+(-[a-z0-9]+)*"
ACCOUNT_ID = r"[0-9a-f]{16}"
SLOT = r"[a-z][a-z0-9_]{0,31}"
ENV_KEY = r"[A-Z][A-Z0-9_]{0,63}"
HEADER = r"[A-Za-z0-9-]{1,64}"
PROGRAMS = ("npx", "uvx", "docker", "python")
NATIVE_SCRIPT = re.compile(r"^native_plugins/[a-z0-9_]+\.py$")
TRANSPORTS = ("stdio", "http", "none")
AUTHS = ("token", "none", "server-login")
REQUIRES = ("node", "uv", "docker")
FIELD_KINDS = ("text", "url", "email", "host", "number", "path")
VALUES = {
    "text": r"[A-Za-z0-9 _.,:/@=+#~\[\]-]{1,200}",
    "email": r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63})+",
    "host": r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?",
    "number": r"[1-9][0-9]{0,5}",
}
ENTRY_KEYS = (
    "id",
    "label",
    "category",
    "publisher",
    "summary",
    "transport",
    "auth",
    "server",
    "fields",
    "setup",
    "scopes_note",
    "read_only_option",
    "docs_url",
    "licence",
    "version",
    "requires",
    "network",
    "warning",
    "triggers",
)
OPTIONAL_KEYS = ("write_option", "login")
FIELD_KEYS = ("slot", "label", "secret", "required", "kind", "help", "placeholder")
OPTION_KEYS = ("args", "url", "env", "headers", "note")
LOOPBACK = ("localhost", "127.0.0.1", "::1")
MARK = "aw-split:"
PART = 1000
MAX_PARTS = 24
MAX_SECRET = 16384
MAX_STORE = 4 << 20
MAX_BUNDLE = 1 << 20
MAX_ACCOUNTS = 500
MAX_TOOLS = 500
LOCK_WAIT = 10
PLAN_TTL = 1800
MAX_PLANS = 16
TEST_TIMEOUT = 60

NO_SERVICE = "Choose a service from the Plugins catalogue."
NO_ACCOUNT = "This account no longer exists. Refresh the list."
BAD_AGENT = "Choose a supported agent."
BUSY = "Workbench is still saving Plugins from another window. Wait a moment, then try again."
DAMAGED = (
    "The Plugins list in the data folder (integrations.json) cannot be read. "
    "Move that file aside, then add your accounts again."
)
BAD_CATALOG = "The Plugins catalogue of this build cannot be read. Reinstall Agent Workbench."
NO_VAULT = (
    "This computer has no usable system credential vault, so Workbench will not keep the secret. "
    "Turn on the system vault, then save the account again."
)
VAULT_FAILED = (
    "The system credential vault refused the request. "
    "Unlock it or restart Agent Workbench, then try again."
)
BAD_BUNDLE = "This is not a Plugins export file from Agent Workbench. Choose another file."
STALE_PLAN = "This import review has expired. Choose the file again."
MOVED = "Your Plugins list changed after you reviewed the import. Review the file again."

_OVERRIDE = None
_CATALOG = {"key": None, "services": None}
_CATALOG_LOCK = threading.Lock()
_PLANS = {}
_PLAN_LOCK = threading.Lock()
_SECRETS = threading.local()
_FACTORY = {"installed": False}
_FACTORY_LOCK = threading.Lock()


class MemoryVault:
    """A vault kept in memory for tests; limit is the largest entry in UTF-16 bytes, as Windows counts."""

    def __init__(self, limit=None):
        self.items, self.limit, self.reads = {}, limit, 0

    def get_password(self, service, user):
        self.reads += 1
        return self.items.get((service, user))

    def set_password(self, service, user, value):
        if self.limit is not None and len(value.encode("utf-16-le")) > self.limit:
            raise OSError("The stored value is larger than this vault accepts.")
        self.items[(service, user)] = value

    def delete_password(self, service, user):
        if (service, user) not in self.items:
            raise KeyError(user)
        del self.items[(service, user)]


def use_vault(store=None):
    """Keep secrets in store (keyring's three calls) instead of the system vault; None restores it."""
    global _OVERRIDE
    _OVERRIDE = store


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value, limit):
    return "".join(c for c in str(value) if unicodedata.category(c)[0] != "C")[:limit]


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf8")
    ).hexdigest()


def _url_ok(url):
    if not isinstance(url, str) or len(url) > 300:
        return False
    if not re.fullmatch(r"[A-Za-z0-9._~:/@=+,%-]+", url):
        return False
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        parts.port
    except ValueError:
        return False
    return bool(
        (parts.scheme == "https" or parts.scheme == "http" and host in LOOPBACK)
        and re.fullmatch(VALUES["host"], host)
        and not parts.username
        and not parts.password
        and not parts.query
        and not parts.fragment
    )


def _placeholder(text):
    """The slot a value names as a whole, such as {token}, or None."""
    found = re.fullmatch(r"\{(" + SLOT + r")\}", text) if isinstance(text, str) else None
    return found.group(1) if found else None


def _bearer(text):
    found = re.fullmatch(r"Bearer \{(" + SLOT + r")\}", text) if isinstance(text, str) else None
    return found.group(1) if found else None


def _need(ok):
    if not ok:
        raise ValueError(BAD_CATALOG)


def _check_text(value, limit, empty=False):
    _need(isinstance(value, str) and len(value) <= limit and (empty or value.strip()))
    _need(_clean(value, limit + 1) == value)


def _check_option(option, entry, writing=False):
    if option is None:
        _need(not writing)
        return
    _need(isinstance(option, dict) and set(option) <= set(OPTION_KEYS))
    _need(writing or "note" in option)
    if "note" in option:
        _check_text(option["note"], 240)
    stdio = entry["transport"] == "stdio"
    _need(stdio or not ({"args", "env"} & set(option)))
    _need(not stdio or not ({"url", "headers"} & set(option)))
    for arg in option.get("args", []):
        _check_text(arg, 200)
    if "url" in option:
        _need(_url_ok(option["url"]))
    for table in ("env", "headers"):
        values = option.get(table, {})
        _need(isinstance(values, dict))
        for key, value in values.items():
            _need(re.fullmatch(ENV_KEY if table == "env" else HEADER, key))
            _check_text(value, 200)
            _need("{" not in value)


def _check_server(entry, slots):
    server = entry["server"]
    if entry["transport"] == "none":
        _need(server is None)
        return
    _need(isinstance(server, dict))
    used = set()
    if entry["transport"] == "stdio":
        _need(set(server) <= {"command", "args", "env"})
        command = server.get("command")
        _need(isinstance(command, str) and (command in PROGRAMS or os.path.isabs(command)))
        args = server.get("args", [])
        _need(isinstance(args, list) and len(args) <= 32)
        if command == "python":
            _need(len(args) >= 1 and isinstance(args[0], str) and NATIVE_SCRIPT.fullmatch(args[0]))
            script = (ROOT / args[0]).resolve()
            _need(script.parent == (ROOT / "native_plugins").resolve() and script.is_file())
        for arg in args:
            _check_text(arg, 300)
            _need("{" not in arg)
        values = server.get("env", {})
        _need(isinstance(values, dict) and len(values) <= 24)
        for key, value in values.items():
            _need(re.fullmatch(ENV_KEY, key) and isinstance(value, str))
            slot = _placeholder(value)
            if slot is None:
                _check_text(value, 300)
                _need("{" not in value)
            else:
                _need(slot in slots)
                used.add(slot)
    else:
        _need(set(server) <= {"url", "headers"})
        _need(_url_ok(server.get("url")))
        values = server.get("headers", {})
        _need(isinstance(values, dict) and len(values) <= 8)
        for header, value in values.items():
            _need(re.fullmatch(HEADER, header) and isinstance(value, str))
            slot = _bearer(value) if header == "Authorization" else None
            slot = slot or _placeholder(value)
            if slot is None:
                _check_text(value, 300)
                _need("{" not in value)
            else:
                _need(slot in slots and slots[slot])
                used.add(slot)
    _need(used == set(slots))


def _check_entry(entry):
    _need(isinstance(entry, dict))
    _need(set(ENTRY_KEYS) <= set(entry) <= set(ENTRY_KEYS) | set(OPTIONAL_KEYS))
    ident = entry["id"]
    _need(isinstance(ident, str) and re.fullmatch(SERVICE_ID, ident) and len(ident) <= 32)
    for key, limit in (("label", 60), ("category", 24), ("publisher", 60), ("summary", 200)):
        _check_text(entry[key], limit)
    for key, limit in (("scopes_note", 240), ("network", 200), ("warning", 200)):
        _check_text(entry[key], limit, empty=True)
    _check_text(entry["licence"], 60)
    _check_text(entry["version"], 40)
    _need(entry["transport"] in TRANSPORTS and entry["auth"] in AUTHS)
    _need(isinstance(entry["triggers"], bool))
    _need(isinstance(entry["docs_url"], str) and _url_ok(entry["docs_url"]))
    _need(isinstance(entry["requires"], list) and set(entry["requires"]) <= set(REQUIRES))
    _need(isinstance(entry["setup"], list) and 1 <= len(entry["setup"]) <= 8)
    for step in entry["setup"]:
        _check_text(step, 300)
    fields = entry["fields"]
    _need(isinstance(fields, list) and len(fields) <= 12)
    slots = {}
    for field in fields:
        _need(isinstance(field, dict))
        _need(set(FIELD_KEYS) <= set(field) <= set(FIELD_KEYS) | {"default"})
        _need(isinstance(field["slot"], str) and re.fullmatch(SLOT, field["slot"]))
        _need(field["slot"] not in slots)
        _need(isinstance(field["secret"], bool) and isinstance(field["required"], bool))
        _need(field["kind"] in FIELD_KINDS and (not field["secret"] or field["kind"] == "text"))
        _check_text(field["label"], 60)
        _check_text(field["help"], 200)
        _check_text(field["placeholder"], 80, empty=True)
        if "default" in field:
            _need(not field["secret"] and _field_ok(field, field["default"]))
        slots[field["slot"]] = field["secret"]
    _check_server(entry, slots if entry["transport"] != "none" else {})
    _check_option(entry["read_only_option"], entry)
    if "write_option" in entry:
        _check_option(entry["write_option"], entry, writing=True)
        _need("note" not in entry["write_option"])
    if "login" in entry:
        login = entry["login"]
        _need(isinstance(login, list) and login and login[0] in PROGRAMS)
        for part in login:
            _check_text(part, 200)


def _read_catalog():
    try:
        info = CATALOG_FILE.stat()
        key = (str(CATALOG_FILE), info.st_mtime_ns, info.st_size)
    except OSError:
        raise ValueError(BAD_CATALOG) from None
    with _CATALOG_LOCK:
        if _CATALOG["key"] == key:
            return _CATALOG["services"]
        try:
            data = json.loads(CATALOG_FILE.read_text(encoding="utf8"))
        except (OSError, ValueError, RecursionError):
            raise ValueError(BAD_CATALOG) from None
        _need(isinstance(data, dict) and data.get("schema") == 1)
        _need(isinstance(data.get("services"), list))
        services = {}
        for entry in data["services"]:
            _check_entry(entry)
            _need(entry["id"] not in services)
            services[entry["id"]] = entry
        _CATALOG.update(key=key, services=services)
        return services


def _entry(service):
    return _read_catalog().get(service) if isinstance(service, str) else None


def _runs(entry, read_only=True):
    """What a connection starts or contacts, as text to show before switching it on."""
    if entry["transport"] == "none":
        return ""
    option = _option(entry, read_only)
    if entry["transport"] == "stdio":
        server = entry["server"]
        return " ".join([server["command"], *server.get("args", []), *option.get("args", [])])
    return option.get("url") or entry["server"]["url"]


def _enforced(entry):
    """True when the read-only switch changes how the server starts, in either direction."""
    changes = {"args", "url", "env", "headers"}
    found = set(entry["read_only_option"] or {}) | set(entry.get("write_option") or {})
    return bool(changes & found)


def catalog():
    """Every service in the catalogue, as the Plugins page shows it."""
    found = []
    for entry in _read_catalog().values():
        view = json.loads(json.dumps(entry))
        view.setdefault("write_option", None)
        view.setdefault("login", [])
        view["read_only_enforced"] = _enforced(entry)
        view["secret_slots"] = [f["slot"] for f in entry["fields"] if f["secret"]]
        view["runs"] = _runs(entry)
        found.append(view)
    return found


def harnesses():
    import project_setup

    return [
        {
            "id": ident,
            "label": HARNESS_LABELS[ident],
            "delivers": ident not in ("hermes", "opencode"),
            "note": project_setup.DELIVERY[HARNESS_LABELS[ident]],
        }
        for ident in HARNESSES
    ]


def _harness(value):
    if isinstance(value, str):
        if value in HARNESSES:
            return value
        if value in HARNESS_NAMES:
            return HARNESS_NAMES[value]
    raise ValueError(BAD_AGENT)


def vault_status():
    if _OVERRIDE is not None:
        return {"available": True, "backend": "memory", "reason": ""}
    try:
        import connections

        status = connections.vault_status()
    except Exception:
        return {"available": False, "backend": "none", "reason": NO_VAULT}
    return {
        "available": bool(status.get("available")),
        "backend": str(status.get("backend", "")),
        "reason": str(status.get("reason", "")),
    }


def _store():
    if _OVERRIDE is not None:
        return _OVERRIDE
    if not vault_status()["available"]:
        return None
    try:
        import keyring

        if "plaintext" in type(keyring.get_keyring()).__name__.lower():
            return None
    except Exception:
        return None
    return keyring


def _user(account_id, slot):
    return f"integration:{account_id}:{slot}"


def _short(value):
    return hashlib.sha256(value.encode("utf8")).hexdigest()[:16]


def _chunks(value):
    parts, current, size = [], [], 0
    for char in value:
        width = 2 if ord(char) > 0xFFFF else 1
        if size + width > PART:
            parts.append("".join(current))
            current, size = [], 0
        current.append(char)
        size += width
    if current:
        parts.append("".join(current))
    return parts


def _split(head):
    """(part count, digest) of a split value's head entry, or None for a value kept whole."""
    if not isinstance(head, str) or not head.startswith(MARK):
        return None
    found = re.fullmatch(re.escape(MARK) + r"([0-9]{1,2}):([0-9a-f]{16})", head)
    if not found or not 2 <= int(found.group(1)) <= MAX_PARTS:
        raise ValueError(VAULT_FAILED)
    return int(found.group(1)), found.group(2)


def _put(user, value):
    store = _store()
    if store is None:
        raise ValueError(NO_VAULT)
    parts = _chunks(value)
    if len(parts) > MAX_PARTS:
        raise ValueError("This value is too long to keep in the credential vault.")
    try:
        try:
            old = _split(store.get_password(VAULT, user))
        except ValueError:
            old = (MAX_PARTS, "")
        if len(parts) == 1:
            store.set_password(VAULT, user, value)
        else:
            for index, part in enumerate(parts, 1):
                store.set_password(VAULT, f"{user}#{index}", part)
            store.set_password(VAULT, user, f"{MARK}{len(parts)}:{_short(value)}")
        first = len(parts) + 1 if len(parts) > 1 else 1
        for index in range(first, (old[0] if old else 0) + 1):
            _forget(store, f"{user}#{index}")
    except ValueError:
        raise
    except Exception:
        raise ValueError(VAULT_FAILED) from None


def _forget(store, user):
    if store.get_password(VAULT, user) is not None:
        store.delete_password(VAULT, user)


def _get(user):
    store = _store()
    if store is None:
        raise ValueError(NO_VAULT)
    try:
        head = store.get_password(VAULT, user)
        split = _split(head)
        if split is None:
            return head
        parts = [store.get_password(VAULT, f"{user}#{index}") for index in range(1, split[0] + 1)]
    except ValueError:
        raise
    except Exception:
        raise ValueError(VAULT_FAILED) from None
    if any(not isinstance(part, str) for part in parts):
        raise ValueError(VAULT_FAILED)
    value = "".join(parts)
    if _short(value) != split[1]:
        raise ValueError(VAULT_FAILED)
    return value


def _drop(user):
    """Remove a saved value and its parts; False when the vault refused."""
    store = _store()
    if store is None:
        return False
    try:
        try:
            split = _split(store.get_password(VAULT, user))
        except ValueError:
            split = (MAX_PARTS, "")
        for index in range(1, (split[0] if split else 0) + 1):
            _forget(store, f"{user}#{index}")
        _forget(store, user)
    except Exception:
        return False
    return True


def _empty():
    return {"version": 1, "accounts": {}}


def _bool_map(value, keys=None):
    if not isinstance(value, dict):
        return {}
    return {
        k: True
        for k, v in value.items()
        if isinstance(k, str) and v is True and (keys is None or k in keys)
    }


def _record(raw, ident):
    """A stored account with every field of the right type, or None when it cannot be used."""
    if not isinstance(raw, dict) or raw.get("id") != ident or not re.fullmatch(ACCOUNT_ID, ident):
        return None
    service, label, name = raw.get("service"), raw.get("label"), raw.get("name")
    if not (
        isinstance(service, str)
        and re.fullmatch(SERVICE_ID, service)
        and isinstance(label, str)
        and isinstance(name, str)
        and re.fullmatch(r"[a-z0-9-]{1,48}", name)
    ):
        return None
    fields = raw.get("fields") if isinstance(raw.get("fields"), dict) else {}
    enabled = raw.get("enabled") if isinstance(raw.get("enabled"), dict) else {}
    record = {
        "id": ident,
        "service": service,
        "label": _clean(label, 60),
        "name": name,
        "fields": {
            k: v
            for k, v in fields.items()
            if isinstance(k, str) and re.fullmatch(SLOT, k) and isinstance(v, str)
        },
        "has": _bool_map(raw.get("has")),
        "created": _clean(raw.get("created", ""), 40),
        "updated": _clean(raw.get("updated", ""), 40),
        "enabled": {
            "harnesses": _bool_map(enabled.get("harnesses"), HARNESSES),
            "projects": _bool_map(enabled.get("projects")),
        },
        "read_only": raw.get("read_only") is True,
    }
    tested = raw.get("tested")
    if isinstance(tested, dict) and isinstance(tested.get("ok"), bool):
        count = tested.get("count")
        record["tested"] = {
            "at": _clean(tested.get("at", ""), 40),
            "ok": tested["ok"],
            "count": count if isinstance(count, int) and not isinstance(count, bool) else 0,
        }
    return record


def _store_file():
    return Path(DATA) / STORE


def _load():
    file = _store_file()
    try:
        with open(file, "rb") as stream:
            raw = stream.read(MAX_STORE + 1)
    except FileNotFoundError:
        return _empty()
    except OSError:
        raise ValueError(DAMAGED) from None
    try:
        data = json.loads(raw.decode("utf-8-sig")) if len(raw) <= MAX_STORE else None
    except (ValueError, RecursionError):
        data = None
    if (
        not isinstance(data, dict)
        or data.get("version") != 1
        or not isinstance(data.get("accounts"), dict)
    ):
        raise ValueError(DAMAGED)
    accounts = {}
    for ident, raw_record in data["accounts"].items():
        record = _record(raw_record, ident) if isinstance(ident, str) else None
        if record is not None:
            accounts[ident] = record
    return {"version": 1, "accounts": accounts}


def _edit(change):
    file = _store_file()
    lock = FileLock(str(file.with_name(STORE + ".lock")), timeout=LOCK_WAIT)
    try:
        lock.acquire()
    except Timeout:
        raise ValueError(BUSY) from None
    try:
        data = _load()
        before = json.dumps(data, sort_keys=True)
        result = change(data["accounts"])
        if json.dumps(data, sort_keys=True) != before:
            file.parent.mkdir(parents=True, exist_ok=True)
            runtime.write_json(file, data)
        return result
    finally:
        lock.release()


def _state(accounts):
    keys = [(r["id"], r["service"], r["label"].casefold()) for r in accounts.values()]
    return _digest(sorted(keys))

def _root(project):
    return paths.canonical(project)


def _fold(path):
    return paths.fold(str(path))


def _on_project(record, root):
    key = _fold(root)
    return any(_fold(path) == key for path in record["enabled"]["projects"])


def _set_project(record, root, on):
    key = _fold(root)
    projects = {p: True for p in record["enabled"]["projects"] if _fold(p) != key}
    if on:
        projects[str(root)] = True
    record["enabled"]["projects"] = projects


def _field_ok(field, value):
    if not isinstance(value, str) or len(value) > 300:
        return False
    if field["kind"] == "url":
        return _url_ok(value)
    if field["kind"] == "path":
        import project_setup

        return project_setup.is_local_path(value)
    pattern = VALUES[field["kind"]]
    if field["kind"] == "number" and re.fullmatch(pattern, value):
        return 1 <= int(value) <= 65535
    return re.fullmatch(pattern, value) is not None


def _secret_ok(value):
    return (
        isinstance(value, str)
        and 4 <= len(value) <= MAX_SECRET
        and not any(ord(c) < 32 or ord(c) == 127 for c in value)
        and not value.startswith(MARK)
    )


def _label(value):
    text = value.strip() if isinstance(value, str) else ""
    if not text or len(text) > 60 or _clean(text, 61) != text:
        raise ValueError(
            "Give the account a name of at most 60 characters, such as work or personal."
        )
    return text


def _slug(text):
    return "-".join(re.findall(r"[a-z0-9]+", text.lower()))[:24].strip("-") or "account"


def _name(service, label, accounts, own=None):
    base = f"{service}-{_slug(label)}"[:44].strip("-")
    taken = {r["name"] for r in accounts.values() if r["id"] != own}
    name, number = base, 2
    while name in taken:
        name, number = f"{base}-{number}", number + 1
    return name


def _missing(record, entry):
    found = []
    for field in entry["fields"]:
        kept = record["has"] if field["secret"] else record["fields"]
        if field["required"] and not kept.get(field["slot"]):
            found.append(field["slot"])
    return found


def _labels(entry):
    return {f["slot"]: f["label"] for f in entry["fields"]}


def _view(record, root=None):
    entry = _entry(record["service"])
    view = {
        "id": record["id"],
        "service": record["service"],
        "service_label": entry["label"] if entry else record["service"],
        "known": entry is not None,
        "label": record["label"],
        "name": record["name"],
        "fields": dict(record["fields"]),
        "has": dict(record["has"]),
        "created": record["created"],
        "updated": record["updated"],
        "enabled": {
            "harnesses": dict(record["enabled"]["harnesses"]),
            "projects": dict(record["enabled"]["projects"]),
        },
        "harnesses": {h: bool(record["enabled"]["harnesses"].get(h)) for h in HARNESSES},
        "projects": [
            {"path": path, "exists": os.path.isdir(path)}
            for path in sorted(record["enabled"]["projects"])
        ],
        "read_only": record["read_only"],
        "read_only_enforced": bool(entry) and _enforced(entry),
        "missing": _missing(record, entry) if entry else [],
        "tested": dict(record.get("tested") or {}),
    }
    view["ready"] = bool(entry) and not view["missing"]
    if entry and entry["transport"] != "none":
        view["runs"] = _runs(entry, record["read_only"])
    if root is not None:
        view["project_on"] = _on_project(record, root)
    return view


def list_accounts(project=None):
    root = _root(project) if project else None
    rows = sorted(_load()["accounts"].values(), key=lambda r: (r["service"], r["label"].casefold()))
    return [_view(record, root) for record in rows]


def _find(accounts, account_id):
    if not isinstance(account_id, str) or account_id not in accounts:
        raise ValueError(NO_ACCOUNT)
    return accounts[account_id]


def account(account_id):
    return _view(_find(_load()["accounts"], account_id))


def _clean_fields(entry, given, old):
    if not isinstance(given, dict):
        raise ValueError("The account settings could not be read. Reopen the form and try again.")
    known = {f["slot"]: f for f in entry["fields"]}
    fields = dict(old)
    for slot, value in given.items():
        field = known.get(slot)
        if field is None:
            raise ValueError(f"{entry['label']} has no setting named {_clean(slot, 40)}.")
        if field["secret"]:
            raise ValueError(f"Enter the {field['label']} in its secret box, not as a setting.")
        value = value.strip() if isinstance(value, str) else value
        if value == "":
            fields.pop(slot, None)
            continue
        if not _field_ok(field, value):
            raise ValueError(f"The {field['label']} is not valid. {field['help']}")
        fields[slot] = value
    for field in entry["fields"]:
        if field["secret"]:
            continue
        if field["slot"] not in fields and "default" in field:
            fields[field["slot"]] = field["default"]
        if field["required"] and field["slot"] not in fields:
            raise ValueError(f"Enter the {field['label']}.")
    return fields


def _clean_secrets(entry, given, forget):
    if not isinstance(given, dict) or not isinstance(forget, (list, tuple)):
        raise ValueError("The account secrets could not be read. Reopen the form and try again.")
    known = {f["slot"]: f for f in entry["fields"] if f["secret"]}
    found = {}
    for slot, value in given.items():
        field = known.get(slot)
        if field is None:
            raise ValueError(f"{entry['label']} has no secret named {_clean(slot, 40)}.")
        if value is None or value == "":
            continue
        value = value.strip() if isinstance(value, str) else value
        if not _secret_ok(value):
            raise ValueError(
                f"Paste the {field['label']} on one line; it has at least 4 characters."
            )
        found[slot] = value
    dropped = []
    for slot in forget:
        if slot not in known:
            raise ValueError(f"{entry['label']} has no secret named {_clean(slot, 40)}.")
        if slot not in found:
            dropped.append(slot)
    return found, dropped


def save_account(service, label, fields, secrets, account_id=None, *, forget=()):
    """Create or update an account; secret values go to the vault only, has-flags to disk."""
    entry = _entry(service)
    if entry is None:
        raise ValueError(NO_SERVICE)
    label = _label(label)
    values, dropped = _clean_secrets(entry, secrets or {}, forget or ())
    if (values or dropped) and _store() is None:
        raise ValueError(NO_VAULT)

    def change(accounts):
        if account_id is None:
            if len(accounts) >= MAX_ACCOUNTS:
                raise ValueError(
                    f"Plugins keeps at most {MAX_ACCOUNTS} accounts. Remove one first."
                )
            ident = token_hex(8)
            record = {
                "id": ident,
                "service": entry["id"],
                "label": label,
                "name": "",
                "fields": {},
                "has": {},
                "created": _now(),
                "updated": "",
                "enabled": {"harnesses": {}, "projects": {}},
                "read_only": _enforced(entry),
            }
        else:
            old = _find(accounts, account_id)
            if old["service"] != entry["id"]:
                raise ValueError(
                    "An account cannot move to another service. Add a new account instead."
                )
            record = json.loads(json.dumps(old))
            ident = record["id"]
        for other in accounts.values():
            same = other["label"].casefold() == label.casefold()
            if other["id"] != ident and other["service"] == entry["id"] and same:
                raise ValueError(
                    f"You already have a {entry['label']} account named {other['label']}. "
                    "Choose another name."
                )
        record["fields"] = _clean_fields(entry, fields or {}, record["fields"])
        record["label"], record["name"] = label, _name(entry["id"], label, accounts, ident)
        written = []
        try:
            for slot, value in values.items():
                _put(_user(ident, slot), value)
                written.append(slot)
        except ValueError:
            if account_id is None:
                for slot in written:
                    _drop(_user(ident, slot))
            raise
        for slot in values:
            record["has"][slot] = True
        for slot in dropped:
            _drop(_user(ident, slot))
            record["has"].pop(slot, None)
        record["updated"] = _now()
        record.pop("tested", None)
        accounts[ident] = record
        return record

    return _view(_edit(change))


def delete_account(account_id):
    """Remove an account and its saved secrets."""
    record = _find(_load()["accounts"], account_id)
    entry = _entry(record["service"])
    slots = set(record["has"])
    slots |= {f["slot"] for f in (entry or {}).get("fields", []) if f["secret"]}
    gone = all([_drop(_user(record["id"], slot)) for slot in sorted(slots)])

    def change(accounts):
        accounts.pop(account_id, None)

    _edit(change)
    message = "Account removed."
    if not gone:
        message = (
            "Account removed, but the system credential vault refused to delete its secrets; "
            f"remove the Agent Workbench entries starting with integration:{record['id']} yourself."
        )
    return {"removed": True, "secrets_removed": gone, "message": message}


def set_enabled(account_id, *, harness=None, project=None, on=True, exclusive=False):
    """Switch an account on or off for one agent CLI, one project folder, or both."""
    if type(on) is not bool:
        raise ValueError("Choose on or off.")
    if harness is None and project is None:
        raise ValueError("Choose an agent or a project folder to switch.")
    ident = _harness(harness) if harness is not None else None
    root = _root(project) if project is not None else None

    def change(accounts):
        record = _find(accounts, account_id)
        if ident is not None:
            switches = dict(record["enabled"]["harnesses"])
            switches.pop(ident, None)
            record["enabled"]["harnesses"] = switches | ({ident: True} if on else {})
        if root is not None:
            if on and exclusive:
                for other_id, other in accounts.items():
                    if other_id != account_id and other.get("service") == record.get("service"):
                        if _on_project(other, root):
                            _set_project(other, root, False)
                            other["updated"] = _now()
            _set_project(record, root, on)
        record["updated"] = _now()
        return record

    return _view(_edit(change), root)


def set_read_only(account_id, on):
    if type(on) is not bool:
        raise ValueError("Choose on or off.")

    def change(accounts):
        record = _find(accounts, account_id)
        record["read_only"] = on
        record["updated"] = _now()
        return record

    return _view(_edit(change))


def secret(account_id, slot):
    """A saved secret for code that uses it at once, such as a trigger; never for the interface."""
    record = _find(_load()["accounts"], account_id)
    entry = _entry(record["service"])
    field = next((f for f in (entry or {}).get("fields", []) if f["slot"] == slot), None)
    if field is None or not field["secret"]:
        raise ValueError(f"This account has no secret named {_clean(slot, 40)}.")
    if not record["has"].get(slot):
        raise ValueError(f"Save the {field['label']} of {record['name']} in Plugins first.")
    return _read(record, field)


def _read(record, field):
    value = _get(_user(record["id"], field["slot"]))
    if not value:
        raise ValueError(
            f"The saved {field['label']} of {record['name']} is missing from the system "
            "credential vault; save it again in Plugins."
        )
    return value


def _var(account_id, slot):
    return f"AW_I_{account_id.upper()}_{slot.upper()}"


def _option(entry, read_only):
    option = entry["read_only_option"] if read_only else entry.get("write_option")
    return option or {}


def _server(record, entry):
    """The neutral server form project_setup delivers; secrets appear only as variable names."""
    import project_setup

    option = _option(entry, record["read_only"])
    template = entry["server"]
    fields = {f["slot"]: f for f in entry["fields"]}
    needs = {}

    def reference(slot):
        if not record["has"].get(slot):
            return ""
        var = _var(record["id"], slot)
        needs[var] = slot
        return var

    def value(slot):
        text = record["fields"].get(slot, "")
        if text and fields[slot]["kind"] == "path":
            text = project_setup.local_path(text) or ""
        return text

    server = {
        "name": record["name"],
        "origin": "integration",
        "transport": entry["transport"],
        "command": "",
        "args": [],
        "cwd": "",
        "env": {},
        "env_from": [],
        "url": "",
        "headers": {},
        "header_env": {},
        "bearer_env": "",
        "platforms": {},
        "enabled": True,
        "env_ref": {},
        "account": record["id"],
        "service": entry["id"],
        "read_only": record["read_only"],
    }
    if entry["transport"] == "stdio":
        env, refs = {}, {}
        for key, text in (template.get("env", {}) | option.get("env", {})).items():
            slot = _placeholder(text)
            if slot is None:
                env[key] = text
            elif fields[slot]["secret"]:
                var = reference(slot)
                if var:
                    refs[key] = var
            elif value(slot):
                env[key] = value(slot)
        cmd = template["command"]
        raw_args = [*template.get("args", []), *option.get("args", [])]
        if cmd == "python" and raw_args and NATIVE_SCRIPT.fullmatch(raw_args[0]):
            cmd = sys.executable
            raw_args = [str((ROOT / raw_args[0]).resolve()), *raw_args[1:]]
        server |= {
            "command": cmd,
            "args": raw_args,
            "env": env,
            "env_ref": refs,
        }
    else:
        headers, header_env, bearer = {}, {}, ""
        for header, text in (template.get("headers", {}) | option.get("headers", {})).items():
            slot = _bearer(text) if header == "Authorization" else None
            whole = _placeholder(text)
            if slot:
                bearer = reference(slot) or bearer
            elif whole and fields[whole]["secret"]:
                var = reference(whole)
                if var:
                    header_env[header] = var
            elif whole:
                if value(whole):
                    headers[header] = value(whole)
            else:
                headers[header] = text
        server |= {
            "url": option.get("url") or template["url"],
            "headers": headers,
            "header_env": header_env,
            "bearer_env": bearer,
        }
    server["needs"] = needs
    return server


def _skipped(row, reason):
    row.update(status="skipped", reason=reason, vault={})


def rows(project, harness, taken=(), resolve=False):
    """Launch rows for project_setup: the accounts switched on for this folder, as one agent gets them.

    resolve reads the saved secrets into each sent row's vault map; without it the vault is not read.
    """
    ident = _harness(harness)
    try:
        root = _root(project)
    except ValueError:
        return []
    found = []
    for record in sorted(_load()["accounts"].values(), key=lambda r: r["name"]):
        entry = _entry(record["service"])
        if entry is None or entry["transport"] == "none" or not _on_project(record, root):
            continue
        server = _server(record, entry)
        row = {"server": server, "status": "sent", "reason": "", "vault": {}, "blanket": False}
        missing = _missing(record, entry)
        name = record["name"]
        if not record["enabled"]["harnesses"].get(ident):
            row["status"] = "off"
        elif name in taken:
            _skipped(
                row,
                f"Your registered server {name} is used instead of the Plugins account of that name.",
            )
        elif missing:
            label = _labels(entry)[missing[0]]
            _skipped(row, f"Save the {label} of {name} in Plugins to use it.")
        elif resolve and server["needs"]:
            fields = {f["slot"]: f for f in entry["fields"]}
            try:
                row["vault"] = {
                    var: _read(record, fields[slot]) for var, slot in server["needs"].items()
                }
            except ValueError as error:
                _skipped(row, str(error))
        found.append(row)
    return found


def servers_for(project, harness):
    """{name: server} for the accounts this agent receives in this folder; secrets as variable names."""
    return {
        row["server"]["name"]: row["server"]
        for row in rows(project, harness)
        if row["status"] == "sent"
    }


def launch_env(servers):
    """The child-process variables that the references in servers name, read from the vault now."""
    accounts = _load()["accounts"]
    env = {}
    for server in servers.values() if isinstance(servers, dict) else servers:
        record = _find(accounts, server.get("account"))
        entry = _entry(record["service"])
        fields = {f["slot"]: f for f in (entry or {}).get("fields", [])}
        for var, slot in server.get("needs", {}).items():
            if slot not in fields or var != _var(record["id"], slot):
                raise ValueError(NO_ACCOUNT)
            env[var] = _read(record, fields[slot])
    return env


def _encrypt_payload(payload, passphrase):
    if not isinstance(passphrase, str) or len(passphrase) < 8 or len(passphrase) > 256:
        raise ValueError("Choose an encryption passphrase of 8 to 256 characters.")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = token_bytes(16)
    nonce = token_bytes(12)
    key = hashlib.scrypt(passphrase.encode("utf8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf8")
    ct = AESGCM(key).encrypt(nonce, raw, ENCRYPTED_EXPORT_SCHEMA.encode("ascii"))
    return {
        "schema": ENCRYPTED_EXPORT_SCHEMA,
        "exported": _now(),
        "kdf": {"name": "scrypt", "n": 16384, "r": 8, "p": 1, "salt": base64.b64encode(salt).decode("ascii")},
        "cipher": "aes-256-gcm",
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ct).decode("ascii"),
        "account_count": len(payload.get("accounts") or []),
        "note": "Encrypted backup with secrets. Keep both this file and its passphrase safe.",
    }


def _decrypt_bundle(bundle, passphrase):
    if not isinstance(passphrase, str) or not passphrase:
        raise ValueError("This backup is encrypted. Enter its passphrase to review it.")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    kdf = bundle.get("kdf") if isinstance(bundle.get("kdf"), dict) else None
    if not kdf or kdf.get("name") != "scrypt" or bundle.get("cipher") != "aes-256-gcm":
        raise ValueError(BAD_BUNDLE)
    try:
        n = int(kdf.get("n", 0))
        r = int(kdf.get("r", 0))
        p = int(kdf.get("p", 0))
        if not (1024 <= n <= 1 << 20 and 1 <= r <= 32 and 1 <= p <= 16):
            raise ValueError(BAD_BUNDLE)
        salt = base64.b64decode(kdf["salt"], validate=True)
        nonce = base64.b64decode(bundle["nonce"], validate=True)
        ct = base64.b64decode(bundle["ciphertext"], validate=True)
        key = hashlib.scrypt(passphrase.encode("utf8"), salt=salt, n=n, r=r, p=p, dklen=32)
        raw = AESGCM(key).decrypt(nonce, ct, ENCRYPTED_EXPORT_SCHEMA.encode("ascii"))
        inner = json.loads(raw.decode("utf8"))
    except ValueError:
        raise
    except Exception:
        raise ValueError("Could not decrypt this backup. Check the passphrase or that the file was not modified.") from None
    if not isinstance(inner, dict) or inner.get("schema") != EXPORT_SCHEMA or not isinstance(inner.get("accounts"), list):
        raise ValueError(BAD_BUNDLE)
    return inner


def _bundle_text(bundle, passphrase=None):
    if isinstance(bundle, str):
        if len(bundle.encode("utf8", errors="replace")) > MAX_BUNDLE:
            raise ValueError(BAD_BUNDLE)
        try:
            bundle = json.loads(bundle)
        except (ValueError, RecursionError):
            raise ValueError(BAD_BUNDLE) from None
    if not isinstance(bundle, dict):
        raise ValueError(BAD_BUNDLE)
    if bundle.get("schema") == ENCRYPTED_EXPORT_SCHEMA:
        inner = _decrypt_bundle(bundle, passphrase)
        return inner, True
    if bundle.get("schema") != EXPORT_SCHEMA:
        raise ValueError(BAD_BUNDLE)
    if not isinstance(bundle.get("accounts"), list):
        raise ValueError(BAD_BUNDLE)
    if "sha256" in bundle:
        body = {k: v for k, v in bundle.items() if k != "sha256"}
        if bundle["sha256"] != _digest(body):
            raise ValueError("This export file was changed after it was made. Export it again.")
    return bundle, False


def export_bundle(ids=None, project=None, passphrase=None):
    """Accounts without secret values by default, or passphrase-encrypted with secrets when passphrase is set."""
    accounts = _load()["accounts"]
    root = _root(project) if project else None
    if ids is None:
        chosen = sorted(accounts.values(), key=lambda r: r["name"])
    elif isinstance(ids, list):
        chosen = [_find(accounts, ident) for ident in dict.fromkeys(ids)]
    else:
        raise ValueError("Choose the accounts to export.")
    if root is not None:
        chosen = [record for record in chosen if _on_project(record, root)]
    rows_out, again, vault_secrets = [], [], {}
    for ref, record in enumerate(chosen, 1):
        entry = _entry(record["service"])
        secret_fields = [f for f in (entry or {}).get("fields", []) if f["secret"]]
        slots = [
            {
                "slot": f["slot"],
                "label": f["label"],
                "saved": bool(record["has"].get(f["slot"])),
                "required": f["required"],
            }
            for f in secret_fields
        ]
        rows_out.append(
            {
                "ref": str(ref),
                "service": record["service"],
                "label": record["label"],
                "fields": dict(record["fields"]),
                "read_only": record["read_only"],
                "harnesses": dict(record["enabled"]["harnesses"]),
                "project": root is not None,
                "secrets": slots,
            }
        )
        if passphrase:
            found_secrets = {}
            for f in secret_fields:
                if record["has"].get(f["slot"]):
                    found_secrets[f["slot"]] = _read(record, f)
            if found_secrets:
                vault_secrets[str(ref)] = found_secrets
        wanted = [s for s in slots if s["saved"] or s["required"]]
        if wanted:
            again.append({"ref": str(ref), "name": record["name"], "slots": wanted})
    body = {
        "schema": EXPORT_SCHEMA,
        "exported": _now(),
        "accounts": rows_out,
        "reenter": again,
        "note": "Secret values are not part of this file; enter them again after importing.",
    }
    if passphrase:
        body["vault_secrets"] = vault_secrets
        return _encrypt_payload(body, passphrase)
    return body | {"sha256": _digest(body)}


def _plan_item(raw, ref, accounts, seen):
    item = {
        "ref": ref,
        "service": "",
        "service_label": "",
        "label": "",
        "action": "skip",
        "reason": "",
        "fields": {},
        "read_only": True,
        "harnesses": {},
        "reenter": [],
        "runs": "",
        "network": "",
    }
    if not isinstance(raw, dict):
        item["reason"] = "This entry could not be read."
        return item
    entry = _entry(raw.get("service"))
    if entry is None:
        item["service"] = _clean(raw.get("service", ""), 40)
        item["reason"] = "This version of Agent Workbench has no such service."
        return item
    read_only = raw.get("read_only") is not False
    item |= {
        "service": entry["id"],
        "service_label": entry["label"],
        "runs": _runs(entry, read_only),
        "network": entry["network"],
    }
    given = raw.get("fields")
    try:
        label = _label(raw.get("label"))
        fields = _clean_fields(entry, given if isinstance(given, dict) else {}, {})
    except ValueError as error:
        item["label"] = _clean(raw.get("label", ""), 60)
        item["reason"] = str(error)
        return item
    item |= {
        "label": label,
        "fields": fields,
        "read_only": read_only,
        "harnesses": _bool_map(raw.get("harnesses"), HARNESSES),
        "reenter": [
            {"slot": f["slot"], "label": f["label"]} for f in entry["fields"] if f["secret"]
        ],
    }
    key = (entry["id"], label.casefold())
    if key in seen or any((r["service"], r["label"].casefold()) == key for r in accounts.values()):
        item["reason"] = (
            f"You already have a {entry['label']} account named {label}; it is kept as it is."
        )
        return item
    seen.add(key)
    item["action"] = "create"
    return item


def import_plan(bundle, project=None, passphrase=None):
    """What importing an export file would add; nothing is written until import_apply."""
    bundle, encrypted = _bundle_text(bundle, passphrase=passphrase)
    root = _root(project) if project else None
    accounts = _load()["accounts"]
    seen = set()
    items = [
        _plan_item(raw, str(index), accounts, seen)
        for index, raw in enumerate(bundle["accounts"][:MAX_ACCOUNTS], 1)
    ]
    raw_secrets = bundle.get("vault_secrets") if encrypted and isinstance(bundle.get("vault_secrets"), dict) else {}
    held_secrets = {}
    for item in items:
        ref = item["ref"]
        found = raw_secrets.get(ref) if isinstance(raw_secrets.get(ref), dict) else {}
        valid_slots = {s["slot"] for s in item["reenter"]}
        cleaned = {k: v for k, v in found.items() if k in valid_slots and isinstance(v, str) and v}
        if cleaned:
            held_secrets[ref] = cleaned
            item["restores_secrets"] = sorted(cleaned)
    plan = {"items": items, "project": str(root) if root else "", "state": _state(accounts), "encrypted": encrypted}
    plan_id = _digest(plan)[:32]
    with _PLAN_LOCK:
        now = time.monotonic()
        for key in [k for k, v in _PLANS.items() if now - v["at"] > PLAN_TTL]:
            del _PLANS[key]
        while len(_PLANS) >= MAX_PLANS:
            del _PLANS[min(_PLANS, key=lambda k: _PLANS[k]["at"])]
        _PLANS[plan_id] = {"at": now, "plan": plan, "secrets": held_secrets}
    notes = [
        (
            "Decrypted secrets from this backup will be saved directly to your system credential vault on confirm."
            if encrypted
            else "Imported accounts start without secrets; enter them again before agents get the account."
        ),
        "Check the command or address of every account before you confirm it.",
    ]
    return {
        "id": plan_id,
        "encrypted": encrypted,
        "items": json.loads(json.dumps(items)),
        "project": plan["project"],
        "notes": notes,
    }


def import_apply(plan_id, confirmed):
    """Create the confirmed accounts of a reviewed import plan."""
    with _PLAN_LOCK:
        held = _PLANS.get(plan_id) if isinstance(plan_id, str) else None
        if held is None or time.monotonic() - held["at"] > PLAN_TTL:
            raise ValueError(STALE_PLAN)
    plan = held["plan"]
    held_secrets = held.get("secrets") or {}
    listed = confirmed if isinstance(confirmed, list) else []
    chosen = {ref for ref in listed if isinstance(ref, str)}
    root = Path(plan["project"]) if plan["project"] else None
    stored_refs = {}

    def change(accounts):
        if _state(accounts) != plan["state"]:
            raise ValueError(MOVED)
        made, skipped = [], []
        for item in plan["items"]:
            if item["action"] != "create":
                skipped.append({"ref": item["ref"], "reason": item["reason"]})
                continue
            if item["ref"] not in chosen:
                skipped.append({"ref": item["ref"], "reason": "Not selected."})
                continue
            ident = token_hex(8)
            to_store = held_secrets.get(item["ref"]) or {}
            has = {}
            for slot, val in to_store.items():
                _put(_user(ident, slot), val)
                has[slot] = True
                stored_refs.setdefault(ident, []).append(slot)
            record = {
                "id": ident,
                "service": item["service"],
                "label": item["label"],
                "name": _name(item["service"], item["label"], accounts, ident),
                "fields": dict(item["fields"]),
                "has": has,
                "created": _now(),
                "updated": _now(),
                "enabled": {"harnesses": dict(item["harnesses"]), "projects": {}},
                "read_only": item["read_only"],
            }
            if root is not None and root.is_dir():
                _set_project(record, root, True)
            accounts[ident] = record
            made.append(record)
        return made, skipped

    try:
        made, skipped = _edit(change)
    except Exception:
        for ident, slots in stored_refs.items():
            for slot in slots:
                _drop(_user(ident, slot))
        raise
    with _PLAN_LOCK:
        _PLANS.pop(plan_id, None)
    views = [_view(record) for record in made]
    return {
        "created": views,
        "skipped": skipped,
        "reenter": [
            {"account": view["id"], "name": view["name"], "slots": view["missing"]}
            for view in views
            if view["missing"]
        ],
    }


def copy_to_project(ids, from_project, to_project):
    """Switch on in one folder the accounts that are on in another."""
    source, target = _root(from_project), _root(to_project)
    if _fold(source) == _fold(target):
        raise ValueError("Choose two different project folders.")
    if ids is not None and not isinstance(ids, list):
        raise ValueError("Choose the accounts to copy.")

    def change(accounts):
        if ids is None:
            chosen = list(accounts.values())
        else:
            chosen = [_find(accounts, ident) for ident in dict.fromkeys(ids)]
        copied, skipped = [], []
        for record in sorted(chosen, key=lambda r: r["name"]):
            if not _on_project(record, source):
                reason = "Not switched on in the first folder."
                skipped.append({"name": record["name"], "reason": reason})
                continue
            if not _on_project(record, target):
                _set_project(record, target, True)
                record["updated"] = _now()
            copied.append(record["name"])
        return copied, skipped

    copied, skipped = _edit(change)
    return {"copied": copied, "skipped": skipped, "project": str(target)}


def _child_env():
    from connections import PROVIDER_KEYS

    hidden = set(PROVIDER_KEYS.values())
    return {
        k: v
        for k, v in os.environ.items()
        if k not in hidden and not k.startswith(("WORKBENCH_", "AW_I_", "ANTHROPIC_"))
    }


def _scrub(text, values):
    text = str(text)
    for value in sorted({v for v in values if v}, key=len, reverse=True):
        for piece in [value, *(_chunks(value) if len(value) > PART else [])]:
            if len(piece) >= 4:
                text = text.replace(piece, "[secret]")
    return text


def _cause(error):
    while isinstance(error, BaseExceptionGroup) and error.exceptions:
        error = error.exceptions[0]
    return error


def _redact(record, values):
    try:
        text = record.getMessage()
    except Exception:
        text = str(record.msg)
    record.msg, record.args = _scrub(text, values), None
    if record.exc_info:
        text = "".join(traceback.format_exception(*record.exc_info)).rstrip("\n")
        record.exc_text, record.exc_info = _scrub(text, values), None
    if record.stack_info:
        record.stack_info = _scrub(record.stack_info, values)


def _install_redaction():
    """Records logged while a thread tests an account have its secrets replaced, whoever logs them."""
    with _FACTORY_LOCK:
        if _FACTORY["installed"]:
            return
        previous = logging.getLogRecordFactory()

        def factory(*args, **kwargs):
            record = previous(*args, **kwargs)
            values = getattr(_SECRETS, "values", None)
            if values:
                _redact(record, values)
            return record

        logging.setLogRecordFactory(factory)
        _FACTORY["installed"] = True


class _Redacting:
    def __init__(self, values):
        self.values = [v for v in values if v]

    def __enter__(self):
        _install_redaction()
        self.before = getattr(_SECRETS, "values", None)
        _SECRETS.values = [*(self.before or []), *self.values]

    def __exit__(self, *exc):
        _SECRETS.values = self.before


async def _list_tools(server, values, errors):
    from contextlib import AsyncExitStack

    import httpx
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.client.streamable_http import streamable_http_client

    async with AsyncExitStack() as stack:
        if server["transport"] == "stdio":
            env = _child_env() | server["env"] | {
                key: values[var] for key, var in server["env_ref"].items()
            }
            params = StdioServerParameters(command=server["command"], args=server["args"], env=env)
            reader, writer = await stack.enter_async_context(stdio_client(params, errlog=errors))
        else:
            headers = dict(server["headers"])
            headers |= {header: values[var] for header, var in server["header_env"].items()}
            if server["bearer_env"]:
                headers["Authorization"] = "Bearer " + values[server["bearer_env"]]
            client = await stack.enter_async_context(httpx.AsyncClient(headers=headers, timeout=30))
            reader, writer, _ = await stack.enter_async_context(
                streamable_http_client(server["url"], http_client=client)
            )
        session = await stack.enter_async_context(ClientSession(reader, writer))
        await session.initialize()
        names, cursor = [], None
        while len(names) < MAX_TOOLS:
            page = await session.list_tools(cursor=cursor)
            names += [_clean(tool.name, 128) for tool in page.tools]
            cursor = page.nextCursor
            if not cursor:
                break
        return names[:MAX_TOOLS]


async def _probe(server, values, errors, timeout, cancel):
    task = asyncio.ensure_future(_list_tools(server, values, errors))
    deadline = time.monotonic() + timeout
    while not task.done():
        stop = cancel is not None and cancel.is_set()
        if stop or time.monotonic() > deadline:
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 10)
            except asyncio.TimeoutError:
                pass
            if stop:
                raise runtime.Cancelled("Test cancelled.")
            raise TimeoutError
        await asyncio.wait({task}, timeout=0.2)
    return task.result()


def _stderr_tail(stream, values):
    try:
        stream.seek(0)
        text = stream.read()[-4000:]
    except (OSError, ValueError):
        return ""
    lines = [line.strip() for line in _scrub(text, values).splitlines() if line.strip()]
    return _clean(lines[-1], 200) if lines else ""


def _test_server(record, entry, timeout, cancel):
    server = _server(record, entry)
    fields = {f["slot"]: f for f in entry["fields"]}
    values = {var: _read(record, fields[slot]) for var, slot in server["needs"].items()}
    name = record["name"]
    started = time.monotonic()
    errors = tempfile.TemporaryFile(mode="w+", encoding="utf8", errors="replace")
    try:
        with _Redacting(values.values()):
            tools = asyncio.run(_probe(server, values, errors, timeout, cancel))
        tools = [_scrub(tool, values.values()) for tool in tools]
    except runtime.Cancelled:
        raise
    except TimeoutError:
        raise ValueError(
            f"{name} did not list its tools within {int(timeout)} seconds; its first start may "
            "download packages, so test again in a minute."
        ) from None
    except Exception as error:
        root = _cause(error)
        if isinstance(root, FileNotFoundError):
            needed = {"node": "Node.js", "uv": "uv", "docker": "Docker"}
            tool = " or ".join(needed[r] for r in entry["requires"])
            fix = f"install {tool}" if tool else "check that it is installed"
            raise ValueError(
                f"The command {server['command']} for {name} was not found; {fix}, then test again."
            ) from None
        detail = _clean(" ".join(_scrub(root, values.values()).split()), 200)
        kind = type(root).__name__ + (": " + detail if detail else "")
        tail = _stderr_tail(errors, values.values())
        raise ValueError(
            f"Could not list tools from {name} ({kind}). "
            "Check the account's settings and secrets, then test again."
            + (f"\nLast server message: {tail}" if tail else "")
        ) from None
    finally:
        try:
            errors.close()
        except OSError:
            pass
    return {
        "ok": True,
        "kind": "mcp",
        "name": name,
        "tools": sorted(tools),
        "count": len(tools),
        "seconds": round(time.monotonic() - started, 2),
    }


def _imap_folder(folder):
    return '"' + folder + '"' if " " in folder else folder


def _test_imap(record, entry, timeout):
    import imaplib
    import ssl

    fields = {f["slot"]: f for f in entry["fields"]}
    password = _read(record, fields["password"])
    host, port = record["fields"]["host"], int(record["fields"]["port"])
    folder = record["fields"].get("folder", "INBOX")
    started = time.monotonic()
    context = ssl.create_default_context()
    try:
        with imaplib.IMAP4_SSL(host, port, ssl_context=context, timeout=timeout) as box:
            box.login(record["fields"]["username"], password)
            status, data = box.select(_imap_folder(folder), readonly=True)
            if status != "OK":
                raise ValueError(
                    f"The folder {folder} was not found on {host}. Check its name, then test again."
                )
            first = data[0] if data else b""
            count = int(first) if isinstance(first, bytes) and first.isdigit() else 0
    except ValueError:
        raise
    except imaplib.IMAP4.error:
        raise ValueError(
            f"{host} refused the sign-in. Check the user name and app password, then test again."
        ) from None
    except (OSError, ssl.SSLError):
        raise ValueError(
            f"Could not reach {host} on port {port}. Check the server name and port, then test again."
        ) from None
    return {
        "ok": True,
        "kind": "imap",
        "name": record["name"],
        "tools": [],
        "count": 0,
        "messages": count,
        "seconds": round(time.monotonic() - started, 2),
    }


def _note_test(account_id, ok, count):
    def change(accounts):
        if account_id in accounts:
            accounts[account_id]["tested"] = {"at": _now(), "ok": ok, "count": count}

    try:
        _edit(change)
    except ValueError:
        pass


def test_account(account_id, timeout=TEST_TIMEOUT, cancel=None, progress=None):
    """Start the account's server with the pinned mcp client, list its tools and stop it."""
    record = _find(_load()["accounts"], account_id)
    entry = _entry(record["service"])
    if entry is None:
        raise ValueError(NO_SERVICE)
    number = isinstance(timeout, (int, float)) and not isinstance(timeout, bool)
    if not number or not 1 <= timeout <= 600:
        raise ValueError("Choose a test time limit between 1 and 600 seconds.")
    missing = _missing(record, entry)
    if missing:
        raise ValueError(f"Save the {_labels(entry)[missing[0]]} of {record['name']} first.")
    if progress is not None:
        progress({"phase": "start", "message": f"Starting {record['name']}"})
    try:
        if entry["transport"] == "none":
            result = _test_imap(record, entry, timeout)
        else:
            result = _test_server(record, entry, timeout, cancel)
    except ValueError:
        _note_test(record["id"], False, 0)
        raise
    _note_test(record["id"], True, result["count"])
    return result


def _account_id(p):
    value = p.get("account", p.get("id"))
    return value if isinstance(value, str) else None


def github_oauth_connect(label="", account_id=None):
    """Connect a GitHub Plugins account using an OAuth session from GitHub CLI (gh auth login); token stays in vault."""
    import shutil
    import subprocess

    gh = shutil.which("gh")
    if not gh:
        return {
            "connected": False,
            "needs_cli": True,
            "needs_login": False,
            "message": "Install GitHub CLI in Settings → Setup to sign in with OAuth, or paste a personal access token below.",
        }
    quiet = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        tok = subprocess.run(
            [gh, "auth", "token"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=quiet,
        )
    except (OSError, subprocess.SubprocessError):
        return {
            "connected": False,
            "needs_cli": False,
            "needs_login": True,
            "message": "Could not read your GitHub CLI login. Sign in to GitHub in your browser, then try again.",
        }
    token = (tok.stdout or "").strip()
    if tok.returncode != 0 or len(token) < 8:
        return {
            "connected": False,
            "needs_cli": False,
            "needs_login": True,
            "message": "You are not signed in to GitHub CLI yet. Sign in via browser OAuth, then click Connect with GitHub again.",
        }
    chosen_label = str(label or "").strip()
    if not chosen_label:
        try:
            who = subprocess.run(
                [gh, "api", "user", "--jq", ".login"],
                capture_output=True,
                text=True,
                timeout=8,
                creationflags=quiet,
            )
            if who.returncode == 0 and who.stdout.strip():
                chosen_label = _clean(who.stdout.strip(), 40)
        except (OSError, subprocess.SubprocessError):
            pass
    if not chosen_label:
        chosen_label = "GitHub OAuth"
    view = save_account("github", chosen_label, {}, {"token": token}, account_id)
    return {"connected": True, "needs_cli": False, "needs_login": False, "account": view}


def dispatch(action, p, progress=None, cancel=None):
    p = p if isinstance(p, dict) else {}
    if action == "integration-catalog":
        return {"services": catalog(), "harnesses": harnesses(), "vault": vault_status()}
    if action == "integration-list":
        return {"accounts": list_accounts(p.get("project") or None), "vault": vault_status()}
    if action == "integration-account-save":
        return save_account(
            p.get("service"),
            p.get("label"),
            p.get("fields") or {},
            p.get("secrets") or {},
            _account_id(p),
            forget=p.get("forget") or (),
        )
    if action == "integration-account-delete":
        return delete_account(_account_id(p))
    if action == "integration-toggle":
        ident = _account_id(p)
        view = None
        if "read_only" in p:
            view = set_read_only(ident, p["read_only"])
        harness, project = p.get("harness"), p.get("project")
        if harness is not None or project is not None:
            view = set_enabled(
                ident,
                harness=harness,
                project=project,
                on=p.get("on", True),
                exclusive=p.get("exclusive") is True,
            )
        if view is None:
            raise ValueError("Choose an agent, a project folder or read-only to switch.")
        return view
    if action == "integration-github-oauth":
        return github_oauth_connect(p.get("label") or "", _account_id(p))
    if action == "integration-test":
        timeout = p.get("timeout", TEST_TIMEOUT)
        return test_account(_account_id(p), timeout=timeout, cancel=cancel, progress=progress)
    if action == "integration-export":
        return export_bundle(p.get("accounts"), p.get("project") or None, passphrase=p.get("passphrase") or None)
    if action == "integration-import-plan":
        return import_plan(p.get("bundle", p.get("text")), p.get("project") or None, passphrase=p.get("passphrase") or None)
    if action == "integration-import-apply":
        return import_apply(p.get("plan"), p.get("confirmed", []))
    if action == "integration-copy":
        return copy_to_project(p.get("accounts"), p.get("from"), p.get("to"))
    raise ValueError("Unknown Plugins action.")
