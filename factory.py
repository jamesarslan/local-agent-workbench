"""Bridge actions of the Factory page: definitions, templates, the setup wizard, runs and the watcher."""

from contextlib import contextmanager
import copy
from datetime import datetime, timezone
import difflib
import hashlib
import importlib
import inspect
import json
from pathlib import Path
import re
import secrets
import time
import traceback

from filelock import FileLock, Timeout

import factory_model as model
import paths
import runtime

ACTIONS = (
    "factory-catalog",
    "factory-list",
    "factory-get",
    "factory-save",
    "factory-delete",
    "factory-validate",
    "factory-templates",
    "factory-template-render",
    "factory-scan",
    "factory-setup-plan",
    "factory-setup-apply",
    "factory-run-start",
    "factory-run-read",
    "factory-run-list",
    "factory-run-get",
    "factory-run-decide",
    "factory-run-resume",
    "factory-run-cancel",
    "factory-watch-start",
    "factory-watch-stop",
    "factory-watch-status",
    "factory-bench-run",
    "factory-bench-read",
)
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}")
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_PAYLOAD = 64 * 1024
MAX_NOTE = 2000
MAX_WIZARD = 16
MAX_DIFF = 20000
PLAN_TTL = 24 * 3600
MAX_PLANS = 30
MAX_BACKUPS = 50
MAX_TRUSTED = 500
LOCK_WAIT = 10

NO_PROJECT = "Choose a project folder first."
MISSING = "This part of the Factory is not included in this build of Agent Workbench. Update Agent Workbench, then try again."
NO_RENDER = "That template did not produce a factory. Update Agent Workbench, then try again."
EXPIRED = "This plan has expired. Review the setup again, then apply it."
CHANGED = "This folder changed after you reviewed the plan. Review it again, then apply it."
BUSY = "Workbench is still saving from another window. Wait a moment, then try again."
REVIEW = (
    "This factory was not saved with Workbench on this computer, or it changed since; "
    "review its steps, then start it again."
)
NO_RUN = "Choose a run from the list."


def _home():
    folder = Path(runtime.DATA) / "factory"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


@contextmanager
def _locked(name):
    try:
        with FileLock(str(_home() / name), timeout=LOCK_WAIT):
            yield
    except Timeout:
        raise ValueError(BUSY) from None


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _sibling(name):
    """A sibling module imported only when an action needs it, so a broken one cannot stop this one loading."""
    try:
        return importlib.import_module(name)
    except Exception:
        traceback.print_exc()
        raise ValueError(MISSING) from None


def _call(module, name, *args, **kwargs):
    fn = getattr(_sibling(module), name, None)
    if not callable(fn):
        raise ValueError(MISSING)
    return fn(*args, **kwargs)


def _object(value, key):
    return value if isinstance(value, dict) else {key: value}


def _project(p, required=True):
    raw = p.get("project", p.get("workspace"))
    if raw is None or raw == "":
        if required:
            raise ValueError(NO_PROJECT)
        return None
    return paths.canonical(raw)


def _key(root):
    return paths.fold(str(root))


def _trust_file():
    return _home() / "approved.json"


def _trust():
    try:
        data = json.loads(_trust_file().read_text(encoding="utf8"))
    except (OSError, ValueError, RecursionError):
        return {}
    projects = data.get("projects") if isinstance(data, dict) and data.get("version") == 1 else None
    if not isinstance(projects, dict):
        return {}
    return {
        key: {ident: sha for ident, sha in entry.items() if isinstance(sha, str)}
        for key, entry in projects.items()
        if isinstance(entry, dict)
    }


def _places():
    try:
        data = json.loads(_trust_file().read_text(encoding="utf8"))
    except (OSError, ValueError, RecursionError):
        return {}
    places = data.get("places") if isinstance(data, dict) else None
    if not isinstance(places, dict):
        return {}
    return {key: path for key, path in places.items() if isinstance(key, str) and isinstance(path, str)}


def _edit_trust(change, place=None):
    with _locked("approved.lock"):
        projects, places = _trust(), _places()
        change(projects)
        if place is not None:
            places[_key(place)] = str(place)
        while len(projects) > MAX_TRUSTED:
            projects.pop(next(iter(projects)))
        places = {key: path for key, path in places.items() if key in projects}
        runtime.write_json(_trust_file(), {"version": 1, "projects": projects, "places": places})


def approve(project, factory_id, sha):
    """Remember that the factory file holding sha was saved or reviewed with Workbench on this computer."""
    root = paths.canonical(project)
    key = _key(root)

    def change(projects):
        entry = projects.pop(key, {})
        entry[factory_id] = sha
        projects[key] = entry

    _edit_trust(change, root)


def trusted_projects():
    """Folders where a factory was saved, set up or reviewed with Workbench on this computer."""
    trust = _trust()
    return [path for key, path in _places().items() if trust.get(key)]


def _forget(root, factory_id):
    key = _key(root)

    def change(projects):
        entry = projects.get(key)
        if entry is not None:
            entry.pop(factory_id, None)
            if not entry:
                projects.pop(key)

    _edit_trust(change)


def trusted(project, factory_id, sha=None):
    """True when the factory file holds exactly what Workbench last saved, or you reviewed, on this computer."""
    try:
        root = paths.canonical(project)
        sha = model.current_sha(root, factory_id) if sha is None else sha
    except ValueError:
        return False
    return bool(sha) and _trust().get(_key(root), {}).get(factory_id) == sha


def enabled_factories(projects=None):
    """Factories the watcher may start: switched on, valid, not started by hand, and trusted on this computer."""
    if projects is None:
        import project_profiles

        projects = [row["path"] for row in project_profiles.folders() if row.get("exists")]
    found = []
    for project in projects:
        try:
            root = paths.canonical(project)
            rows = model.list_all(root)
        except ValueError:
            continue
        for row in rows:
            if (
                row["enabled"]
                and row["valid"]
                and row["trigger"] not in ("", "trigger.manual")
                and trusted(root, row["id"], row["sha"])
            ):
                found.append({"project": str(root), "id": row["id"], "sha": row["sha"], "trigger": row["trigger"]})
    return found


def _backup(root, removed):
    folder = _home() / "deleted"
    folder.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    file = folder / f"{stamp}-{removed['id']}-{secrets.token_hex(2)}.json"
    runtime.write_json(
        file,
        {
            "version": 1,
            "project": str(root),
            "id": removed["id"],
            "path": removed["path"],
            "sha": removed["sha"],
            "deleted": _now(),
            "content": removed["content"],
        },
    )
    kept = sorted(folder.glob("*.json"))
    for old in kept[:-MAX_BACKUPS]:
        old.unlink(missing_ok=True)
    return str(file)


def catalog():
    out = {
        "schema": model.SCHEMA,
        "node_types": model.catalog(),
        "untrusted_triggers": list(model.UNTRUSTED_TRIGGERS),
        "effects": list(model.EFFECTS),
        "harness_ids": list(model.HARNESSES),
        "limits": copy.deepcopy(model.LIMIT_FIELDS),
        "security": copy.deepcopy(model.SECURITY_FIELDS),
        "defaults": model.defaults(),
        "quarantine_shapes": copy.deepcopy(model.QUARANTINE_SHAPES),
        "folder": model.FOLDER,
        "rules_file": model.RULES_FILE,
        "reports": model.REPORTS,
        "harnesses": [],
        "harness_error": "",
    }
    try:
        found = _call("factory_harness", "available")
    except ValueError as error:
        out["harness_error"] = str(error)
    except Exception:
        traceback.print_exc()
        out["harness_error"] = "The list of agents could not be read. Run Doctor in Advanced, Setup, then try again."
    else:
        out["harnesses"] = found if isinstance(found, list) else []
    return out


def listing(p):
    root = _project(p)
    rows = model.list_all(root)
    trust = _trust().get(_key(root), {})
    for row in rows:
        row["trusted"] = bool(row["sha"]) and trust.get(row["id"]) == row["sha"]
    return {"project": str(root), "folder": model.FOLDER, "git": model.is_git(root), "factories": rows}


def _webhook_state(root, factory_id):
    try:
        data = json.loads((_home() / "trigger-state.json").read_text(encoding="utf8"))
        state = data["factories"][f"{_key(root)}|{factory_id}"]["state"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return {}
    return state if isinstance(state, dict) else {}


def _webhook(root, defn, reveal=False):
    """Where a sender posts to this factory's webhook trigger and how it signs; the secret only when asked for."""
    node = model.trigger_node(defn)
    if not isinstance(node, dict) or node.get("type") != "trigger.webhook":
        return None
    triggers = _sibling("factory_triggers")
    state = _webhook_state(root, defn["id"])
    info = {k: v for k, v in triggers.webhook_info(state).items() if k != "running"}
    if reveal:
        info["secret"] = triggers.webhook_secret(state)
    return info


def get(p):
    root = _project(p)
    record = model.read(root, p.get("id"))
    return record | {
        "issues": model.validate(record["factory"], project=root),
        "trusted": trusted(root, p.get("id"), record["sha"]),
        "git": model.is_git(root),
        "webhook": _webhook(root, record["factory"], p.get("reveal_secret") is True),
    }


def _sha_arg(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ValueError("Reload the factory, then try again.")
    return value


def save(p):
    root = _project(p)
    defn, sha_before = p.get("factory"), _sha_arg(p.get("sha_before"))
    previous = p.get("previous_id")
    renamed = isinstance(defn, dict) and previous not in (None, "") and previous != defn.get("id")
    try:
        if renamed:
            model.rel_for(previous)
            now = model.current_sha(root, previous)
            if sha_before and now != sha_before:
                raise model.Conflict(
                    "This factory was changed outside the editor after you opened it. Reload it, then make your changes again.",
                    now,
                )
            result = model.save(root, defn, None)
        else:
            result = model.save(root, defn, sha_before)
    except model.Invalid as error:
        return {"saved": False, "reason": "invalid", "message": str(error), "issues": error.issues, "sha": ""}
    except model.Conflict as error:
        return {"saved": False, "reason": "conflict", "message": str(error), "issues": [], "sha": error.sha}
    approve(root, result["factory"]["id"], result["sha"])
    if renamed and model.current_sha(root, previous):
        removed = model.delete(root, previous, sha_before)
        _backup(root, removed)
        _forget(root, previous)
    return {"saved": True, "reason": "", "message": "", "trusted": True} | result


def _forget_webhook(root, removed):
    """Remove the signing secret of a deleted factory's webhook trigger from the vault."""
    try:
        defn = json.loads(removed["content"])
        node = model.trigger_node(defn) if isinstance(defn, dict) else None
        if isinstance(node, dict) and node.get("type") == "trigger.webhook":
            triggers = _sibling("factory_triggers")
            triggers.forget_webhook({"key": triggers.webhook_key(root, removed["id"], node.get("id"))})
    except Exception:
        traceback.print_exc()


def delete(p):
    root = _project(p)
    factory_id = p.get("id")
    removed = model.delete(root, factory_id, _sha_arg(p.get("sha_before")))
    backup = _backup(root, removed)
    _forget(root, factory_id)
    _forget_webhook(root, removed)
    return {"deleted": True, "id": factory_id, "path": removed["path"], "backup": backup}


def check(p):
    defn = p.get("factory")
    issues = model.validate(defn, project=_project(p, required=False))
    try:
        shown = model.normalise(defn) if isinstance(defn, dict) else None
    except RecursionError:
        shown = None
    return {"ok": not model.errors(issues), "issues": issues, "factory": shown}


def _answers(value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("The template answers must be an object.")
    return value


def _render(template, answers, root):
    """A template rendered by factory_templates, told about the folder when its render accepts one."""
    fn = getattr(_sibling("factory_templates"), "render", None)
    if not callable(fn):
        raise ValueError(MISSING)
    try:
        named = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        named = {}
    extra = {"project": str(root)} if root is not None and "project" in named else {}
    defn = fn(template, _answers(answers), **extra)
    if not isinstance(defn, dict):
        raise ValueError(NO_RENDER)
    return dict(defn)


def render(p):
    root = _project(p, required=False)
    defn = model.normalise(_render(p.get("template"), p.get("answers"), root))
    out = {"factory": defn, "issues": model.validate(defn, project=root), "exists": False, "suggested_id": ""}
    ident = defn.get("id")
    if root is not None and isinstance(ident, str) and model.ID.fullmatch(ident) and len(ident) <= model.MAX_ID:
        taken = {row["id"] for row in model.list_all(root)}
        if ident in taken:
            out |= {"exists": True, "suggested_id": model.new_id(ident, taken)}
    return out


def _diff(old, new, path):
    lines = difflib.unified_diff(old.splitlines(), new.splitlines(), path, path, lineterm="")
    text = "\n".join(lines)
    return text if len(text) <= MAX_DIFF else text[:MAX_DIFF] + "\n... diff shortened"


def _rules_text():
    text = getattr(_sibling("factory_gates"), "DEFAULT_RULES_TEXT", None)
    if not isinstance(text, str) or not text.strip():
        raise ValueError(MISSING)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text if text.endswith("\n") else text + "\n"


def _wanted(root, p):
    asked, given = p.get("templates") or [], p.get("factories") or []
    if not isinstance(asked, list) or not isinstance(given, list) or len(asked) + len(given) > MAX_WIZARD:
        raise ValueError(f"Choose at most {MAX_WIZARD} factories for one setup.")
    found = []
    for row in asked:
        if not isinstance(row, dict) or not isinstance(row.get("template"), str):
            raise ValueError("Choose each template from the list.")
        defn = _render(row["template"], row.get("answers"), root)
        for key in ("id", "name", "enabled"):
            if key in row:
                defn[key] = row[key]
        found.append(model.normalise(defn))
    for defn in given:
        if not isinstance(defn, dict):
            raise ValueError("Each factory to set up must be an object.")
        found.append(model.normalise(defn))
    taken = set()
    for defn in found:
        ident = defn.get("id")
        if isinstance(ident, str):
            if ident in taken:
                defn["id"] = ident = model.new_id(ident, taken)
            taken.add(ident)
    return found


def _rules_named(defn):
    named = set()
    security = defn.get("security")
    if isinstance(security, dict) and isinstance(security.get("rules_file"), str):
        named.add(security["rules_file"])
    for node in defn.get("nodes") if isinstance(defn.get("nodes"), list) else []:
        config = node.get("config") if isinstance(node, dict) else None
        if isinstance(config, dict) and node.get("type") == "gate.security" and isinstance(config.get("rules_file"), str):
            named.add(config["rules_file"])
    return {rel for rel in named if rel}


def _factory_entry(root, defn, planned):
    ident = defn.get("id") if isinstance(defn.get("id"), str) else ""
    try:
        rel = model.rel_for(ident)
    except ValueError:
        rel = ""
    name = defn.get("name") if isinstance(defn.get("name"), str) else ident
    return {
        "path": rel,
        "kind": "factory",
        "factory_id": ident,
        "name": name,
        "content": model.dump(defn),
        "issues": model.validate(defn, project=root, planned=planned),
    }


def _entries(root, p):
    defns = _wanted(root, p)
    named = set().union(*(_rules_named(d) for d in defns)) if defns else set()
    rules = p.get("rules", True) is not False or model.RULES_FILE in named
    if not defns and not rules:
        raise ValueError("Choose at least one factory to set up.")
    planned = {model.RULES_FILE} if rules else set()
    entries = []
    if rules:
        entries.append(
            {
                "path": model.RULES_FILE,
                "kind": "rules",
                "factory_id": "",
                "name": "Security rules",
                "content": _rules_text(),
                "issues": [],
            }
        )
    entries += [_factory_entry(root, defn, planned) for defn in defns]
    return entries


def _item(entry):
    return {
        "path": entry["path"],
        "kind": entry["kind"],
        "factory_id": entry["factory_id"],
        "name": entry["name"],
        "action": "skip",
        "reason": "",
        "diff": "",
        "content": entry["content"],
        "sha_before": "",
        "sha_after": model.sha_text(entry["content"]),
        "issues": entry["issues"],
    }


def _plan_items(root, entries, overwrite):
    items = []
    for entry in entries:
        item = _item(entry)
        bad = model.errors(entry["issues"])
        if bad or not entry["path"]:
            reason = bad[0]["message"] if bad else model.BAD_ID
            items.append(item | {"reason": "This factory cannot be saved: " + reason})
            continue
        path = entry["path"]
        try:
            sha = model.file_sha(root, path)
            state, old = model.existing(root, path)
        except ValueError as error:
            items.append(item | {"reason": str(error)})
            continue
        item["sha_before"] = sha
        if state == "opaque":
            items.append(item | {"reason": f"{path} is not a text file Workbench can compare. Your file is kept."})
        elif state == "missing":
            items.append(item | {"action": "create"})
        elif old == entry["content"]:
            items.append(item | {"reason": "Already up to date."})
        elif path in overwrite:
            items.append(item | {"action": "update", "diff": _diff(old, entry["content"], path)})
        else:
            kept = "Your rules file is kept." if entry["kind"] == "rules" else "A factory with this id already exists. Your file is kept."
            items.append(item | {"reason": kept, "diff": _diff(old, entry["content"], path)})
    return items


def _plan_id(root, items):
    rows = [[i["path"], i["action"], i["sha_before"], i["sha_after"]] for i in items]
    return hashlib.sha256(json.dumps([_key(root), rows]).encode("utf8")).hexdigest()


def _plans():
    folder = _home() / "plans"
    folder.mkdir(exist_ok=True)
    return folder


def _prune_plans(folder):
    now, found = time.time(), []
    for file in folder.glob("*.json"):
        try:
            found.append((file.stat().st_mtime, file))
        except OSError:
            continue
    found.sort()
    for index, (when, file) in enumerate(found):
        if now - when > PLAN_TTL or index < len(found) - MAX_PLANS + 1:
            file.unlink(missing_ok=True)


def _stored_plan(plan_id):
    if not isinstance(plan_id, str) or not DIGEST.fullmatch(plan_id):
        raise ValueError(EXPIRED)
    try:
        data = json.loads((_plans() / f"{plan_id}.json").read_text(encoding="utf8"))
    except (OSError, ValueError, RecursionError):
        raise ValueError(EXPIRED) from None
    if (
        not isinstance(data, dict)
        or data.get("id") != plan_id
        or not isinstance(data.get("entries"), list)
        or not isinstance(data.get("created"), (int, float))
        or time.time() - data["created"] > PLAN_TTL
    ):
        raise ValueError(EXPIRED)
    return data


def _overwrite(value):
    return [path for path in value if isinstance(path, str)] if isinstance(value, list) else []


def setup_plan(p):
    root = _project(p)
    entries = _entries(root, p)
    overwrite = _overwrite(p.get("overwrite"))
    items = _plan_items(root, entries, overwrite)
    plan_id = _plan_id(root, items)
    folder = _plans()
    _prune_plans(folder)
    runtime.write_json(
        folder / f"{plan_id}.json",
        {
            "version": 1,
            "id": plan_id,
            "project": _key(root),
            "created": time.time(),
            "entries": entries,
            "overwrite": overwrite,
        },
    )
    warnings = []
    for entry in entries:
        for issue in entry["issues"]:
            if issue["level"] == "warning" and issue["code"] == "rules-missing":
                warnings.append(f"{entry['name']}: {issue['message']}")
    return {
        "id": plan_id,
        "project": str(root),
        "git": model.is_git(root),
        "items": items,
        "warnings": list(dict.fromkeys(warnings)),
    }


def _recheck(root, entries):
    """The stored entries with every factory parsed and validated again against the folder as it is now."""
    planned = {e["path"] for e in entries if isinstance(e, dict) and e.get("kind") == "rules"}
    fresh = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("content"), str) or not isinstance(entry.get("path"), str):
            raise ValueError(EXPIRED)
        if entry.get("kind") == "factory":
            try:
                defn = json.loads(entry["content"])
            except (ValueError, RecursionError):
                raise ValueError(EXPIRED) from None
            fresh.append(entry | {"issues": model.validate(defn, project=root, planned=planned)})
        elif entry.get("kind") == "rules" and entry["path"] == model.RULES_FILE:
            fresh.append(entry | {"issues": []})
        else:
            raise ValueError(EXPIRED)
    return fresh


def setup_apply(p):
    root = _project(p)
    plan_id = p.get("plan_id", p.get("plan"))
    stored = _stored_plan(plan_id)
    if stored.get("project") != _key(root):
        raise ValueError(CHANGED)
    items = _plan_items(root, _recheck(root, stored["entries"]), _overwrite(stored.get("overwrite")))
    if _plan_id(root, items) != plan_id:
        raise ValueError(CHANGED)
    confirmed = p.get("confirmed", [])
    chosen = {path for path in confirmed if isinstance(path, str)} if isinstance(confirmed, list) else set()
    written, skipped, failed, factories = [], [], [], []
    for item in items:
        if item["action"] == "skip":
            continue
        path = item["path"]
        if path not in chosen:
            skipped.append({"path": path, "reason": "Not selected."})
            continue
        try:
            sha = model.write_file(root, path, item["content"], item["sha_before"])
        except model.Conflict as error:
            skipped.append({"path": path, "reason": str(error)})
            continue
        except ValueError as error:
            failed.append({"path": path, "reason": str(error)})
            continue
        written.append(path)
        if item["kind"] == "factory":
            approve(root, item["factory_id"], sha)
            factories.append(item["factory_id"])
    (_plans() / f"{plan_id}.json").unlink(missing_ok=True)
    return {"written": written, "skipped": skipped, "failed": failed, "factories": factories}


def _payload(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("The run input must be an object.")
    try:
        size = len(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError, RecursionError):
        raise ValueError("The run input holds values that are not plain JSON.") from None
    if size > MAX_PAYLOAD:
        raise ValueError("The run input is larger than 64 KiB; shorten it, then start again.")
    return value


def run_start(p):
    root = _project(p)
    factory_id = p.get("id")
    record = model.read(root, factory_id)
    bad = model.errors(model.validate(record["factory"], project=root))
    if bad:
        raise ValueError(bad[0]["message"])
    if not trusted(root, factory_id, record["sha"]):
        if p.get("confirm_sha") != record["sha"]:
            return {
                "started": False,
                "needs_review": True,
                "message": REVIEW,
                "sha": record["sha"],
                "factory": record["factory"],
                "run_id": "",
            }
        approve(root, factory_id, record["sha"])
    payload = _payload(p.get("payload"))
    trigger = model.trigger_node(record["factory"])
    if trigger["type"] == "trigger.manual" and trigger["config"].get("input_required"):
        text = (payload or {}).get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Enter the text this factory asks for, then start it again.")
    run_id = _call(
        "factory_engine", "start_run", str(root), factory_id, payload, keep=p.get("keep") is True, expect_sha=record["sha"]
    )
    return {"started": True, "needs_review": False, "message": "", "sha": record["sha"], "run_id": run_id}


def _run_id(p):
    value = p.get("run_id")
    if not isinstance(value, str) or not RUN_ID.fullmatch(value):
        raise ValueError(NO_RUN)
    return value


def _whole(p, key, default, least, most):
    value = p.get(key, default)
    if type(value) is not int or not least <= value <= most:
        raise ValueError(f"Ask for a {key} from {least} to {most}.")
    return value


def _bench_run(row):
    """True for a run in one of the benchmark's own fixture folders, which the run list leaves out."""
    project = row.get("project") if isinstance(row, dict) else None
    return isinstance(project, str) and bool(project) and Path(project).is_relative_to(_home() / "bench")


def decide(p):
    run_id = _run_id(p)
    digest = p.get("digest")
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ValueError("Reload the run, then decide again.")
    decision = p.get("decision")
    if decision not in ("approve", "reject"):
        raise ValueError("Choose approve or reject.")
    note = p.get("note", "")
    if not isinstance(note, str) or len(note) > MAX_NOTE or not all(c.isprintable() or c in "\n\t" for c in note):
        raise ValueError(f"Shorten the note to at most {MAX_NOTE} characters of plain text.")
    return _object(_call("factory_engine", "decide", run_id, digest, decision, note), "result")


def bench_run(p, progress=None, cancel=None):
    options = p.get("options", {})
    if not isinstance(options, dict):
        raise ValueError("The benchmark options must be an object.")
    return _object(_call("factory_bench", "run", options, progress=progress, cancel=cancel), "result")


def dispatch(action, p, progress=None, cancel=None):
    p = p if isinstance(p, dict) else {}
    if action == "factory-catalog":
        return catalog()
    if action == "factory-list":
        return listing(p)
    if action == "factory-get":
        return get(p)
    if action == "factory-save":
        return save(p)
    if action == "factory-delete":
        return delete(p)
    if action == "factory-validate":
        return check(p)
    if action == "factory-templates":
        return {"templates": _call("factory_templates", "catalog")}
    if action == "factory-template-render":
        return render(p)
    if action == "factory-scan":
        return _object(_call("factory_templates", "scan", str(_project(p))), "scan")
    if action == "factory-setup-plan":
        return setup_plan(p)
    if action == "factory-setup-apply":
        return setup_apply(p)
    if action == "factory-run-start":
        return run_start(p)
    if action == "factory-run-read":
        return _object(
            _call(
                "factory_engine",
                "read_events",
                _run_id(p),
                _whole(p, "offset", 0, 0, 1 << 40),
                _whole(p, "limit", 500, 1, 2000),
            ),
            "events",
        )
    if action == "factory-run-list":
        root = _project(p, required=False)
        found = _call(
            "factory_engine", "list_runs", str(root) if root else None, _whole(p, "limit", 50, 1, 500)
        )
        if root is None and isinstance(found, list):
            found = [row for row in found if not _bench_run(row)]
        return {"runs": found} if isinstance(found, list) else _object(found, "runs")
    if action == "factory-run-get":
        return _object(_call("factory_engine", "get_run", _run_id(p)), "run")
    if action == "factory-run-decide":
        return decide(p)
    if action == "factory-run-resume":
        return _object(_call("factory_engine", "resume", _run_id(p)), "run")
    if action == "factory-run-cancel":
        return _object(_call("factory_engine", "cancel", _run_id(p)), "result")
    if action == "factory-watch-start":
        return _object(_call("factory_engine", "watch_start"), "result")
    if action == "factory-watch-stop":
        return _object(_call("factory_engine", "watch_stop"), "result")
    if action == "factory-watch-status":
        return _object(_call("factory_engine", "watch_status"), "status")
    if action == "factory-bench-run":
        return bench_run(p, progress, cancel)
    if action == "factory-bench-read":
        return _object(_call("factory_bench", "latest"), "result")
    raise ValueError("Unknown factory action.")
