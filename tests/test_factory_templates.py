import atexit
from collections import defaultdict
import copy
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import unittest

if "WORKBENCH_DATA" not in os.environ:
    os.environ["WORKBENCH_DATA"] = tempfile.mkdtemp(prefix="awb-test-")
    atexit.register(shutil.rmtree, os.environ["WORKBENCH_DATA"], ignore_errors=True)

import factory_templates as templates

try:
    import factory_model
except ImportError:
    factory_model = None

CONTRACT_ROW = {"id", "name", "summary", "trigger", "needs", "read_only", "tags"}
TRIGGERS = {"trigger.manual", "trigger.folder", "trigger.schedule", "trigger.webhook", "trigger.slack", "trigger.mail", "trigger.github"}
UNTRUSTED = {"trigger.webhook", "trigger.slack", "trigger.mail", "trigger.github"}
OUT = {
    **{kind: {"out"} for kind in TRIGGERS},
    "quarantine": {"out"}, "agent": {"out"}, "apply": {"out"}, "output.note": {"out"}, "output.message": {"out"},
    "command": {"pass", "fail"}, "council": {"pass", "fail"}, "gate.security": {"pass", "fail"},
    "gate.approval": {"approved", "rejected"},
}
SHAPES = {"summary", "ticket", "bug-report", "change-request"}
TRACKERS = r"posthog|sentry|segment\.(io|com)|google-analytics|googletagmanager|gtag\(|mixpanel|amplitude|bugsnag|datadoghq"
BANNED = (
    r"\b(TODO|TBD|FIXME|XXX)\b|lorem ipsum|example\.(com|org)|[A-Za-z]:\\\\Users|/home/[a-z]|/Users/[A-Za-z]"
    r"|\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}\b|seamless|effortless|cutting-edge|state-of-the-art|blazing"
    r"|revolutionary|\bsimply\b|Co-Authored-By|Generated with"
)


def minimal(template_id):
    answers = {}
    for question in templates.template(template_id)["questions"]:
        if question["id"] == "test_command":
            answers["test_command"] = ["python", "-m", "pytest", "-q"]
        elif question["id"] == "account":
            answers["account"] = "acct-1"
        elif question["id"] == "channel":
            answers["channel"] = "C0123456789"
    return answers


def effect(node):
    kind = node["type"]
    if kind == "agent":
        return "write-worktree" if node["config"].get("access") == "write" else "read"
    if kind in ("apply", "output.note"):
        return "write-project"
    if kind == "output.message":
        return "external"
    return "none" if kind in TRIGGERS or kind == "gate.approval" else "read"


def walks(defn):
    """Every walk from the trigger that uses each connection at most once, as [(node, port left)]."""
    out = defaultdict(list)
    for edge in defn["edges"]:
        out[edge["from"]].append(edge)
    start = next(n["id"] for n in defn["nodes"] if n["type"] in TRIGGERS)
    found = []

    def visit(node, walk, used):
        found.append(walk + [(node, None)])
        for edge in out[node]:
            if edge["id"] not in used:
                visit(edge["to"], walk + [(node, edge["from_port"])], used | {edge["id"]})

    visit(start, [], frozenset())
    return found


def strict_problems(defn):
    """An independent check of the contract's graph rules, written separately from factory_templates.check."""
    problems = []
    nodes = {n["id"]: n for n in defn["nodes"]}
    if len(nodes) != len(defn["nodes"]):
        problems.append("duplicate node ids")
    if len({e["id"] for e in defn["edges"]}) != len(defn["edges"]):
        problems.append("duplicate edge ids")
    triggers = [n for n in defn["nodes"] if n["type"] in TRIGGERS]
    if len(triggers) != 1:
        return problems + ["not exactly one trigger"]
    for edge in defn["edges"]:
        source, target = nodes.get(edge["from"]), nodes.get(edge["to"])
        if source is None or target is None:
            problems.append(f"edge {edge['id']} points nowhere")
            continue
        if edge["from_port"] not in OUT[source["type"]]:
            problems.append(f"edge {edge['id']} leaves a port {source['type']} lacks")
        if edge["to_port"] != "in" or target["type"] in TRIGGERS:
            problems.append(f"edge {edge['id']} does not end at an in port")
        if type(edge["loop"]) is not bool:
            problems.append(f"edge {edge['id']} loop is not a bool")
    if problems:
        return problems
    every = walks(defn)
    reached = {node for walk in every for node, _ in walk}
    problems += [f"{n} unreachable" for n in nodes if n not in reached]
    plain = defaultdict(set)
    for edge in defn["edges"]:
        if not edge["loop"]:
            plain[edge["from"]].add(edge["to"])
    indegree = {n: 0 for n in nodes}
    for source in plain:
        for target in plain[source]:
            indegree[target] += 1
    ready = [n for n, d in indegree.items() if d == 0]
    seen = 0
    while ready:
        node = ready.pop()
        seen += 1
        for target in plain[node]:
            indegree[target] -= 1
            if indegree[target] == 0:
                ready.append(target)
    if seen != len(nodes):
        problems.append("a cycle without a loop edge")
    for edge in defn["edges"]:
        if edge["loop"]:
            back = {edge["to"]}
            todo = [edge["to"]]
            while todo:
                for nxt in plain[todo.pop()]:
                    if nxt not in back:
                        back.add(nxt)
                        todo.append(nxt)
            if edge["from"] not in back:
                problems.append(f"loop edge {edge['id']} does not go back")
    untrusted = triggers[0]["type"] in UNTRUSTED
    for walk in every:
        last = nodes[walk[-1][0]]
        kinds = [(nodes[n]["type"], port) for n, port in walk]
        if effect(last) in ("write-project", "external"):
            security = [i for i, (kind, port) in enumerate(kinds) if kind == "gate.security" and port == "pass"]
            approval = [i for i, (kind, port) in enumerate(kinds) if kind == "gate.approval" and port == "approved"]
            if not security or not approval or max(approval) < min(security):
                problems.append(f"{last['id']} reachable without security then approval")
            elif max(approval) != len(walk) - 2:
                problems.append(f"{last['id']} does not follow its approval directly")
            else:
                after = walk[max(i for i in security if i < max(approval)) + 1:-1]
                if any(effect(nodes[n]) == "write-worktree" for n, _ in after):
                    problems.append(f"{last['id']} gets edits made after the security gate")
        if untrusted and effect(last) == "write-worktree":
            if not any(nodes[n]["type"] == "quarantine" for n, _ in walk[:-1]):
                problems.append(f"{last['id']} can write after untrusted input without quarantine")
    return sorted(set(problems))


class CatalogTest(unittest.TestCase):
    def test_catalogue_size_and_rows(self):
        rows = templates.catalog()
        self.assertTrue(12 <= len(rows) <= 15, len(rows))
        ids = [row["id"] for row in rows]
        self.assertEqual(len(ids), len(set(ids)))
        for row in rows:
            self.assertLessEqual(CONTRACT_ROW, set(row))
            self.assertIn(row["trigger"], TRIGGERS)
            self.assertTrue(set(row["needs"]) <= set(templates.NEEDS))
            self.assertIsInstance(row["read_only"], bool)
            self.assertTrue(row["questions"])
        self.assertEqual({row["trigger"] for row in rows}, TRIGGERS, "every trigger kind has at least one template")
        self.assertEqual(sum(1 for row in rows if row["read_only"]), 7)
        json.dumps(rows, allow_nan=False)

    def test_contract_templates_are_present(self):
        ids = {row["id"] for row in templates.catalog()}
        for wanted in ("issue-to-change", "failing-test-fixer", "review-new-commits", "docs-drift-check", "dependency-update",
                       "test-coverage-raiser", "refactor-loop", "mail-triage", "slack-triage", "bug-to-repro", "release-notes",
                       "research-digest", "dropped-file-processor", "security-sweep", "retrospective"):
            self.assertIn(wanted, ids)

    def test_read_only_matches_the_graph(self):
        for row in templates.catalog():
            defn = templates.render(row["id"], minimal(row["id"]))
            writes = any(n["type"] == "apply" or effect(n) == "write-worktree" for n in defn["nodes"])
            self.assertEqual(row["read_only"], not writes, row["id"])
            if writes:
                self.assertIn("git", row["needs"])
                self.assertIn("write-harness", row["needs"])

    def test_template_files_are_clean_text(self):
        for path in sorted(templates.TEMPLATES_DIR.glob("*.json")):
            raw = path.read_bytes()
            with self.subTest(path.name):
                self.assertNotIn(b"\r", raw)
                self.assertTrue(raw.endswith(b"\n"))
                text = raw.decode("ascii")
                self.assertIsNone(re.search(r"https?://", text))
                self.assertIsNone(re.search(TRACKERS, text, re.I))
                self.assertIsNone(re.search(BANNED, text), re.search(BANNED, text) and re.search(BANNED, text).group(0))
                self.assertNotIn("!", text)
                self.assertEqual(json.loads(text)["id"], path.stem)


class RenderTest(unittest.TestCase):
    def test_every_template_passes_the_strict_rules(self):
        for row in templates.catalog():
            with self.subTest(row["id"]):
                defn = templates.render(row["id"], minimal(row["id"]))
                self.assertEqual(defn["schema"], "factory@1")
                self.assertIs(defn["enabled"], False)
                self.assertEqual(defn["id"], row["id"])
                self.assertEqual(strict_problems(defn), [])
                self.assertEqual(templates.check(defn), [])
                text = json.dumps(defn, allow_nan=False)
                self.assertIsNone(templates.PLACEHOLDER.search(text))
                self.assertIsInstance(defn["limits"]["max_iterations"], int)

    def test_every_template_with_all_optional_steps_passes_too(self):
        for row in templates.catalog():
            answers = minimal(row["id"]) | {"focus": "Leave the public API alone."} if any(
                q["id"] == "focus" for q in row["questions"]) else minimal(row["id"])
            if any(q["id"] == "lint_command" for q in row["questions"]):
                answers["lint_command"] = ["ruff", "check", "."]
            with self.subTest(row["id"]):
                defn = templates.render(row["id"], answers)
                self.assertEqual(strict_problems(defn), [])
                if "focus" in answers:
                    self.assertIn("Leave the public API alone.", json.dumps(defn))

    @unittest.skipIf(factory_model is None or not hasattr(factory_model, "validate"), "factory_model is not available yet")
    def test_factory_model_finds_no_errors(self):
        for row in templates.catalog():
            for answers in (minimal(row["id"]), minimal(row["id"]) | ({"lint_command": ["ruff", "check", "."]}
                            if any(q["id"] == "lint_command" for q in row["questions"]) else {})):
                with self.subTest(row["id"]):
                    issues = factory_model.validate(templates.render(row["id"], answers))
                    self.assertEqual([i for i in issues if i["level"] == "error"], [])

    @unittest.skipIf(factory_model is None or not hasattr(factory_model, "validate"), "factory_model is not available yet")
    def test_factory_model_accepts_them_in_a_git_project(self):
        project = Path(tempfile.mkdtemp(prefix="awb-tpl-"))
        self.addCleanup(shutil.rmtree, project, ignore_errors=True)
        (project / ".git").mkdir()
        (project / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf8")
        for row in templates.catalog():
            with self.subTest(row["id"]):
                defn = templates.render(row["id"], minimal(row["id"]), project=str(project))
                issues = factory_model.validate(defn, project=str(project), planned=[templates.DEFAULT_RULES])
                self.assertEqual([i for i in issues if i["level"] == "error"], [])

    def test_answers_are_checked(self):
        base = minimal("issue-to-change")
        bad = [
            {"nope": 1},
            {"harness": "unknown-agent"},
            {"test_command": "/usr/bin/pytest -q"},
            {"test_command": ["C:\\tools\\py.exe"]},
            {"test_command": "pytest 'unclosed"},
            {"focus": "use {{harness}} here"},
            {"max_iterations": 0},
            {"max_iterations": True},
            {"apply_mode": "force-push"},
            {"repo": "../etc"},
            {"label": "a\nb"},
            {"rules_file": "../outside.md"},
            {"rules_file": ".git/config"},
            {"id": "Bad Id"},
            {"name": ""},
        ]
        for extra in bad:
            with self.subTest(extra), self.assertRaises(ValueError) as caught:
                templates.render("issue-to-change", base | extra)
            self.assertNotIn("\n", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            templates.render("failing-test-fixer", {})
        self.assertIn("test command", str(caught.exception))
        with self.assertRaises(ValueError):
            templates.render("mail-triage", {})
        with self.assertRaises(ValueError):
            templates.render("no-such-template", {})
        with self.assertRaises(ValueError):
            templates.render("issue-to-change", ["not", "an", "object"])

    def test_answers_fill_the_factory(self):
        defn = templates.render("issue-to-change", {
            "test_command": "pytest -q", "harness": "codex", "repo": "owner/name", "label": "ready", "authors": ["me"],
            "max_iterations": 5, "apply_mode": "files", "rules_file": "SECURITY.md", "id": "my-issues", "name": "My issues",
        })
        nodes = {n["id"]: n for n in defn["nodes"]}
        self.assertEqual((defn["id"], defn["name"]), ("my-issues", "My issues"))
        self.assertEqual(nodes["n5"]["config"]["argv"], ["pytest", "-q"])
        self.assertEqual(nodes["n1"]["config"] | {}, {"events": "issues", "repo": "owner/name", "label": "ready",
                                                       "authors": ["me"], "poll_seconds": 300})
        self.assertEqual(nodes["n4"]["config"]["harness"], "codex")
        self.assertEqual({m["harness"] for m in nodes["n7"]["config"]["members"]}, {"codex"}, "the reviewer copies the worker")
        self.assertEqual(nodes["n10"]["config"]["mode"], "files")
        self.assertEqual(defn["limits"]["max_iterations"], 5)
        self.assertEqual(defn["security"]["rules_file"], "SECURITY.md")
        other = templates.render("issue-to-change", minimal("issue-to-change") | {"harness": "codex", "reviewer": "claude"})
        council = next(n for n in other["nodes"] if n["type"] == "council")
        self.assertEqual({m["harness"] for m in council["config"]["members"]}, {"claude"})
        self.assertEqual(next(n for n in other["nodes"] if n["type"] == "gate.security")["config"]["reviewer"], "claude")

    def test_optional_lint_step_is_dropped_and_joined(self):
        without = templates.render("issue-to-change", minimal("issue-to-change"))
        ids = {n["id"] for n in without["nodes"]}
        self.assertNotIn("n6", ids)
        self.assertTrue(any(e["from"] == "n5" and e["from_port"] == "pass" and e["to"] == "n7" for e in without["edges"]))
        self.assertFalse(any("n6" in (e["from"], e["to"]) for e in without["edges"]))
        with_lint = templates.render("issue-to-change", minimal("issue-to-change") | {"lint_command": "ruff check ."})
        lint = next(n for n in with_lint["nodes"] if n["id"] == "n6")
        self.assertEqual(lint["config"]["argv"], ["ruff", "check", "."])

    def test_schedule_folder_and_mail_answers(self):
        sweep = templates.render("security-sweep", {"mode": "daily", "time": "07:15", "weekdays_only": True})
        self.assertEqual(sweep["nodes"][0]["config"], {"mode": "daily", "every_minutes": 10080, "at": "07:15", "weekdays_only": True})
        dropped = templates.render("dropped-file-processor", {"folder": "drop/here", "glob": "*.pdf,*.docx", "settle": 30,
                                                               "events": "new-or-changed", "task": "List the action items."})
        config = dropped["nodes"][0]["config"]
        self.assertEqual((config["folder"], config["glob"], config["settle_seconds"], config["events"]),
                         ("drop/here", "*.pdf,*.docx", 30, "new-or-changed"))
        self.assertIn("List the action items.", dropped["nodes"][1]["config"]["prompt"])
        triage = templates.render("mail-triage", {"account": "box", "senders": ["help@customer.invalid"], "subject": "Ticket"})
        config = triage["nodes"][0]["config"]
        self.assertEqual((config["account"], config["senders"], config["subject_contains"], config["mark_read"]),
                         ("box", ["help@customer.invalid"], "Ticket", False))

    def test_renders_are_independent_copies(self):
        first = templates.render("security-sweep", {})
        first["nodes"][0]["config"]["mode"] = "changed"
        second = templates.render("security-sweep", {})
        self.assertEqual(second["nodes"][0]["config"]["mode"], "interval")

    def test_template_details_take_defaults_from_a_scan(self):
        project = Path(tempfile.mkdtemp(prefix="awb-tpl-"))
        self.addCleanup(shutil.rmtree, project, ignore_errors=True)
        (project / "Cargo.toml").write_text("[package]\nname = 'x'\n", encoding="utf8")
        detail = templates.template("refactor-loop", project=str(project))
        questions = {q["id"]: q for q in detail["questions"]}
        self.assertEqual(questions["test_command"]["default"], ["cargo", "test"])
        self.assertEqual(questions["lint_command"]["default"], ["cargo", "clippy"])
        self.assertEqual(questions["rules_file"]["default"], templates.DEFAULT_RULES)
        defn = templates.render("refactor-loop", {}, project=str(project))
        self.assertEqual(next(n for n in defn["nodes"] if n["id"] == "n4")["config"]["argv"], ["cargo", "test"])


class PromptTest(unittest.TestCase):
    def rendered(self):
        for row in templates.catalog():
            answers = minimal(row["id"])
            if any(q["id"] == "lint_command" for q in row["questions"]):
                answers["lint_command"] = ["ruff", "check", "."]
            yield row, templates.render(row["id"], answers)

    def test_agent_prompts_have_role_input_output_and_stop(self):
        for row, defn in self.rendered():
            for node in defn["nodes"]:
                config = node["config"]
                with self.subTest(template=row["id"], node=node["id"]):
                    if node["type"] == "agent":
                        prompt = config["prompt"]
                        for part in ("Role:", "Input:", "Output:", "Stop:"):
                            self.assertIn(part, prompt)
                        self.assertGreater(len(prompt), 400)
                        self.assertLessEqual(len(prompt), 20000)
                        self.assertTrue(config["role"])
                        if config["access"] == "write":
                            self.assertIn("worktree", prompt)
                            self.assertRegex(prompt, r"Do not commit")
                            self.assertIn("Rules:", prompt)
                            self.assertIn("Change only", prompt)
                        else:
                            self.assertIn("cannot change them", prompt)
                    if node["type"] == "quarantine":
                        self.assertIn(config["shape"], SHAPES)
                        self.assertIn("untrusted", config["prompt"])
                        self.assertIn("Stop:", config["prompt"])
                        self.assertLessEqual(len(config["prompt"]), 4000)

    def test_reviewers_answer_with_the_strict_verdict_shape(self):
        for row, defn in self.rendered():
            members, gates = [], []
            for node in defn["nodes"]:
                if node["type"] == "council":
                    members += [m["prompt"] for m in node["config"]["members"]]
                    self.assertLessEqual(node["config"]["quorum"], len(node["config"]["members"]))
                if node["type"] == "gate.security":
                    gates.append(node["config"]["reviewer_prompt"])
                    self.assertEqual(node["config"]["reviewer"], "claude")
            self.assertTrue(gates, row["id"])
            for prompt in members:
                with self.subTest(row["id"]):
                    self.assertIn('{"pass": true, "findings": [{"severity": "warn", "path": "src/module.py", "message":', prompt)
                    self.assertIn("takes precedence", prompt, "the format attached by the engine wins over the example")
                    for word in ('"block"', '"warn"', "Role:", "Input:", "Stop:", "Approve (pass true, or vote approve)"):
                        self.assertIn(word, prompt)
                    self.assertNotIn('"info"', prompt, "the enforced formats accept only block and warn")
                    self.assertLessEqual(len(prompt), 8000)
            for prompt in gates:
                with self.subTest(row["id"]):
                    self.assertIn("block finding", prompt)
                    self.assertNotIn("Output:", prompt, "the gate attaches its own answer format")
                    self.assertLessEqual(len(prompt), 8000)

    @unittest.skipIf(factory_model is None, "factory_model is not available yet")
    def test_member_answers_in_the_fallback_shape_count_as_votes(self):
        try:
            import factory_gates
        except ImportError:
            self.skipTest("factory_gates is not available yet")
        votes = [{"ok": True, "json": {"pass": True, "findings": []}},
                 {"ok": True, "json": {"pass": False, "findings": [{"severity": "block", "path": "a.py", "message": "Broken."}]}}]
        decided = factory_gates.council_decide(votes, 1)
        self.assertTrue(decided["pass"])
        self.assertEqual((decided["tally"]["approve"], decided["tally"]["reject"]), (1, 1))

    def test_write_steps_never_see_untrusted_text_directly(self):
        for row, defn in self.rendered():
            trigger = defn["nodes"][0]
            if trigger["type"] not in UNTRUSTED:
                continue
            first = [e["to"] for e in defn["edges"] if e["from"] == trigger["id"]]
            kinds = {n["id"]: n["type"] for n in defn["nodes"]}
            self.assertEqual([kinds[n] for n in first], ["quarantine"], row["id"])


class LoaderTest(unittest.TestCase):
    def broken(self, change, template_id="security-sweep"):
        root = Path(tempfile.mkdtemp(prefix="awb-tpls-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        data = json.loads((templates.TEMPLATES_DIR / f"{template_id}.json").read_text(encoding="utf8"))
        change(data)
        (root / f"{template_id}.json").write_text(json.dumps(data), encoding="utf8")
        return root

    def test_flawed_templates_are_reported_and_skipped(self):
        def unknown(data):
            data["extra"] = 1

        def placeholder(data):
            data["factory"]["nodes"][1]["name"] = "{{nobody}}"

        def wrong_id(data):
            data["id"] = "other"

        def embedded_list(data):
            data["factory"]["nodes"][1]["name"] = "Days {{weekdays_only}}"

        def bad_kind(data):
            data["questions"][0]["kind"] = "colour"

        def bad_optional(data):
            data["optional"] = [{"node": "n99", "when": "mode", "bypass": "pass"}]

        def bad_default(data):
            data["questions"][0]["default"] = "hourly"

        def bad_copy(data):
            data["questions"].append({"id": "copy", "label": "Copy", "kind": "harness", "default": "@nobody", "help": "x"})

        for change in (unknown, placeholder, wrong_id, embedded_list, bad_kind, bad_optional, bad_default, bad_copy):
            root = self.broken(change)
            with self.subTest(change.__name__):
                with self.assertRaises(ValueError) as caught:
                    templates.load_template("security-sweep", root)
                self.assertIn("factory_templates/security-sweep.json", str(caught.exception))
                self.assertEqual(templates.catalog(root), [])

    def test_unreadable_files(self):
        root = Path(tempfile.mkdtemp(prefix="awb-tpls-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / "broken.json").write_text("{not json", encoding="utf8")
        (root / "huge.json").write_bytes(b" " * (templates.MAX_TEMPLATE + 10))
        (root / "Bad_Name.json").write_text("{}", encoding="utf8")
        self.assertEqual(templates.catalog(root), [])
        for name in ("broken", "huge"):
            with self.assertRaises(ValueError):
                templates.load_template(name, root)
        for name in ("../x", "Bad_Name", None, "a" * 60):
            with self.assertRaises(ValueError):
                templates.load_template(name, root)


class CheckTest(unittest.TestCase):
    def factory(self, nodes, edges, trigger="trigger.manual"):
        return {
            "schema": "factory@1", "id": "t", "name": "T", "enabled": False,
            "nodes": [{"id": "n1", "type": trigger, "config": {}}] + [{"id": i, "type": k, "config": c} for i, k, c in nodes],
            "edges": [{"id": f"e{n}", "from": a, "from_port": p, "to": b, "to_port": "in", "loop": loop}
                      for n, (a, p, b, loop) in enumerate(edges, 1)],
        }

    def codes(self, defn):
        return sorted({e["code"] for e in templates.check(defn)})

    def test_local_check_catches_each_rule(self):
        writer = ("w", "agent", {"access": "write", "prompt": "x"})
        gate = ("g", "gate.security", {})
        ok = ("a", "gate.approval", {})
        apply = ("p", "apply", {})
        good = self.factory([writer, gate, ok, apply],
                            [("n1", "out", "w", False), ("w", "out", "g", False), ("g", "pass", "a", False), ("a", "approved", "p", False)])
        self.assertEqual(self.codes(good), [])
        self.assertEqual(strict_problems(good), [])
        missing = self.factory([writer, apply], [("n1", "out", "w", False), ("w", "out", "p", False)])
        self.assertEqual(self.codes(missing), ["gate-missing"])
        self.assertTrue(strict_problems(missing))
        backwards = self.factory([writer, gate, ok, apply],
                                 [("n1", "out", "w", False), ("w", "out", "a", False), ("a", "approved", "g", False), ("g", "pass", "p", False)])
        self.assertEqual(self.codes(backwards), ["gate-missing"])
        self.assertTrue(strict_problems(backwards))
        through_fail = self.factory([writer, gate, ok, apply],
                                    [("n1", "out", "w", False), ("w", "out", "g", False), ("g", "fail", "a", False), ("a", "approved", "p", False)])
        self.assertEqual(self.codes(through_fail), ["gate-missing"])
        tainted = copy.deepcopy(good)
        tainted["nodes"][0]["type"] = "trigger.slack"
        self.assertEqual(self.codes(tainted), ["taint"])
        self.assertTrue(strict_problems(tainted))
        cycle = self.factory([writer, ("c", "command", {"argv": ["pytest"]})],
                             [("n1", "out", "w", False), ("w", "out", "c", False), ("c", "fail", "w", False)])
        self.assertIn("cycle", self.codes(cycle))
        looped = self.factory([writer, ("c", "command", {"argv": ["pytest"]})],
                              [("n1", "out", "w", False), ("w", "out", "c", False), ("c", "fail", "w", True)])
        self.assertNotIn("cycle", self.codes(looped))
        ports = self.factory([writer], [("n1", "pass", "w", False)])
        self.assertEqual(self.codes(ports), ["edge-port"])
        two = self.factory([("t2", "trigger.manual", {})], [("n1", "out", "t2", False)])
        self.assertEqual(self.codes(two), ["trigger-count"])
        lonely = self.factory([writer, ("x", "agent", {"access": "read"})], [("n1", "out", "w", False)])
        self.assertIn("unreachable", self.codes(lonely))
        noargv = self.factory([("c", "command", {"argv": []})], [("n1", "out", "c", False)])
        self.assertEqual(self.codes(noargv), ["command-argv"])


class ScanTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="awb-scan-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def write(self, rel, text=""):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf8")

    def test_python_project_with_pytest_and_ruff(self):
        self.write("pyproject.toml", "[project]\nname='x'\n[tool.pytest.ini_options]\naddopts='-q'\n[tool.ruff]\nline-length=100\n")
        for name in ("app.py", "lib.py", "tests/test_app.py"):
            self.write(name, "print(1)\n")
        self.write(".git/HEAD", "ref: refs/heads/main\n")
        self.write("AGENTS.md", "# Agents\n")
        self.write(".github/copilot-instructions.md", "x")
        found = templates.scan(str(self.root))
        self.assertEqual(set(found) - {"github_repo"}, {"git", "languages", "test_commands", "lint_commands",
                                                        "instruction_files", "has_rules", "suggested", "notes"})
        self.assertTrue(found["git"])
        self.assertEqual(found["languages"][0], "Python")
        self.assertEqual(found["test_commands"], [["python", "-m", "pytest"]])
        self.assertEqual(found["lint_commands"], [["ruff", "check", "."]])
        self.assertEqual(found["instruction_files"], ["AGENTS.md", ".github/copilot-instructions.md"])
        self.assertFalse(found["has_rules"])
        self.assertIn("failing-test-fixer", found["suggested"])
        self.assertTrue(set(found["suggested"]) <= {row["id"] for row in templates.catalog()})
        self.assertTrue(any("factory-security.md" in note for note in found["notes"]))
        json.dumps(found, allow_nan=False)

    def test_uv_unittest_and_rules(self):
        self.write("uv.lock", "")
        self.write("pyproject.toml", "[project]\nname='x'\n")
        self.write("tests/test_one.py", "")
        self.write(".agent-workbench/factory-security.md", "FS-001 ...\n")
        self.write("SECURITY.md", "# Security\n")
        found = templates.scan(str(self.root))
        self.assertEqual(found["test_commands"], [["uv", "run", "python", "-m", "unittest", "discover", "-s", "tests"]])
        self.assertTrue(found["has_rules"])
        self.assertFalse(found["git"])
        self.assertFalse(any("SECURITY.md exists" in note for note in found["notes"]))
        self.assertTrue(any("not a git repository" in note for note in found["notes"]))
        writers = {row["id"] for row in templates.catalog() if not row["read_only"]}
        self.assertFalse(set(found["suggested"]) & writers)
        self.assertIn("security-sweep", found["suggested"])

    def test_node_project(self):
        self.write("package.json", json.dumps({"scripts": {"test": "vitest run", "lint": "eslint .", "typecheck": "tsc -p ."}}))
        self.write("pnpm-lock.yaml", "")
        self.write("tsconfig.json", "{}")
        for name in ("src/a.ts", "src/b.ts", "src/c.ts"):
            self.write(name, "")
        found = templates.scan(str(self.root))
        self.assertEqual(found["test_commands"], [["pnpm", "test"]])
        self.assertEqual(found["lint_commands"], [["pnpm", "run", "lint"], ["pnpm", "run", "typecheck"]])
        self.assertEqual(found["languages"][:2], ["JavaScript", "TypeScript"])

    def test_npm_placeholder_test_script_is_ignored(self):
        self.write("package.json", json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}}))
        found = templates.scan(str(self.root))
        self.assertEqual(found["test_commands"], [])

    def test_other_ecosystems(self):
        self.write("go.mod", "module x\n")
        self.write("Makefile", "build:\n\tgo build\ntest:\n\tgo test ./...\nlint:\n\tgolangci-lint run\n")
        self.write(".golangci.yml", "")
        found = templates.scan(str(self.root))
        self.assertEqual(found["test_commands"], [["go", "test", "./..."], ["make", "test"]])
        self.assertEqual(found["lint_commands"], [["go", "vet", "./..."], ["golangci-lint", "run"], ["make", "lint"]])
        self.assertIn("Go", found["languages"])

    def test_github_remote_and_parent_repository(self):
        self.write(".git/config", '[remote "origin"]\n\turl = git@github.com:owner/project.git\n')
        child = self.root / "sub"
        child.mkdir()
        found = templates.scan(str(child))
        self.assertTrue(found["git"])
        self.assertEqual(found["github_repo"], "owner/project")
        self.assertTrue(any("parent folder" in note for note in found["notes"]))
        top = templates.scan(str(self.root))
        self.assertEqual(top["github_repo"], "owner/project")
        self.assertNotIn("issue-to-change", top["suggested"], "no test command was found")

    def test_large_or_broken_manifests_are_ignored(self):
        self.write("package.json", "{" + " " * (templates.MAX_MANIFEST + 5) + "}")
        self.write("pyproject.toml", "this is [not toml")
        self.write("Cargo.toml", "")
        found = templates.scan(str(self.root))
        self.assertEqual(found["test_commands"], [["cargo", "test"]])

    def test_cursor_rules_folder_and_claude_file(self):
        (self.root / ".cursor" / "rules").mkdir(parents=True)
        self.write("CLAUDE.md", "x")
        self.write(".claude/CLAUDE.md", "x")
        found = templates.scan(str(self.root))
        self.assertEqual(found["instruction_files"], ["CLAUDE.md", ".claude/CLAUDE.md", ".cursor/rules"])

    def test_missing_project_is_refused(self):
        with self.assertRaises(ValueError):
            templates.scan(str(self.root / "missing"))


if __name__ == "__main__":
    unittest.main()
