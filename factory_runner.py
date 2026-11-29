"""Runs one factory run in its own process, and the watcher that polls enabled factory triggers while it is switched on."""

import hashlib
import json
import sys
import time
import traceback

import factory_engine as engine
import paths
from runtime import load, write_json

INTERVAL = 5.0
SEEN = 500
PENDING = 20
SUMMARY = 200


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) == 2 and args[0] == "run":
        try:
            engine.execute(args[1])
        except ValueError as exc:
            sys.stderr.write(f"{exc}\n")
            return 1
        return 0
    if len(args) == 2 and args[0] == "watch":
        return watch(args[1])
    sys.stderr.write("Use: factory_runner.py run <run id>, or factory_runner.py watch <token>\n")
    return 2


def watch(token, interval=INTERVAL, rounds=None):
    """Poll until the user stops the watcher; one pass every interval seconds."""
    if not engine.claim_watcher(token):
        return 1
    count = 0
    try:
        while engine.watcher_wanted(token):
            error = ""
            try:
                report = tick()
            except Exception:
                traceback.print_exc()
                sys.stderr.flush()
                report, error = [], "The watcher hit an internal error; the details are in watch.log."
            engine.watcher_beat(token, report, error)
            count += 1
            if rounds is not None and count >= rounds:
                break
            limit = time.monotonic() + interval
            while time.monotonic() < limit and engine.watcher_wanted(token):
                time.sleep(0.25)
    finally:
        _shutdown()
    return 0


def _shutdown():
    try:
        import factory_triggers

        close = getattr(factory_triggers, "stop_webhooks", None) or getattr(factory_triggers, "shutdown", None)
        if callable(close):
            close()
    except Exception:
        traceback.print_exc()


def _load_state():
    try:
        state = load(engine.TRIGGER_STATE, {})
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict) or state.get("version") != 1 or not isinstance(state.get("factories"), dict):
        state = {"version": 1, "factories": {}}
    return state


def _factories(project):
    """(definition, sha) of each factory here the watcher may start: switched on, valid, automatic and trusted."""
    import factory
    import factory_model

    found = []
    for row in factory.enabled_factories([project]) or []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not isinstance(row.get("sha"), str):
            continue
        try:
            current = factory_model.read(project, row["id"])
        except Exception:
            continue
        defn = current.get("factory") if isinstance(current, dict) else None
        if current.get("sha") == row["sha"] and isinstance(defn, dict) and defn.get("enabled") is True:
            found.append((defn, row["sha"]))
    return found


def _trigger(defn):
    for node in defn.get("nodes") or []:
        if isinstance(node, dict) and str(node.get("type", "")).startswith("trigger."):
            return node
    return None


def _fresh(sig):
    return {"sig": sig, "state": {}, "seen": [], "pending": [], "dropped": 0, "error": "", "last_run": None}


def _queue(entry, events):
    known = set(entry["seen"]) | {item["id"] for item in entry["pending"]}
    for event in events or []:
        if not isinstance(event, dict) or not isinstance(event.get("id"), str) or not event["id"]:
            continue
        ident = event["id"][:200]
        if ident in known:
            continue
        known.add(ident)
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        entry["pending"].append({
            "id": ident,
            "summary": engine._clean(event.get("summary") or "", SUMMARY),
            "payload": payload,
            "untrusted": event.get("untrusted") is not False,
        })
    extra = len(entry["pending"]) - PENDING
    if extra > 0:
        for item in entry["pending"][:extra]:
            entry["seen"].append(item["id"])
        entry["pending"] = entry["pending"][extra:]
        entry["dropped"] += extra


def _start(project, defn, sha, node, entry):
    limit = engine._limits(defn)["max_runs_per_day"]
    while entry["pending"]:
        if engine.active_run(project, defn["id"]):
            return
        item = entry["pending"].pop(0)
        entry["seen"] = (entry["seen"] + [item["id"]])[-SEEN:]
        if engine.runs_today(project, defn["id"]) >= limit:
            entry["dropped"] += 1
            entry["error"] = engine.DAILY.format(limit)
            continue
        trigger = {"type": node.get("type"), "event_id": item["id"], "summary": item["summary"], "untrusted": item["untrusted"]}
        try:
            entry["last_run"] = engine.start_run(
                project, defn["id"], item["payload"], trigger=trigger, detach=True, expect_sha=sha
            )
        except ValueError as exc:
            entry["dropped"] += 1
            entry["error"] = engine._clean(str(exc), 400)


def tick(projects=None):
    """One pass over every enabled factory with an automatic trigger; returns one status row per factory."""
    import factory_triggers

    state = _load_state()
    report = []
    for project in engine.known_projects() if projects is None else projects:
        place = paths.fold(str(project))
        try:
            allowed = _factories(project)
        except Exception as exc:
            report.append({"project": str(project), "factory_id": None, "name": "", "trigger": None, "polled": engine._now(),
                           "pending": 0, "dropped": 0, "last_run": None,
                           "error": engine._sentence(str(exc), "The factories of this folder could not be read.")})
            continue
        for defn, sha in allowed:
            node = _trigger(defn)
            if node is None or node.get("type") == "trigger.manual":
                continue
            key = f"{place}|{defn['id']}"
            watched = {k: node.get(k) for k in ("id", "type", "config")}
            sig = hashlib.sha256(json.dumps(watched, sort_keys=True, default=str).encode("utf8")).hexdigest()
            entry = state["factories"].get(key)
            if not isinstance(entry, dict) or entry.get("sig") != sig:
                kept = entry.get("state") if isinstance(entry, dict) and isinstance(entry.get("state"), dict) else {}
                entry = _fresh(sig)
                entry["state"] = kept
            state["factories"][key] = entry
            try:
                events, after = factory_triggers.poll(node, entry["state"], project=str(project), factory_id=defn["id"])
                entry["state"] = after if isinstance(after, dict) else {}
                entry["error"] = ""
            except Exception as exc:
                events = []
                entry["error"] = engine._sentence(str(exc), "The trigger could not be checked.")
            entry["polled"] = engine._now()
            _queue(entry, events)
            _start(str(project), defn, sha, node, entry)
            report.append({
                "project": str(project),
                "factory_id": defn["id"],
                "name": engine._clean(defn.get("name") or defn["id"], 120),
                "trigger": node.get("type"),
                "polled": entry["polled"],
                "pending": len(entry["pending"]),
                "dropped": entry["dropped"],
                "last_run": entry["last_run"],
                "error": entry["error"],
            })
    engine.BASE.mkdir(parents=True, exist_ok=True)
    write_json(engine.TRIGGER_STATE, state)
    return report


if __name__ == "__main__":
    sys.exit(main())
