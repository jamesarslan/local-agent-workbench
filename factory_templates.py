"""Factory templates: the built-in catalogue, rendering a template with answers, and a project scan."""

import copy
import functools
import itertools
import json
import os
from pathlib import Path
import re
import shlex
import stat
import tomllib

import paths

TEMPLATES_DIR = Path(__file__).resolve().parent / "factory_templates"
TEMPLATE_SCHEMA = "factory-template@1"
FACTORY_SCHEMA = "factory@1"
DEFAULT_RULES = ".agent-workbench/factory-security.md"
FACTORIES_DIR = ".agent-workbench/factories"
TEMPLATE_KEYS = ("schema", "id", "name", "summary", "description", "tags", "needs", "questions", "optional", "factory")
QUESTION_KEYS = ("id", "label", "kind", "default", "required", "help", "choices", "min", "max", "wrap", "from_scan")
QUESTION_NEEDS = ("id", "label", "kind", "default", "help")
FACTORY_KEYS = ("schema", "id", "name", "description", "enabled", "limits", "security", "nodes", "edges", "notes")
NODE_KEYS = ("id", "type", "name", "x", "y", "config")
EDGE_KEYS = ("id", "from", "from_port", "to", "to_port", "loop")
KINDS = (
    "text", "prompt", "int", "bool", "choice", "harness", "argv", "time", "days", "list",
    "folder", "path", "glob", "repo", "account", "channel", "label",
)
HARNESSES = ("claude", "codex", "omp", "opencode", "pi", "hermes", "mock")
NEEDS = ("git", "gh", "test-command", "write-harness", "slack-account", "mail-account", "vault")
TAGS = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
PLACEHOLDER = re.compile(r"\{\{([a-z][a-z0-9_]{0,31})\}\}")
FACTORY_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
PROGRAM = re.compile(r"(\./)?[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")
PATTERNS = {
    "repo": re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}"),
    "account": re.compile(r"[A-Za-z0-9_.:-]{1,64}"),
    "channel": re.compile(r"[CGD][A-Z0-9]{2,30}"),
    "time": re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]"),
    "folder": re.compile(r"[A-Za-z0-9._-]{1,100}(/[A-Za-z0-9._-]{1,100}){0,5}"),
    "path": re.compile(r"[A-Za-z0-9._-]{1,100}(/[A-Za-z0-9._-]{1,100}){0,7}"),
    "glob": re.compile(r"[A-Za-z0-9 _.*?\[\]{}!,/-]{1,200}"),
    "label": re.compile(r"[^\x00-\x1f\x7f]{1,50}"),
}
TEXT_CAP = {"text": 200, "label": 50, "prompt": 1000}
COMMON_QUESTIONS = (
    {
        "id": "rules_file",
        "label": "Security rules file",
        "kind": "path",
        "default": DEFAULT_RULES,
        "required": True,
        "help": "A file inside the project that the security gate checks every change against, "
                "for example SECURITY.md.",
    },
)
TRIGGERS = (
    "trigger.manual", "trigger.folder", "trigger.schedule", "trigger.webhook",
    "trigger.slack", "trigger.mail", "trigger.github",
)
UNTRUSTED = frozenset(("trigger.webhook", "trigger.slack", "trigger.mail", "trigger.github"))
OUT_PORTS = {
    **{kind: ("out",) for kind in TRIGGERS},
    "quarantine": ("out",),
    "agent": ("out",),
    "command": ("pass", "fail"),
    "council": ("pass", "fail"),
    "gate.security": ("pass", "fail"),
    "gate.approval": ("approved", "rejected"),
    "apply": ("out",),
    "output.note": ("out",),
    "output.message": ("out",),
}
MAX_TEMPLATE = 256 * 1024
MAX_MANIFEST = 1 << 20
SCAN_DEPTH = 3
SCAN_CAP = 5000
SKIP_DIRS = frozenset(
    ("node_modules", ".git", ".venv", "venv", "env", "__pycache__", "dist", "build", "target", ".next",
     ".agent-workbench", "vendor", ".tox", ".mypy_cache", ".pytest_cache", "coverage", "Library", "Temp")
)
DOT_DIRS = (".github", ".claude", ".cursor", ".omp")
INSTRUCTION_FILES = (
    "AGENTS.md", "CLAUDE.md", ".claude/CLAUDE.md", "GEMINI.md", ".omp/AGENTS.md", ".github/copilot-instructions.md",
    ".cursorrules", ".cursor/rules", ".windsurfrules", "CONVENTIONS.md", "CONTRIBUTING.md", ".github/CONTRIBUTING.md",
    "docs/CONTRIBUTING.md",
)
MANIFESTS = {
    "pyproject.toml": "Python", "setup.py": "Python", "setup.cfg": "Python", "requirements.txt": "Python",
    "Pipfile": "Python", "package.json": "JavaScript", "tsconfig.json": "TypeScript", "deno.json": "TypeScript",
    "deno.jsonc": "TypeScript", "Cargo.toml": "Rust", "go.mod": "Go", "pom.xml": "Java", "build.gradle": "Java",
    "build.gradle.kts": "Kotlin", "Gemfile": "Ruby", "composer.json": "PHP", "mix.exs": "Elixir",
    "pubspec.yaml": "Dart", "Package.swift": "Swift", "CMakeLists.txt": "C++",
}
EXTENSIONS = {
    ".py": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript", ".jsx": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".rs": "Rust", ".go": "Go", ".java": "Java", ".kt": "Kotlin",
    ".rb": "Ruby", ".php": "PHP", ".cs": "C#", ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".hpp": "C++",
    ".swift": "Swift", ".dart": "Dart", ".ex": "Elixir", ".exs": "Elixir", ".sh": "Shell", ".ps1": "PowerShell",
    ".lua": "Lua", ".zig": "Zig", ".scala": "Scala",
}
LOCKS = (("pnpm", ("pnpm-lock.yaml",)), ("yarn", ("yarn.lock",)), ("bun", ("bun.lock", "bun.lockb")))
NO_TEST_SCRIPT = "no test specified"

NO_TEMPLATE = "Choose a factory template from the list."


class _Flaw(Exception):
    """A mistake inside a template file; load_template reports it with the file name."""


def _need(ok, what):
    if not ok:
        raise _Flaw(what)


def _printable(value, cap, lines=False):
    if not isinstance(value, str) or len(value) > cap:
        return False
    return all(c.isprintable() or (lines and c in "\n\t") for c in value)


def _peek(path, cap):
    """The first cap + 1 bytes of a regular file, or None when there is no such file to read."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with open(fd, "rb", closefd=False) as stream:
            return stream.read(cap + 1)
    except OSError:
        return None
    finally:
        os.close(fd)


def _text(path, cap=MAX_MANIFEST):
    raw = _peek(path, cap)
    if raw is None or len(raw) > cap:
        return None
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _walk(value):
    """Every string inside a JSON value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk(item)


def _check_question(question, ids):
    _need(isinstance(question, dict), "each question must be an object")
    for key in question:
        _need(key in QUESTION_KEYS, f"a question has the unknown key {str(key)[:40]}")
    for key in QUESTION_NEEDS:
        _need(key in question, f"a question needs the key {key}")
    qid = question["id"]
    _need(isinstance(qid, str) and PLACEHOLDER.fullmatch("{{" + qid + "}}"), "a question id must be lower_case")
    _need(qid not in ids and qid not in ("id", "name"), f"the question {qid} is listed twice or uses a reserved id")
    _need(question["kind"] in KINDS, f"the question {qid} has an unknown kind")
    _need(_printable(question["label"], 80) and question["label"].strip(), f"the question {qid} needs a short label")
    _need(_printable(question["help"], 300), f"the question {qid} needs help text of at most 300 characters")
    if question["kind"] == "choice":
        choices = question.get("choices")
        _need(isinstance(choices, list) and choices and all(isinstance(c, str) for c in choices),
              f"the question {qid} needs a list of choices")
    if "wrap" in question:
        _need(isinstance(question["wrap"], str) and "{value}" in question["wrap"] and len(question["wrap"]) <= 300,
              f"the question {qid} has a wrap without {{value}}")
    _need(question.get("from_scan") in (None, "test", "lint"), f"the question {qid} has an unknown from_scan")
    _need(type(question.get("required", False)) is bool, f"the question {qid}: required must be true or false")
    try:
        _answer(question, question["default"], strict=False)
    except ValueError as error:
        raise _Flaw(f"the default of {qid} is not valid: {error}") from None
    return qid


def _check_factory(factory, questions):
    _need(isinstance(factory, dict), "factory must be an object")
    for key in factory:
        _need(key in FACTORY_KEYS, f"factory has the unknown key {str(key)[:40]}")
    _need(factory.get("schema") == FACTORY_SCHEMA, "factory.schema must be factory@1")
    _need(isinstance(factory.get("nodes"), list) and factory["nodes"], "factory needs nodes")
    _need(isinstance(factory.get("edges"), list), "factory needs edges")
    for node in factory["nodes"]:
        _need(isinstance(node, dict) and set(node) <= set(NODE_KEYS) and "type" in node and "id" in node,
              "each node needs id and type and no other keys than " + ", ".join(NODE_KEYS))
    for edge in factory["edges"]:
        _need(isinstance(edge, dict) and set(edge) == set(EDGE_KEYS), "each edge needs exactly " + ", ".join(EDGE_KEYS))
    whole_only = {q["id"] for q in questions if q["kind"] in ("argv", "days", "list", "bool")}
    for text in _walk(factory):
        for match in PLACEHOLDER.finditer(text):
            name = match.group(1)
            _need(name in {q["id"] for q in questions}, f"factory uses {{{{{name}}}}}, which no question fills")
            _need(name not in whole_only or PLACEHOLDER.fullmatch(text),
                  f"{{{{{name}}}}} fills a list or true/false and must stand alone in its string")


def _check_template(template_id, data):
    _need(isinstance(data, dict), "the template must be a JSON object")
    for key in data:
        _need(key in TEMPLATE_KEYS, f"the template has the unknown key {str(key)[:40]}")
    for key in TEMPLATE_KEYS:
        _need(key in data, f"the template needs the key {key}")
    _need(data["schema"] == TEMPLATE_SCHEMA, f"schema must be {TEMPLATE_SCHEMA}")
    _need(data["id"] == template_id, "id must equal the file name")
    _need(_printable(data["name"], 60) and data["name"].strip(), "name must be text of at most 60 characters")
    _need(_printable(data["summary"], 200) and data["summary"].strip(), "summary must be text of at most 200 characters")
    _need(_printable(data["description"], 1200), "description must be text of at most 1200 characters")
    _need(isinstance(data["tags"], list) and all(isinstance(t, str) and TAGS.fullmatch(t) for t in data["tags"]),
          "tags must be a list of lower-case words")
    _need(isinstance(data["needs"], list) and all(n in NEEDS for n in data["needs"]),
          "needs may list " + ", ".join(NEEDS))
    _need(isinstance(data["questions"], list) and len(data["questions"]) <= 24, "questions must be a list")
    ids = set()
    for question in data["questions"]:
        ids.add(_check_question(question, ids))
    questions = _questions(data)
    ids |= {q["id"] for q in questions}
    for question in questions:
        default = question["default"]
        if isinstance(default, str) and default.startswith("@"):
            other = next((q for q in questions if q["id"] == default[1:]), None)
            _need(other is not None and not str(other["default"]).startswith("@") and other["kind"] == question["kind"],
                  f"the default of {question['id']} copies an unknown question")
    _check_factory(data["factory"], questions)
    nodes = {node["id"] for node in data["factory"]["nodes"]}
    _need(isinstance(data["optional"], list), "optional must be a list")
    for rule in data["optional"]:
        _need(isinstance(rule, dict) and set(rule) == {"node", "when", "bypass"}, "optional rules need node, when, bypass")
        _need(rule["node"] in nodes and rule["when"] in ids, "an optional rule names an unknown node or question")


def _questions(data):
    asked = list(data["questions"])
    present = {q["id"] for q in asked}
    return asked + [dict(q) for q in COMMON_QUESTIONS if q["id"] not in present]


def _load(template_id, root):
    raw = _peek(root / f"{template_id}.json", MAX_TEMPLATE)
    if raw is None:
        raise ValueError(NO_TEMPLATE)
    _need(len(raw) <= MAX_TEMPLATE, f"the template is larger than {MAX_TEMPLATE // 1024} KiB")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError, UnicodeDecodeError):
        raise _Flaw("the template is not valid JSON") from None
    _check_template(template_id, data)
    return data


def _root(root):
    return Path(root) if root is not None else TEMPLATES_DIR


@functools.lru_cache(maxsize=64)
def _cached(template_id, root):
    try:
        return _load(template_id, Path(root))
    except _Flaw as flaw:
        raise ValueError(f"factory_templates/{template_id}.json: {flaw}.") from None


def load_template(template_id, root=None):
    if not isinstance(template_id, str) or not FACTORY_ID.fullmatch(template_id) or len(template_id) > 48:
        raise ValueError(NO_TEMPLATE)
    return copy.deepcopy(_cached(template_id, str(_root(root))))


def _ids(root):
    try:
        with os.scandir(root) as listing:
            names = sorted(entry.name[:-5] for entry in listing if entry.name.endswith(".json") and entry.is_file())
    except OSError:
        return []
    return [name for name in names if FACTORY_ID.fullmatch(name) and len(name) <= 48]


def _trigger(factory):
    return next((n["type"] for n in factory["nodes"] if str(n.get("type", "")).startswith("trigger.")), "")


def _read_only(factory):
    return not any(
        node["type"] == "apply" or (node["type"] == "agent" and (node.get("config") or {}).get("access") == "write")
        for node in factory["nodes"]
    )


def _row(data):
    return {
        "id": data["id"],
        "name": data["name"],
        "summary": data["summary"],
        "trigger": _trigger(data["factory"]),
        "needs": list(data["needs"]),
        "read_only": _read_only(data["factory"]),
        "tags": list(data["tags"]),
    }


def catalog(root=None):
    """One row per template that loads, in file-name order, with its description and the questions it asks."""
    found = []
    for template_id in _ids(_root(root)):
        try:
            data = load_template(template_id, root)
        except ValueError:
            continue
        questions = [_public_question(q, q["default"]) for q in _questions(data)]
        found.append(_row(data) | {"description": data["description"], "questions": questions})
    return found


def _public_question(question, default):
    row = {k: question[k] for k in ("id", "label", "kind", "help")}
    row |= {"default": default, "required": question.get("required", False)}
    for key in ("choices", "min", "max", "from_scan"):
        if key in question:
            row[key] = question[key]
    return row


def _scan_default(question, found):
    if question.get("from_scan") and found is not None:
        commands = found["test_commands" if question["from_scan"] == "test" else "lint_commands"]
        if commands:
            return list(commands[0])
    return question["default"]


def template(template_id, project=None, root=None):
    """The template's catalogue row plus its description and questions, with defaults from a project scan."""
    data = load_template(template_id, root)
    found = scan(project) if project is not None else None
    questions = [_public_question(q, _scan_default(q, found)) for q in _questions(data)]
    return _row(data) | {"description": data["description"], "questions": questions}


def _fail(question, what):
    raise ValueError(f"{question['label']}: {what}")


def _single(question, value, cap):
    if not isinstance(value, str):
        _fail(question, "enter text.")
    value = value.strip()
    if len(value) > cap or not value.isprintable():
        _fail(question, f"enter one line of at most {cap} characters.")
    return value


def _argv(question, value):
    if isinstance(value, str):
        try:
            value = shlex.split(value)
        except ValueError:
            _fail(question, "the command has an unmatched quote.")
    if not isinstance(value, list) or len(value) > 32 or not all(isinstance(a, str) for a in value):
        _fail(question, "enter a command of at most 32 words.")
    if not value:
        return []
    if not all(0 < len(a) <= 200 and a.isprintable() for a in value):
        _fail(question, "each word of the command must be one line of at most 200 characters.")
    if not PROGRAM.fullmatch(value[0]):
        _fail(question, "start the command with a program name such as npm or python, not a path.")
    return list(value)


def _answer(question, value, strict=True):
    """The typed value of one answer; raises ValueError with a sentence that names the question."""
    kind = question["kind"]
    if kind == "bool":
        if type(value) is not bool:
            _fail(question, "choose yes or no.")
        return value
    if kind == "int":
        if isinstance(value, str) and value.strip().isdigit():
            value = int(value.strip())
        low, high = question.get("min", 0), question.get("max", 1000000)
        if type(value) is not int or not low <= value <= high:
            _fail(question, f"enter a whole number from {low} to {high}.")
        return value
    if kind == "argv":
        return _argv(question, value)
    if kind in ("days", "list"):
        if not isinstance(value, list) or len(value) > 50 or not all(isinstance(v, str) for v in value):
            _fail(question, "enter a list of short text entries.")
        items = [_single(question, v, 200) for v in value]
        items = [v for v in items if v]
        if kind == "days":
            items = [v.lower()[:3] for v in items]
            if any(v not in DAYS for v in items):
                _fail(question, "name the days as mon, tue, wed, thu, fri, sat or sun.")
        if any("{{" in v or "}}" in v for v in items):
            _fail(question, "remove the double braces.")
        return items
    if kind == "prompt":
        if not isinstance(value, str) or len(value) > TEXT_CAP["prompt"] or not _printable(value, TEXT_CAP["prompt"], True):
            _fail(question, f"enter text of at most {TEXT_CAP['prompt']} characters.")
        value = value.strip()
    else:
        value = _single(question, value, TEXT_CAP.get(kind, 200))
    if "{{" in value or "}}" in value:
        _fail(question, "remove the double braces.")
    if kind == "choice" and value not in question["choices"]:
        _fail(question, "choose one of " + ", ".join(question["choices"]) + ".")
    if kind == "harness" and value not in HARNESSES and not (value.startswith("@") and not strict):
        _fail(question, "choose one of " + ", ".join(HARNESSES) + ".")
    if kind in PATTERNS and value and not (value.startswith("@") and not strict):
        normal = value.replace("\\", "/").strip("/") if kind in ("folder", "path") else value
        if not PATTERNS[kind].fullmatch(normal) or ".." in normal.split("/"):
            _fail(question, "the value has characters or a form that is not allowed.")
        if kind in ("folder", "path") and normal.split("/")[0] == ".git":
            _fail(question, "choose a place outside the .git folder.")
        return normal
    return value


def _resolve(questions, answers, found):
    """Typed answers for every question, defaults filled in and '@other' defaults copied."""
    values = {}
    for question in questions:
        qid = question["id"]
        if qid in answers:
            raw = answers[qid]
        else:
            raw = _scan_default(question, found)
            if isinstance(raw, str) and raw.startswith("@"):
                continue
        values[qid] = _answer(question, raw)
    for question in questions:
        qid = question["id"]
        if qid not in values:
            values[qid] = values[question["default"][1:]]
        if question.get("required") and values[qid] in ("", []):
            raise ValueError(f"Answer {question['label'].lower()} to use this template.")
    return values


def _embedded(value, question):
    if isinstance(value, bool):
        text = "true" if value else "false"
    else:
        text = str(value)
    wrap = question.get("wrap")
    if wrap:
        return wrap.replace("{value}", text) if text else ""
    return text


def _fill(value, values, questions):
    if isinstance(value, str):
        whole = PLACEHOLDER.fullmatch(value)
        if whole and not questions[whole.group(1)].get("wrap"):
            return copy.deepcopy(values[whole.group(1)])
        return PLACEHOLDER.sub(lambda m: _embedded(values[m.group(1)], questions[m.group(1)]), value)
    if isinstance(value, list):
        return [_fill(item, values, questions) for item in value]
    if isinstance(value, dict):
        return {key: _fill(item, values, questions) for key, item in value.items()}
    return value


def _drop(factory, node_id, bypass):
    """Remove an optional node and join each edge into it to each edge leaving it through bypass."""
    edges = factory["edges"]
    into = [e for e in edges if e["to"] == node_id]
    out = [e for e in edges if e["from"] == node_id and e["from_port"] == bypass]
    kept = [e for e in edges if node_id not in (e["from"], e["to"])]
    seen = {(e["from"], e["from_port"], e["to"]) for e in kept}
    for a, b in itertools.product(into, out):
        if (a["from"], a["from_port"], b["to"]) in seen:
            continue
        seen.add((a["from"], a["from_port"], b["to"]))
        kept.append({"id": f"{a['id']}-{b['id']}", "from": a["from"], "from_port": a["from_port"],
                     "to": b["to"], "to_port": b["to_port"], "loop": bool(a["loop"] or b["loop"])})
    factory["nodes"] = [n for n in factory["nodes"] if n["id"] != node_id]
    factory["edges"] = kept


def _effect(node):
    kind = node.get("type")
    if kind in ("apply", "output.note"):
        return "write-project"
    if kind == "output.message":
        return "external"
    if kind == "agent" and (node.get("config") or {}).get("access") == "write":
        return "write-worktree"
    return "none" if kind in TRIGGERS or kind == "gate.approval" else "read"


def _reach(start, edges, blocked=frozenset()):
    seen, todo = {start}, [start]
    while todo:
        here = todo.pop()
        for edge in edges:
            if edge["from"] == here and edge["to"] not in seen and edge["to"] not in blocked:
                seen.add(edge["to"])
                todo.append(edge["to"])
    return seen


def _acyclic(nodes, edges):
    forward = [e for e in edges if not e.get("loop")]
    marks = {}

    def visit(node):
        marks[node] = 1
        for edge in forward:
            if edge["from"] == node:
                mark = marks.get(edge["to"])
                if mark == 1 or (mark is None and not visit(edge["to"])):
                    return False
        marks[node] = 2
        return True

    return all(marks.get(n) == 2 or visit(n) for n in nodes)


def check(defn):
    """Graph-rule errors (one trigger, ports, gates before writes, quarantine before write agents, loops)."""
    errors = []

    def error(code, message, node=None):
        errors.append({"level": "error", "node": node, "code": code, "message": message})

    nodes = {n.get("id"): n for n in defn.get("nodes", []) if isinstance(n, dict)}
    edges = [e for e in defn.get("edges", []) if isinstance(e, dict)]
    if len(nodes) != len(defn.get("nodes", [])):
        error("duplicate-id", "Two nodes share an id.")
    triggers = [n for n in nodes.values() if n.get("type") in TRIGGERS]
    if len(triggers) != 1:
        error("trigger-count", "A factory needs exactly one trigger.")
        return errors
    start = triggers[0]["id"]
    for edge in edges:
        source, target = nodes.get(edge.get("from")), nodes.get(edge.get("to"))
        if source is None or target is None:
            error("edge-node", "An edge points at a node that does not exist.")
        elif edge.get("from_port") not in OUT_PORTS.get(source.get("type"), ()):
            error("edge-port", "An edge leaves a port its node does not have.", source["id"])
        elif target.get("type") in TRIGGERS or edge.get("to_port") != "in":
            error("edge-port", "An edge must end at the in port of a step.", target["id"])
    if errors:
        return errors
    reached = _reach(start, edges)
    for node_id in nodes:
        if node_id not in reached:
            error("unreachable", "This step cannot be reached from the trigger.", node_id)
    if not _acyclic(list(nodes), edges):
        error("cycle", "A cycle must go through an edge marked as a loop.")
    for node_id, node in nodes.items():
        if node.get("type") == "command":
            argv = (node.get("config") or {}).get("argv")
            if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
                error("command-argv", "A command step needs a program and its arguments as a list.", node_id)
    states = {(start, 0)}
    todo = [(start, 0)]
    while todo:
        here, level = todo.pop()
        kind = nodes[here]["type"]
        for edge in edges:
            if edge["from"] != here:
                continue
            nxt = level
            if kind == "gate.security" and edge["from_port"] == "pass":
                nxt = max(level, 1)
            elif kind == "gate.approval" and edge["from_port"] == "approved" and level >= 1:
                nxt = 2
            if (edge["to"], nxt) not in states:
                states.add((edge["to"], nxt))
                todo.append((edge["to"], nxt))
    for node_id, level in sorted(states, key=str):
        if _effect(nodes[node_id]) in ("write-project", "external") and level < 2:
            error("gate-missing", "A step that writes to the project or sends a message must come after a "
                  "passed security gate and then an approval.", node_id)
    if triggers[0]["type"] in UNTRUSTED:
        shielded = {n for n, node in nodes.items() if node.get("type") == "quarantine"}
        for node_id in _reach(start, edges, blocked=shielded):
            if _effect(nodes[node_id]) == "write-worktree":
                error("taint", "An agent that can write must not see untrusted trigger content before a "
                      "quarantine step.", node_id)
    unique = {}
    for entry in errors:
        unique.setdefault((entry["code"], entry["node"]), entry)
    return list(unique.values())


def _validate(defn):
    errors = [e for e in check(defn) if e["level"] == "error"]
    try:
        import factory_model
    except ImportError:
        factory_model = None
    if factory_model is not None and hasattr(factory_model, "validate"):
        errors += [e for e in factory_model.validate(copy.deepcopy(defn)) if e.get("level") == "error"]
    return errors


def render(template_id, answers=None, project=None, root=None):
    """A factory@1 definition from a template and the wizard's answers; it passes the graph rules."""
    data = load_template(template_id, root)
    answers = {} if answers is None else answers
    if not isinstance(answers, dict):
        raise ValueError("Send the template answers as an object.")
    questions = _questions(data)
    by_id = {q["id"]: q for q in questions}
    unknown = sorted(set(answers) - set(by_id) - {"id", "name"})
    if unknown:
        raise ValueError(f"This template has no question named {str(unknown[0])[:40]}.")
    found = scan(project) if project is not None else None
    values = _resolve(questions, answers, found)
    factory = _fill(data["factory"], values, by_id)
    for rule in data["optional"]:
        if values[rule["when"]] in ("", [], None, False):
            _drop(factory, rule["node"], rule["bypass"])
    ident = answers.get("id", data["id"])
    if not isinstance(ident, str) or not FACTORY_ID.fullmatch(ident) or len(ident) > 48:
        raise ValueError("Use a factory id of lower-case letters, digits and single dashes, at most 48 characters.")
    name = answers.get("name", data["name"])
    if not isinstance(name, str) or not name.strip() or len(name) > 80 or not name.isprintable():
        raise ValueError("Give the factory a name of at most 80 characters.")
    factory |= {"id": ident, "name": name.strip(), "enabled": False}
    left = [m.group(0) for text in _walk(factory) for m in PLACEHOLDER.finditer(text)]
    if left:
        raise ValueError(f"The template {template_id} left {left[0]} unfilled; report this template.")
    errors = _validate(factory)
    if errors:
        raise ValueError(f"The template {template_id} does not form a valid factory: {errors[0]['message']}")
    return factory


def _manager(root):
    for name, locks in LOCKS:
        if any((root / lock).exists() for lock in locks):
            return name
    return "npm"


def _scan_files(root):
    """Relative paths of the files in the folder down to SCAN_DEPTH levels, without following links."""
    files, seen, level = [], 0, [(root, "")]
    for depth in range(SCAN_DEPTH + 1):
        deeper = []
        for folder, prefix in level:
            if seen >= SCAN_CAP:
                return files, True
            try:
                with os.scandir(folder) as listing:
                    entries = list(itertools.islice(listing, SCAN_CAP - seen + 1))
            except OSError:
                continue
            seen += len(entries)
            for entry in sorted(entries, key=lambda entry: entry.name):
                try:
                    if entry.is_symlink() or entry.is_junction():
                        continue
                    if entry.is_file(follow_symlinks=False):
                        files.append(prefix + entry.name)
                    elif (depth < SCAN_DEPTH and entry.is_dir(follow_symlinks=False) and entry.name not in SKIP_DIRS
                          and (not entry.name.startswith(".") or entry.name in DOT_DIRS)):
                        deeper.append((Path(entry.path), f"{prefix}{entry.name}/"))
                except OSError:
                    continue
        level = deeper
    return files, seen >= SCAN_CAP


def _json_file(path):
    text = _text(path)
    try:
        data = json.loads(text) if text is not None else None
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _toml_file(path):
    text = _text(path)
    try:
        return tomllib.loads(text) if text is not None else None
    except (tomllib.TOMLDecodeError, ValueError, RecursionError):
        return None


def _section(path, header):
    text = _text(path)
    return text is not None and header in text


def _make_target(root, name, target):
    for file in name:
        text = _text(root / file)
        if text is not None and re.search(rf"^{target}\s*:", text, re.M):
            return True
    return False


def _dig(data, *keys):
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def _mentions(data, word):
    return any(word in text.lower() for text in _walk(data)) if data is not None else False


def _python(root, top, files, pyproject, add_test, add_lint):
    runner = ["uv", "run"] if "uv.lock" in top else ["poetry", "run"] if "poetry.lock" in top else []
    pytest = (
        _dig(pyproject, "tool", "pytest") is not None
        or "pytest.ini" in top
        or "conftest.py" in top
        or "tests/conftest.py" in files
        or _section(root / "tox.ini", "[pytest]")
        or _section(root / "setup.cfg", "[tool:pytest]")
        or _mentions(_dig(pyproject, "project", "optional-dependencies"), "pytest")
        or _mentions(_dig(pyproject, "dependency-groups"), "pytest")
        or _mentions(_dig(pyproject, "tool", "poetry"), "pytest")
        or "pytest" in (_text(root / "requirements-dev.txt") or "").lower()
    )
    if pytest:
        add_test(runner + ["pytest"] if runner else ["python", "-m", "pytest"])
    elif any(re.fullmatch(r"tests/test_[^/]+\.py", f) for f in files):
        add_test(runner + ["python", "-m", "unittest", "discover", "-s", "tests"])
    elif any(re.fullmatch(r"test_[^/]+\.py", f) for f in files):
        add_test(runner + ["python", "-m", "unittest"])
    if _dig(pyproject, "tool", "ruff") is not None or "ruff.toml" in top or ".ruff.toml" in top:
        add_lint(runner + ["ruff", "check", "."])
    if ".flake8" in top or _section(root / "setup.cfg", "[flake8]") or _section(root / "tox.ini", "[flake8]"):
        add_lint(runner + ["flake8"])
    if _dig(pyproject, "tool", "mypy") is not None or "mypy.ini" in top:
        add_lint(runner + ["mypy", "."])
    if _dig(pyproject, "tool", "pyright") is not None or "pyrightconfig.json" in top:
        add_lint(runner + ["pyright"])


def _node(root, package, add_test, add_lint):
    scripts = package.get("scripts") if isinstance(package.get("scripts"), dict) else {}
    manager = _manager(root)

    def run(name):
        return [manager, "run", name]

    test = scripts.get("test")
    if isinstance(test, str) and test.strip() and NO_TEST_SCRIPT not in test:
        add_test(run("test") if manager == "bun" else [manager, "test"])
    for name in ("lint", "typecheck", "type-check", "check-types"):
        if isinstance(scripts.get(name), str):
            add_lint(run(name))


def _commands(root, top, files):
    tests, lints = [], []

    def add(bucket):
        return lambda argv: bucket.append(argv) if argv not in bucket else None

    add_test, add_lint = add(tests), add(lints)
    pyproject = _toml_file(root / "pyproject.toml") if "pyproject.toml" in top else None
    if top & {"pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "Pipfile"} or any(
        f.endswith(".py") for f in files
    ):
        _python(root, top, files, pyproject, add_test, add_lint)
    package = _json_file(root / "package.json") if "package.json" in top else None
    if package is not None:
        _node(root, package, add_test, add_lint)
    if "Cargo.toml" in top:
        add_test(["cargo", "test"])
        add_lint(["cargo", "clippy"])
    if "go.mod" in top:
        add_test(["go", "test", "./..."])
        add_lint(["go", "vet", "./..."])
    if top & {".golangci.yml", ".golangci.yaml"}:
        add_lint(["golangci-lint", "run"])
    if "pom.xml" in top:
        add_test(["mvn", "-q", "test"])
    if top & {"build.gradle", "build.gradle.kts"}:
        add_test(["gradle", "test"])
    if "mix.exs" in top:
        add_test(["mix", "test"])
    if "Gemfile" in top:
        if any(f.startswith("spec/") for f in files):
            add_test(["bundle", "exec", "rspec"])
        elif "Rakefile" in top:
            add_test(["bundle", "exec", "rake", "test"])
    composer = _json_file(root / "composer.json") if "composer.json" in top else None
    if composer is not None:
        scripts = composer.get("scripts") if isinstance(composer.get("scripts"), dict) else {}
        if "test" in scripts:
            add_test(["composer", "test"])
        elif top & {"phpunit.xml", "phpunit.xml.dist"}:
            add_test(["composer", "exec", "phpunit"])
    if "pubspec.yaml" in top:
        add_test(["flutter", "test"] if "flutter" in (_text(root / "pubspec.yaml") or "") else ["dart", "test"])
    if "Package.swift" in top:
        add_test(["swift", "test"])
    if any(f.endswith((".sln", ".csproj")) and "/" not in f for f in top):
        add_test(["dotnet", "test"])
    deno = next((_json_file(root / name) for name in ("deno.json", "deno.jsonc") if name in top), None)
    if deno is not None:
        add_test(["deno", "task", "test"] if isinstance(_dig(deno, "tasks", "test"), str) else ["deno", "test"])
    makefiles = [name for name in ("Makefile", "makefile", "GNUmakefile") if name in top]
    if _make_target(root, makefiles, "test"):
        add_test(["make", "test"])
    if _make_target(root, makefiles, "lint"):
        add_lint(["make", "lint"])
    justfiles = [name for name in ("justfile", "Justfile", ".justfile") if name in top]
    if _make_target(root, justfiles, "test"):
        add_test(["just", "test"])
    return tests[:6], lints[:6]


def _languages(top, files):
    strong = []
    for name, language in MANIFESTS.items():
        if name in top and language not in strong:
            strong.append(language)
    if any(name.endswith((".csproj", ".sln")) for name in top) and "C#" not in strong:
        strong.append("C#")
    counts = {}
    for rel in files:
        language = EXTENSIONS.get(os.path.splitext(rel)[1].lower())
        if language:
            counts[language] = counts.get(language, 0) + 1
    extra = sorted(
        (lang for lang, n in counts.items() if lang not in strong and n >= 3), key=lambda lang: (-counts[lang], lang)
    )
    return (strong + extra)[:8]


def _git_root(root):
    for folder in [root, *root.parents][:12]:
        if os.path.lexists(folder / ".git"):
            return folder
    return None


def _instructions(root):
    found = []
    for rel in INSTRUCTION_FILES:
        path = root.joinpath(*rel.split("/"))
        try:
            mode = os.lstat(path).st_mode
        except OSError:
            continue
        if stat.S_ISREG(mode) or (rel == ".cursor/rules" and stat.S_ISDIR(mode)):
            found.append(rel)
    return found


def _factories_present(root):
    folder = root.joinpath(*FACTORIES_DIR.split("/"))
    try:
        with os.scandir(folder) as listing:
            return any(entry.name.endswith(".json") for entry in listing)
    except OSError:
        return False


def _origin(root):
    import factory_triggers

    return factory_triggers.origin_repo(root)


def _suggest(facts):
    git, tests, repo = facts["git"], facts["tests"], facts["repo"]
    order = []
    if git and tests:
        order.append("failing-test-fixer")
    if git and repo and tests:
        order += ["issue-to-change", "bug-to-repro"]
    if git:
        order.append("review-new-commits")
    if git and facts["docs"]:
        order.append("docs-drift-check")
    if git and tests:
        order += ["test-coverage-raiser", "refactor-loop"]
    if git and tests and facts["manifests"]:
        order.append("dependency-update")
    if git and facts["changelog"]:
        order.append("release-notes")
    order.append("security-sweep")
    if facts["factories"]:
        order.append("retrospective")
    if not git:
        order += ["research-digest", "dropped-file-processor"]
    known = {row["id"] for row in catalog()}
    return [name for name in dict.fromkeys(order) if name in known][:6]


def scan(project):
    """What a factory wizard needs to know about a folder: git, languages, commands, instruction files, rules."""
    root = paths.canonical(project)
    files, truncated = _scan_files(root)
    top = {f for f in files if "/" not in f}
    tests, lints = _commands(root, top, files)
    git_root = _git_root(root)
    repo = _origin(git_root) if git_root is not None else ""
    has_rules = (root / ".agent-workbench" / "factory-security.md").is_file()
    notes = []
    if git_root is None:
        notes.append("This folder is not a git repository, so only factories that read the project are offered; "
                     "run git init to use the ones that change code.")
    elif git_root != root:
        notes.append(f"The git repository starts at the parent folder {git_root.name}; factory changes are "
                     "made in a worktree of that repository.")
    if git_root is not None and not tests:
        notes.append("No test command was found; enter one in the wizard so changes are checked before review.")
    if (root / ".venv").is_dir() or (root / "venv").is_dir():
        notes.append("Factory steps run in a separate worktree without the project's virtual environment; "
                     "use a test command that works from a fresh checkout, for example through uv run.")
    if (root / "SECURITY.md").is_file() and not has_rules:
        notes.append("SECURITY.md exists; a factory can use it as its security rules file.")
    if not has_rules:
        notes.append(f"The wizard creates {DEFAULT_RULES} with the default security rules.")
    if truncated:
        notes.append(f"The folder holds more than {SCAN_CAP} entries; only the first ones were scanned.")
    facts = {
        "git": git_root is not None,
        "tests": bool(tests),
        "repo": repo,
        "docs": "README.md" in top or any(f.startswith("docs/") for f in files),
        "manifests": bool(top & {"package.json", "pyproject.toml", "requirements.txt", "Cargo.toml", "go.mod",
                                 "Gemfile", "composer.json", "pom.xml"}),
        "changelog": bool(top & {"CHANGELOG.md", "CHANGES.md", "HISTORY.md"}),
        "factories": _factories_present(root),
    }
    return {
        "git": facts["git"],
        "languages": _languages(top, files),
        "test_commands": tests,
        "lint_commands": lints,
        "instruction_files": _instructions(root),
        "has_rules": has_rules,
        "suggested": _suggest(facts),
        "notes": notes,
        "github_repo": repo,
    }
