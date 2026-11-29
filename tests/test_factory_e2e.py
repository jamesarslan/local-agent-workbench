"""End to end through desktop_bridge.dispatch with the real factory and Plugins modules: wizard, runs, gates, watcher."""

import atexit
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import patch

import psutil

if "WORKBENCH_DATA" not in os.environ:
    os.environ["WORKBENCH_DATA"] = tempfile.mkdtemp(prefix="awb-test-")
    atexit.register(shutil.rmtree, os.environ["WORKBENCH_DATA"], ignore_errors=True)

import desktop_bridge as bridge  # noqa: E402
import factory  # noqa: E402
import factory_bench  # noqa: E402
import factory_engine as engine  # noqa: E402
import factory_gates  # noqa: E402
import factory_runner  # noqa: E402
import integrations  # noqa: E402
import paths  # noqa: E402
import runtime  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TABLE = json.loads((ROOT / "desktop" / "actions.json").read_text(encoding="utf8"))["actions"]
PROGRAM = Path(sys.executable).stem
WRONG = "def add(a, b):\n    return a - b\n"
FIXED = "def add(a, b):\n    return a + b\n"
TESTS = (
    "import unittest\n\nfrom calc import add\n\n\nclass AddTest(unittest.TestCase):\n"
    "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"
)
INTEGRATION_ACTIONS = (
    "integration-catalog", "integration-list", "integration-account-save", "integration-account-delete",
    "integration-toggle", "integration-test", "integration-export", "integration-import-plan",
    "integration-import-apply", "integration-copy",
)
FINISHED = ("succeeded", "failed", "cancelled", "rejected")
ALLOWED = (chr(9), chr(10))
RULE_IDS = [rule["id"] for rule in factory_gates.parse_rules(factory_gates.DEFAULT_RULES_TEXT)]
REVIEW = {"json": {"verdict": "pass", "findings": [], "rules_checked": RULE_IDS}}
VOTE = {"json": {"vote": "approve", "summary": "The fix is right and test_add covers it.", "findings": []}}


def rmtree(path):
    def retry(func, name, _):
        try:
            os.chmod(name, stat.S_IWRITE)
            func(name)
        except OSError:
            pass

    for _ in range(20):
        shutil.rmtree(path, onexc=retry)
        if not Path(path).exists():
            return
        time.sleep(0.25)


def git(cwd, *args):
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf8")
    if proc.returncode:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr}")
    return proc.stdout


def call(action, payload=None, progress=None):
    return bridge.dispatch(action, payload or {}, progress, None)


def node(ident, kind, name, x, **config):
    return {"id": ident, "type": kind, "name": name, "x": x, "y": 160, "config": config}


def line(*idents):
    return [{"id": f"e{i}", "from": a, "to": b} for i, (a, b) in enumerate(zip(idents, idents[1:]), 1)]


def mocked(defn, writes):
    """The rendered template with fixed replies for the built-in test agent in every step that runs one."""
    for item in defn["nodes"]:
        config = item["config"]
        if item["type"] == "agent" and config.get("access") == "write":
            config["mock"] = {"text": "## Fixed\n- add() adds again.", "writes": writes}
        elif item["type"] == "agent":
            config["mock"] = {"text": "## test_add\n- Cause: add() subtracts.\n- Fix: calc.py.\n- Confidence: high"}
        elif item["type"] == "council":
            for member in config["members"]:
                member["mock"] = VOTE
        elif item["type"] == "gate.security" and config.get("reviewer") not in (None, "none"):
            config["mock"] = REVIEW
    return defn


@unittest.skipUnless(shutil.which("git"), "Git is not installed.")
class EndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = paths.canonical(tempfile.mkdtemp(prefix="awb-e2e-"))
        self.addCleanup(rmtree, self.tmp)
        data = self.tmp / "data"
        data.mkdir()
        base = data / "factory"
        empty = self.tmp / "gitconfig"
        empty.write_text("", encoding="utf8")
        targets = [(runtime, "DATA", data), (bridge, "DATA", data), (integrations, "DATA", data)]
        targets += [(factory_bench, "FOLDER", base / "bench"), (factory_bench, "RUNS", base / "runs")]
        for name, value in (
            ("DATA", data), ("BASE", base), ("RUNS", base / "runs"), ("TREES", base / "worktrees"),
            ("HOOKS", base / "no-hooks"), ("WATCH", base / "watch.json"), ("WATCH_STOP", base / "watch.stop"),
            ("TRIGGER_STATE", base / "trigger-state.json"),
        ):
            targets.append((engine, name, value))
        for owner, name, value in targets:
            patcher = patch.object(owner, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        env = patch.dict(os.environ, {
            "WORKBENCH_DATA": str(data),
            "GIT_CONFIG_GLOBAL": str(empty),
            "GIT_CONFIG_NOSYSTEM": "1",
            "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", ""),
        })
        env.start()
        self.addCleanup(env.stop)
        integrations.use_vault(integrations.MemoryVault(limit=2560))
        self.addCleanup(integrations.use_vault, None)
        plans = patch.dict(integrations._PLANS, clear=True)
        plans.start()
        self.addCleanup(plans.stop)
        self.addCleanup(self.wait_for_children)

    def wait_for_children(self):
        try:
            bridge.stop_watcher(wait=5)
        finally:
            for child in list(engine._CHILDREN):
                try:
                    child.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    child.kill()

    def project(self, name="shop"):
        root = self.tmp / name
        for rel, text in {
            "calc.py": WRONG,
            "test_calc.py": TESTS,
            "AGENTS.md": "# Agents\n\nRun the unit tests before you finish.\n",
            "inbox/.keep": "",
        }.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf8", newline="\n")
        git(root, "init", "-q")
        git(root, "config", "user.name", "Factory Test")
        git(root, "config", "user.email", "factory-test")
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "Start")
        return str(paths.canonical(root))

    def fixer(self, root, ident, writes):
        rendered = call("factory-template-render", {
            "project": root,
            "template": "failing-test-fixer",
            "answers": {"harness": "mock", "test_command": [PROGRAM, "-m", "unittest"], "apply_mode": "files"},
        })
        self.assertEqual([i for i in rendered["issues"] if i["level"] == "error"], [])
        defn = mocked(rendered["factory"], writes)
        defn["id"] = ident
        return defn

    def set_up(self, root, factories, templates=()):
        plan = call("factory-setup-plan", {"project": root, "rules": True, "templates": list(templates), "factories": factories})
        chosen = [item["path"] for item in plan["items"] if item["action"] == "create"]
        done = call("factory-setup-apply", {"project": root, "plan_id": plan["id"], "confirmed": chosen})
        self.assertEqual((done["skipped"], done["failed"]), ([], []))
        return plan, done

    def wait(self, run_id, until=FINISHED, seconds=90):
        offset, events, status = 0, [], ""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            got = call("factory-run-read", {"run_id": run_id, "offset": offset, "limit": 500})
            events += got["events"]
            offset, status = got["next"], got["status"]
            if status in until:
                return status, events
            time.sleep(0.2)
        log = engine.RUNS / run_id / "runner.log"
        self.fail(f"Run {run_id} stayed {status}: {log.read_text(encoding='utf8', errors='replace')[-2000:] if log.exists() else ''}")

    def test_every_new_action_is_listed_routed_and_classed(self):
        for name in (*factory.ACTIONS, *INTEGRATION_ACTIONS):
            with self.subTest(name):
                self.assertIn(name, TABLE)
                self.assertEqual(bridge.owner(name), "factory" if name.startswith("factory-") else "integrations")
        self.assertEqual(TABLE["factory-bench-run"], {"class": "long", "events": True, "cancel": True})
        self.assertEqual(TABLE["integration-test"], {"class": "slow", "events": True, "cancel": True})
        for name in ("factory-list", "factory-get", "factory-run-read", "factory-run-list", "factory-run-get",
                     "factory-watch-status", "factory-bench-read", "integration-catalog", "integration-list"):
            self.assertEqual(TABLE[name], {"class": "quick", "retry": True}, name)

    def test_wizard_sets_up_trusted_factories_from_a_scan(self):
        root = self.project()
        scan = call("factory-scan", {"project": root})
        self.assertTrue(scan["git"])
        self.assertIn("failing-test-fixer", scan["suggested"])
        templates = call("factory-templates")["templates"]
        self.assertIn("security-sweep", {row["id"] for row in templates})
        catalog = call("factory-catalog")
        self.assertIn("mock", {row["id"] for row in catalog["harnesses"]})
        services = {row["id"] for row in call("integration-catalog")["services"]}
        accounts = {
            entry["type"]: entry["config"]["account"].get("service")
            for entry in catalog["node_types"]
            if "account" in entry["config"]
        }
        self.assertLessEqual({accounts["trigger.slack"], accounts["trigger.mail"]}, services)
        fixer = self.fixer(root, "fix-tests", {"calc.py": FIXED})
        plan, done = self.set_up(root, [fixer], [{"template": "security-sweep", "answers": {"harness": "mock"}}])
        self.assertEqual(
            [(item["path"], item["action"]) for item in plan["items"]],
            [(".agent-workbench/factory-security.md", "create"),
             (".agent-workbench/factories/security-sweep.json", "create"),
             (".agent-workbench/factories/fix-tests.json", "create")],
        )
        self.assertEqual(done["factories"], ["security-sweep", "fix-tests"])
        rules = Path(root, ".agent-workbench", "factory-security.md").read_text(encoding="utf8")
        self.assertEqual(rules.strip(), factory_gates.DEFAULT_RULES_TEXT.strip())
        listed = call("factory-list", {"project": root})["factories"]
        self.assertEqual({(row["id"], row["valid"], row["trusted"]) for row in listed},
                         {("security-sweep", True, True), ("fix-tests", True, True)})
        got = call("factory-get", {"project": root, "id": "fix-tests"})
        self.assertEqual(call("factory-validate", {"project": root, "factory": got["factory"]})["ok"], True)
        with self.assertRaisesRegex(ValueError, "Review the setup again"):
            call("factory-setup-apply", {"project": root, "plan_id": plan["id"], "confirmed": []})

    def test_a_write_run_waits_for_approval_then_applies_the_approved_diff(self):
        root = self.project()
        self.set_up(root, [self.fixer(root, "fix-tests", {"calc.py": FIXED})])
        started = call("factory-run-start", {"project": root, "id": "fix-tests"})
        self.assertTrue(started["started"])
        run_id = started["run_id"]
        status, events = self.wait(run_id, until=("waiting-approval", *FINISHED))
        self.assertEqual(status, "waiting-approval")
        asked = [e for e in events if e["type"] == "approval-requested"]
        self.assertEqual(len(asked), 1)
        self.assertEqual(asked[0]["data"]["files"], ["calc.py"])
        waiting = call("factory-run-get", {"run_id": run_id})
        self.assertEqual(waiting["approval"]["digest"], asked[0]["data"]["digest"])
        diff = (engine.RUNS / run_id / "diff.patch").read_bytes()
        self.assertEqual(asked[0]["data"]["digest"], factory_gates.digest(diff.decode("utf8")))
        self.assertEqual(Path(root, "calc.py").read_text(encoding="utf8"), WRONG)
        with self.assertRaisesRegex(ValueError, "review it again"):
            call("factory-run-decide", {"run_id": run_id, "digest": "0" * 64, "decision": "approve"})
        call("factory-run-decide", {"run_id": run_id, "digest": asked[0]["data"]["digest"], "decision": "approve",
                                    "note": "Looks right."})
        status, stream = self.wait(run_id)
        self.assertEqual(status, "succeeded")
        self.assertEqual(stream[:len(events)], events)
        seqs = [e["seq"] for e in stream]
        self.assertEqual(seqs, list(range(1, len(seqs) + 1)))
        self.assertIn("approval-granted", [e["type"] for e in stream[len(events):]])
        self.assertEqual(stream[-1]["type"], "run-finished")
        verdicts = [e for e in stream if e["type"] == "verdict"]
        self.assertEqual([(v["node"], v["data"]["pass"]) for v in verdicts], [("n2", False), ("n5", True), ("n6", True), ("n7", True)])
        self.assertEqual(verdicts[0]["data"]["findings"][0]["rule"], "command")
        for verdict in verdicts:
            for finding in verdict["data"]["findings"]:
                self.assertLessEqual({"rule", "severity", "path", "line", "message"}, set(finding))
        self.assertEqual(Path(root, "calc.py").read_text(encoding="utf8"), FIXED)
        self.assertEqual(git(root, "diff", "--cached", "--name-only").split(), ["calc.py"])
        self.assertFalse((engine.TREES / run_id).exists())
        rows = call("factory-run-list", {"project": root})["runs"]
        self.assertEqual([(r["id"], r["status"]) for r in rows], [(run_id, "succeeded")])
        with self.assertRaisesRegex(ValueError, "not waiting for your decision"):
            call("factory-run-decide", {"run_id": run_id, "digest": asked[0]["data"]["digest"], "decision": "approve"})

    def test_the_security_gate_stops_a_fix_that_adds_a_key(self):
        root = self.project()
        leak = "AKIA" + "QX7ZK2M4" + "PL9RT3VB"
        self.set_up(root, [self.fixer(root, "fix-with-key", {"calc.py": FIXED, "settings.py": f"KEY = '{leak}'\n"})])
        run_id = call("factory-run-start", {"project": root, "id": "fix-with-key"})["run_id"]
        status, events = self.wait(run_id, until=("waiting-approval", *FINISHED))
        self.assertEqual(status, "failed")
        kinds = [e["type"] for e in events]
        self.assertNotIn("approval-requested", kinds)
        verdict = [e for e in events if e["type"] == "verdict" and e["node"] == "n7"][-1]["data"]
        self.assertFalse(verdict["pass"])
        self.assertEqual({(f["rule"], f["severity"]) for f in verdict["findings"]}, {("FS-001", "block")})
        self.assertNotIn(leak, json.dumps(events))
        self.assertIn("security gate blocked", call("factory-run-get", {"run_id": run_id})["summary"])
        self.assertEqual(Path(root, "calc.py").read_text(encoding="utf8"), WRONG)
        self.assertFalse(Path(root, "settings.py").exists())
        self.assertEqual(git(root, "status", "--porcelain", "--untracked-files=no"), "")

    def test_a_read_only_run_finishes_without_asking_and_changes_nothing(self):
        root = self.project()
        review = {
            "schema": "factory@1",
            "id": "read-review",
            "name": "Read-only review",
            "nodes": [
                node("n1", "trigger.manual", "Start", 64),
                node("n2", "command", "Run tests", 304, argv=[PROGRAM, "-m", "unittest"]),
                node("n3", "agent", "Review", 544, harness="mock", access="read", role="reviewer",
                     prompt="Say why the tests fail.", mock={"text": "add() subtracts instead of adding."}),
            ],
            "edges": [{"id": "e1", "from": "n1", "to": "n2"}, {"id": "e2", "from": "n2", "from_port": "fail", "to": "n3"}],
        }
        self.set_up(root, [review])
        run_id = call("factory-run-start", {"project": root, "id": "read-review"})["run_id"]
        status, events = self.wait(run_id, until=("waiting-approval", *FINISHED))
        self.assertEqual(status, "succeeded")
        self.assertNotIn("approval-requested", [e["type"] for e in events])
        nodes = call("factory-run-get", {"run_id": run_id})["nodes"]
        self.assertEqual((nodes["n2"]["port"], nodes["n3"]["summary"]), ("fail", "add() subtracts instead of adding."))
        self.assertEqual(git(root, "status", "--porcelain", "--untracked-files=no"), "")
        self.assertFalse((engine.TREES / run_id).exists())

    def test_a_folder_trigger_fires_through_the_watcher(self):
        root = self.project()
        inbox = {
            "schema": "factory@1",
            "id": "inbox-notes",
            "name": "Inbox notes",
            "enabled": True,
            "nodes": [
                node("n1", "trigger.folder", "New note", 64, folder="inbox", glob="*.md", settle_seconds=1),
                node("n2", "agent", "Read note", 304, harness="mock", access="read", prompt="Summarise the note.",
                     mock={"text": "A short note."}),
            ],
            "edges": line("n1", "n2"),
        }
        self.set_up(root, [inbox])
        first = factory_runner.tick()
        self.assertEqual([(row["factory_id"], row["last_run"], row["error"]) for row in first], [("inbox-notes", None, "")])
        Path(root, "inbox", "note.md").write_text("hello\n", encoding="utf8")
        runs = []
        for _ in range(20):
            report = factory_runner.tick()
            runs = call("factory-run-list", {"project": root})["runs"]
            if runs:
                break
            time.sleep(0.4)
        self.assertEqual([(r["factory_id"], r["trigger"]["type"]) for r in runs], [("inbox-notes", "trigger.folder")])
        self.assertEqual((report[0]["project"], report[0]["error"]), (root, ""))
        status, _ = self.wait(runs[0]["id"])
        self.assertEqual(status, "succeeded")
        self.assertEqual(call("factory-run-get", {"run_id": runs[0]["id"]})["nodes"]["n1"]["summary"], "New file inbox/note.md")
        factory_runner.tick()
        self.assertEqual(len(call("factory-run-list", {"project": root})["runs"]), 1)

    def test_the_watcher_starts_on_request_and_stops_with_the_app(self):
        self.assertFalse(call("factory-watch-status")["running"])
        started = call("factory-watch-start")
        self.assertTrue(started["running"], (engine.BASE / "watch.log").read_bytes()[-2000:])
        self.assertTrue(call("factory-watch-status")["running"])
        bridge.stop_watcher(wait=5)
        self.assertFalse(call("factory-watch-status")["running"])

    def test_closing_the_bridge_like_the_app_does_ends_the_watcher(self):
        proc = subprocess.Popen(
            [sys.executable, "-u", str(ROOT / "desktop_bridge.py")], cwd=str(ROOT), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf8",
        )
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        self.assertEqual(json.loads(proc.stdout.readline())["event"], "bridge-ready")
        proc.stdin.write(json.dumps({"id": 1, "action": "factory-watch-start", "data": {}}) + "\n")
        proc.stdin.flush()
        reply = json.loads(proc.stdout.readline())
        self.assertTrue(reply["value"]["running"], reply)
        watcher = psutil.Process(reply["value"]["pid"])
        proc.stdin.close()
        self.assertEqual(proc.wait(10), 0)
        proc.stdout.close()
        self.assertFalse(watcher.is_running() and watcher.status() != psutil.STATUS_ZOMBIE)
        self.assertFalse(call("factory-watch-status")["running"])

    def test_the_benchmark_runs_and_is_read_back_through_the_bridge(self):
        self.assertEqual(call("factory-bench-read"), {"result": None})
        progress = []
        report = call("factory-bench-run", {"options": {"stages": ["validate"], "condition": "e2e"}}, progress.append)
        self.assertTrue(report["summary"]["passed"], report["summary"])
        self.assertEqual(progress[-1]["phase"], "done")
        self.assertEqual(call("factory-bench-read")["file"], report["file"])

    def test_plugins_accounts_save_switch_export_and_import(self):
        shop, blog = self.project("shop"), self.project("blog")
        token = "github_pat_" + "e2e" + "7" * 30
        saved = call("integration-account-save", {"service": "github", "label": "work", "fields": {}, "secrets": {"token": token}})
        self.assertEqual(saved["has"], {"token": True})
        view = call("integration-toggle", {"account": saved["id"], "harness": "claude", "project": shop, "on": True})
        self.assertTrue(view["harnesses"]["claude"])
        listed = call("integration-list", {"project": shop})["accounts"]
        self.assertEqual([(a["name"], a["project_on"]) for a in listed], [("github-work", True)])
        bundle = call("integration-export", {"project": shop})
        self.assertEqual([a["service"] for a in bundle["accounts"]], ["github"])
        call("integration-account-delete", {"account": saved["id"]})
        plan = call("integration-import-plan", {"text": json.dumps(bundle), "project": blog})
        self.assertEqual([i["action"] for i in plan["items"]], ["create"])
        done = call("integration-import-apply", {"plan": plan["id"], "confirmed": [plan["items"][0]["ref"]]})
        self.assertEqual(done["created"][0]["missing"], ["token"])
        copied = call("integration-copy", {"accounts": None, "from": blog, "to": shop})
        self.assertEqual(copied["copied"], ["github-work"])
        stored = (Path(integrations.DATA) / "integrations.json").read_text(encoding="utf8")
        self.assertNotIn(token, stored + json.dumps([saved, view, listed, bundle, plan, done, copied]))


class SourceTest(unittest.TestCase):
    def test_new_sources_hold_no_invisible_or_bidirectional_characters(self):
        files = [*ROOT.glob("factory*.py"), ROOT / "integrations.py", ROOT / "integrations_catalog.json"]
        files += [*ROOT.glob("factory_templates/*.json"), *ROOT.glob("tests/test_factory*.py"), *ROOT.glob("tests/test_integrations*.py")]
        self.assertGreater(len(files), 20)
        for file in files:
            text = file.read_text(encoding="utf8")
            hidden = sorted({f"U+{ord(c):04X}" for c in text if unicodedata.category(c) in ("Cf", "Cc") and c not in ALLOWED})
            self.assertEqual(hidden, [], f"{file.name} holds characters that do not show in an editor; write them as escapes.")


if __name__ == "__main__":
    unittest.main()
