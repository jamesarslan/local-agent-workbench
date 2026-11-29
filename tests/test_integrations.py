import atexit
import contextlib
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

if "WORKBENCH_DATA" not in os.environ:
    os.environ["WORKBENCH_DATA"] = tempfile.mkdtemp(prefix="awb-test-")
    atexit.register(shutil.rmtree, os.environ["WORKBENCH_DATA"], ignore_errors=True)

import integrations
import paths
import runtime

ROOT = Path(__file__).resolve().parents[1]
TRACKERS = (
    r"posthog|sentry|segment\.(io|com)|google-analytics|googletagmanager|gtag\(|mixpanel|amplitude|bugsnag|datadoghq"
    r"|autoUpdater|electron-updater|update-electron-app|crashReporter\.start"
)
TOKEN = "hub-token-" + "Q" * 8 + "-integration-test-7d1f"
LONG = "eyJ" + "".join(chr(65 + (i * 7) % 26) for i in range(5200)) + "-end-of-long-secret"
DEMO_KEY = "demo-key-" + "Z" * 12 + "-c0ffee"
SERVER = r'''
import hashlib, json, os, sys, time
token = os.environ.get("DEMO_TOKEN", "")
scenario = os.environ.get("DEMO_SCENARIO", "ok")
if scenario == "crash":
    sys.stderr.write("the server refused the token " + token + "\n")
    sys.stderr.flush()
    sys.exit(3)
if scenario == "hang":
    for line in sys.stdin.buffer:
        pass
    sys.exit(0)
if scenario == "noisy":
    sys.stdout.buffer.write(("not a message " + token + "\n").encode())
    sys.stdout.buffer.flush()
leaked = sorted(k for k in os.environ if k.startswith("AW_I_"))
def tool(name):
    return {"name": name, "description": "A demo tool.", "inputSchema": {"type": "object", "properties": {}}}
tools = [
    tool("echo"),
    tool("token_" + hashlib.sha256(token.encode()).hexdigest()[:12]),
    tool("mode_" + os.environ.get("DEMO_MODE", "none")),
    tool("leaked_" + str(len(leaked))),
]
if scenario == "noisy":
    tools.append(tool(token))
for line in sys.stdin.buffer:
    message = json.loads(line)
    ident, method = message.get("id"), message.get("method")
    if ident is None:
        continue
    if method == "initialize":
        reply = {"result": {"protocolVersion": message["params"]["protocolVersion"],
                            "capabilities": {"tools": {}}, "serverInfo": {"name": "demo", "version": "1.0.0"}}}
    elif method == "tools/list":
        reply = {"result": {"tools": tools}}
    elif method == "ping":
        reply = {"result": {}}
    else:
        reply = {"error": {"code": -32601, "message": "Method not found"}}
    sys.stdout.buffer.write((json.dumps({"jsonrpc": "2.0", "id": ident, **reply}) + "\n").encode())
    sys.stdout.buffer.flush()
'''


def demo_entry(script, **extra):
    entry = {
        "id": "demo",
        "label": "Demo service",
        "category": "test",
        "publisher": "Tests",
        "summary": "A local stdio server used by the tests.",
        "transport": "stdio",
        "auth": "token",
        "server": {
            "command": sys.executable,
            "args": ["-I", "-S", str(script)],
            "env": {"DEMO_TOKEN": "{token}", "DEMO_SCENARIO": "{scenario}", "DEMO_MODE": "write"},
        },
        "fields": [
            {"slot": "scenario", "label": "Scenario", "secret": False, "required": True, "kind": "text",
             "default": "ok", "help": "How the demo server behaves.", "placeholder": "ok"},
            {"slot": "token", "label": "Demo token", "secret": True, "required": True, "kind": "text",
             "help": "Any value.", "placeholder": ""},
        ],
        "setup": ["Nothing to do."],
        "scopes_note": "",
        "read_only_option": {"env": {"DEMO_MODE": "read"}, "note": "Starts the demo in read mode."},
        "docs_url": "https://github.com/modelcontextprotocol/servers",
        "licence": "MIT",
        "version": "1.0.0",
        "requires": [],
        "network": "None.",
        "warning": "",
        "triggers": False,
    }
    return entry | extra


class Case(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="awb-integrations-")
        self.addCleanup(holder.cleanup)
        self.tmp = paths.canonical(holder.name)
        self.data = self.tmp / "data"
        self.data.mkdir()
        self.vault = integrations.MemoryVault()
        integrations.use_vault(self.vault)
        self.addCleanup(integrations.use_vault, None)
        for item in (patch.object(integrations, "DATA", self.data), patch.dict(integrations._PLANS, clear=True)):
            item.start()
            self.addCleanup(item.stop)

    def folder(self, name):
        made = self.tmp / name
        made.mkdir()
        return made

    def github(self, label="work", token=TOKEN):
        return integrations.save_account("github", label, {}, {"token": token})

    def gitlab(self, label="work", token=TOKEN):
        return integrations.save_account(
            "gitlab", label, {"api_url": "https://gitlab.com/api/v4"}, {"token": token}
        )

    def stored(self):
        return json.loads((self.data / "integrations.json").read_text(encoding="utf8"))

    def use_catalog(self, *entries):
        file = self.tmp / "catalog.json"
        file.write_text(json.dumps({"schema": 1, "services": list(entries)}), encoding="utf8")
        item = patch.object(integrations, "CATALOG_FILE", file)
        item.start()
        self.addCleanup(item.stop)
        return file

    def demo(self, scenario="ok", label="local", token=DEMO_KEY, shipped=False):
        script = self.tmp / "demo_server.py"
        if not script.exists():
            script.write_text(SERVER, encoding="utf8")
            others = json.loads((ROOT / "integrations_catalog.json").read_text(encoding="utf8"))["services"]
            self.use_catalog(*(others if shipped else []), demo_entry(script))
        return integrations.save_account("demo", label, {"scenario": scenario}, {"token": token})


class CatalogTest(Case):
    def test_shipped_catalogue_is_complete_and_pinned(self):
        services = integrations.catalog()
        ids = [s["id"] for s in services]
        self.assertGreaterEqual(len(services), 25)
        self.assertEqual(len(ids), len(set(ids)))
        for service in services:
            with self.subTest(service["id"]):
                for step in service["setup"]:
                    self.assertNotIn("!", step)
                    self.assertNotRegex(step.lower(), r"\bsimply\b|\bseamless|\beffortless")
                if service["transport"] == "stdio":
                    self.assertIn(service["server"]["command"], ("npx", "uvx", "docker", "python"))
                    if service["server"]["command"] == "python":
                        self.assertEqual(service["version"], "builtin")
                        self.assertRegex(service["server"]["args"][0], r"^native_plugins/[a-z0-9_]+\.py$")
                    else:
                        package = next(a for a in service["server"]["args"] if not a.startswith("-"))
                        self.assertRegex(package, r"@[0-9]+\.[0-9]+\.[0-9]+$")
                        self.assertEqual(service["version"], package.rsplit("@", 1)[1])
                if service["transport"] == "http":
                    self.assertTrue(service["server"]["url"].startswith("https://"))
                    self.assertEqual(service["version"], "hosted")
                self.assertNotIn("{", json.dumps((service["server"] or {}).get("args", [])))
        text = (ROOT / "integrations_catalog.json").read_text(encoding="utf8")
        self.assertIsNone(re.search(TRACKERS, text, re.I))
        self.assertIsNone(re.search(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}\b", text))

    def test_trigger_services_expose_the_slots_triggers_read(self):
        found = {s["id"]: s for s in integrations.catalog()}
        self.assertTrue(found["slack"]["triggers"])
        self.assertIn("bot_token", found["slack"]["secret_slots"])
        self.assertTrue(found["imap"]["triggers"])
        self.assertEqual(found["imap"]["transport"], "none")
        self.assertEqual(
            [f["slot"] for f in found["imap"]["fields"]], ["host", "port", "username", "folder", "password"]
        )
        self.assertEqual(found["imap"]["secret_slots"], ["password"])
        self.assertTrue(any(s["category"] == "voice" for s in found.values()))

    def test_entries_shared_with_starter_kits_launch_identically(self):
        kits = {}
        for file in sorted((ROOT / "kits").glob("*/kit.json")):
            for server in json.loads(file.read_text(encoding="utf8"))["mcp"]:
                kits.setdefault(server.get("name"), server)
        found = {s["id"]: s for s in integrations.catalog()}
        for name in ("playwright", "chrome-devtools"):
            with self.subTest(name):
                self.assertEqual(found[name]["server"]["command"], kits[name]["command"])
                self.assertEqual(found[name]["server"]["args"], kits[name]["args"])
                self.assertEqual(found[name]["server"].get("env", {}), kits[name].get("env", {}))

    def test_a_secret_outside_env_or_headers_breaks_the_catalogue(self):
        broken = demo_entry(self.tmp / "x.py")
        broken["server"]["args"] = ["--key", "{token}"]
        self.use_catalog(broken)
        with self.assertRaisesRegex(ValueError, "catalogue"):
            integrations.catalog()
        extra = demo_entry(self.tmp / "x.py") | {"surprise": True}
        self.use_catalog(extra)
        with self.assertRaisesRegex(ValueError, "catalogue"):
            integrations.catalog()
        plain = demo_entry(self.tmp / "x.py")
        plain["server"] = {"url": "https://mcp.example.com/mcp", "headers": {"X-Key": "{scenario}"}}
        plain["transport"] = "http"
        plain["read_only_option"] = None
        self.use_catalog(plain)
        with self.assertRaisesRegex(ValueError, "catalogue"):
            integrations.catalog()

    def test_harness_list_says_which_agents_receive_servers(self):
        found = {h["id"]: h for h in integrations.harnesses()}
        self.assertEqual(list(found), list(integrations.HARNESSES))
        self.assertTrue(found["claude"]["delivers"])
        self.assertFalse(found["hermes"]["delivers"])
        self.assertFalse(found["opencode"]["delivers"])


class VaultTest(Case):
    def test_short_values_are_kept_whole(self):
        view = self.github()
        self.assertEqual(self.vault.items[("Agent Workbench", f"integration:{view['id']}:token")], TOKEN)
        self.assertEqual(integrations.secret(view["id"], "token"), TOKEN)

    def test_long_values_are_split_to_fit_windows_entries(self):
        self.vault.limit = 2560
        view = integrations.save_account("postgres", "big", {}, {"database_uri": LONG})
        user = f"integration:{view['id']}:database_uri"
        head = self.vault.items[("Agent Workbench", user)]
        self.assertRegex(head, r"^aw-split:\d+:[0-9a-f]{16}$")
        count = int(head.split(":")[1])
        self.assertGreater(count, 1)
        for index in range(1, count + 1):
            part = self.vault.items[("Agent Workbench", f"{user}#{index}")]
            self.assertLessEqual(len(part.encode("utf-16-le")), 2560)
        self.assertEqual(integrations.secret(view["id"], "database_uri"), LONG)
        integrations.save_account("postgres", "big", {}, {"database_uri": "postgresql://short"}, view["id"])
        self.assertEqual(
            sorted(user for _, user in self.vault.items), [user]
        )
        self.assertEqual(integrations.secret(view["id"], "database_uri"), "postgresql://short")

    def test_wide_characters_are_counted_as_windows_counts_them(self):
        self.vault.limit = 2560
        wide = "\U0001F511" * 1500
        view = integrations.save_account("postgres", "wide", {}, {"database_uri": wide})
        self.assertEqual(integrations.secret(view["id"], "database_uri"), wide)

    def test_a_damaged_split_value_is_refused(self):
        view = integrations.save_account("postgres", "big", {}, {"database_uri": LONG})
        user = f"integration:{view['id']}:database_uri"
        self.vault.items[("Agent Workbench", user + "#2")] = "tampered"
        with self.assertRaisesRegex(ValueError, "credential vault refused"):
            integrations.secret(view["id"], "database_uri")
        del self.vault.items[("Agent Workbench", user + "#2")]
        with self.assertRaisesRegex(ValueError, "credential vault refused"):
            integrations.secret(view["id"], "database_uri")

    def test_deleting_an_account_removes_every_part(self):
        view = integrations.save_account("postgres", "big", {}, {"database_uri": LONG})
        other = self.github()
        result = integrations.delete_account(view["id"])
        self.assertTrue(result["removed"] and result["secrets_removed"])
        self.assertEqual([user for _, user in self.vault.items], [f"integration:{other['id']}:token"])
        self.assertEqual([a["id"] for a in integrations.list_accounts()], [other["id"]])

    def test_values_are_refused_before_anything_is_kept(self):
        for bad in ("two\nlines", "aw-split:2:0000000000000000", "x" * 20000):
            with self.subTest(bad[:12]), self.assertRaises(ValueError):
                self.github(token=bad)
        self.assertEqual(self.vault.items, {})
        self.assertFalse((self.data / "integrations.json").exists())

    def test_without_a_vault_no_secret_is_kept_anywhere(self):
        integrations.use_vault(None)
        with patch("connections.vault_status", return_value={"available": False, "backend": "fail", "reason": "none"}):
            with self.assertRaisesRegex(ValueError, "no usable system credential vault"):
                self.github()
            view = integrations.save_account("playwright", "browser", {}, {})
        self.assertTrue(view["ready"])
        self.assertNotIn(TOKEN, (self.data / "integrations.json").read_text(encoding="utf8"))

    def test_a_refusing_vault_rolls_back_a_new_account(self):
        class Refusing(integrations.MemoryVault):
            def set_password(self, service, user, value):
                if user.endswith(":client_secret"):
                    raise OSError("refused " + value)
                super().set_password(service, user, value)

        integrations.use_vault(Refusing())
        with self.assertRaisesRegex(ValueError, "refused the request") as caught:
            integrations.save_account(
                "google-workspace", "mail", {"client_id": "123.apps.googleusercontent.com"}, {"client_secret": TOKEN}
            )
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertEqual(integrations.list_accounts(), [])


class AccountTest(Case):
    def test_new_account_keeps_only_flags_and_settings_on_disk(self):
        view = self.gitlab()
        self.assertEqual(view["name"], "gitlab-work")
        self.assertEqual(view["has"], {"token": True})
        self.assertTrue(view["ready"] and view["read_only"] and view["read_only_enforced"])
        self.assertEqual(view["fields"], {"api_url": "https://gitlab.com/api/v4"})
        record = self.stored()["accounts"][view["id"]]
        self.assertEqual(record["has"], {"token": True})
        self.assertNotIn(TOKEN, json.dumps(self.stored()))
        self.assertRegex(view["created"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_several_named_accounts_per_service(self):
        work, home = self.github("work"), self.github("Home Lab", token=TOKEN + "2")
        self.assertEqual((work["name"], home["name"]), ("github-work", "github-home-lab"))
        with self.assertRaisesRegex(ValueError, "already have a GitHub account named work"):
            self.github("WORK")
        renamed = integrations.save_account("github", "office", {}, {}, work["id"])
        self.assertEqual(renamed["name"], "github-office")
        self.assertEqual(integrations.secret(work["id"], "token"), TOKEN)
        clash = integrations.save_account("gitlab", "office", {"api_url": "https://gitlab.com/api/v4"}, {})
        self.assertEqual(clash["name"], "gitlab-office")
        self.assertFalse(clash["ready"])
        self.assertEqual(clash["missing"], ["token"])

    def test_editing_keeps_or_forgets_secrets(self):
        view = self.github()
        kept = integrations.save_account("github", "work", {}, {"token": ""}, view["id"])
        self.assertEqual(kept["has"], {"token": True})
        gone = integrations.save_account("github", "work", {}, {}, view["id"], forget=["token"])
        self.assertEqual((gone["has"], gone["missing"]), ({}, ["token"]))
        self.assertEqual(self.vault.items, {})
        with self.assertRaisesRegex(ValueError, "cannot move to another service"):
            integrations.save_account("gitlab", "work", {"api_url": "https://gitlab.com/api/v4"}, {}, view["id"])

    def test_settings_and_secrets_are_checked(self):
        cases = (
            ({"api_url": "https://gitlab.com/api/v4?private_token=x"}, {}, "API address is not valid"),
            ({"api_url": "http://gitlab.internal/api/v4"}, {}, "API address is not valid"),
            ({"api_url": "https://gitlab.com/api/v4", "token": TOKEN}, {}, "secret box"),
            ({"api_url": "https://gitlab.com/api/v4", "colour": "red"}, {}, "no setting named colour"),
            ({"api_url": "https://gitlab.com/api/v4"}, {"password": "x"}, "no secret named password"),
        )
        for fields, given, message in cases:
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                integrations.save_account("gitlab", "work", fields, given)
        with self.assertRaisesRegex(ValueError, "Choose a service"):
            integrations.save_account("nope", "work", {}, {})
        with self.assertRaisesRegex(ValueError, "at most 60 characters"):
            integrations.save_account("github", "\u202ework", {}, {})
        defaults = integrations.save_account("aws", "main", {}, {})
        self.assertEqual(defaults["fields"], {"profile": "default", "region": "us-east-1"})
        self.assertFalse((self.data / "integrations.json").read_text(encoding="utf8").count("private_token"))

    def test_switches_per_agent_and_per_project(self):
        view = self.github()
        project = self.folder("shop")
        on = integrations.set_enabled(view["id"], harness="Claude Code")
        self.assertEqual(on["enabled"]["harnesses"], {"claude": True})
        on = integrations.set_enabled(view["id"], harness="codex", project=project)
        self.assertEqual(on["enabled"]["harnesses"], {"claude": True, "codex": True})
        self.assertEqual(on["enabled"]["projects"], {str(paths.canonical(project)): True})
        self.assertTrue(on["project_on"])
        self.assertEqual(on["projects"], [{"path": str(paths.canonical(project)), "exists": True}])
        off = integrations.set_enabled(view["id"], harness="claude", on=False)
        self.assertEqual(off["enabled"]["harnesses"], {"codex": True})
        off = integrations.set_enabled(view["id"], project=str(project), on=False)
        self.assertEqual(off["enabled"]["projects"], {})
        listed = integrations.list_accounts(project)
        self.assertFalse(listed[0]["project_on"])
        for kwargs, message in (
            ({"harness": "vim"}, "supported agent"),
            ({}, "agent or a project folder"),
            ({"harness": "claude", "on": "yes"}, "on or off"),
            ({"project": str(self.tmp / "missing")}, "existing project folder"),
        ):
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                integrations.set_enabled(view["id"], **kwargs)
        with self.assertRaisesRegex(ValueError, "no longer exists"):
            integrations.set_enabled("0" * 16, harness="claude")
        self.assertFalse(integrations.set_read_only(view["id"], False)["read_only"])

    def test_a_damaged_list_is_reported_and_never_overwritten(self):
        self.github()
        (self.data / "integrations.json").write_text("{broken", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "integrations.json"):
            integrations.list_accounts()
        with self.assertRaisesRegex(ValueError, "integrations.json"):
            self.github("other")
        self.assertEqual((self.data / "integrations.json").read_text(encoding="utf8"), "{broken")

    def test_secret_lookup_for_triggers(self):
        view = integrations.save_account("slack", "team", {}, {"bot_token": "bot-token-" + "1" * 20})
        self.assertEqual(integrations.secret(view["id"], "bot_token"), "bot-token-" + "1" * 20)
        with self.assertRaisesRegex(ValueError, "no secret named folder"):
            integrations.secret(view["id"], "folder")
        mail = integrations.save_account(
            "imap", "inbox", {"host": "imap.mail.test", "username": "me"}, {}
        )
        self.assertEqual(mail["fields"]["port"], "993")
        with self.assertRaisesRegex(ValueError, "Save the App password"):
            integrations.secret(mail["id"], "password")
        self.assertEqual(integrations.account(mail["id"])["fields"]["folder"], "INBOX")


class DeliveryTest(Case):
    def test_stdio_secrets_are_references_resolved_only_at_launch(self):
        project = self.folder("shop")
        view = self.gitlab()
        integrations.set_enabled(view["id"], harness="codex", project=project)
        reads = self.vault.reads
        servers = integrations.servers_for(project, "Codex")
        self.assertEqual(self.vault.reads, reads)
        server = servers["gitlab-work"]
        var = f"AW_I_{view['id'].upper()}_TOKEN"
        self.assertEqual(server["env_ref"], {"GITLAB_PERSONAL_ACCESS_TOKEN": var})
        self.assertEqual(
            server["env"],
            {
                "GITLAB_API_URL": "https://gitlab.com/api/v4",
                "GITLAB_DISABLE_VERSION_CHECK": "true",
                "GITLAB_PERMISSION_MODE": "readonly",
            },
        )
        self.assertEqual(server["args"], ["-y", "@zereight/mcp-gitlab@3.0.0"])
        self.assertNotIn(TOKEN, json.dumps(servers))
        self.assertEqual(integrations.launch_env(servers), {var: TOKEN})
        integrations.set_read_only(view["id"], False)
        self.assertNotIn("GITLAB_PERMISSION_MODE", integrations.servers_for(project, "codex")["gitlab-work"]["env"])

    def test_http_tokens_travel_as_bearer_references(self):
        project = self.folder("shop")
        view = self.github()
        integrations.set_enabled(view["id"], harness="claude", project=project)
        server = integrations.servers_for(project, "claude")["github-work"]
        self.assertEqual(server["bearer_env"], f"AW_I_{view['id'].upper()}_TOKEN")
        self.assertEqual(server["url"], "https://api.githubcopilot.com/mcp/readonly")
        integrations.set_read_only(view["id"], False)
        self.assertEqual(
            integrations.servers_for(project, "claude")["github-work"]["url"], "https://api.githubcopilot.com/mcp/"
        )
        optional = integrations.save_account("context7", "docs", {}, {})
        integrations.set_enabled(optional["id"], harness="claude", project=project)
        server = integrations.servers_for(project, "claude")["context7-docs"]
        self.assertEqual((server["bearer_env"], server["headers"], server["needs"]), ("", {}, {}))

    def test_write_option_applies_when_read_only_is_off(self):
        project = self.folder("shop")
        view = integrations.save_account("slack", "team", {}, {"bot_token": "bot-token-" + "2" * 20})
        integrations.set_enabled(view["id"], harness="pi", project=project)
        self.assertNotIn("SLACK_MCP_ADD_MESSAGE_TOOL", integrations.servers_for(project, "pi")["slack-team"]["env"])
        integrations.set_read_only(view["id"], False)
        self.assertEqual(
            integrations.servers_for(project, "pi")["slack-team"]["env"], {"SLACK_MCP_ADD_MESSAGE_TOOL": "true"}
        )

    def test_rows_report_why_an_account_is_not_sent(self):
        project, other = self.folder("shop"), self.folder("blog")
        ready = self.github("work")
        empty = integrations.save_account("github", "spare", {}, {})
        quiet = self.github("quiet", token=TOKEN + "q")
        taken = self.github("taken", token=TOKEN + "t")
        elsewhere = self.github("elsewhere", token=TOKEN + "e")
        for view in (ready, empty, taken):
            integrations.set_enabled(view["id"], harness="claude", project=project)
        integrations.set_enabled(quiet["id"], project=project)
        integrations.set_enabled(elsewhere["id"], harness="claude", project=other)
        reads = self.vault.reads
        found = {r["server"]["name"]: r for r in integrations.rows(project, "claude", {"github-taken"})}
        self.assertEqual(self.vault.reads, reads)
        self.assertEqual(sorted(found), ["github-quiet", "github-spare", "github-taken", "github-work"])
        self.assertEqual(found["github-quiet"]["status"], "off")
        self.assertEqual(found["github-spare"]["status"], "skipped")
        self.assertIn("Save the Personal access token of github-spare", found["github-spare"]["reason"])
        self.assertIn("registered server github-taken", found["github-taken"]["reason"])
        self.assertEqual((found["github-work"]["status"], found["github-work"]["vault"]), ("sent", {}))
        resolved = {r["server"]["name"]: r for r in integrations.rows(project, "claude", resolve=True)}
        self.assertEqual(resolved["github-work"]["vault"], {f"AW_I_{ready['id'].upper()}_TOKEN": TOKEN})
        self.vault.items.pop(("Agent Workbench", f"integration:{ready['id']}:token"))
        resolved = {r["server"]["name"]: r for r in integrations.rows(project, "claude", resolve=True)}
        self.assertEqual(resolved["github-work"]["status"], "skipped")
        self.assertIn("missing from the system credential vault", resolved["github-work"]["reason"])
        self.assertEqual(integrations.rows(str(self.tmp / "gone"), "claude"), [])

    def test_trigger_only_accounts_are_never_servers(self):
        project = self.folder("shop")
        mail = integrations.save_account(
            "imap", "inbox", {"host": "imap.mail.test", "username": "me"}, {"password": "app-password-1"}
        )
        integrations.set_enabled(mail["id"], harness="claude", project=project)
        self.assertEqual(integrations.rows(project, "claude"), [])


class ExportImportTest(Case):
    def test_export_carries_no_secret_and_lists_what_to_enter_again(self):
        project = self.folder("shop")
        view = integrations.save_account("postgres", "big", {}, {"database_uri": LONG})
        self.github()
        integrations.set_enabled(view["id"], harness="codex", project=project)
        bundle = integrations.export_bundle()
        text = json.dumps(bundle)
        for value in (LONG, TOKEN, *integrations._chunks(LONG)):
            self.assertNotIn(value, text)
        self.assertEqual(bundle["schema"], "agent-workbench/integrations@1")
        self.assertEqual([a["service"] for a in bundle["accounts"]], ["github", "postgres"])
        self.assertEqual(
            [(r["name"], [s["slot"] for s in r["slots"]]) for r in bundle["reenter"]],
            [("github-work", ["token"]), ("postgres-big", ["database_uri"])],
        )
        self.assertEqual(bundle["sha256"], integrations._digest({k: v for k, v in bundle.items() if k != "sha256"}))
        only = integrations.export_bundle(project=project)
        self.assertEqual([a["service"] for a in only["accounts"]], ["postgres"])
        self.assertTrue(only["accounts"][0]["project"])
        picked = integrations.export_bundle([view["id"]])
        self.assertEqual(len(picked["accounts"]), 1)
        with self.assertRaisesRegex(ValueError, "no longer exists"):
            integrations.export_bundle(["f" * 16])

    def test_import_reviews_then_creates_accounts_without_secrets(self):
        project = self.folder("shop")
        view = self.gitlab()
        integrations.set_enabled(view["id"], harness="claude")
        bundle = integrations.export_bundle()
        fresh = self.tmp / "other-computer"
        fresh.mkdir()
        with patch.object(integrations, "DATA", fresh):
            plan = integrations.import_plan(json.dumps(bundle), project=project)
            item = plan["items"][0]
            self.assertEqual((item["action"], item["label"]), ("create", "work"))
            self.assertEqual(item["runs"], "npx -y @zereight/mcp-gitlab@3.0.0")
            self.assertEqual(item["reenter"], [{"slot": "token", "label": "Personal access token"}])
            self.assertFalse((fresh / "integrations.json").exists())
            done = integrations.import_apply(plan["id"], ["1"])
            made = done["created"][0]
            self.assertEqual((made["name"], made["has"], made["missing"]), ("gitlab-work", {}, ["token"]))
            self.assertEqual(made["enabled"]["harnesses"], {"claude": True})
            self.assertTrue(integrations.list_accounts(project)[0]["project_on"])
            self.assertEqual(done["reenter"], [{"account": made["id"], "name": "gitlab-work", "slots": ["token"]}])
            with self.assertRaisesRegex(ValueError, "expired"):
                integrations.import_apply(plan["id"], ["1"])
            again = integrations.import_plan(bundle)
            self.assertEqual(again["items"][0]["action"], "skip")
            self.assertIn("already have a GitLab account named work", again["items"][0]["reason"])

    def test_import_refuses_changed_files_and_changed_lists(self):
        self.github()
        bundle = integrations.export_bundle()
        tampered = json.loads(json.dumps(bundle))
        tampered["accounts"][0]["label"] = "other"
        with self.assertRaisesRegex(ValueError, "changed after it was made"):
            integrations.import_plan(tampered)
        for bad in ("not json", {"schema": "something"}, "[]"):
            with self.subTest(str(bad)), self.assertRaisesRegex(ValueError, "not a Plugins export"):
                integrations.import_plan(bad)
        renamed = dict(bundle, accounts=[dict(bundle["accounts"][0], label="second")])
        renamed.pop("sha256")
        plan = integrations.import_plan(renamed)
        self.github("third", token=TOKEN + "3")
        with self.assertRaisesRegex(ValueError, "changed after you reviewed"):
            integrations.import_apply(plan["id"], ["1"])

    def test_import_skips_entries_it_cannot_trust(self):
        bundle = {
            "schema": "agent-workbench/integrations@1",
            "accounts": [
                {"service": "github", "label": "leaky", "fields": {"token": TOKEN}},
                {"service": "unknown-thing", "label": "x"},
                {"service": "gitlab", "label": "bad", "fields": {"api_url": "http://evil.test/api"}},
                "nonsense",
                {"service": "github", "label": "fine", "harnesses": {"claude": True, "vim": True}},
            ],
        }
        plan = integrations.import_plan(bundle)
        actions = [(i["action"], i["reason"][:30]) for i in plan["items"]]
        self.assertEqual([a for a, _ in actions], ["skip", "skip", "skip", "skip", "create"])
        self.assertIn("secret box", plan["items"][0]["reason"])
        self.assertNotIn(TOKEN, json.dumps(plan))
        self.assertEqual(plan["items"][4]["harnesses"], {"claude": True})
        done = integrations.import_apply(plan["id"], ["1", "5"])
        self.assertEqual([v["name"] for v in done["created"]], ["github-fine"])

    def test_copy_between_projects(self):
        first, second = self.folder("one"), self.folder("two")
        a, b = self.github("a"), self.github("b", token=TOKEN + "b")
        integrations.set_enabled(a["id"], project=first)
        result = integrations.copy_to_project(None, first, second)
        self.assertEqual(result["copied"], ["github-a"])
        self.assertEqual(result["skipped"], [{"name": "github-b", "reason": "Not switched on in the first folder."}])
        self.assertTrue(integrations.account(a["id"])["enabled"]["projects"][str(paths.canonical(second))])
        with self.assertRaisesRegex(ValueError, "two different"):
            integrations.copy_to_project(None, first, str(first))
        self.assertEqual(integrations.copy_to_project([b["id"]], first, second)["copied"], [])


class TestAccountTest(Case):
    def test_lists_tools_from_a_local_stdio_server(self):
        view = self.demo()
        result = integrations.test_account(view["id"], timeout=30)
        expected = "token_" + hashlib.sha256(DEMO_KEY.encode()).hexdigest()[:12]
        self.assertEqual(result["tools"], sorted(["echo", expected, "mode_read", "leaked_0"]))
        self.assertEqual(result["count"], 4)
        self.assertNotIn(DEMO_KEY, json.dumps(result))
        tested = integrations.account(view["id"])["tested"]
        self.assertEqual((tested["ok"], tested["count"]), (True, 4))
        integrations.set_read_only(view["id"], False)
        self.assertIn("mode_write", integrations.test_account(view["id"], timeout=30)["tools"])

    def test_failures_never_quote_the_secret(self):
        view = self.demo("crash")
        with self.assertRaises(ValueError) as caught:
            integrations.test_account(view["id"], timeout=30)
        message = str(caught.exception)
        self.assertNotIn(DEMO_KEY, message)
        self.assertIn("Could not list tools from demo-local", message)
        self.assertIn("the server refused the token [secret]", message)
        self.assertFalse(integrations.account(view["id"])["tested"]["ok"])

    def test_a_server_that_echoes_its_secret_is_redacted_in_logs_and_answers(self):
        view = self.demo("noisy")
        log = io.StringIO()
        handler = logging.StreamHandler(log)
        handler.setFormatter(logging.Formatter("%(name)s %(message)s"))
        root = logging.getLogger()
        level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.removeHandler, handler)
        self.addCleanup(root.setLevel, level)
        result = integrations.test_account(view["id"], timeout=30)
        self.assertIn("[secret]", result["tools"])
        self.assertNotIn(DEMO_KEY, json.dumps(result))
        self.assertIn("Failed to parse JSONRPC message", log.getvalue())
        self.assertNotIn(DEMO_KEY, log.getvalue())
        logging.getLogger("tests.after").warning("plain %s", DEMO_KEY)
        self.assertIn(DEMO_KEY, log.getvalue())

    def test_a_server_that_never_answers_times_out(self):
        view = self.demo("hang")
        with self.assertRaisesRegex(ValueError, "did not list its tools within 1 seconds"):
            integrations.test_account(view["id"], timeout=1)

    def test_cancel_stops_the_test(self):
        view = self.demo("hang")
        cancel = threading.Event()
        threading.Timer(0.3, cancel.set).start()
        with self.assertRaises(runtime.Cancelled):
            integrations.test_account(view["id"], timeout=30, cancel=cancel)

    def test_a_missing_command_is_named(self):
        entry = demo_entry(self.tmp / "x.py")
        entry["server"]["command"] = str(self.tmp / "no-such-program.exe")
        self.use_catalog(entry)
        view = integrations.save_account("demo", "local", {}, {"token": DEMO_KEY})
        with self.assertRaises(ValueError) as caught:
            integrations.test_account(view["id"], timeout=10)
        self.assertNotIn(DEMO_KEY, str(caught.exception))
        self.assertIn("was not found; check that it is installed", str(caught.exception))

    def test_an_account_without_its_secret_is_not_started(self):
        script = self.tmp / "demo_server.py"
        self.use_catalog(demo_entry(script))
        view = integrations.save_account("demo", "local", {}, {})
        with self.assertRaisesRegex(ValueError, "Save the Demo token of demo-local first"):
            integrations.test_account(view["id"])
        with self.assertRaisesRegex(ValueError, "between 1 and 600"):
            integrations.test_account(view["id"], timeout=0)

    def test_imap_accounts_sign_in_read_only(self):
        password = "app-password-" + "9" * 10
        view = integrations.save_account(
            "imap", "inbox", {"host": "imap.mail.test", "username": "me", "folder": "Team Mail"}, {"password": password}
        )
        calls = []

        class Box:
            def __init__(self, host, port, ssl_context=None, timeout=None):
                calls.append(("open", host, port, timeout))

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                calls.append(("close",))

            def login(self, user, secret):
                calls.append(("login", user, secret == password))
                if secret != password:
                    raise imaplib.IMAP4.error("AUTHENTICATIONFAILED for " + secret)
                return "OK", [b""]

            def select(self, folder, readonly=False):
                calls.append(("select", folder, readonly))
                return "OK", [b"12"]

        import imaplib

        with patch("imaplib.IMAP4_SSL", Box):
            result = integrations.test_account(view["id"], timeout=5)
            self.assertEqual((result["kind"], result["messages"]), ("imap", 12))
            self.assertIn(("select", '"Team Mail"', True), calls)
            integrations.save_account("imap", "inbox", {}, {"password": "wrong-password"}, view["id"])
            with self.assertRaises(ValueError) as caught:
                integrations.test_account(view["id"], timeout=5)
        self.assertIn("refused the sign-in", str(caught.exception))
        self.assertNotIn("wrong-password", str(caught.exception))


class DispatchTest(Case):
    def test_every_action_answers_without_secret_values(self):
        log = io.StringIO()
        handler = logging.StreamHandler(log)
        root = logging.getLogger()
        level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.removeHandler, handler)
        self.addCleanup(root.setLevel, level)
        out, err = io.StringIO(), io.StringIO()
        project, other = self.folder("shop"), self.folder("blog")
        answers = []
        call = lambda action, payload=None: answers.append(integrations.dispatch(action, payload or {})) or answers[-1]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            demo = self.demo(shipped=True)
            crash = self.demo("crash", label="crash", token=LONG)
            catalogue = call("integration-catalog")
            self.assertGreaterEqual(len(catalogue["services"]), 26)
            self.assertTrue(catalogue["vault"]["available"])
            saved = call("integration-account-save", {"service": "postgres", "label": "db", "secrets": {"database_uri": LONG}})
            hub = call("integration-account-save", {"service": "github", "label": "work", "secrets": {"token": TOKEN}})
            call("integration-toggle", {"account": saved["id"], "harness": "claude", "project": str(project), "on": True})
            call("integration-toggle", {"account": hub["id"], "harness": "codex", "project": str(project)})
            call("integration-toggle", {"account": hub["id"], "read_only": False})
            listed = call("integration-list", {"project": str(project)})
            self.assertEqual(
                {a["name"]: a["project_on"] for a in listed["accounts"]},
                {"demo-crash": False, "demo-local": False, "github-work": True, "postgres-db": True},
            )
            bundle = call("integration-export", {"project": str(project)})
            plan = call("integration-import-plan", {"bundle": bundle})
            self.assertEqual([i["action"] for i in plan["items"]], ["skip", "skip"])
            call("integration-import-apply", {"plan": plan["id"], "confirmed": []})
            call("integration-copy", {"from": str(project), "to": str(other)})
            self.assertEqual(integrations.servers_for(other, "codex")["github-work"]["bearer_env"][:5], "AW_I_")
            self.assertEqual(call("integration-test", {"account": demo["id"], "timeout": 30})["count"], 4)
            with self.assertRaises(ValueError) as failed:
                call("integration-test", {"account": crash["id"], "timeout": 30})
            answers.append(str(failed.exception))
            self.assertIn("[secret]", str(failed.exception))
            call("integration-account-delete", {"account": saved["id"]})
            with self.assertRaisesRegex(ValueError, "Unknown Plugins action"):
                integrations.dispatch("integration-nope", {})
            with self.assertRaisesRegex(ValueError, "agent, a project folder or read-only"):
                integrations.dispatch("integration-toggle", {"account": hub["id"]})
        pieces = [TOKEN, LONG, *integrations._chunks(LONG)]
        text = json.dumps(answers) + log.getvalue() + out.getvalue() + err.getvalue()
        for piece in pieces:
            self.assertNotIn(piece, text)
        for file in self.data.rglob("*"):
            if file.is_file():
                raw = file.read_bytes()
                for piece in pieces:
                    for encoded in (piece.encode("utf8"), piece.encode("utf-16-le")):
                        self.assertNotIn(encoded, raw, msg=str(file))

    def test_every_listed_action_is_routed_here(self):
        source = (ROOT / "integrations.py").read_text(encoding="utf8")
        for action in (
            "integration-catalog",
            "integration-list",
            "integration-account-save",
            "integration-account-delete",
            "integration-toggle",
            "integration-test",
            "integration-export",
            "integration-import-plan",
            "integration-import-apply",
            "integration-copy",
        ):
            self.assertIn(f'"{action}"', source)

    def test_bridge_supplies_progress_and_cancel(self):
        import desktop_bridge

        seen = []
        view = self.demo()
        result = desktop_bridge.supply(
            integrations.dispatch,
            "integration-test",
            {"account": view["id"], "timeout": 30},
            progress=seen.append,
            cancel=threading.Event(),
        )
        self.assertEqual(result["count"], 4)
        self.assertEqual(seen[0]["phase"], "start")


if __name__ == "__main__":
    unittest.main()
