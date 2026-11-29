"""factory@1: the node catalogue, strict schema, the gate, taint and loop rules, and storage in the project folder."""

import atexit
import copy
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

if "WORKBENCH_DATA" not in os.environ:
    os.environ["WORKBENCH_DATA"] = tempfile.mkdtemp(prefix="awb-test-")
    atexit.register(shutil.rmtree, os.environ["WORKBENCH_DATA"], ignore_errors=True)

import factory_model as model  # noqa: E402
import paths  # noqa: E402

TABLE = {
    "trigger.manual": ("none", ["out"]),
    "trigger.folder": ("none", ["out"]),
    "trigger.schedule": ("none", ["out"]),
    "trigger.webhook": ("none", ["out"]),
    "trigger.slack": ("none", ["out"]),
    "trigger.mail": ("none", ["out"]),
    "trigger.github": ("none", ["out"]),
    "quarantine": ("read", ["out"]),
    "agent": ("read", ["out"]),
    "command": ("read", ["pass", "fail"]),
    "council": ("read", ["pass", "fail"]),
    "gate.security": ("read", ["pass", "fail"]),
    "gate.approval": ("none", ["approved", "rejected"]),
    "apply": ("write-project", ["out"]),
    "output.note": ("write-project", ["out"]),
    "output.message": ("external", ["out"]),
}
TRIGGER_CONFIG = {
    "trigger.manual": {},
    "trigger.folder": {},
    "trigger.schedule": {},
    "trigger.webhook": {},
    "trigger.slack": {"account": "slack-team", "channel": "C0123456789"},
    "trigger.mail": {"account": "mail-work"},
    "trigger.github": {},
}
WRITE = {"access": "write", "prompt": "Make the change."}
READ = {"access": "read", "prompt": "Look at the change."}
MESSAGE = {"service": "slack", "account": "slack-team", "target": "C0123456789"}


def node(ident, kind, **config):
    return {"id": ident, "type": kind, "name": ident.capitalize(), "x": 0, "y": 0, "config": config}


def edge(source, target, port=None, loop=False):
    found = {"from": source, "to": target, "loop": loop}
    if port:
        found["from_port"] = port
    return found


def factory(nodes, edges, **top):
    return {"schema": model.SCHEMA, "id": "test-factory", "name": "Test factory", "nodes": nodes, "edges": edges} | top


def chain(trigger="trigger.manual", tail=("p", "apply", {})):
    """Trigger, writing agent, security gate (fail loops back), approval, and an output step."""
    ident, kind, config = tail
    return factory(
        [
            node("t", trigger, **TRIGGER_CONFIG.get(trigger, {})),
            node("w", "agent", **WRITE),
            node("s", "gate.security"),
            node("a", "gate.approval"),
            node(ident, kind, **config),
        ],
        [
            edge("t", "w"),
            edge("w", "s"),
            edge("s", "a", "pass"),
            edge("s", "w", "fail", loop=True),
            edge("a", ident, "approved"),
        ],
    )


def codes(defn, level="error", **kwargs):
    return [i["code"] for i in model.validate(defn, **kwargs) if i["level"] == level]


def errors_at(defn, ident):
    return [i["code"] for i in model.validate(defn) if i["level"] == "error" and i["node"] == ident]


class CatalogTest(unittest.TestCase):
    def test_every_type_of_the_contract_is_listed_with_its_effect_and_ports(self):
        self.assertEqual(list(model.NODE_TYPES), list(TABLE))
        for kind, (effect, outs) in TABLE.items():
            entry = model.NODE_TYPES[kind]
            self.assertEqual(entry["type"], kind)
            self.assertEqual(entry["effect"], effect, kind)
            self.assertEqual(entry["ports"]["out"], outs, kind)
            self.assertEqual(entry["ports"]["in"], [] if kind.startswith("trigger.") else ["in"], kind)
            self.assertEqual(set(entry["port_labels"]), {*entry["ports"]["in"], *outs})
            for key in ("label", "group", "summary"):
                self.assertTrue(entry[key].strip(), (kind, key))
            self.assertIs(entry["trigger"], kind.startswith("trigger."))
            self.assertIs(entry["untrusted"], kind in model.UNTRUSTED_TRIGGERS)

    def test_untrusted_triggers_are_the_four_from_outside(self):
        self.assertEqual(
            set(model.UNTRUSTED_TRIGGERS),
            {"trigger.webhook", "trigger.slack", "trigger.mail", "trigger.github"},
        )

    def test_every_field_describes_itself_for_an_inspector_form(self):
        kinds = {"text", "textarea", "int", "bool", "choice", "list", "argv", "path", "glob", "account",
                 "members", "json", "time", "branch", "filename"}
        specs = [(kind, key, spec) for kind, entry in model.NODE_TYPES.items() for key, spec in entry["config"].items()]
        specs += [("limits", key, spec) for key, spec in model.LIMIT_FIELDS.items()]
        specs += [("security", key, spec) for key, spec in model.SECURITY_FIELDS.items()]
        specs += [("member", key, spec) for key, spec in model.NODE_TYPES["council"]["config"]["members"]["item"].items()]
        for owner, key, spec in specs:
            where = f"{owner}.{key}"
            self.assertIn(spec["kind"], kinds, where)
            self.assertTrue(spec["label"].strip(), where)
            self.assertTrue(spec["help"].strip().endswith("."), where)
            self.assertIsInstance(spec["required"], bool, where)
            self.assertIn("default", spec, where)
            if spec["kind"] == "choice":
                self.assertIn(spec["default"], spec["choices"], where)
            if spec["kind"] == "int":
                self.assertLessEqual(spec["min"], spec["default"], where)
                self.assertLessEqual(spec["default"], spec["max"], where)
            if "when" in spec:
                for other, value in spec["when"].items():
                    self.assertIn(value, model.NODE_TYPES[owner]["config"][other]["choices"], where)
            empty_required = spec["required"] and spec["default"] in ("", [])
            if not empty_required:
                self.assertIsNone(model._value_problem(spec, spec["default"]), where)

    def test_catalogue_is_plain_json_and_handed_out_as_a_copy(self):
        json.dumps(model.catalog(), allow_nan=False)
        json.dumps(model.QUARANTINE_SHAPES, allow_nan=False)
        rows = model.catalog()
        rows[0]["label"] = "changed"
        self.assertNotEqual(model.NODE_TYPES["trigger.manual"]["label"], "changed")

    def test_agent_choices_list_the_harness_ids_and_mock(self):
        self.assertEqual(
            model.NODE_TYPES["agent"]["config"]["harness"]["choices"],
            ["claude", "codex", "omp", "opencode", "pi", "hermes", "mock"],
        )

    def test_quarantine_shapes_are_closed_objects(self):
        for name, shape in model.QUARANTINE_SHAPES.items():
            self.assertFalse(shape["additionalProperties"], name)
            self.assertEqual(sorted(shape["required"]), sorted(shape["properties"]), name)

    def test_effect_of_an_agent_follows_its_access_and_is_writing_when_unclear(self):
        self.assertEqual(model.node_effect(node("a", "agent", access="read")), "read")
        self.assertEqual(model.node_effect(node("a", "agent", access="write")), "write-worktree")
        self.assertEqual(model.node_effect(node("a", "agent", access="admin")), "write-worktree")
        self.assertEqual(model.node_effect({"type": "agent", "config": "x"}), "write-worktree")
        self.assertEqual(model.node_effect({"type": ["agent"]}), "none")


class SchemaTest(unittest.TestCase):
    def test_a_full_chain_is_valid(self):
        self.assertEqual(codes(chain()), [])
        self.assertEqual(model.validate(model.blank()), [])

    def test_issue_shape(self):
        issue = model.validate(factory([], []))[0]
        self.assertEqual(set(issue), {"level", "node", "edge", "field", "code", "message"})
        self.assertTrue(issue["message"].endswith("."))

    def test_unknown_keys_are_rejected_everywhere(self):
        top = chain() | {"view": {}}
        self.assertIn("unknown-key", codes(top))
        defn = chain()
        defn["nodes"][1]["disabled"] = False
        self.assertIn("unknown-key", codes(defn))
        defn = chain()
        defn["nodes"][1]["config"]["model"] = "big"
        self.assertIn("unknown-key", codes(defn))
        defn = chain()
        defn["edges"][0]["label"] = "go"
        self.assertIn("unknown-key", codes(defn))
        defn = chain(notes=None) if False else chain()
        defn["notes"] = [{"id": "s1", "x": 0, "y": 0, "w": 240, "h": 160, "text": "hi", "color": 2}]
        self.assertIn("unknown-key", codes(defn))
        defn = chain()
        defn["limits"] = {"max_iterations": 3, "budget": 5}
        self.assertIn("unknown-key", codes(defn))

    def test_unknown_node_type_is_rejected(self):
        defn = chain()
        defn["nodes"].append(node("x", "http.request"))
        self.assertIn("unknown-type", codes(defn))

    def test_factory_ids(self):
        for good in ("a", "issue-to-change", "x1-2y", "a" * 48):
            self.assertNotIn("bad-id", codes(chain() | {"id": good}), good)
        for bad in ("A", "a--b", "-a", "a-", "a_b", "a b", "a" * 49, "", 7, None, "../x"):
            self.assertIn("bad-id", codes(chain() | {"id": bad}), bad)

    def test_schema_must_be_factory_at_1(self):
        self.assertIn("schema", codes(chain() | {"schema": "factory@2"}))

    def test_whole_value_problems(self):
        self.assertEqual(codes([]), ["not-object"])
        self.assertEqual(codes(chain() | {"description": {1, 2}}), ["not-json"])
        self.assertEqual(codes(chain() | {"description": float("nan")}), ["not-json"])
        big = chain() | {"description": "x" * (model.MAX_FILE + 1)}
        self.assertEqual(codes(big), ["too-large"])

    def test_text_rules(self):
        defn = chain()
        defn["nodes"][1]["config"]["prompt"] = "Line one\nLine two\twith a tab."
        self.assertEqual(codes(defn), [])
        defn["nodes"][1]["config"]["prompt"] = "Fix it" + chr(0x202E) + "dlrow"
        self.assertIn("bad-value", codes(defn))
        defn["nodes"][1]["config"]["prompt"] = "Fix" + chr(0x200B) + "it"
        self.assertIn("bad-value", codes(defn))
        defn["nodes"][1]["config"]["prompt"] = "   "
        self.assertIn("bad-value", codes(defn))
        defn = chain()
        defn["nodes"][1]["name"] = "Bad\x07name"
        self.assertIn("bad-name", codes(defn))
        self.assertIn("bad-name", codes(chain() | {"name": "a\nb"}))

    def test_node_and_edge_structure(self):
        defn = chain()
        defn["nodes"][2]["id"] = "w"
        self.assertIn("duplicate-id", codes(defn))
        defn = chain()
        defn["edges"].append(edge("w", "ghost"))
        self.assertIn("missing-step", codes(defn))
        defn = chain()
        defn["edges"].append(edge("s", "a", "maybe"))
        self.assertIn("bad-port", codes(defn))
        defn = chain()
        defn["edges"].append(edge("w", "t"))
        self.assertIn("bad-port", codes(defn))
        defn = chain()
        defn["edges"].append(edge("t", "w"))
        self.assertIn("duplicate-edge", codes(defn))
        defn = chain()
        del defn["edges"][2]["from_port"]
        self.assertIn("bad-port", codes(defn))
        defn = chain()
        defn["edges"][0]["loop"] = "yes"
        self.assertIn("bad-value", codes(defn))
        defn = chain()
        defn["nodes"][0]["x"] = float("inf")
        self.assertIn("not-json", codes(defn))
        defn = chain()
        defn["nodes"][0]["x"] = 10**9
        self.assertIn("bad-position", codes(defn))

    def test_hostile_values_never_crash_validation(self):
        junk = [None, 1, "x", [], {}, [1], {"a": [1]}, True, 1.5]
        base = chain()
        for value in junk:
            for path in (
                ("nodes",),
                ("edges",),
                ("notes",),
                ("limits",),
                ("security",),
                ("nodes", 0),
                ("nodes", 1, "config"),
                ("nodes", 1, "id"),
                ("nodes", 1, "type"),
                ("nodes", 1, "config", "access"),
                ("edges", 0),
                ("edges", 0, "id"),
                ("edges", 0, "from"),
                ("edges", 0, "to"),
                ("edges", 0, "from_port"),
            ):
                defn = copy.deepcopy(base)
                holder = defn
                for step in path[:-1]:
                    holder = holder[step]
                holder[path[-1]] = value
                found = model.validate(defn)
                self.assertIsInstance(found, list, (path, value))
                model.normalise(defn)

    def test_normalise_fills_defaults_and_keeps_unknown_keys(self):
        raw = {
            "schema": model.SCHEMA,
            "id": "x",
            "name": "X",
            "nodes": [{"id": "t", "type": "trigger.manual"}, {"id": "c", "type": "command", "config": {"argv": ["pytest"], "odd": 1}}],
            "edges": [{"from": "t", "to": "c"}],
            "extra": True,
        }
        found = model.normalise(raw)
        self.assertEqual(list(found)[: len(model.TOP_KEYS)], list(model.TOP_KEYS))
        self.assertEqual(found["limits"], model.defaults()["limits"])
        self.assertEqual(found["security"]["rules_file"], model.RULES_FILE)
        self.assertIs(found["enabled"], False)
        self.assertEqual(found["nodes"][0]["name"], "Start by hand")
        self.assertEqual(found["nodes"][1]["config"]["timeout_minutes"], 10)
        self.assertEqual(found["nodes"][1]["config"]["odd"], 1)
        self.assertEqual(found["edges"][0], {"id": "e1", "from": "t", "from_port": "out", "to": "c", "to_port": "in", "loop": False})
        self.assertTrue(found["extra"])
        self.assertEqual(model.normalise(found), found)
        self.assertNotIn("limits", raw)

    def test_two_port_steps_need_an_explicit_port(self):
        defn = factory(
            [node("t", "trigger.manual"), node("c", "command", argv=["pytest"]), node("n", "agent", **READ)],
            [edge("t", "c"), {"from": "c", "to": "n"}],
        )
        self.assertNotIn("from_port", model.normalise(defn)["edges"][1])
        self.assertIn("bad-port", codes(defn))

    def test_validate_does_not_change_its_input(self):
        defn = chain()
        before = copy.deepcopy(defn)
        model.validate(defn)
        self.assertEqual(defn, before)

    def test_notes(self):
        defn = chain()
        defn["notes"] = [{"id": "s1", "x": 0, "y": 0, "w": 240, "h": 160, "text": "Read me.\nTwo lines."}]
        self.assertEqual(codes(defn), [])
        defn["notes"][0]["w"] = 10
        self.assertIn("bad-note", codes(defn))
        defn["notes"] = [{"id": "s1", "x": 0, "y": 0, "w": 240, "h": 160, "text": "a"}] * 2
        self.assertIn("bad-note", codes(defn))

    def test_new_id(self):
        self.assertEqual(model.new_id("Issue to reviewed change!"), "issue-to-reviewed-change")
        self.assertEqual(model.new_id("Fix", {"fix", "fix-2"}), "fix-3")
        made = model.new_id("")
        self.assertRegex(made, r"^factory-[0-9a-f]{6}$")
        long = model.new_id("x" * 60, {"x" * 40})
        self.assertLessEqual(len(long), model.MAX_ID)
        self.assertTrue(model.ID.fullmatch(long))
        self.assertTrue(model.ID.fullmatch(model.new_id("Ünïcödé café")))


class GateRuleTest(unittest.TestCase):
    def test_security_then_approval_before_every_output(self):
        for tail in (("p", "apply", {}), ("o", "output.note", {}), ("m", "output.message", MESSAGE)):
            self.assertEqual(codes(chain(tail=tail)), [], tail)

    def test_no_gates(self):
        defn = factory([node("t", "trigger.manual"), node("w", "agent", **WRITE), node("p", "apply")], [edge("t", "w"), edge("w", "p")])
        self.assertEqual(errors_at(defn, "p"), ["gate-missing"])

    def test_security_without_approval(self):
        defn = factory(
            [node("t", "trigger.manual"), node("w", "agent", **WRITE), node("s", "gate.security"), node("p", "apply")],
            [edge("t", "w"), edge("w", "s"), edge("s", "p", "pass")],
        )
        self.assertEqual(errors_at(defn, "p"), ["approval-missing"])

    def test_approval_without_security(self):
        defn = factory(
            [node("t", "trigger.manual"), node("w", "agent", **WRITE), node("a", "gate.approval"), node("p", "apply")],
            [edge("t", "w"), edge("w", "a"), edge("a", "p", "approved")],
        )
        self.assertEqual(errors_at(defn, "p"), ["gate-missing"])

    def test_approval_before_security(self):
        defn = factory(
            [node("t", "trigger.manual"), node("w", "agent", **WRITE), node("a", "gate.approval"), node("s", "gate.security"), node("p", "apply")],
            [edge("t", "w"), edge("w", "a"), edge("a", "s", "approved"), edge("s", "p", "pass")],
        )
        self.assertEqual(errors_at(defn, "p"), ["approval-before-security"])

    def test_gates_on_a_side_branch(self):
        defn = factory(
            [node("t", "trigger.manual"), node("w", "agent", **WRITE), node("s", "gate.security"), node("a", "gate.approval"), node("p", "apply")],
            [edge("t", "w"), edge("w", "s"), edge("s", "a", "pass"), edge("w", "p")],
        )
        self.assertEqual(errors_at(defn, "p"), ["gate-missing"])

    def test_output_reachable_by_a_second_path(self):
        defn = chain()
        defn["edges"].append(edge("w", "p"))
        self.assertIn("gate-missing", errors_at(defn, "p"))
        defn = chain()
        defn["edges"].append(edge("s", "p", "pass"))
        self.assertIn("approval-missing", errors_at(defn, "p"))
        defn = chain(tail=("m", "output.message", MESSAGE))
        defn["nodes"].append(node("r", "agent", **READ))
        defn["edges"] += [edge("t", "r"), edge("r", "m")]
        self.assertIn("gate-missing", errors_at(defn, "m"))

    def test_failed_or_rejected_gates_do_not_count(self):
        defn = chain()
        defn["edges"][2] = edge("s", "a", "fail")
        defn["edges"][3] = edge("s", "w", "pass", loop=True)
        self.assertIn("gate-missing", errors_at(defn, "p"))
        defn = chain()
        defn["edges"][4] = edge("a", "p", "rejected")
        self.assertIn("gate-missing", errors_at(defn, "p"))
        defn = factory(
            [node("t", "trigger.manual"), node("w", "agent", **WRITE), node("s1", "gate.security"), node("s2", "gate.security"),
             node("a", "gate.approval"), node("p", "apply")],
            [edge("t", "w"), edge("w", "s1"), edge("s1", "s2", "pass"), edge("s2", "a", "fail"), edge("a", "p", "approved")],
        )
        self.assertNotEqual(errors_at(defn, "p"), [])

    def test_editing_after_the_gates_makes_them_stale(self):
        defn = chain()
        defn["nodes"].append(node("w2", "agent", **WRITE))
        defn["edges"][4] = edge("a", "w2", "approved")
        defn["edges"].append(edge("w2", "p"))
        self.assertEqual(errors_at(defn, "p"), ["write-after-gate"])
        defn = factory(
            [node("t", "trigger.manual"), node("w", "agent", **WRITE), node("s", "gate.security"), node("w2", "agent", **WRITE),
             node("a", "gate.approval"), node("p", "apply")],
            [edge("t", "w"), edge("w", "s"), edge("s", "w2", "pass"), edge("w2", "a"), edge("a", "p", "approved")],
        )
        self.assertEqual(errors_at(defn, "p"), ["write-after-gate"])

    def test_loop_edges_cannot_skip_a_gate(self):
        defn = chain()
        defn["nodes"].append(node("w2", "agent", **WRITE))
        defn["edges"] += [edge("a", "w2", "rejected", loop=True), edge("w2", "a")]
        self.assertEqual(errors_at(defn, "p"), ["gate-missing"])
        defn = factory(
            [node("t", "trigger.manual"), node("w", "agent", **WRITE), node("s", "gate.security"), node("c", "command", argv=["pytest"]),
             node("w2", "agent", **WRITE), node("a", "gate.approval"), node("p", "apply")],
            [edge("t", "w"), edge("w", "s"), edge("s", "c", "pass"), edge("c", "a", "pass"), edge("c", "w2", "fail", loop=True),
             edge("w2", "c"), edge("a", "p", "approved")],
        )
        self.assertEqual(errors_at(defn, "p"), ["write-after-gate"])
        defn = factory(
            [node("t", "trigger.manual"), node("w", "agent", **WRITE), node("s", "gate.security"), node("a", "gate.approval"), node("p", "apply")],
            [edge("t", "w"), edge("w", "s"), edge("s", "a", "pass"), edge("a", "p", "approved"), edge("a", "w", "rejected", loop=True),
             edge("w", "a", loop=True)],
        )
        self.assertIn("gate-missing", errors_at(defn, "p"))

    def test_a_retry_loop_that_returns_through_the_gates_is_valid(self):
        defn = factory(
            [node("t", "trigger.manual"), node("w", "agent", **WRITE), node("c", "command", argv=["python", "-m", "pytest"]),
             node("s", "gate.security"), node("a", "gate.approval"), node("p", "apply")],
            [edge("t", "w"), edge("w", "c"), edge("c", "s", "pass"), edge("c", "w", "fail", loop=True), edge("s", "a", "pass"),
             edge("s", "w", "fail", loop=True), edge("a", "p", "approved"), edge("a", "w", "rejected", loop=True)],
        )
        self.assertEqual(codes(defn), [])

    def test_text_made_after_the_approval(self):
        defn = chain(tail=("m", "output.message", MESSAGE))
        defn["nodes"].append(node("r", "agent", **READ))
        defn["edges"][4] = edge("a", "r", "approved")
        defn["edges"].append(edge("r", "m"))
        self.assertEqual(errors_at(defn, "m"), ["content-after-approval"])
        defn = chain()
        defn["nodes"].append(node("r", "command", argv=["pytest"]))
        defn["edges"][4] = edge("a", "r", "approved")
        defn["edges"].append(edge("r", "p", "pass"))
        self.assertEqual(errors_at(defn, "p"), [])

    def test_one_approval_covers_outputs_after_apply(self):
        defn = chain()
        defn["nodes"].append(node("o", "output.note"))
        defn["edges"].append(edge("p", "o"))
        self.assertEqual(codes(defn), [])

    def test_a_read_only_report_still_needs_both_gates(self):
        defn = factory(
            [node("t", "trigger.schedule"), node("r", "agent", **READ), node("o", "output.note")],
            [edge("t", "r"), edge("r", "o")],
        )
        self.assertEqual(errors_at(defn, "o"), ["gate-missing"])


class TaintRuleTest(unittest.TestCase):
    def tainted(self, trigger):
        return factory(
            [node("t", trigger, **TRIGGER_CONFIG[trigger]), node("w", "agent", **WRITE), node("s", "gate.security"),
             node("a", "gate.approval"), node("p", "apply")],
            [edge("t", "w"), edge("w", "s"), edge("s", "a", "pass"), edge("a", "p", "approved")],
        )

    def quarantined(self, trigger="trigger.slack"):
        defn = self.tainted(trigger)
        defn["nodes"].append(node("q", "quarantine"))
        defn["edges"][0] = edge("t", "q")
        defn["edges"].append(edge("q", "w"))
        return defn

    def test_every_untrusted_trigger_needs_quarantine_before_a_writing_agent(self):
        for trigger in model.UNTRUSTED_TRIGGERS:
            self.assertEqual(errors_at(self.tainted(trigger), "w"), ["taint"], trigger)
            self.assertEqual(codes(self.quarantined(trigger)), [], trigger)

    def test_trusted_triggers_do_not(self):
        for trigger in ("trigger.manual", "trigger.schedule"):
            self.assertEqual(codes(self.tainted(trigger)), [], trigger)

    def test_folder_trigger_gets_a_warning(self):
        defn = self.tainted("trigger.folder")
        self.assertEqual(codes(defn), [])
        self.assertIn("taint-folder", codes(defn, "warning"))

    def test_a_second_path_around_the_quarantine(self):
        defn = self.quarantined()
        defn["nodes"].append(node("r", "agent", **READ))
        defn["edges"] += [edge("t", "r"), edge("r", "w")]
        self.assertEqual(errors_at(defn, "w"), ["taint"])

    def test_quarantine_on_a_side_branch(self):
        defn = self.tainted("trigger.github")
        defn["nodes"].append(node("q", "quarantine"))
        defn["edges"].append(edge("t", "q"))
        self.assertEqual(errors_at(defn, "w"), ["taint"])

    def test_read_only_agents_may_read_untrusted_text(self):
        defn = factory(
            [node("t", "trigger.mail", account="mail-work"), node("r", "agent", **READ), node("s", "gate.security"),
             node("a", "gate.approval"), node("m", "output.message", **MESSAGE)],
            [edge("t", "r"), edge("r", "s"), edge("s", "a", "pass"), edge("a", "m", "approved")],
        )
        self.assertEqual(codes(defn), [])

    def test_unclear_access_counts_as_writing(self):
        defn = self.tainted("trigger.webhook")
        defn["nodes"][1]["config"]["access"] = "sometimes"
        self.assertIn("taint", codes(defn))


class LoopRuleTest(unittest.TestCase):
    def test_cycles_need_a_loop_mark(self):
        defn = chain()
        defn["edges"][3]["loop"] = False
        found = [i for i in model.validate(defn) if i["code"] == "cycle"]
        self.assertEqual(len(found), 1)
        self.assertIn("form a cycle", found[0]["message"])
        self.assertEqual(codes(chain()), [])

    def test_self_connection(self):
        defn = factory([node("t", "trigger.manual"), node("r", "agent", **READ)], [edge("t", "r"), edge("r", "r")])
        self.assertIn("cycle", codes(defn))
        defn["edges"][1]["loop"] = True
        self.assertEqual(codes(defn), [])

    def test_a_loop_mark_must_close_a_cycle(self):
        defn = factory(
            [node("t", "trigger.manual"), node("r", "agent", **READ), node("r2", "agent", **READ)],
            [edge("t", "r"), edge("r", "r2", loop=True)],
        )
        self.assertEqual(codes(defn), ["loop-not-cycle"])

    def test_outputs_cannot_sit_inside_a_loop(self):
        defn = chain()
        defn["edges"].append(edge("p", "w", loop=True))
        self.assertIn("write-in-loop", errors_at(defn, "p"))


class StepRuleTest(unittest.TestCase):
    def test_exactly_one_trigger(self):
        self.assertEqual(codes(factory([node("r", "agent", **READ)], [])), ["trigger-missing"])
        defn = factory([node("t", "trigger.manual"), node("t2", "trigger.schedule")], [])
        self.assertEqual(codes(defn), ["trigger-extra"])

    def test_every_step_is_reachable(self):
        defn = chain()
        defn["nodes"].append(node("lost", "agent", **READ))
        self.assertEqual(errors_at(defn, "lost"), ["unreachable"])

    def test_one_apply(self):
        defn = chain()
        defn["nodes"].append(node("p2", "apply"))
        defn["edges"].append(edge("a", "p2", "approved"))
        self.assertIn("apply-extra", codes(defn))

    def command(self, *argv):
        return factory([node("t", "trigger.manual"), node("c", "command", argv=list(argv))], [edge("t", "c")])

    def test_command_policy(self):
        self.assertEqual(codes(self.command("python", "-m", "pytest", "-q")), [])
        self.assertEqual(codes(self.command("git", "diff", "--stat")), [])
        self.assertEqual(codes(self.command("git", "-C", "sub", "log")), [])
        for argv, code in (
            (("bash", "-c", "make"), "shell-command"),
            (("cmd.exe", "/c", "dir"), "shell-command"),
            (("PowerShell", "-Command", "x"), "shell-command"),
            (("curl", "-d", "@secrets"), "network-command"),
            (("gh", "pr", "create"), "network-command"),
            (("rm", "-rf", "src"), "destructive-command"),
            (("git", "push"), "git-command"),
            (("git", "-c", "core.pager=sh", "log"), "git-command"),
            (("git", "diff", "--output=out.txt"), "git-command"),
            (("./run-tests",), "bad-value"),
            (("C:\\tools\\x.exe",), "bad-value"),
        ):
            self.assertIn(code, codes(self.command(*argv)), argv)
        self.assertIn("installs-packages", codes(self.command("npm", "install"), "warning"))
        self.assertIn("installs-packages", codes(self.command("python", "-m", "pip", "install", "x"), "warning"))
        self.assertIn("downloads-code", codes(self.command("npx", "eslint@9.0.0"), "warning"))
        self.assertIn("batch-unsafe", codes(self.command("npm", "test", "--", "a&b"), "warning"))
        empty = factory([node("t", "trigger.manual"), node("c", "command")], [edge("t", "c")])
        self.assertIn("bad-value", codes(empty))
        self.assertIn("bad-value", codes(self.command("pytest", "a\nb")))

    def test_council_quorum(self):
        defn = factory([node("t", "trigger.manual"), node("c", "council", quorum=3)], [edge("t", "c")])
        self.assertEqual(codes(defn), ["quorum-too-high"])
        defn["nodes"][1]["config"]["quorum"] = 2
        self.assertEqual(codes(defn), [])
        defn["nodes"][1]["config"]["members"] = [{"role": "Only", "harness": "nope", "prompt": "x"}]
        self.assertIn("bad-value", codes(defn))

    def test_trigger_settings(self):
        hook = factory([node("t", "trigger.webhook", port=80)], [])
        self.assertEqual(codes(hook), ["bad-port"])
        hook["nodes"][0]["config"]["port"] = 8790
        self.assertEqual(codes(hook), [])
        slack = factory([node("t", "trigger.slack", account="team")], [])
        self.assertIn("bad-value", codes(slack))
        slack["nodes"][0]["config"]["channel"] = "general"
        self.assertIn("bad-value", codes(slack))
        slack["nodes"][0]["config"]["channel"] = "C0123456789"
        self.assertEqual(codes(slack), [])
        daily = factory([node("t", "trigger.schedule", mode="daily", at="25:00")], [])
        self.assertIn("bad-value", codes(daily))
        folder = factory([node("t", "trigger.folder", folder="../outside")], [])
        self.assertIn("bad-value", codes(folder))

    def test_message_target_must_match_the_service(self):
        defn = chain(tail=("m", "output.message", MESSAGE | {"target": "someone"}))
        self.assertIn("bad-target", codes(defn))
        defn = chain(tail=("m", "output.message", MESSAGE | {"service": "mail", "account": "mail-work", "target": "team@mail.test"}))
        self.assertEqual(codes(defn), [])

    def test_output_settings(self):
        note = chain(tail=("o", "output.note", {"file_name": "../../evil.md"}))
        self.assertIn("bad-value", codes(note))
        note = chain(tail=("o", "output.note", {"file_name": "{factory}-{secret}.md"}))
        self.assertIn("bad-value", codes(note))
        note = chain(tail=("o", "output.note", {"file_name": "report.exe"}))
        self.assertIn("bad-value", codes(note))
        branch = chain(tail=("p", "apply", {"mode": "branch", "branch": "factory/{run}/../x"}))
        self.assertIn("bad-value", codes(branch))
        branch = chain(tail=("p", "apply", {"mode": "branch", "branch": "factory/{factory}/{run}"}))
        self.assertEqual(codes(branch), [])

    def test_mock_replies(self):
        defn = chain()
        defn["nodes"][1]["config"] |= {"harness": "mock", "mock": {"text": "done", "writes": {"src/a.py": "x = 1\n"}}}
        self.assertEqual(codes(defn), [])
        self.assertIn("mock-agent", codes(defn, "warning"))
        defn["nodes"][1]["config"]["access"] = "read"
        self.assertIn("mock-writes-read", codes(defn))
        defn = chain()
        defn["nodes"][1]["config"]["mock"] = {"text": "x", "shell": "rm"}
        self.assertIn("bad-value", codes(defn))
        defn["nodes"][1]["config"]["mock"] = {"writes": {"../x": "y"}}
        self.assertIn("bad-value", codes(defn))
        defn["nodes"][1]["config"]["mock"] = {"text": "ok"}
        self.assertIn("mock-ignored", codes(defn, "warning"))

    def test_quiet_warnings(self):
        lonely = factory([node("t", "trigger.manual"), node("w", "agent", **WRITE)], [edge("t", "w")])
        self.assertIn("write-unused", codes(lonely, "warning"))
        idle = factory(
            [node("t", "trigger.manual"), node("s", "gate.security"), node("a", "gate.approval"), node("p", "apply")],
            [edge("t", "s"), edge("s", "a", "pass"), edge("a", "p", "approved")],
        )
        self.assertIn("apply-nothing", codes(idle, "warning"))
        self.assertIn("manual-enabled", codes(chain() | {"enabled": True}, "warning"))


class ProjectRuleTest(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="awb-factory-")
        self.addCleanup(holder.cleanup)
        self.root = paths.canonical(holder.name)

    def test_writing_steps_need_git(self):
        with patch.object(model, "is_git", return_value=False):
            found = [i for i in model.validate(chain(), project=self.root) if i["level"] == "error"]
        self.assertEqual({i["code"] for i in found}, {"needs-git"})
        self.assertEqual({i["node"] for i in found}, {"w", "p"})
        read_only = factory([node("t", "trigger.manual"), node("r", "agent", **READ)], [edge("t", "r")])
        with patch.object(model, "is_git", return_value=False):
            self.assertEqual(codes(read_only, project=self.root), [])

    def test_git_is_found_in_a_parent(self):
        (self.root / "repo" / ".git").mkdir(parents=True)
        (self.root / "repo" / "pkg").mkdir()
        self.assertTrue(model.is_git(self.root / "repo"))
        self.assertTrue(model.is_git(self.root / "repo" / "pkg"))

    def test_missing_rules_file_is_a_warning_unless_planned(self):
        (self.root / ".git").mkdir()
        self.assertIn("rules-missing", codes(chain(), "warning", project=self.root))
        self.assertNotIn("rules-missing", codes(chain(), "warning", project=self.root, planned=[model.RULES_FILE]))
        rules = self.root / ".agent-workbench" / "factory-security.md"
        rules.parent.mkdir()
        rules.write_text("FS-001 No secrets.\n", encoding="utf8")
        self.assertEqual(codes(chain(), "warning", project=self.root), [])
        gate = chain()
        gate["nodes"][2]["config"]["rules_file"] = "SECURITY.md"
        self.assertIn("rules-missing", codes(gate, "warning", project=self.root))


class StorageTest(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="awb-factory-")
        self.addCleanup(holder.cleanup)
        self.root = paths.canonical(holder.name)
        (self.root / ".git").mkdir()
        self.folder = self.root / ".agent-workbench" / "factories"

    def test_save_load_round_trip(self):
        saved = model.save(self.root, chain())
        file = self.folder / "test-factory.json"
        raw = file.read_bytes()
        self.assertNotIn(b"\r", raw)
        self.assertEqual(raw.decode("utf8"), model.dump(model.normalise(chain())))
        self.assertEqual(saved["sha"], model.current_sha(self.root, "test-factory"))
        self.assertEqual(saved["path"], ".agent-workbench/factories/test-factory.json")
        self.assertEqual(model.load(self.root, "test-factory"), model.normalise(chain()))
        self.assertEqual(model.read(self.root, "test-factory")["sha"], saved["sha"])
        self.assertEqual(model.path_for(self.root, "test-factory"), file)
        self.assertEqual(list(self.folder.iterdir()), [file])

    def test_sha_before_detects_conflicts(self):
        first = model.save(self.root, chain())
        with self.assertRaises(model.Conflict) as caught:
            model.save(self.root, chain())
        self.assertIn("already exists", str(caught.exception))
        self.assertEqual(caught.exception.sha, first["sha"])
        second = model.save(self.root, chain() | {"name": "Renamed"}, first["sha"])
        with self.assertRaises(model.Conflict) as caught:
            model.save(self.root, chain() | {"name": "Late"}, first["sha"])
        self.assertIn("changed outside the editor", str(caught.exception))
        self.assertEqual(model.load(self.root, "test-factory")["name"], "Renamed")
        (self.folder / "test-factory.json").unlink()
        with self.assertRaises(model.Conflict) as caught:
            model.save(self.root, chain(), second["sha"])
        self.assertIn("removed", str(caught.exception))

    def test_invalid_factories_are_not_written(self):
        defn = chain()
        defn["edges"].append(edge("w", "p"))
        with self.assertRaises(model.Invalid) as caught:
            model.save(self.root, defn)
        self.assertIn("gate-missing", [i["code"] for i in caught.exception.issues])
        self.assertTrue(str(caught.exception).endswith("."))
        self.assertFalse(self.folder.exists())

    def test_list_all(self):
        model.save(self.root, chain() | {"id": "b-second", "name": "Beta"})
        model.save(self.root, chain() | {"id": "a-first", "name": "alpha", "enabled": True})
        (self.folder / "broken.json").write_text("{nope", encoding="utf8")
        (self.folder / "other.json").write_text(json.dumps(chain() | {"id": "not-other"}), encoding="utf8")
        (self.folder / "Bad Name.json").write_text("{}", encoding="utf8")
        (self.folder / "notes.txt").write_text("x", encoding="utf8")
        rows = model.list_all(self.root)
        self.assertEqual([r["id"] for r in rows], ["a-first", "b-second", "broken", "other"])
        first = rows[0]
        self.assertEqual(first["trigger"], "trigger.manual")
        self.assertTrue(first["valid"])
        self.assertTrue(first["enabled"])
        self.assertFalse(first["read_only"])
        self.assertEqual(first["node_count"], 5)
        self.assertEqual(first["sha"], model.current_sha(self.root, "a-first"))
        self.assertIn("not valid JSON", rows[2]["problem"])
        self.assertIn("different id", rows[3]["problem"])
        self.assertEqual(model.list_all(self.root / ".git"), [])

    def test_read_refuses_what_is_not_a_factory(self):
        self.folder.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "no factory named"):
            model.read(self.root, "absent")
        (self.folder / "big.json").write_text(" " * (model.MAX_FILE + 1), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "larger than 256 KiB"):
            model.read(self.root, "big")
        (self.folder / "list.json").write_text("[1]", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "does not hold a factory"):
            model.read(self.root, "list")
        for bad in ("../x", "X", "a/b", "", None):
            with self.assertRaisesRegex(ValueError, "lower-case"):
                model.path_for(self.root, bad)

    def test_delete(self):
        saved = model.save(self.root, chain())
        with self.assertRaises(model.Conflict):
            model.delete(self.root, "test-factory", "0" * 64)
        removed = model.delete(self.root, "test-factory", saved["sha"])
        self.assertEqual(removed["sha"], saved["sha"])
        self.assertEqual(json.loads(removed["content"])["id"], "test-factory")
        self.assertFalse((self.folder / "test-factory.json").exists())
        with self.assertRaisesRegex(ValueError, "no factory named"):
            model.delete(self.root, "test-factory")

    def test_a_failed_replace_keeps_the_old_file_and_leaves_no_temp_file(self):
        saved = model.save(self.root, chain())
        with patch.object(model.os, "replace", side_effect=PermissionError("busy")):
            with self.assertRaisesRegex(ValueError, "Close programs"):
                model.save(self.root, chain() | {"name": "New"}, saved["sha"])
        self.assertEqual(model.load(self.root, "test-factory")["name"], "Test factory")
        self.assertEqual([p.name for p in self.folder.iterdir()], ["test-factory.json"])

    def test_write_file_stays_inside_its_folder_and_checks_the_sha(self):
        for rel in ("AGENTS.md", "../x.md", ".agent-workbench/../x", ".agent-workbench"):
            with self.assertRaisesRegex(ValueError, "only inside the .agent-workbench folder"):
                model.write_file(self.root, rel, "x")
        rel = ".agent-workbench/factory-security.md"
        sha = model.write_file(self.root, rel, "one\r\ntwo\n")
        self.assertEqual((self.root / rel).read_bytes(), b"one\ntwo\n")
        self.assertEqual(sha, model.file_sha(self.root, rel))
        with self.assertRaises(model.Conflict):
            model.write_file(self.root, rel, "three\n")
        model.write_file(self.root, rel, "three\n", sha)
        self.assertEqual(model.file_sha(self.root, ".agent-workbench/absent.md"), "")

    def test_links_are_refused(self):
        outside = tempfile.TemporaryDirectory(prefix="awb-outside-")
        self.addCleanup(outside.cleanup)
        link = self.root / ".agent-workbench"
        try:
            os.symlink(outside.name, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            try:
                import _winapi

                _winapi.CreateJunction(outside.name, str(link))
            except (ImportError, AttributeError, OSError):
                self.skipTest("This system does not let the test create a link.")
        with self.assertRaisesRegex(ValueError, "goes through a link"):
            model.save(self.root, chain())
        with self.assertRaisesRegex(ValueError, "goes through a link"):
            model.list_all(self.root)
        self.assertEqual(list(Path(outside.name).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
