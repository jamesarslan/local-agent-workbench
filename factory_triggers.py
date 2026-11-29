"""Factory triggers: poll a folder, a schedule, a loopback webhook, Slack, mail and GitHub for new events."""

import collections
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import email
from email import policy as email_policy
from email.utils import parseaddr
import fnmatch
import hashlib
import hmac
import http.server
import imaplib
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

import paths

TYPES = (
    "trigger.manual",
    "trigger.folder",
    "trigger.schedule",
    "trigger.webhook",
    "trigger.slack",
    "trigger.mail",
    "trigger.github",
)
UNTRUSTED = frozenset(("trigger.webhook", "trigger.slack", "trigger.mail", "trigger.github"))
MAX_EVENTS = 20
TEXT_CAP = 8000
TITLE_CAP = 300
SUMMARY_CAP = 200
NAME_CAP = 120
LIST_CAP = 20
FOLDER_FILES = 2000
FOLDER_DEPTH = 3
WEBHOOK_BODY = 256 * 1024
WEBHOOK_WINDOW = 300
WEBHOOK_QUEUE = 100
WEBHOOK_SEEN = 10000
WEBHOOK_DEPTH = 8
WEBHOOK_ITEMS = 200
WEBHOOK_DISCARD = 1 << 20
WEBHOOK_IDLE = 120
HTTP_CAP = 2 << 20
GH_CAP = 4 << 20
GH_TIMEOUT = 60
MAIL_CAP = 64 * 1024
SEEN_KEEP = 1000
SLACK_PAGES = 5
BACKOFF_MAX = 1800
SCHEDULE_GRACE = 300
VAULT_SERVICE = "Agent Workbench"
SLACK_API = "https://slack.com/api/"
SIGNATURE_HEADER = "X-Workbench-Signature"
TIMESTAMP_HEADER = "X-Workbench-Timestamp"
DELIVERY_HEADER = "X-Workbench-Delivery"
GITHUB_EVENTS = ("issues", "pull-requests", "failed-checks")
IGNORED_DIRS = frozenset((".git", ".agent-workbench", "node_modules", "__pycache__", ".venv", "venv"))
TEMP_SUFFIXES = (".tmp", ".temp", ".part", ".partial", ".crdownload", ".download", ".swp")
SEGMENT = re.compile(r"[A-Za-z0-9._-]{1,100}")
ACCOUNT = re.compile(r"[A-Za-z0-9_.:-]{1,80}")
CHANNEL = re.compile(r"[A-Z0-9]{6,24}")
SLACK_USER = re.compile(r"[A-Z0-9]{6,24}")
SLACK_TS = re.compile(r"[0-9]{1,12}\.[0-9]{1,8}")
SLACK_ERROR = re.compile(r"[a-z_]{1,60}")
REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
LOGIN = re.compile(r"[A-Za-z0-9-]{1,39}(\[bot\])?")
SENDER = re.compile(r"[^\s@<>\"]{0,64}@[A-Za-z0-9.-]{1,253}")
MAILBOX = re.compile(r"[A-Za-z0-9 ._/\[\]-]{1,100}")
HOST = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
LABEL = re.compile(r"[^\x00-\x1f\x7f]{1,50}")
DELIVERY = re.compile(r"[A-Za-z0-9._:-]{1,128}")
FACTORY_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
KEY = re.compile(r"[0-9a-f]{32}")
SLACK_SERVICES = ("slack",)
MAIL_SERVICES = ("imap", "mail")
CLOCK = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")
WEBHOOK_PATH = re.compile(r"[A-Za-z0-9_-]{0,64}")
ORIGIN = re.compile(r"github\.com[:/]+([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")
COMMENT = re.compile(r"<!--.*?(-->|$)", re.S)
IMAGE = re.compile(r"!\[([^\]\n]{0,200})\]\([^)\n]{0,2000}\)")
TAG = re.compile(r"<[^>]{0,2000}>")

NO_VAULT = (
    "Webhook triggers keep their signing secret in the system credential vault, and none is "
    "available; set one up, then start the watcher again."
)
GH_MISSING = "Install the GitHub CLI (gh) and sign in with gh auth login, then start the watcher again."
NOT_TRIGGER = "This node is not a trigger that Workbench can watch."


def _spec(kind, label, default, help_text, required=False):
    return {"kind": kind, "label": label, "default": default, "required": required, "help": help_text}


CONFIG = {
    "trigger.manual": {
        "input_prompt": _spec("text", "Question shown at start", "", "Shown when a run is started by hand."),
        "input_required": _spec("bool", "Input required", False, "Refuse to start until some text is entered."),
    },
    "trigger.folder": {
        "folder": _spec("text", "Folder to watch", "inbox", "A folder inside the project.", True),
        "glob": _spec("text", "File names", "*", "For example *.pdf, several separated by commas, or *.{md,txt}."),
        "events": _spec("choice", "Start on", "new", "new, or new-or-changed."),
        "recursive": _spec("bool", "Include subfolders", False, "Look up to three folder levels down."),
        "settle_seconds": _spec("int", "Settle time (seconds)", 5, "A file must stay unchanged this long."),
        "max_files": _spec("int", "Most files per check", 10, "Files beyond this number wait for the next check."),
    },
    "trigger.schedule": {
        "mode": _spec("choice", "Repeat", "interval", "interval or daily."),
        "every_minutes": _spec("int", "Every (minutes)", 60, "Minutes between runs."),
        "at": _spec("time", "Time of day", "09:00", "Local time as HH:MM; a time missed while the watcher was stopped is skipped."),
        "weekdays_only": _spec("bool", "Weekdays only", False, "Skip Saturday and Sunday."),
    },
    "trigger.webhook": {
        "port": _spec("int", "Port", 0, "Port on 127.0.0.1; 0 picks a free port once and keeps it."),
        "path": _spec("text", "Address path", "", "Last part of the address; empty uses the factory id."),
        "max_kb": _spec("int", "Largest body (KiB)", 64, "Larger requests are refused."),
        "replay_seconds": _spec("int", "Replay window (seconds)", 300, "Requests signed longer ago are refused."),
    },
    "trigger.slack": {
        "account": _spec("text", "Slack account", "", "A Slack account saved in Settings, Plugins.", True),
        "channel": _spec("text", "Channel ID", "", "For example C0123456789; invite the app to the channel first.", True),
        "poll_seconds": _spec("int", "Check every (seconds)", 60, "At least 30."),
        "ignore_bots": _spec("bool", "Ignore bot messages", True, "Skip messages posted by apps."),
        "senders": _spec("list", "Only these senders", [], "Slack member IDs; empty accepts everyone in the channel."),
    },
    "trigger.mail": {
        "account": _spec("text", "Mail account", "", "An IMAP account saved in Settings, Plugins.", True),
        "folder": _spec("text", "Mail folder", "INBOX", "The IMAP folder to read."),
        "poll_seconds": _spec("int", "Check every (seconds)", 300, "At least 60."),
        "senders": _spec("list", "Only these senders", [], "Mail addresses or @domain entries; empty accepts everyone."),
        "subject_contains": _spec("text", "Subject contains", "", "Only mail whose subject holds this text."),
        "mark_read": _spec("bool", "Mark as read", False, "Off leaves the mailbox unchanged."),
    },
    "trigger.github": {
        "events": _spec("choice", "Watch for", "issues", "issues, pull-requests or failed-checks."),
        "repo": _spec("text", "Repository", "", "owner/name; empty uses the project's GitHub origin remote."),
        "label": _spec("text", "Only with label", "", "Empty accepts every label."),
        "authors": _spec("list", "Only these authors", [], "GitHub logins; empty accepts everyone."),
        "poll_seconds": _spec("int", "Check every (seconds)", 300, "At least 60."),
    },
}
CHOICES = {
    ("trigger.folder", "events"): ("new", "new-or-changed"),
    ("trigger.schedule", "mode"): ("interval", "daily"),
    ("trigger.github", "events"): GITHUB_EVENTS,
}
MIN_POLL = {"trigger.slack": 30, "trigger.mail": 60, "trigger.github": 60}

OWNER_TTL = 60

_SERVERS = {}
_SERVERS_LOCK = threading.Lock()
_OWNERS = {}


class _SourceError(Exception):
    """A source could not be read this time; the trigger records the sentence and waits."""

    def __init__(self, message, wait=None, detail=""):
        super().__init__(message)
        self.wait = wait
        self.detail = detail


def _now():
    return time.time()


def _iso(seconds):
    moment = datetime.fromtimestamp(seconds, timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _hash(text):
    return hashlib.sha256(text.encode("utf8", "replace")).hexdigest()


def _number(value, default=0.0):
    plain = isinstance(value, (int, float)) and not isinstance(value, bool)
    return float(value) if plain and value == value else default


def untrusted_text(value, cap=TEXT_CAP):
    """Text from outside, bounded and stripped of hidden characters, comments and image links."""
    if not isinstance(value, str):
        return ""
    text = value[: cap * 4].replace("\r\n", "\n").replace("\r", "\n")
    text = COMMENT.sub("", text)
    text = IMAGE.sub(lambda match: f"[image: {match.group(1)}]", text)
    text = "".join(c for c in text if c in "\n\t" or unicodedata.category(c)[0] != "C")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:cap]


def _line(value, cap=NAME_CAP):
    return " ".join(untrusted_text(value, cap * 4).split())[:cap]


def _fail(message):
    raise ValueError(message)


def _check(kind, name, value):
    label = kind.removeprefix("trigger.")
    spec = CONFIG[kind][name]
    if spec["kind"] == "bool":
        if type(value) is not bool:
            _fail(f"The {label} trigger setting {name} must be true or false.")
        return value
    if spec["kind"] == "int":
        if type(value) is not int:
            _fail(f"The {label} trigger setting {name} must be a whole number.")
        return value
    if spec["kind"] == "list":
        if not isinstance(value, list) or len(value) > 100 or not all(isinstance(v, str) for v in value):
            _fail(f"The {label} trigger setting {name} must be a list of text entries.")
        return [v.strip() for v in value if v.strip()]
    if not isinstance(value, str) or len(value) > 200:
        _fail(f"The {label} trigger setting {name} must be text of at most 200 characters.")
    value = value.strip()
    choices = CHOICES.get((kind, name))
    if choices and value not in choices:
        _fail(f"The {label} trigger setting {name} must be one of " + ", ".join(choices) + ".")
    return value


def _config(kind, raw):
    """The trigger's settings with defaults filled in; settings this module does not use are ignored."""
    raw = raw if isinstance(raw, dict) else {}
    found = {
        name: _check(kind, name, raw[name] if name in raw else spec["default"])
        for name, spec in CONFIG[kind].items()
    }
    for name, spec in CONFIG[kind].items():
        if spec["required"] and found[name] in ("", [], None):
            _fail(f"Fill in {spec['label'].lower()} for the {kind.removeprefix('trigger.')} trigger.")
    CHECKS.get(kind, lambda config: None)(found)
    return found


def _patterns(glob):
    """The file name patterns of a glob setting: split at top-level commas or semicolons, braces expanded."""
    parts, depth, current = [], 0, ""
    for char in glob:
        if char in ",;" and depth == 0:
            parts.append(current)
            current = ""
            continue
        depth += {"{": 1, "}": -1}.get(char, 0)
        current += char
    parts.append(current)
    found = []
    for part in (p.strip() for p in parts):
        match = re.fullmatch(r"([^{}]*)\{([^{}]*)\}([^{}]*)", part)
        found += [match.group(1) + alt.strip() + match.group(3) for alt in match.group(2).split(",")] if match else [part]
    return [p for p in found if p][:20]


def _check_folder(config):
    folder = config["folder"].replace("\\", "/").strip("/")
    parts = folder.split("/")
    if not all(SEGMENT.fullmatch(p) and p not in (".", "..") for p in parts) or parts[0] in IGNORED_DIRS:
        _fail(
            "Use a folder inside the project whose name uses letters, digits, dots, dashes or "
            "underscores, for example inbox."
        )
    if len(parts) > 6:
        _fail("Use a folder at most six levels below the project folder.")
    config["folder"] = folder
    patterns = _patterns(config["glob"]) or ["*"]
    if any(".." in p or p.startswith("/") or "{" in p or "}" in p for p in patterns):
        _fail("Use file name patterns such as *.md, without .. or a leading /.")
    config["glob"] = ",".join(patterns)
    if not 0 <= config["settle_seconds"] <= 3600:
        _fail("The settle time must be between 0 and 3600 seconds.")
    if not 1 <= config["max_files"] <= 500:
        _fail("The most files per check must be between 1 and 500.")


def _check_schedule(config):
    if config["mode"] == "interval" and not 1 <= config["every_minutes"] <= 10080:
        _fail("The schedule interval must be between 1 and 10080 minutes.")
    if config["mode"] == "daily" and not CLOCK.fullmatch(config["at"]):
        _fail("Enter the time of day as HH:MM, for example 09:30.")


def _check_webhook(config):
    if not 0 <= config["port"] <= 65535 or 0 < config["port"] < 1024:
        _fail("Use 0 or a webhook port from 1024 to 65535.")
    if not WEBHOOK_PATH.fullmatch(config["path"]):
        _fail("The webhook address path may use letters, digits, hyphens and underscores, at most 64.")
    if not 1 <= config["max_kb"] <= 1024 or not 30 <= config["replay_seconds"] <= 3600:
        _fail("Keep the webhook body limit between 1 and 1024 KiB and the replay window between 30 and 3600 seconds.")


def _check_poll(kind, config):
    least = MIN_POLL[kind]
    if not least <= config["poll_seconds"] <= 86400:
        _fail(f"Check at most once every {least} seconds and at least once a day.")
    if "account" in config and not ACCOUNT.fullmatch(config["account"]):
        _fail("Choose the account from Settings, Plugins again; its id is not valid.")


def _check_slack(config):
    _check_poll("trigger.slack", config)
    if not CHANNEL.fullmatch(config["channel"]):
        _fail("Enter the Slack channel ID, for example C0123456789, not its name.")
    if not all(SLACK_USER.fullmatch(user) for user in config["senders"]):
        _fail("List Slack member IDs such as U0123456789.")


def _check_mail(config):
    _check_poll("trigger.mail", config)
    if not MAILBOX.fullmatch(config["folder"]) or '"' in config["folder"]:
        _fail("Use a mail folder name such as INBOX.")
    senders = [sender.lower() for sender in config["senders"]]
    if not all(SENDER.fullmatch(sender) for sender in senders):
        _fail("List senders as full addresses or as @domain entries.")
    config["senders"] = senders


def _check_github(config):
    _check_poll("trigger.github", config)
    if config["repo"] and (not REPO.fullmatch(config["repo"]) or ".." in config["repo"]):
        _fail("Enter the GitHub repository as owner/name.")
    if config["label"] and not LABEL.fullmatch(config["label"]):
        _fail("Use a GitHub label of at most 50 characters.")
    if not all(LOGIN.fullmatch(login) for login in config["authors"]):
        _fail("List GitHub logins such as octocat.")
    config["authors"] = [login.lower() for login in config["authors"]]


CHECKS = {
    "trigger.folder": _check_folder,
    "trigger.schedule": _check_schedule,
    "trigger.webhook": _check_webhook,
    "trigger.slack": _check_slack,
    "trigger.mail": _check_mail,
    "trigger.github": _check_github,
}


def _signature(kind, config):
    return _hash(json.dumps([kind, config], sort_keys=True))[:16]


def _clear(state):
    return {k: v for k, v in state.items() if k not in ("error", "error_at", "failures", "detail")}


def _failed(state, error, now):
    failures = int(min(_number(state.get("failures")), 30)) + 1
    wait = error.wait if error.wait is not None else min(60 * 2 ** (failures - 1), BACKOFF_MAX)
    return state | {
        "error": str(error),
        "detail": _line(error.detail, 300),
        "error_at": _iso(now),
        "failures": failures,
        "wait_until": now + wait,
    }


def poll(node, state, *, project, factory_id=None):
    """(events, new_state) for one trigger node; the first poll only records a baseline.

    Settings come from the node's config; ones this module does not use are ignored. A source that
    cannot be read this time does not raise: new_state["error"] holds one sentence and the trigger
    waits before it tries again. Settings that cannot work raise ValueError.
    """
    if not isinstance(node, dict) or node.get("type") not in POLLERS:
        raise ValueError(NOT_TRIGGER)
    kind = node["type"]
    config = _config(kind, node.get("config"))
    _close_idle()
    state = dict(state) if isinstance(state, dict) else {}
    sig = _signature(kind, config)
    if state.get("sig") != sig or state.get("kind") != kind:
        state = {k: state[k] for k in ("key", "port") if k in state} if kind == "trigger.webhook" else {}
    now = _now()
    if now < _number(state.get("wait_until")):
        return [], state
    if not (isinstance(factory_id, str) and FACTORY_ID.fullmatch(factory_id)):
        factory_id = _owner(project, node) if kind == "trigger.webhook" else None
    context = {
        "project": project,
        "factory_id": factory_id,
        "node_id": node.get("id") if isinstance(node.get("id"), str) else "",
    }
    try:
        events, new = POLLERS[kind](config, state, context, now)
        new = _clear(new)
    except _SourceError as error:
        events, new = [], _failed(state, error, now)
    return events[:MAX_EVENTS], new | {"sig": sig, "kind": kind}


def _owner(project, node):
    """The id of the one saved webhook factory in project whose trigger is this node, for callers that do not say."""
    key = (str(project), _hash(json.dumps(node, sort_keys=True, default=str)))
    cached = _OWNERS.get(key)
    if cached is not None and time.monotonic() - cached[1] < OWNER_TTL:
        return cached[0]
    found = []
    try:
        import factory_model

        for row in factory_model.list_all(project):
            if row.get("trigger") == "trigger.webhook" and isinstance(row.get("id"), str):
                if factory_model.trigger_node(factory_model.load(project, row["id"])) == node:
                    found.append(row["id"])
    except Exception:
        found = []
    owner = found[0] if len(found) == 1 and FACTORY_ID.fullmatch(found[0]) else None
    if len(_OWNERS) > 256:
        _OWNERS.clear()
    _OWNERS[key] = (owner, time.monotonic())
    return owner


def _poll_manual(config, state, context, now):
    return [], {"ready": True}


def _project_folder(root, folder):
    try:
        base = paths.inside(root, folder)
    except ValueError as error:
        raise _SourceError(str(error), wait=30) from None
    if not base.is_dir():
        raise _SourceError(
            f"The watched folder {folder} does not exist; create it inside the project, then start "
            "the watcher again.",
            wait=30,
        )
    return base


def _skipped(name):
    lowered = name.lower()
    return name.startswith((".", "~$")) or lowered.endswith(TEMP_SUFFIXES)


def _matches(inner, patterns):
    """Case-insensitive on every system: a pattern with / matches the path inside the watched folder."""
    inner = inner.lower()
    name = inner.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(inner if "/" in p else name, p.lower()) for p in patterns)


def _listing(base, prefix, config):
    """{project-relative path: [size, mtime_ns]} for the matching files, without following links."""
    patterns = config["glob"].split(",")
    depth = FOLDER_DEPTH if config["recursive"] else 0
    found, level = {}, [(base, "")]
    for step in range(depth + 1):
        deeper = []
        for folder, inner in level:
            try:
                with os.scandir(folder) as listing:
                    entries = sorted(listing, key=lambda entry: entry.name)
            except OSError:
                continue
            for entry in entries:
                if len(found) >= FOLDER_FILES:
                    return found
                if _skipped(entry.name):
                    continue
                try:
                    if entry.is_symlink() or entry.is_junction():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if step < depth and entry.name not in IGNORED_DIRS:
                            deeper.append((entry.path, f"{inner}{entry.name}/"))
                    elif entry.is_file(follow_symlinks=False) and _matches(inner + entry.name, patterns):
                        info = entry.stat(follow_symlinks=False)
                        found[prefix + inner + entry.name] = [info.st_size, info.st_mtime_ns]
                except OSError:
                    continue
        level = deeper
    return found


def _pairs(value):
    if not isinstance(value, dict):
        return {}
    return {
        str(k): [int(v[0]), int(v[1]), *([float(v[2])] if len(v) > 2 else [])]
        for k, v in list(value.items())[:FOLDER_FILES]
        if isinstance(v, list)
        and len(v) in (2, 3)
        and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v)
    }


def _file_event(rel, signature, change):
    size, mtime_ns = signature
    return {
        "id": "folder:" + _hash(f"{rel}\0{size}\0{mtime_ns}")[:24],
        "summary": _line(f"{change.capitalize()} file {rel}", SUMMARY_CAP),
        "payload": {
            "path": rel,
            "name": rel.rsplit("/", 1)[-1],
            "size": size,
            "modified": _iso(mtime_ns / 1e9),
            "change": change,
        },
        "untrusted": False,
    }


def _poll_folder(config, state, context, now):
    root = paths.canonical(context["project"])
    base = _project_folder(root, config["folder"])
    current = _listing(base, config["folder"] + "/", config)
    if not state.get("ready"):
        return [], {"ready": True, "seen": current, "pending": {}}
    seen, pending = _pairs(state.get("seen")), _pairs(state.get("pending"))
    settle, cap = config["settle_seconds"], min(config["max_files"], MAX_EVENTS)
    changes = config["events"] == "new-or-changed"
    events, kept, waiting = [], {}, {}
    for rel, signature in current.items():
        if seen.get(rel) == signature:
            kept[rel] = signature
            continue
        if rel in seen and not changes:
            kept[rel] = signature
            continue
        held = pending.get(rel)
        since = held[2] if held and held[:2] == signature and len(held) == 3 else now
        if len(events) < cap and (settle == 0 or now - since >= settle):
            events.append(_file_event(rel, signature, "changed" if rel in seen else "new"))
            kept[rel] = signature
            continue
        if rel in seen:
            kept[rel] = seen[rel]
        waiting[rel] = [*signature, since]
    return events, {"ready": True, "seen": kept, "pending": waiting}


def _local(seconds):
    return datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M")


def _next_due(config, now, after=None):
    """The first due time after now; an interval keeps its rhythm from the previous due time."""
    if config["mode"] == "interval":
        period = config["every_minutes"] * 60
        if after is None or after > now:
            return now + period
        return after + period * (int((now - after) // period) + 1)
    hour, minute = map(int, config["at"].split(":"))
    today = datetime.fromtimestamp(now).replace(hour=hour, minute=minute, second=0, microsecond=0)
    for offset in range(9):
        moment = today + timedelta(days=offset)
        if moment.timestamp() > now and not (config["weekdays_only"] and moment.weekday() >= 5):
            return moment.timestamp()
    return now + 86400


def _grace(config):
    """How late a due time may be noticed and still run; anything later was missed and is skipped."""
    return min(config["every_minutes"] * 60, SCHEDULE_GRACE) if config["mode"] == "interval" else SCHEDULE_GRACE


def _poll_schedule(config, state, context, now):
    due = _number(state.get("next"), None)
    if not state.get("ready") or due is None:
        return [], {"ready": True, "next": _next_due(config, now)}
    if now < due:
        return [], state
    new = {"ready": True, "next": _next_due(config, now, due)}
    weekend = config["weekdays_only"] and datetime.fromtimestamp(due).weekday() >= 5
    if now - due > _grace(config) or weekend:
        return [], new | {"skipped": _iso(due)}
    event = {
        "id": f"schedule:{int(due)}",
        "summary": f"Scheduled run due at {_local(due)}",
        "payload": {"due": _iso(due), "fired": _iso(now)},
        "untrusted": False,
    }
    return [event], new


def _finite(text):
    value = float(text)
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError("not a finite number")
    return value


def _constant(name):
    raise ValueError(f"{name} is not JSON")


def _json(text):
    """JSON without NaN or Infinity, so the value can be passed on as strict JSON."""
    return json.loads(text, parse_float=_finite, parse_constant=_constant)


def _bounded(value, depth=0):
    """A JSON value cut to size: strings cleaned and capped, lists and objects limited in length."""
    if depth > WEBHOOK_DEPTH:
        raise ValueError("too deep")
    if isinstance(value, str):
        return untrusted_text(value)
    if isinstance(value, list):
        return [_bounded(item, depth + 1) for item in value[:WEBHOOK_ITEMS]]
    if isinstance(value, dict):
        items = list(value.items())[:WEBHOOK_ITEMS]
        return {_line(k, 100): _bounded(v, depth + 1) for k, v in items}
    return value


def sign(secret, body, timestamp=None):
    """The headers a sender adds to a webhook delivery: a timestamp and an HMAC-SHA256 signature."""
    stamp = str(int(_now() if timestamp is None else timestamp))
    raw = body.encode("utf8") if isinstance(body, str) else bytes(body)
    digest = hmac.new(secret.encode("utf8"), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return {TIMESTAMP_HEADER: stamp, SIGNATURE_HEADER: "sha256=" + digest}


def _bind_options(windows):
    """Socket options for the webhook listener: Windows gets exclusive use of its port."""
    if windows:
        return [(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", -5), 1)]
    return [(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)]


class _Listener(http.server.ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True
    request_queue_size = 16

    def server_bind(self):
        for level, option, value in _bind_options(os.name == "nt"):
            try:
                self.socket.setsockopt(level, option, value)
            except OSError:
                pass
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


def _handler(owner):
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "AgentWorkbench"
        sys_version = ""
        protocol_version = "HTTP/1.0"
        timeout = 10

        def log_message(self, *args):
            pass

        def _reply(self, status, reply):
            body = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if status == 503:
                self.send_header("Retry-After", "30")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_POST(self):
            status, reply = owner._accept(self)
            self._reply(status, reply)

        def _refuse(self):
            self._reply(405, {"ok": False, "error": "Send deliveries with POST."})

        do_GET = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _refuse

    return Handler


class WebhookServer:
    """A loopback HTTP endpoint that accepts signed JSON deliveries and queues them as untrusted events."""

    def __init__(self, secret, *, port=0, path="/hook", max_body=WEBHOOK_BODY, window=WEBHOOK_WINDOW,
                 capacity=WEBHOOK_QUEUE, clock=None):
        if not isinstance(secret, str) or len(secret) < 16:
            raise ValueError("A webhook needs a signing secret of at least 16 characters.")
        if not isinstance(path, str) or not path.startswith("/") or not WEBHOOK_PATH.fullmatch(path[1:]) or path == "/":
            raise ValueError("The webhook path must be / followed by letters, digits, hyphens or underscores.")
        self._secret = secret.encode("utf8")
        self._wanted = port
        self.path = path
        self.max_body = max_body
        self.window = window
        self.capacity = capacity
        self._clock = clock or _now
        self._queue = collections.deque()
        self._seen = {}
        self._lock = threading.Lock()
        self._server = None
        self._thread = None
        self.drained = time.monotonic()

    def start(self):
        server = _Listener(("127.0.0.1", self._wanted), _handler(self))
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()
        return self

    @property
    def port(self):
        return self._server.server_address[1] if self._server else self._wanted

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}{self.path}"

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def close(self):
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()
        if self._thread is not None:
            self._thread.join(2)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.close()

    def drain(self, limit=None):
        """The queued events, oldest first, removed from the queue."""
        with self._lock:
            self.drained = time.monotonic()
            count = len(self._queue) if limit is None else min(limit, len(self._queue))
            return [self._queue.popleft() for _ in range(count)]

    def pending(self):
        with self._lock:
            return len(self._queue)

    def _host_ok(self, host):
        return (host or "").strip().lower() in (f"127.0.0.1:{self.port}", f"localhost:{self.port}")

    def _accept(self, request):
        if request.path != self.path:
            return 404, {"ok": False, "error": "Unknown path."}
        if not self._host_ok(request.headers.get("Host")):
            return 403, {"ok": False, "error": "Send deliveries to 127.0.0.1 or localhost."}
        kind = (request.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if kind != "application/json":
            return 415, {"ok": False, "error": "Send the delivery as application/json."}
        length = request.headers.get("Content-Length") or ""
        if not length.isdigit() or int(length) == 0:
            return 411, {"ok": False, "error": "Send a Content-Length header."}
        if int(length) > self.max_body:
            request.close_connection = True
            try:
                request.rfile.read(min(int(length), WEBHOOK_DISCARD))
            except OSError:
                pass
            return 413, {"ok": False, "error": f"Deliveries are limited to {self.max_body} bytes."}
        try:
            body = request.rfile.read(int(length))
        except OSError:
            return 400, {"ok": False, "error": "The delivery body could not be read."}
        if len(body) != int(length):
            return 400, {"ok": False, "error": "The delivery body is shorter than its Content-Length."}
        return self.receive(request.headers, body)

    def receive(self, headers, body):
        """(status, reply) for one delivery; a valid one is queued as an untrusted event."""
        now = self._clock()
        stamp = (headers.get(TIMESTAMP_HEADER) or "").strip()
        if not stamp.isdigit() or len(stamp) > 12 or abs(now - int(stamp)) > self.window:
            return 401, {"ok": False, "error": "The delivery timestamp is missing or outside the allowed window."}
        given = (headers.get(SIGNATURE_HEADER) or "").strip()
        wanted = "sha256=" + hmac.new(self._secret, stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(given.encode("utf8", "replace"), wanted.encode()):
            return 401, {"ok": False, "error": "The delivery signature does not match."}
        delivery = (headers.get(DELIVERY_HEADER) or "").strip()
        if delivery and not DELIVERY.fullmatch(delivery):
            return 400, {"ok": False, "error": "The delivery id may use letters, digits, dots, dashes and colons."}
        try:
            data = _bounded(_json(body.decode("utf8")))
        except (ValueError, RecursionError, UnicodeDecodeError):
            return 400, {"ok": False, "error": "The delivery is not a JSON value of limited depth."}
        key = delivery or "sig:" + wanted
        ident = "webhook:" + (delivery or hashlib.sha256(body).hexdigest()[:32])
        with self._lock:
            self._seen = {k: until for k, until in self._seen.items() if until > now}
            if key in self._seen:
                return 200, {"ok": True, "duplicate": True, "id": ident}
            if len(self._queue) >= self.capacity or len(self._seen) >= WEBHOOK_SEEN:
                return 503, {"ok": False, "error": "Too many deliveries are waiting; try again later."}
            self._seen[key] = max(now, int(stamp)) + self.window
            self._queue.append(
                {
                    "id": ident,
                    "summary": "Webhook delivery received",
                    "payload": {"delivery": delivery, "received": _iso(now), "data": data},
                    "untrusted": True,
                }
            )
        return 202, {"ok": True, "id": ident}


def _vault_name(key):
    return f"factory-webhook:{key}"


def _vault_get(name):
    try:
        import keyring

        return keyring.get_password(VAULT_SERVICE, name) or ""
    except Exception:
        return ""


def _vault_set(name, value):
    try:
        import connections

        if not connections.vault_status()["available"]:
            return False
        import keyring

        keyring.set_password(VAULT_SERVICE, name, value)
        return True
    except Exception:
        return False


def _vault_delete(name):
    try:
        import keyring

        keyring.delete_password(VAULT_SERVICE, name)
    except Exception:
        pass


def webhook_key(project, factory_id, node_id):
    """The stable id of a webhook trigger's secret and server: one per project, factory and node."""
    return _hash(f"{paths.project_key(project)}\0{factory_id}\0{node_id}")[:32]


def _server_for(key, secret, port, path, options):
    """The running webhook server for key, started or restarted to match the port, path and limits."""
    options = dict(options)
    fallback = options.pop("fallback", 0)
    with _SERVERS_LOCK:
        server = _SERVERS.get(key)
        same = server is not None and server.running and server.path == path and all(
            getattr(server, name) == value for name, value in options.items()
        )
        if same and (not port or server.port == port):
            return server, False
        if server is not None:
            fallback = fallback or server.port
            server.close()
            _SERVERS.pop(key, None)
        moved = False
        try:
            server = WebhookServer(secret, port=port or fallback, path=path, **options).start()
        except OSError:
            if port or not fallback:
                raise
            server, moved = WebhookServer(secret, port=0, path=path, **options).start(), True
        for other, running in list(_SERVERS.items()):
            if running.port == server.port:
                running.close()
                _SERVERS.pop(other, None)
        _SERVERS[key] = server
        return server, moved


def _poll_webhook(config, state, context, now):
    if context["factory_id"]:
        key = webhook_key(context["project"], context["factory_id"], context["node_id"])
    else:
        key = state.get("key") if isinstance(state.get("key"), str) and KEY.fullmatch(state["key"]) else secrets.token_hex(16)
    secret = _vault_get(_vault_name(key))
    if not secret:
        secret = secrets.token_urlsafe(32)
        if not _vault_set(_vault_name(key), secret):
            raise _SourceError(NO_VAULT, wait=300)
    path = "/" + (config["path"] or context["factory_id"] or "hook")
    remembered = state.get("port") if type(state.get("port")) is int and 1024 <= state["port"] <= 65535 else 0
    options = {"max_body": config["max_kb"] * 1024, "window": config["replay_seconds"]}
    try:
        server, moved = _server_for(key, secret, config["port"], path, options | {"fallback": remembered})
    except OSError:
        raise _SourceError(
            f"Port {config['port'] or remembered} is in use by another program; choose another webhook "
            "port in the trigger settings.",
            wait=30,
        ) from None
    new = {"ready": True, "key": key, "port": server.port, "path": server.path}
    if moved:
        new["note"] = f"Port {remembered} was taken, so the webhook moved to port {server.port}."
    if not state.get("ready"):
        server.drain()
        return [], new
    return server.drain(MAX_EVENTS), new


def _state_key(state):
    key = state.get("key") if isinstance(state, dict) else None
    return key if isinstance(key, str) and KEY.fullmatch(key) else None


def webhook_info(state):
    """Where a sender delivers to and how it signs; the secret itself comes only from webhook_secret."""
    state = state if isinstance(state, dict) else {}
    port, path, key = state.get("port"), state.get("path"), _state_key(state)
    with _SERVERS_LOCK:
        server = _SERVERS.get(key) if key else None
        running = bool(server and server.running)
    return {
        "url": f"http://127.0.0.1:{port}{path}" if type(port) is int and port and isinstance(path, str) else "",
        "running": running,
        "headers": [TIMESTAMP_HEADER, SIGNATURE_HEADER, DELIVERY_HEADER],
        "signing": "HMAC-SHA256 with the secret over the timestamp, a dot and the raw body, sent as sha256=<hex>.",
        "content_type": "application/json",
    }


def webhook_secret(state):
    """The signing secret of a webhook trigger, for the person setting up the sender; '' when none is saved."""
    key = _state_key(state)
    return _vault_get(_vault_name(key)) if key else ""


def forget_webhook(state):
    """Stop the webhook server of this trigger state and remove its secret from the vault."""
    key = _state_key(state)
    if not key:
        return False
    with _SERVERS_LOCK:
        server = _SERVERS.pop(key, None)
    if server is not None:
        server.close()
    _vault_delete(_vault_name(key))
    return True


def _close_idle(limit=WEBHOOK_IDLE):
    """Close webhook servers that no poll has drained for a while, such as those of a factory switched off."""
    with _SERVERS_LOCK:
        idle = [(key, server) for key, server in _SERVERS.items() if time.monotonic() - server.drained > limit]
        for key, _ in idle:
            _SERVERS.pop(key, None)
    for _, server in idle:
        server.close()
    return len(idle)


def stop_webhooks():
    """Close every webhook server this process started."""
    with _SERVERS_LOCK:
        servers = list(_SERVERS.values())
        _SERVERS.clear()
    for server in servers:
        server.close()
    return len(servers)


def shutdown():
    """Called by the watcher when it stops: closes the webhook servers."""
    return stop_webhooks()


def _secret_for(account, slot):
    try:
        import integrations

        value = integrations.secret(account, slot)
    except Exception:
        value = None
    if not isinstance(value, str) or not value:
        raise _SourceError(
            f"The account {account} has no saved {slot.replace('_', ' ')}; add it in Settings, Plugins, "
            "then start the watcher again.",
            wait=300,
        )
    return value


def _account_fields(account, services):
    """The non-secret settings of a Plugins account, checked to be of one of the given services."""
    try:
        import integrations

        found = integrations.account(account)
    except Exception:
        found = None
    fields = found.get("fields") if isinstance(found, dict) else None
    if not isinstance(fields, dict):
        raise _SourceError(
            f"The account {account} is not in Settings, Plugins; add it there, then start the watcher again.",
            wait=300,
        )
    if found.get("service") not in services:
        kind = "Slack" if services == SLACK_SERVICES else "mail"
        raise _SourceError(
            f"The account {account} is not a {kind} account; choose another one in the trigger settings.",
            wait=600,
        )
    return fields


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _http_get(url, headers, cap=HTTP_CAP):
    """(status, headers, body) of one GET with redirects refused and the body read up to cap + 1 bytes."""
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers=headers | {"User-Agent": "agent-workbench"})
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, dict(response.headers), response.read(cap + 1)
    except urllib.error.HTTPError as error:
        try:
            body = error.read(cap + 1)
        except OSError:
            body = b""
        return error.code, dict(error.headers or {}), body
    except (urllib.error.URLError, OSError, ValueError):
        host = urllib.parse.urlsplit(url).hostname or "the service"
        raise _SourceError(f"{host} could not be reached; check the network connection.") from None


SLACK_ERRORS = {
    "not_in_channel": "The Slack app is not in channel {channel}; invite it with /invite, then start the watcher again.",
    "channel_not_found": "Slack cannot find channel {channel}; check the channel id in the trigger settings.",
    "invalid_auth": "Slack refused the saved bot token; save a new token for this account in Settings, Plugins.",
    "not_authed": "Slack refused the saved bot token; save a new token for this account in Settings, Plugins.",
    "token_revoked": "Slack refused the saved bot token; save a new token for this account in Settings, Plugins.",
    "account_inactive": "Slack refused the saved bot token; save a new token for this account in Settings, Plugins.",
    "missing_scope": "The Slack app needs the channels:history scope; add it and reinstall the app.",
}


def _retry_after(headers, default=60):
    value = str({k.lower(): v for k, v in headers.items()}.get("retry-after", "")).strip()
    return min(int(value), 3600) if value.isdigit() else default


def _slack(token, method, channel, **params):
    url = SLACK_API + method + "?" + urllib.parse.urlencode({"channel": channel, **params})
    status, headers, body = _http_get(url, {"Authorization": "Bearer " + token, "Accept": "application/json"})
    if status == 429:
        raise _SourceError("Slack asked Workbench to slow down; the trigger waits before it checks again.",
                           wait=_retry_after(headers))
    if len(body) > HTTP_CAP:
        raise _SourceError("Slack sent a larger reply than Workbench accepts; the trigger tries again later.")
    try:
        data = json.loads(body.decode("utf8"))
    except (ValueError, RecursionError, UnicodeDecodeError):
        data = None
    if not isinstance(data, dict):
        raise _SourceError(f"Slack sent a reply Workbench cannot read (status {status}).")
    if data.get("ok") is not True:
        code = data.get("error") if isinstance(data.get("error"), str) else ""
        code = code if SLACK_ERROR.fullmatch(code) else "unknown_error"
        if code == "ratelimited":
            raise _SourceError("Slack asked Workbench to slow down; the trigger waits before it checks again.",
                               wait=_retry_after(headers))
        text = SLACK_ERRORS.get(code, "Slack returned the error {code}; check the account and channel.")
        raise _SourceError(text.format(channel=channel, code=code), wait=300 if code in SLACK_ERRORS else None)
    return data


def _slack_messages(data):
    found = data.get("messages")
    return [m for m in found if isinstance(m, dict) and isinstance(m.get("ts"), str)
            and SLACK_TS.fullmatch(m["ts"])] if isinstance(found, list) else []


def _wanted_message(message, config):
    subtype = message.get("subtype")
    bot = bool(message.get("bot_id")) or subtype == "bot_message"
    if subtype not in (None, "thread_broadcast", "file_share", "bot_message"):
        return False
    if bot and config["ignore_bots"]:
        return False
    user = message.get("user") if isinstance(message.get("user"), str) else ""
    return not config["senders"] or user in config["senders"]


def _slack_event(channel, message):
    user = message.get("user") if isinstance(message.get("user"), str) else ""
    files = message.get("files") if isinstance(message.get("files"), list) else []
    thread = message.get("thread_ts")
    return {
        "id": f"slack:{channel}:{message['ts']}",
        "summary": f"New Slack message in {channel}",
        "payload": {
            "channel": channel,
            "ts": message["ts"],
            "thread_ts": thread if isinstance(thread, str) and SLACK_TS.fullmatch(thread) else "",
            "user": user if SLACK_USER.fullmatch(user) else "",
            "bot": bool(message.get("bot_id")),
            "text": untrusted_text(message.get("text")),
            "files": [_line(f.get("name"), NAME_CAP) for f in files[:LIST_CAP] if isinstance(f, dict)],
        },
        "untrusted": True,
    }


def _poll_slack(config, state, context, now):
    _account_fields(config["account"], SLACK_SERVICES)
    token = _secret_for(config["account"], "bot_token")
    channel, wait = config["channel"], now + config["poll_seconds"]
    if not state.get("ready") or not SLACK_TS.fullmatch(str(state.get("oldest", ""))):
        newest = _slack_messages(_slack(token, "conversations.history", channel, limit=1))
        oldest = max((m["ts"] for m in newest), key=Decimal, default=f"{now:.6f}")
        return [], {"ready": True, "oldest": oldest, "wait_until": wait}
    oldest, cursor, found = state["oldest"], "", {}
    for _ in range(SLACK_PAGES):
        params = {"oldest": oldest, "inclusive": "false", "limit": 200} | ({"cursor": cursor} if cursor else {})
        data = _slack(token, "conversations.history", channel, **params)
        for message in _slack_messages(data):
            found.setdefault(message["ts"], message)
        meta = data.get("response_metadata") if isinstance(data.get("response_metadata"), dict) else {}
        cursor = meta.get("next_cursor") if data.get("has_more") and isinstance(meta.get("next_cursor"), str) else ""
        if not cursor:
            break
    events, last = [], oldest
    for ts in sorted((ts for ts in found if Decimal(ts) > Decimal(oldest)), key=Decimal):
        if len(events) >= MAX_EVENTS:
            break
        last = ts
        if _wanted_message(found[ts], config):
            events.append(_slack_event(channel, found[ts]))
    return events, {"ready": True, "oldest": last, "wait_until": wait}


def _imap_connect(host, port):
    context = ssl.create_default_context()
    return imaplib.IMAP4_SSL(host, port, ssl_context=context, timeout=30)


def _mail_target(fields):
    host = next((fields.get(k) for k in ("host", "imap_host", "server") if isinstance(fields.get(k), str)), "")
    user = next((fields.get(k) for k in ("username", "user", "email", "login") if isinstance(fields.get(k), str)), "")
    port = fields.get("port", 993)
    port = int(port) if isinstance(port, str) and port.isdigit() else port
    if not HOST.fullmatch(host or "") or not user or type(port) is not int or not 0 < port < 65536:
        raise _SourceError(
            "The mail account needs an IMAP host, port and user name; complete it in Settings, Plugins.",
            wait=300,
        )
    return host, port, user


def _ok_imap(reply, what):
    kind, data = reply
    if kind != "OK":
        detail = data[0].decode("utf8", "replace") if data and isinstance(data[0], bytes) else ""
        raise _SourceError(f"The mail server refused to {what}.", detail=detail)
    return data


def _mail_status(conn, quoted):
    data = _ok_imap(conn.status(quoted, "(UIDNEXT UIDVALIDITY)"), "report the folder status")
    text = b" ".join(item for item in data if isinstance(item, bytes)).decode("ascii", "replace")
    nxt, validity = re.search(r"UIDNEXT (\d+)", text), re.search(r"UIDVALIDITY (\d+)", text)
    if not nxt or not validity:
        raise _SourceError("The mail server did not report the folder status.")
    return int(validity.group(1)), int(nxt.group(1))


def _mail_bytes(conn, uid):
    data = _ok_imap(conn.uid("FETCH", str(uid), f"(BODY.PEEK[]<0.{MAIL_CAP}>)"), "send a message")
    for item in data:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], bytes):
            return item[1][:MAIL_CAP]
    return None


def _mail_text(message):
    try:
        part = message.get_body(preferencelist=("plain", "html"))
        if part is None:
            return ""
        content = part.get_content()
        if part.get_content_type() == "text/html":
            content = TAG.sub(" ", content)
        return untrusted_text(content)
    except Exception:
        return ""


def _mail_attachments(message):
    found = []
    try:
        for part in message.iter_attachments():
            if len(found) >= LIST_CAP:
                break
            found.append({"name": _line(part.get_filename() or "", NAME_CAP), "type": _line(part.get_content_type(), 80)})
    except Exception:
        pass
    return found


def _header(message, name):
    try:
        return str(message.get(name, "") or "")
    except Exception:
        return ""


def _sender_allowed(address, senders):
    address = address.lower()
    return not senders or any(address == s or (s.startswith("@") and address.endswith(s)) for s in senders)


def _mail_event(folder, validity, uid, message):
    name, address = parseaddr(_header(message, "From"))
    return {
        "id": f"mail:{validity}:{uid}",
        "summary": f"New mail in {folder}",
        "payload": {
            "folder": folder,
            "uid": uid,
            "from": _line(address, 254).lower(),
            "from_name": _line(name),
            "to": _line(_header(message, "To"), 500),
            "subject": _line(_header(message, "Subject"), TITLE_CAP),
            "date": _line(_header(message, "Date"), 80),
            "message_id": _line(_header(message, "Message-ID"), 300),
            "text": _mail_text(message),
            "attachments": _mail_attachments(message),
        },
        "untrusted": True,
    }


def _wanted_mail(payload, config):
    subject = config["subject_contains"].casefold()
    return _sender_allowed(payload["from"], config["senders"]) and (not subject or subject in payload["subject"].casefold())


def _poll_mail(config, state, context, now):
    host, port, user = _mail_target(_account_fields(config["account"], MAIL_SERVICES))
    password = _secret_for(config["account"], "password")
    folder, wait = config["folder"], now + config["poll_seconds"]
    quoted = '"' + folder + '"'
    try:
        conn = _imap_connect(host, port)
    except (OSError, imaplib.IMAP4.error, ssl.SSLError):
        raise _SourceError(f"The mail server {host} could not be reached; check the network connection.") from None
    try:
        try:
            _ok_imap(conn.login(user, password), "sign in")
        except imaplib.IMAP4.error:
            raise _SourceError(
                f"The mail server {host} refused the saved user name or password; update the account in "
                "Settings, Plugins.",
                wait=600,
            ) from None
        validity, uidnext = _mail_status(conn, quoted)
        last = state.get("last")
        if not state.get("ready") or state.get("validity") != validity or type(last) is not int:
            return [], {"ready": True, "validity": validity, "last": uidnext - 1, "wait_until": wait}
        if uidnext - 1 <= last:
            return [], {"ready": True, "validity": validity, "last": last, "wait_until": wait}
        _ok_imap(conn.select(quoted, readonly=not config["mark_read"]), "open the folder")
        data = _ok_imap(conn.uid("SEARCH", None, f"UID {last + 1}:*"), "search the folder")
        uids = sorted({int(x) for x in (data[0] or b"").split() if x.isdigit() and int(x) > last})
        events, newest = [], last
        for uid in uids[:MAX_EVENTS]:
            newest = uid
            raw = _mail_bytes(conn, uid)
            if raw is None:
                continue
            message = email.message_from_bytes(raw, policy=email_policy.default)
            event = _mail_event(folder, validity, uid, message)
            if not _wanted_mail(event["payload"], config):
                continue
            if config["mark_read"]:
                conn.uid("STORE", str(uid), "+FLAGS", "(\\Seen)")
            events.append(event)
        return events, {"ready": True, "validity": validity, "last": newest, "wait_until": wait}
    except (OSError, imaplib.IMAP4.error, ssl.SSLError) as error:
        raise _SourceError(
            f"The mail server {host} stopped answering or refused the request.", detail=str(error)
        ) from None
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def origin_repo(root):
    """owner/name of the project's GitHub origin remote, read from .git/config, or ''."""
    config = os.path.join(root, ".git", "config")
    try:
        with open(config, "rb") as stream:
            text = stream.read(65536).decode("utf8", "replace")
    except OSError:
        return ""
    section = re.search(r'\[remote "origin"\]([^\[]*)', text)
    url = re.search(r"^\s*url\s*=\s*(\S+)\s*$", section.group(1), re.M) if section else None
    found = ORIGIN.search(url.group(1)) if url else None
    repo = f"{found.group(1)}/{found.group(2)}" if found else ""
    return repo if REPO.fullmatch(repo) and ".." not in repo else ""


def _gh_env():
    return dict(os.environ) | {"GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1"}


def _gh(args, cwd):
    """(exit code, stdout bytes up to GH_CAP + 1, stderr text) of one gh call; never through a shell."""
    program = shutil.which("gh")
    if not program:
        raise _SourceError(GH_MISSING, wait=600)
    try:
        proc = subprocess.Popen(
            [program, *args], cwd=cwd, env=_gh_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        raise _SourceError(GH_MISSING, wait=600) from None
    errors = []

    def drain():
        while chunk := proc.stderr.read(8192):
            if sum(map(len, errors)) < 8192:
                errors.append(chunk)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    timer = threading.Timer(GH_TIMEOUT, proc.kill)
    timer.start()
    try:
        out = proc.stdout.read(GH_CAP + 1)
        if len(out) > GH_CAP:
            proc.kill()
        code = proc.wait(GH_TIMEOUT)
        reader.join(2)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise _SourceError("The GitHub CLI did not answer in time; the trigger tries again later.") from None
    finally:
        timer.cancel()
        proc.stdout.close()
        proc.stderr.close()
    return code, out, b"".join(errors).decode("utf8", "replace")


def _gh_json(path, repo, cwd):
    code, out, err = _gh(["api", "-H", "Accept: application/vnd.github+json", path], cwd)
    if len(out) > GH_CAP:
        raise _SourceError(f"GitHub sent a larger reply for {repo} than Workbench accepts.")
    if code != 0:
        raise _SourceError(
            f"The GitHub CLI could not read {repo}; run gh auth status to check the sign-in and the repository name.",
            detail=err.strip().splitlines()[0] if err.strip() else "",
        )
    try:
        return json.loads(out.decode("utf8"))
    except (ValueError, RecursionError, UnicodeDecodeError):
        raise _SourceError(f"GitHub sent a reply for {repo} that Workbench cannot read.") from None


def _login(item, field="user"):
    who = item.get(field) if isinstance(item.get(field), dict) else {}
    login = who.get("login") if isinstance(who.get("login"), str) else ""
    return login if LOGIN.fullmatch(login) else ""


def _labels(item):
    found = item.get("labels") if isinstance(item.get("labels"), list) else []
    return [_line(label.get("name"), 50) for label in found[:LIST_CAP] if isinstance(label, dict)]


def _whole(value):
    return value if type(value) is int and value > 0 else None


def _github_items(kind, repo, config, cwd):
    """[(seen kind, number, event)] for one GitHub listing, filtered by label and author."""
    if kind == "failed-checks":
        query = urllib.parse.urlencode({"status": "failure", "per_page": 20})
        data = _gh_json(f"repos/{repo}/actions/runs?{query}", repo, cwd)
        runs = data.get("workflow_runs") if isinstance(data, dict) else None
        items = [run for run in runs if isinstance(run, dict)] if isinstance(runs, list) else []
        found = []
        for run in items:
            ident = _whole(run.get("id"))
            if ident is None or (config["authors"] and _login(run, "actor").lower() not in config["authors"]):
                continue
            found.append(("run", ident, {
                "id": f"github:{repo}:run:{ident}",
                "summary": f"Failed workflow run in {repo}",
                "payload": {
                    "kind": "check",
                    "repo": repo,
                    "run_id": ident,
                    "run_number": _whole(run.get("run_number")) or 0,
                    "workflow": _line(run.get("name"), NAME_CAP),
                    "branch": _line(run.get("head_branch"), NAME_CAP),
                    "commit": _line(run.get("head_sha"), 40),
                    "event": _line(run.get("event"), 40),
                    "actor": _login(run, "actor"),
                    "url": _line(run.get("html_url"), 300),
                    "created": _line(run.get("created_at"), 40),
                },
                "untrusted": True,
            }))
        return found
    params = {"state": "open", "sort": "created", "direction": "desc", "per_page": 30}
    if kind == "issues" and config["label"]:
        params["labels"] = config["label"]
    endpoint = "issues" if kind == "issues" else "pulls"
    data = _gh_json(f"repos/{repo}/{endpoint}?{urllib.parse.urlencode(params)}", repo, cwd)
    items = [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []
    noun, word = ("issue", "issue") if kind == "issues" else ("pull", "pull request")
    found = []
    for item in items:
        number = _whole(item.get("number"))
        if number is None or (kind == "issues" and "pull_request" in item):
            continue
        labels = _labels(item)
        if config["label"] and config["label"].lower() not in {label.lower() for label in labels}:
            continue
        author = _login(item)
        if config["authors"] and author.lower() not in config["authors"]:
            continue
        payload = {
            "kind": noun,
            "repo": repo,
            "number": number,
            "title": _line(item.get("title"), TITLE_CAP),
            "body": untrusted_text(item.get("body")),
            "author": author,
            "labels": labels,
            "url": _line(item.get("html_url"), 300),
            "created": _line(item.get("created_at"), 40),
        }
        if kind == "pull-requests":
            head = item.get("head") if isinstance(item.get("head"), dict) else {}
            base = item.get("base") if isinstance(item.get("base"), dict) else {}
            payload |= {"head": _line(head.get("ref"), NAME_CAP), "base": _line(base.get("ref"), NAME_CAP),
                        "draft": item.get("draft") is True}
        found.append((noun, number, {
            "id": f"github:{repo}:{noun}:{number}",
            "summary": f"New {word} #{number} in {repo}",
            "payload": payload,
            "untrusted": True,
        }))
    return found


def _seen_sets(value):
    value = value if isinstance(value, dict) else {}
    return {
        kind: {n for n in value.get(kind, []) if type(n) is int} if isinstance(value.get(kind), list) else set()
        for kind in ("issue", "pull", "run")
    }


def _poll_github(config, state, context, now):
    root = paths.canonical(context["project"])
    repo = config["repo"] or origin_repo(root)
    if not repo:
        raise _SourceError(
            "Enter the GitHub repository as owner/name in the trigger settings; the project has no GitHub "
            "origin remote.",
            wait=600,
        )
    wait = now + config["poll_seconds"]
    found = _github_items(config["events"], repo, config, str(root))
    seen = _seen_sets(state.get("seen"))
    baseline = not state.get("ready") or state.get("repo") != repo
    order = {"issue": 0, "pull": 1, "run": 2}
    fresh = [] if baseline else sorted(
        (item for item in found if item[1] not in seen[item[0]]), key=lambda item: (order[item[0]], item[1])
    )
    events = fresh[:MAX_EVENTS]
    held = {(kind, number) for kind, number, _ in fresh[MAX_EVENTS:]}
    for kind, number, _ in found:
        if (kind, number) not in held:
            seen[kind].add(number)
    kept = {kind: sorted(numbers)[-SEEN_KEEP:] for kind, numbers in seen.items()}
    return [event for _, _, event in events], {"ready": True, "repo": repo, "seen": kept, "wait_until": wait}


POLLERS = {
    "trigger.manual": _poll_manual,
    "trigger.folder": _poll_folder,
    "trigger.schedule": _poll_schedule,
    "trigger.webhook": _poll_webhook,
    "trigger.slack": _poll_slack,
    "trigger.mail": _poll_mail,
    "trigger.github": _poll_github,
}
