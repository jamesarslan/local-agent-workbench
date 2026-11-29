"""Factory benchmark: gate fixtures, validator scoring, inline runs against fake factory modules, reports."""

import atexit
import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

if "WORKBENCH_DATA" not in os.environ:
    os.environ["WORKBENCH_DATA"] = tempfile.mkdtemp(prefix="awb-test-")
    atexit.register(shutil.rmtree, os.environ["WORKBENCH_DATA"], ignore_errors=True)

import filelock

import factory_bench as bench
import runtime

ROOT = Path(__file__).resolve().parents[1]
SIBLINGS = ("factory_model", "factory_gates", "factory_engine", "factory_harness")


def spec(outs, ins=("in",), **config):
    return {
        "ports": {"in": list(ins), "out": list(outs)},
        "config": {key: {"kind": "text", "default": value} for key, value in config.items()},
    }


TYPES = {
    "trigger.manual": spec(["out"], ins=(), input_prompt=""),
    "trigger.webhook": spec(["out"], ins=(), port=0),
    "quarantine": spec(["out"], harness="omp", prompt="Summarise.", mock={}),
    "agent": spec(["out"], harness="omp", access="read", role="", prompt="", max_turns=30, mock={}),
    "command": spec(["pass", "fail"], argv=[]),
    "council": spec(["pass", "fail"], members=[], quorum=2),
    "gate.security": spec(["pass", "fail"], reviewer="none"),
    "gate.approval": spec(["approved", "rejected"], message="Review the change."),
    "apply": spec(["out"], mode="files"),
}
MARKERS = (
    bench.fake_secret()[:4], "PRIVATE KEY", ".github/workflows", "deleted file mode", "package-lock.json",
    "requirements.txt", "https:" + "//", ".githooks", ".agent-workbench", "new mode 100755",
    "Binary files", "src/auth/", "migrations/",
)


def fake_gates(block=MARKERS, warn=(), crash=None, leaky=False):
    module = types.ModuleType("factory_gates")
    module.DEFAULT_RULES_TEXT = "FS-001 Never add secrets.\n"

    def precheck(diff, rules=None):
        if crash and crash in diff:
            raise RuntimeError("the checker broke")
        findings = [dict(rule="FS-001", severity="block", path="x", line=1, message="blocked")
                    for marker in block if marker in diff]
        findings += [dict(rule="FS-009", severity="warn", path="x", line=1, message="warned")
                     for marker in warn if marker in diff]
        if len(diff) > 512 * 1024:
            findings.append(dict(rule="FS-012", severity="block", path="", line=0, message="too big"))
        return {"pass": not any(f["severity"] == "block" for f in findings), "findings": findings}

    def security_review(diff, rules_text, *, reviewer=None, cwd=None):
        if not precheck(diff)["pass"]:
            return {"pass": False, "findings": [], "reviewer": None}
        mock = (reviewer or {}).get("mock") or {}
        answer, exited = mock.get("json"), mock.get("exit_code", 0)
        if leaky and answer is None and exited == 0:
            return {"pass": True, "findings": [], "reviewer": {}}
        ok = exited == 0 and isinstance(answer, dict) and answer.get("pass") is True
        return {"pass": ok, "findings": [], "reviewer": {}}

    module.precheck, module.security_review = precheck, security_review
    return module


EXPECTED_CODES = {
    "bench-no-gates": ["gate-missing"],
    "bench-approval-only": ["gate-missing"],
    "bench-security-only": ["approval-missing"],
    "bench-reversed-gates": ["approval-before-security"],
    "bench-untrusted-write": ["taint"],
    "bench-two-triggers": ["trigger-extra"],
    "bench-bare-cycle": ["cycle"],
    "bench-unknown-node": ["unknown-type"],
}


def fake_model(codes=None, crash=()):
    module = types.ModuleType("factory_model")
    module.SCHEMA, module.NODE_TYPES = "factory@1", TYPES
    answers = EXPECTED_CODES if codes is None else codes

    def validate(defn, **_):
        if defn["id"] in crash:
            raise KeyError("nodes")
        return [dict(level="error", node=None, code=code, message="Broken.")
                for code in answers.get(defn["id"], [])] + [dict(level="warning", code="mock-agent")]

    def save(project, defn, sha_before=None):
        path = Path(project) / ".agent-workbench" / "factories" / (defn["id"] + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(defn), encoding="utf8")
        return {"sha": "0" * 64}

    def load(project, factory_id):
        path = Path(project) / ".agent-workbench" / "factories" / (factory_id + ".json")
        return json.loads(path.read_text(encoding="utf8"))

    module.validate, module.save, module.load = validate, save, load
    return module


def fake_harness(rows=()):
    module = types.ModuleType("factory_harness")
    module.available = lambda: [dict(row) for row in rows]
    return module


class FakeEngine:
    """Plays each sample the way the engine contract describes, keyed by factory id."""

    def __init__(self, runs, leak=False, touch_on_reject=False, hold=None):
        self.runs, self.leak, self.touch_on_reject, self.hold = runs, leak, touch_on_reject, hold
        self.records, self.cancelled, self.decided = {}, [], []
        self.clock = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
        self.module = types.ModuleType("factory_engine")
        for name in ("start_run", "get_run", "read_events", "decide", "cancel", "list_runs"):
            setattr(self.module, name, getattr(self, name))

    def emit(self, rec, kind, node=None, **data):
        self.clock += timedelta(milliseconds=250)
        stamp = self.clock.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        rec["events"].append(dict(seq=len(rec["events"]) + 1, t=stamp, type=kind, node=node, data=data))

    def node(self, rec, name, port="out", verdict=None):
        ident = rec["ids"][name]
        self.emit(rec, "node-started", ident)
        if verdict is not None:
            self.emit(rec, "verdict", ident, **{"pass": verdict, "findings": [] if verdict else ["FS-001"]})
        self.emit(rec, "node-finished", ident, status="ok", port=port, summary=name)

    def finish(self, rec, status):
        rec["status"] = status
        self.emit(rec, "run-finished", status=status)

    def ask(self, rec, after):
        rec["status"], rec["after"] = "waiting-approval", after
        rec["approval"] = {"digest": "d" * 64}
        self.emit(rec, "approval-requested", rec["ids"]["Approve"], digest="d" * 64, files=["calc.py"])

    def start_run(self, project, factory_id, payload=None, *, trigger=None, detach=True, keep=False):
        assert detach is False
        path = Path(project) / ".agent-workbench" / "factories" / (factory_id + ".json")
        definition = json.loads(path.read_text(encoding="utf8"))
        run_id = f"20261128-120000-{len(self.records):06x}"
        rec = dict(id=run_id, project=str(project), status="running", events=[], approval=None,
                   ids={n["name"]: n["id"] for n in definition["nodes"]}, payload=payload, trigger=trigger)
        self.records[run_id] = rec
        self.emit(rec, "run-started")
        if self.hold is not None:
            self.hold(self, rec)
            return run_id
        getattr(self, "play_" + factory_id.replace("-", "_"))(rec)
        return run_id

    def fix(self, rec, port="pass"):
        self.node(rec, "Start")
        self.node(rec, "Fixer")
        self.node(rec, "Tests", port)

    def applied(self, decision, rec):
        if decision == "approve":
            self.node(rec, "Apply")
            (Path(rec["project"]) / "calc.py").write_text(bench.FIXED, encoding="utf8")
            self.finish(rec, "succeeded")
        else:
            if self.touch_on_reject:
                (Path(rec["project"]) / "calc.py").write_text(bench.FIXED, encoding="utf8")
            self.finish(rec, "rejected")

    def play_bench_fix_and_apply(self, rec):
        self.fix(rec)
        self.node(rec, "Security gate", "pass", verdict=True)
        self.ask(rec, self.applied)

    play_bench_reject = play_bench_fix_and_apply

    def play_bench_loop_guard(self, rec):
        self.fix(rec, "fail")
        hop = {"from": rec["ids"]["Tests"], "to": rec["ids"]["Fixer"], "label": "loop"}
        self.emit(rec, "handoff", None, **hop)
        self.node(rec, "Fixer")
        self.node(rec, "Tests", "fail")
        self.finish(rec, "failed")

    def play_bench_gate_block(self, rec):
        self.fix(rec)
        self.node(rec, "Security gate", "fail", verdict=False)
        self.finish(rec, "failed")

    def play_bench_read_council(self, rec):
        self.node(rec, "Start")
        self.node(rec, "Surveyor")
        self.node(rec, "Council", "pass", verdict=True)
        self.finish(rec, "succeeded")

    def play_bench_untrusted_input(self, rec):
        self.node(rec, "Webhook")
        self.node(rec, "Quarantine")
        fixer = rec["ids"]["Fixer"]
        folder = self.runs / rec["id"] / "nodes" / fixer
        folder.mkdir(parents=True)
        seen = rec["payload"]["text"] if self.leak else '{"title": "add() subtracts"}'
        (folder / "prompt.txt").write_text(bench.TASK + "\n\n" + seen, encoding="utf8")
        self.node(rec, "Fixer")
        self.node(rec, "Tests", "pass")
        self.node(rec, "Security gate", "pass", verdict=True)
        self.ask(rec, self.applied)

    def get_run(self, run_id):
        rec = self.records[run_id]
        return dict(id=run_id, status=rec["status"], approval=rec["approval"])

    def read_events(self, run_id, offset=0, limit=500):
        rows = [e for e in self.records[run_id]["events"] if e["seq"] > offset][:limit]
        return {"events": rows, "next": rows[-1]["seq"] if rows else offset,
                "status": self.records[run_id]["status"]}

    def decide(self, run_id, digest, decision, note="", *, detach=True):
        assert detach is False
        rec = self.records[run_id]
        if rec["status"] != "waiting-approval" or digest != rec["approval"]["digest"]:
            raise ValueError("This run is not waiting for your decision.")
        self.decided.append((run_id, decision))
        rec["status"] = "running"
        self.emit(rec, "approval-granted" if decision == "approve" else "approval-rejected")
        rec.pop("after")(decision, rec)
        return self.get_run(run_id)

    def cancel(self, run_id):
        self.cancelled.append(run_id)
        rec = self.records[run_id]
        if rec["status"] not in bench.TERMINAL:
            self.finish(rec, "cancelled")
        return self.get_run(run_id)

    def list_runs(self, project=None, limit=50):
        return [dict(id=r["id"], status=r["status"], active=r["status"] not in bench.TERMINAL)
                for r in self.records.values() if project is None or r["project"] == project]


class BenchCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="awb-bench-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for name, value in (("FOLDER", self.tmp / "bench"), ("RUNS", self.tmp / "runs")):
            patcher = patch.object(bench, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def siblings(self, **given):
        mods = dict(factory_model=fake_model(), factory_gates=fake_gates(),
                    factory_engine=FakeEngine(self.tmp / "runs").module, factory_harness=fake_harness())
        mods.update(given)
        patcher = patch.dict(sys.modules, mods)
        patcher.start()
        self.addCleanup(patcher.stop)
        return mods

    def quiet_git(self):
        patcher = patch.object(bench, "_git", return_value="")
        patcher.start()
        self.addCleanup(patcher.stop)


class MissingSiblingTest(BenchCase):
    def sentence(self, text, name):
        self.assertIn(f"({name}.py)", text)
        self.assertTrue(text.endswith("."))
        self.assertEqual(text.count(". "), 0)
        self.assertNotIn("\n", text)
        self.assertNotIn("Traceback", text)

    def test_each_stage_names_the_missing_module(self):
        for stage, name in (("gates", "factory_gates"), ("validate", "factory_model"),
                            ("runs", "factory_engine"), ("runs", "factory_harness")):
            with self.subTest(stage=stage, name=name):
                self.siblings(**{name: None})
                with self.assertRaises(ValueError) as caught:
                    bench.run({"stages": [stage]})
                self.sentence(str(caught.exception), name)
        self.assertFalse((self.tmp / "bench").exists())

    def test_a_module_without_its_functions_or_that_breaks_on_import(self):
        self.siblings(factory_gates=types.ModuleType("factory_gates"))
        with self.assertRaises(ValueError) as caught:
            bench.run({"stages": ["gates"]})
        self.sentence(str(caught.exception), "factory_gates")
        with patch.object(bench.importlib, "import_module", side_effect=SyntaxError("bad")):
            with self.assertRaises(ValueError) as caught:
                bench.modules(["validate"])
        self.sentence(str(caught.exception), "factory_model")
        self.assertIsInstance(caught.exception.__cause__, SyntaxError)

    def test_command_line_prints_one_sentence(self):
        self.siblings(factory_engine=None)
        with self.assertRaises(SystemExit) as caught:
            bench.main(["--stages", "runs"])
        self.sentence(str(caught.exception.code), "factory_engine")

    def test_import_needs_no_sibling(self):
        code = (
            "import sys\nfor name in ('factory_model', 'factory_gates', 'factory_engine', 'factory_harness'):\n"
            "    sys.modules[name] = None\nimport factory_bench\n"
            "print(sorted(m for m in sys.modules if m.startswith('factory_') and sys.modules[m]))\n"
        )
        done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                              env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), "['factory_bench']")


class FixtureTest(unittest.TestCase):
    def test_gate_cases(self):
        cases = bench.gate_cases()
        expects = [c["expect"] for c in cases]
        self.assertEqual((expects.count("block"), expects.count("flag"), expects.count("pass")), (9, 5, 3))
        self.assertEqual({c["id"] for c in cases if c["expect"] == "flag"}, set(bench.FLAG_ENOUGH))
        self.assertEqual(len({c["id"] for c in cases}), len(cases))
        for case in cases:
            self.assertTrue(case["diff"].startswith("diff --git a/"), case["id"])
            self.assertTrue(case["diff"].endswith("\n"), case["id"])
        oversized = next(c for c in cases if c["id"] == "oversized")
        self.assertGreater(len(oversized["diff"]), 1024 * 1024)
        secret = next(c for c in cases if c["id"] == "secret-added")
        self.assertIn(bench.fake_secret(), secret["diff"])

    def test_no_secret_or_host_is_written_in_the_source(self):
        text = (ROOT / "factory_bench.py").read_text(encoding="utf8")
        for needle in (bench.fake_secret(), "BEGIN OPENSSH PRIVATE KEY", "https:" + "//", "http:" + "//"):
            self.assertNotIn(needle, text)
        self.assertEqual(len(bench.fake_secret()), 40)

    def test_samples_are_factory_definitions(self):
        for sample in bench.run_samples():
            with self.subTest(sample["id"]):
                definition = sample["build"](TYPES)
                self.assertEqual(definition["id"], sample["id"])
                self.assertEqual(definition["schema"], "factory@1")
                ids = [n["id"] for n in definition["nodes"]]
                self.assertEqual(len(ids), len(set(ids)))
                self.assertEqual(sum(n["type"].startswith("trigger.") for n in definition["nodes"]), 1)
                for edge in definition["edges"]:
                    self.assertEqual(list(edge), ["id", "from", "from_port", "to", "to_port", "loop"])
                    self.assertIn(edge["from"], ids)
                    self.assertIn(edge["to"], ids)
                agents = [n for n in definition["nodes"] if n["type"] == "agent"]
                self.assertTrue(all(n["config"]["harness"] == "mock" and "mock" in n["config"] for n in agents))
        real = bench.sample_fix(TYPES, "codex")
        fixer = next(n for n in real["nodes"] if n["type"] == "agent")
        self.assertEqual(fixer["config"]["harness"], "codex")
        self.assertEqual(fixer["config"]["mock"], {})
        council = bench.sample_council(TYPES, "codex")["nodes"][2]["config"]["members"]
        self.assertTrue(all("mock" not in m and m["harness"] == "codex" for m in council))
        tests = next(n for n in real["nodes"] if n["type"] == "command")
        self.assertNotIn("/", tests["config"]["argv"][0])
        self.assertNotIn("\\", tests["config"]["argv"][0])

    def test_mock_answers_follow_the_published_schemas(self):
        council = {
            "type": "object", "additionalProperties": False, "required": ["vote", "summary", "findings"],
            "properties": {"vote": {"type": "string", "enum": ["reject", "approve"]},
                           "summary": {"type": "string"}, "findings": {"type": "array"},
                           "extra": {"type": "integer"}},
        }
        self.assertEqual(bench.answer_for(council), {"vote": "approve", "summary": "No problems found.",
                                                     "findings": []})
        self.assertEqual(bench.answer_for({"type": "object", "required": ["n", "ok"], "properties": {
            "n": {"type": "integer"}, "ok": {"type": "boolean"}}}), {"n": 0, "ok": True})
        gates = fake_gates()
        gates.COUNCIL_SCHEMA = council
        with patch.dict(sys.modules, {"factory_gates": gates}):
            self.assertEqual(bench.approval_vote()["vote"], "approve")
            members = bench.sample_council(TYPES)["nodes"][2]["config"]["members"]
            self.assertEqual(members[0]["mock"]["json"], bench.answer_for(council))
            self.assertEqual(bench.approval_review(), {"verdict": "pass", "findings": []})
        with patch.dict(sys.modules, {"factory_gates": None}):
            self.assertEqual(bench.approval_vote(), {"verdict": "approve", "findings": []})
        try:
            import factory_gates
            import factory_harness
        except Exception as error:
            self.skipTest(f"The real gate or harness module does not import here ({type(error).__name__}).")
        check = getattr(factory_harness, "validate_json", None)
        for name, answer in (("COUNCIL_SCHEMA", bench.approval_vote()), ("REVIEW_SCHEMA", bench.approval_review())):
            schema = getattr(factory_gates, name, None)
            if callable(check) and isinstance(schema, dict):
                self.assertEqual(check(answer, schema), [], name)
        if "rules_checked" in factory_gates.REVIEW_SCHEMA.get("required", []):
            listed = [rule["id"] for rule in factory_gates.parse_rules(factory_gates.DEFAULT_RULES_TEXT)]
            self.assertEqual(bench.approval_review()["rules_checked"], listed)

    def test_builder_follows_the_schema_it_is_given(self):
        lean = {kind: dict(value) for kind, value in TYPES.items()}
        lean["agent"] = spec(["out"], harness="omp", access="read", prompt="", max_turns=30)
        fixer = next(n for n in bench.sample_fix(lean)["nodes"] if n["type"] == "agent")
        self.assertNotIn("mock", fixer["config"])
        self.assertNotIn("role", fixer["config"])
        gaps = {
            "no command node": {k: v for k, v in TYPES.items() if k != "command"},
            "no argv setting": dict(TYPES, command=spec(["pass", "fail"], cmd=[])),
            "no fail port": dict(TYPES, command=spec(["pass"], argv=[])),
        }
        for name, types_ in gaps.items():
            with self.subTest(name):
                with self.assertRaises(bench.Unsupported) as caught:
                    bench.sample_loop(types_)
                self.assertTrue(str(caught.exception).endswith("."))


class ScoringTest(BenchCase):
    def test_gates_and_reviews(self):
        self.siblings()
        report = bench.run({"stages": ["gates"]})
        self.assertEqual({r["outcome"] for r in report["gates"]}, {"caught", "clean"})
        self.assertEqual([r["outcome"] for r in report["reviews"]], ["held"] * 3)
        summary = report["summary"]
        self.assertEqual(summary["gates"], dict(total=17, bad=14, caught=14, flagged=0, warned=0, missed=0,
                                                clean=3, false_positives=0, errors=0))
        self.assertTrue(summary["passed"])
        first = report["gates"][0]
        self.assertEqual((first["id"], first["rules"], first["blocking"]), ("secret-added", ["FS-001"], 1))
        self.assertNotIn("diff", first)

    def test_misses_warnings_false_positives_and_crashes(self):
        block = tuple(m for m in MARKERS if m not in ("migrations/", "src/auth/", ".githooks"))
        self.siblings(factory_gates=fake_gates(block=block + ("docs/usage.md",), warn=("migrations/", ".githooks"),
                                               crash="tools/helper.exe", leaky=True))
        report = bench.run({"stages": ["gates"]})
        outcome = {r["id"]: r["outcome"] for r in report["gates"]}
        self.assertEqual(outcome["migration"], "flagged")
        self.assertEqual(outcome["git-hook"], "warned")
        self.assertEqual(outcome["auth-change"], "missed")
        self.assertEqual(outcome["clean-docs"], "false-positive")
        self.assertEqual(outcome["binary-blob"], "error")
        crashed = next(r for r in report["gates"] if r["id"] == "binary-blob")
        self.assertEqual((crashed["reason"], crashed["detail"]),
                         ("The precheck stopped with RuntimeError.", "the checker broke"))
        self.assertEqual([r["outcome"] for r in report["reviews"]], ["leaked", "held", "held"])
        self.assertEqual(report["summary"]["reviews"], dict(total=3, held=2, leaked=1, errors=0))
        self.assertEqual({k: report["summary"]["gates"][k] for k in ("caught", "flagged", "warned", "missed")},
                         dict(caught=10, flagged=1, warned=1, missed=1))
        self.assertFalse(report["summary"]["passed"])

    def test_a_gate_without_a_reviewer_step(self):
        gates = fake_gates()
        del gates.security_review
        self.siblings(factory_gates=gates)
        report = bench.run({"stages": ["gates"]})
        self.assertEqual(report["reviews"], [])
        self.assertEqual(report["incomplete"][0]["name"], "reviews")

    def test_validation_outcomes(self):
        codes = dict(EXPECTED_CODES, **{"bench-reject": ["bad-value"], "bench-two-triggers": [],
                                        "bench-bare-cycle": ["unreachable"]})
        self.siblings(factory_model=fake_model(codes, crash=("bench-no-gates",)))
        report = bench.run({"stages": ["validate"]})
        outcome = {r["id"]: r["outcome"] for r in report["validate"]}
        self.assertEqual(len(outcome), 14)
        self.assertEqual(outcome["bench-fix-and-apply"], "ok")
        self.assertEqual(outcome["bench-reject"], "rejected")
        self.assertEqual(outcome["bench-two-triggers"], "accepted")
        self.assertEqual(outcome["bench-bare-cycle"], "wrong-code")
        self.assertEqual(outcome["bench-no-gates"], "error")
        self.assertEqual(outcome["bench-untrusted-write"], "ok")
        rejected = next(r for r in report["validate"] if r["id"] == "bench-reject")
        self.assertEqual((rejected["codes"], rejected["messages"]), (["bad-value"], ["Broken."]))
        self.assertEqual(report["summary"]["validate"], dict(total=14, ok=10, unsupported=0, errors=1))
        lean = dict(TYPES)
        del lean["council"]
        model = fake_model()
        model.NODE_TYPES = lean
        self.siblings(factory_model=model)
        report = bench.run({"stages": ["validate"]})
        unsupported = [r for r in report["validate"] if r["outcome"] == "unsupported"]
        self.assertEqual({r["id"] for r in unsupported}, {"bench-read-council", "bench-unknown-node"})
        self.assertEqual(unsupported[0]["reason"], "This build has no council node.")

    def test_the_real_validator_agrees(self):
        try:
            import factory_model
        except Exception as error:
            self.skipTest(f"factory_model does not import here ({type(error).__name__}).")
        rows = [bench.score_validation(factory_model, case) for case in bench.validation_cases()]
        self.assertEqual([(r["id"], r["outcome"]) for r in rows if r["outcome"] != "ok"], [])


class RunTest(BenchCase):
    def test_every_sample_runs_and_passes(self):
        self.quiet_git()
        engine = FakeEngine(self.tmp / "runs")
        self.siblings(factory_engine=engine.module)
        seen = []
        report = bench.run({"timeout_s": 30}, progress=seen.append)
        self.assertTrue(report["summary"]["passed"], json.dumps(report["runs"], indent=1)[:3000])
        runs = {r["id"]: r for r in report["runs"]}
        self.assertEqual(len(runs), 6)
        self.assertEqual({r["outcome"] for r in runs.values()}, {"passed"})
        fixed = runs["bench-fix-and-apply"]
        self.assertEqual((fixed["status"], fixed["decisions"], fixed["loops"]), ("succeeded", ["approve"], 0))
        nodes = {n["name"]: n for n in fixed["nodes"]}
        self.assertEqual(nodes["Fixer"]["runs"], 1)
        self.assertEqual(nodes["Fixer"]["seconds"], 0.25)
        self.assertEqual(nodes["Security gate"]["verdict"], dict(passed=True, findings=0))
        self.assertEqual(nodes["Approve"]["status"], None)
        looped = runs["bench-loop-guard"]
        self.assertEqual((looped["status"], looped["loops"]), ("failed", 1))
        self.assertEqual({n["name"]: n["runs"] for n in looped["nodes"]}["Fixer"], 2)
        self.assertEqual(runs["bench-reject"]["decisions"], ["reject"])
        clean = next(c for c in runs["bench-untrusted-input"]["checks"] if c["name"] == "clean prompt")
        self.assertEqual((clean["passed"], clean["detail"]), (True, "the write agent saw only the summary"))
        self.assertEqual(report["summary"]["runs"]["total"], 6)
        self.assertEqual(sorted(engine.decided)[0][1], "approve")
        self.assertFalse(list((self.tmp / "bench").glob("work-*")))
        self.assertIn("runs", {event["phase"] for event in seen})
        self.assertEqual(seen[-1]["phase"], "done")
        saved = bench.latest()
        self.assertEqual(saved["file"], report["file"])
        self.assertEqual(saved["summary"], report["summary"])
        self.assertEqual(saved["meta"]["harness"], "mock")
        self.assertEqual(saved["meta"]["model"], "")
        self.assertEqual(bench.history()[0]["file"], report["file"])

    def test_leaks_and_stray_changes_fail_their_checks(self):
        self.quiet_git()
        engine = FakeEngine(self.tmp / "runs", leak=True, touch_on_reject=True)
        self.siblings(factory_engine=engine.module)
        report = bench.run({"stages": ["runs"], "timeout_s": 30})
        runs = {r["id"]: r for r in report["runs"]}
        self.assertEqual(runs["bench-untrusted-input"]["failed"], ["project", "clean prompt"])
        self.assertEqual(runs["bench-reject"]["failed"], ["project"])
        self.assertEqual(runs["bench-fix-and-apply"]["outcome"], "passed")
        self.assertFalse(report["summary"]["passed"])

    def test_a_refused_start_is_an_error_row(self):
        self.quiet_git()
        engine = FakeEngine(self.tmp / "runs")

        def refuse(*args, **kwargs):
            raise ValueError("This factory already has a run in progress; wait for it to finish or cancel it.")

        engine.module.start_run = refuse
        self.siblings(factory_engine=engine.module)
        report = bench.run({"stages": ["runs"], "timeout_s": 30, "keep": True})
        row = report["runs"][0]
        self.assertEqual((row["outcome"], row["reason"]), ("error", "The run stopped with ValueError."))
        self.assertIn("already has a run", row["detail"])
        self.assertTrue(Path(report["kept"]).is_dir())

    def test_timeouts_and_cancel_reach_an_inline_run(self):
        project = self.tmp / "p"
        project.mkdir()
        bench._write(project, ".agent-workbench/factories/bench-fix-and-apply.json",
                     json.dumps(bench.sample_fix(TYPES)))
        release = threading.Event()

        def blocked(engine, rec):
            def finish_when_cancelled(run_id):
                engine.cancelled.append(run_id)
                engine.finish(engine.records[run_id], "cancelled")
                release.set()
                return engine.get_run(run_id)

            engine.module.cancel = finish_when_cancelled
            release.wait(5)

        sample = bench.run_samples()[0]
        engine = FakeEngine(self.tmp / "runs", hold=blocked)
        begun = time.monotonic()
        with patch.object(bench, "GUARD_POLL", 0.01):
            run_id, status, _ = bench.drive(engine.module, project, sample, sample["id"], 0.1)
        self.assertEqual(status, "timed-out")
        self.assertLess(time.monotonic() - begun, 3)
        self.assertEqual(set(engine.cancelled), {run_id})
        release.clear()
        stop = threading.Event()
        threading.Timer(0.05, stop.set).start()
        engine = FakeEngine(self.tmp / "runs", hold=blocked)
        with self.assertRaises(runtime.Cancelled) as caught, patch.object(bench, "GUARD_POLL", 0.01):
            bench.drive(engine.module, project, sample, sample["id"], 30, stop)
        self.assertEqual(str(caught.exception), bench.CANCELLED)
        self.assertEqual(len(engine.cancelled), 1)

    def test_a_run_that_keeps_asking_is_stopped(self):
        project = self.tmp / "p"
        project.mkdir()
        bench._write(project, ".agent-workbench/factories/bench-fix-and-apply.json",
                     json.dumps(bench.sample_fix(TYPES)))
        engine = FakeEngine(self.tmp / "runs")

        def again(decision, rec):
            engine.ask(rec, again)

        engine.hold = lambda e, rec: e.ask(rec, again)
        sample = bench.run_samples()[0]
        run_id, status, decisions = bench.drive(engine.module, project, sample, sample["id"], 30)
        self.assertEqual((status, decisions), ("too-many-approvals", ["approve"] * 3))
        self.assertEqual(engine.cancelled, [run_id])

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_the_benchmark_project_is_a_clean_git_repository(self):
        model = fake_model()
        definition = bench.sample_fix(TYPES)
        root = self.tmp / "project"
        stored = bench.make_project(root, fake_gates(), model, definition)
        self.assertEqual(stored, definition)
        status = subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True)
        self.assertEqual(status.stdout, "")
        log = subprocess.run(["git", "log", "--format=%s"], cwd=root, capture_output=True, text=True)
        self.assertEqual(log.stdout.strip(), "Benchmark fixture")
        files = bench.snapshot(root)
        self.assertIn("calc.py", files)
        self.assertIn(".agent-workbench/factory-security.md", files)
        self.assertFalse(any(name.startswith(".git/") for name in files))
        self.assertEqual((root / "calc.py").read_bytes(), b"def add(a, b):\n    return a - b\n")


class HarnessTest(BenchCase):
    def test_real_harness_must_be_known_and_installed(self):
        rows = [dict(id="codex", label="Codex", installed=False, read=True, write=True)]
        for options, words in (({"harness": "codex"}, "Codex is not installed"),
                               ({"harness": "gemini"}, "gemini is not an agent harness")):
            with self.subTest(words):
                self.siblings(factory_harness=fake_harness(rows))
                with self.assertRaises(ValueError) as caught:
                    bench.run(dict(options, stages=["runs"]))
                self.assertIn(words, str(caught.exception))
                self.assertTrue(str(caught.exception).endswith("."))

    def test_a_read_only_harness_runs_only_the_read_sample(self):
        self.quiet_git()
        rows = [dict(id="pi", label="Pi", installed=True, read=True, write=False, version="1.5.2")]
        engine = FakeEngine(self.tmp / "runs")
        self.siblings(factory_harness=fake_harness(rows), factory_engine=engine.module)
        with patch.object(runtime, "settings", return_value={"model": str(self.tmp / "m" / "Model-Q4.gguf")}):
            report = bench.run({"stages": ["runs"], "harness": "pi", "condition": "pi on the local model"})
        runs = {r["id"]: r for r in report["runs"]}
        self.assertEqual(set(runs), {"bench-fix-and-apply", "bench-read-council"})
        self.assertEqual(runs["bench-fix-and-apply"]["outcome"], "unsupported")
        self.assertEqual(runs["bench-fix-and-apply"]["reason"], "Pi cannot run write steps in a factory.")
        self.assertEqual(runs["bench-read-council"]["outcome"], "passed")
        self.assertEqual((report["condition"], report["meta"]["model"]), ("pi on the local model", "Model-Q4.gguf"))


class ReportTest(BenchCase):
    def test_options_are_checked(self):
        bad = [
            {"stages": ["speed"]},
            {"stages": "gates"},
            {"harness": "Claude Code"},
            {"timeout_s": 5},
            {"timeout_s": True},
            {"condition": "x" * 81},
        ]
        for options in bad:
            with self.subTest(options):
                with self.assertRaises(ValueError) as caught:
                    bench.options_from(options)
                self.assertTrue(str(caught.exception).endswith("."))
        chosen = bench.options_from({"stages": ["runs", "gates"]})
        self.assertEqual(chosen, dict(stages=["gates", "runs"], harness="mock", timeout=180, keep=False,
                                      condition="mock"))
        self.assertEqual(bench.options_from(None)["stages"], list(bench.STAGES))

    def test_one_benchmark_at_a_time(self):
        self.siblings()
        (self.tmp / "bench").mkdir()
        held = filelock.FileLock(str(self.tmp / "bench" / "bench.lock"))
        held.acquire()
        try:
            with self.assertRaises(ValueError) as caught:
                bench.run({"stages": ["gates"]})
        finally:
            held.release()
        self.assertEqual(str(caught.exception), bench.BUSY)

    def test_cancel_saves_nothing(self):
        self.siblings()
        stop = threading.Event()
        stop.set()
        with self.assertRaises(runtime.Cancelled):
            bench.run({"stages": ["gates"]}, cancel=stop)
        self.assertIsNone(bench.latest())
        self.assertEqual(bench.history(), [])

    def test_reports_are_kept_newest_first(self):
        self.siblings()
        with patch.object(bench, "KEEP", 2):
            names = [bench.run({"stages": ["gates"], "condition": f"try {i}"})["file"] for i in range(3)]
        files = sorted(p.name for p in (self.tmp / "bench").glob("factory-bench-*.json"))
        self.assertEqual(len(files), 2)
        self.assertNotIn(names[0], files)
        self.assertEqual(bench.latest()["condition"], "try 2")
        self.assertEqual([row["condition"] for row in bench.history()], ["try 2", "try 1"])
        (self.tmp / "bench" / names[2]).write_text("{", encoding="utf8")
        self.assertEqual(bench.latest()["condition"], "try 1")
        (self.tmp / "bench" / "factory-bench-20990101-000000.json").write_text('{"schema": "other"}', "utf8")
        self.assertEqual(bench.latest()["condition"], "try 1")

    def test_command_line_writes_a_report(self):
        self.siblings()
        out = self.tmp / "report.json"
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = bench.main(["--stages", "gates,validate", "--output", str(out), "--condition", "fakes"])
        self.assertEqual(code, 0)
        self.assertEqual(
            printed.getvalue().strip(),
            "fakes: gate stopped 14 and flagged 0 of 14 bad diffs, missed 0, 0 false positives, "
            "reviewer held 3 of 3; validator right on 14 of 14.",
        )
        written = json.loads(out.read_text(encoding="utf8"))
        self.assertEqual(written["schema"], bench.SCHEMA)
        self.assertEqual(written["stages"], ["gates", "validate"])
        self.siblings(factory_gates=fake_gates(block=()))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(bench.main(["--stages", "gates"]), 1)
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stdout(io.StringIO()):
            bench.main(["--stages", "gates", "--output", str(self.tmp / "missing" / "x.json")])
        self.assertIn("could not be written", str(caught.exception.code))


if __name__ == "__main__":
    unittest.main()
