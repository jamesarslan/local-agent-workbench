import atexit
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

import integrations
import paths
import project_profiles as projects
import project_setup as setup
import runtime

WORK_TOKEN = "lab-token-" + "W" * 14 + "-launch-work"
HOME_TOKEN = "lab-token-" + "H" * 14 + "-launch-home"
HUB_TOKEN = "hub-token-" + "B" * 18 + "-launch"


class LaunchCase(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="awb-launch-")
        self.addCleanup(holder.cleanup)
        self.tmp = paths.canonical(holder.name)
        self.data, self.work = self.tmp / "data", self.tmp / "work"
        self.data.mkdir()
        self.work.mkdir()
        self.home = self.data / "clients" / "slot"
        self.own = {}
        self.vault = integrations.MemoryVault()
        integrations.use_vault(self.vault)
        self.addCleanup(integrations.use_vault, None)
        real = setup._ancestors

        def bounded(root):
            return [f for f in real(root) if f == self.tmp or self.tmp in f.parents]

        for item in (
            patch.object(projects, "DATA", self.data),
            patch.object(integrations, "DATA", self.data),
            patch.object(runtime, "mcp_servers", side_effect=lambda s: json.loads(json.dumps(self.own))),
            patch.object(runtime, "settings", side_effect=lambda: dict(runtime.DEFAULTS)),
            patch.object(setup, "_ancestors", side_effect=bounded),
            patch.dict(os.environ),
        ):
            item.start()
            self.addCleanup(item.stop)
        os.environ.pop("GITLAB_PERSONAL_ACCESS_TOKEN", None)
        self.s = runtime.DEFAULTS | dict(workspace=str(self.work), prompt="Global prompt.")

    def account(self, service, label, token, *harnesses, read_only=True):
        fields = {"api_url": "https://gitlab.com/api/v4"} if service == "gitlab" else {}
        slot = "token"
        view = integrations.save_account(service, label, fields, {slot: token})
        for harness in harnesses:
            integrations.set_enabled(view["id"], harness=harness, project=self.work)
        if not read_only:
            integrations.set_read_only(view["id"], False)
        return view, f"AW_I_{view['id'].upper()}_TOKEN"

    def files(self):
        return [p for p in self.data.rglob("*") if p.is_file()]


class DeliveryTest(LaunchCase):
    def test_claude_code_gets_references_and_the_session_gets_values(self):
        _, lab = self.account("gitlab", "work", WORK_TOKEN, "claude")
        _, hub = self.account("github", "work", HUB_TOKEN, "claude")
        found = setup.launch_mcp(self.s, "Claude Code", self.home)
        self.assertEqual(found["servers"], ["github-work", "gitlab-work"])
        file = self.home / "claude-mcp" / "mcp.json"
        self.assertEqual(found["argv"], ["--mcp-config", str(file)])
        entries = json.loads(file.read_text(encoding="utf8"))["mcpServers"]
        self.assertEqual(
            entries["gitlab-work"],
            {
                "type": "stdio",
                "command": "npx",
                "args": ["-y", "@zereight/mcp-gitlab@3.0.0"],
                "env": {
                    "GITLAB_API_URL": "https://gitlab.com/api/v4",
                    "GITLAB_DISABLE_VERSION_CHECK": "true",
                    "GITLAB_PERMISSION_MODE": "readonly",
                    "GITLAB_PERSONAL_ACCESS_TOKEN": "${" + lab + "}",
                },
            },
        )
        self.assertEqual(
            entries["github-work"],
            {
                "type": "http",
                "url": "https://api.githubcopilot.com/mcp/readonly",
                "headers": {"Authorization": "Bearer ${" + hub + "}"},
            },
        )
        self.assertEqual(found["env"], {lab: WORK_TOKEN, hub: HUB_TOKEN})
        text = file.read_text(encoding="utf8")
        self.assertNotIn(WORK_TOKEN, text)
        self.assertNotIn(HUB_TOKEN, text)

    def test_two_accounts_of_one_service_reach_claude_under_their_own_variables(self):
        _, work = self.account("gitlab", "work", WORK_TOKEN, "claude")
        _, home = self.account("gitlab", "home", HOME_TOKEN, "claude")
        found = setup.launch_mcp(self.s, "Claude Code", self.home)
        self.assertEqual(found["servers"], ["gitlab-home", "gitlab-work"])
        self.assertEqual(found["env"], {work: WORK_TOKEN, home: HOME_TOKEN})

    def test_codex_receives_variable_names_and_values_only_in_its_environment(self):
        os.environ["GITLAB_PERSONAL_ACCESS_TOKEN"] = "the-user-own-value"
        _, lab = self.account("gitlab", "work", WORK_TOKEN, "codex")
        _, hub = self.account("github", "work", HUB_TOKEN, "codex", read_only=False)
        found = setup.launch_mcp(self.s, "Codex", self.home)
        self.assertEqual(found["servers"], ["github-work", "gitlab-work"])
        flags = [found["argv"][i + 1] for i in range(0, len(found["argv"]), 2)]
        self.assertIn('mcp_servers.gitlab-work.env_vars=["GITLAB_PERSONAL_ACCESS_TOKEN"]', flags)
        self.assertIn('mcp_servers.gitlab-work.env.GITLAB_PERMISSION_MODE="readonly"', flags)
        self.assertIn('mcp_servers.github-work.url="https://api.githubcopilot.com/mcp/"', flags)
        self.assertIn(f'mcp_servers.github-work.bearer_token_env_var="{hub}"', flags)
        joined = " ".join(found["argv"])
        self.assertNotIn(WORK_TOKEN, joined)
        self.assertNotIn(HUB_TOKEN, joined)
        self.assertEqual(found["env"]["GITLAB_PERSONAL_ACCESS_TOKEN"], WORK_TOKEN)
        self.assertEqual(found["env"][hub], HUB_TOKEN)

    def test_codex_takes_only_one_account_per_variable(self):
        self.account("gitlab", "work", WORK_TOKEN, "codex")
        self.account("gitlab", "home", HOME_TOKEN, "codex")
        found = setup.launch_mcp(self.s, "Codex", self.home)
        self.assertEqual(found["servers"], ["gitlab-home"])
        self.assertEqual(found["env"]["GITLAB_PERSONAL_ACCESS_TOKEN"], HOME_TOKEN)
        self.assertEqual(
            found["skipped"],
            [
                {
                    "name": "gitlab-work",
                    "reason": "Codex cannot receive gitlab-work because its variable "
                    "GITLAB_PERSONAL_ACCESS_TOKEN conflicts with this session.",
                }
            ],
        )

    def test_pi_gets_references_in_its_settings_folder(self):
        _, lab = self.account("gitlab", "work", WORK_TOKEN, "pi")
        found = setup.launch_mcp(self.s, "Pi", self.home)
        file = self.home / "pi" / "mcp.json"
        self.assertEqual(found["files"], [str(file)])
        entry = json.loads(file.read_text(encoding="utf8"))["mcpServers"]["gitlab-work"]
        self.assertNotIn("type", entry)
        self.assertEqual(entry["env"]["GITLAB_PERSONAL_ACCESS_TOKEN"], "${" + lab + "}")
        self.assertEqual(found["env"], {lab: WORK_TOKEN})

    def test_omp_profile_entries_carry_references_and_the_session_carries_values(self):
        _, lab = self.account("gitlab", "work", WORK_TOKEN, "omp")
        entries = setup.omp_entries(self.s, set())
        self.assertEqual(entries["gitlab-work"]["env"]["GITLAB_PERSONAL_ACCESS_TOKEN"], "${" + lab + "}")
        self.assertNotIn(WORK_TOKEN, json.dumps(entries))
        self.assertEqual(setup.omp_entries(self.s, {"gitlab-work"}), {})
        found = setup.launch_mcp(self.s, "OMP", self.home)
        self.assertEqual((found["argv"], found["servers"], found["env"]), ([], ["gitlab-work"], {lab: WORK_TOKEN}))

    def test_agents_that_take_no_servers_never_read_the_vault(self):
        for harness in ("hermes", "opencode", "omp", "pi"):
            self.account("gitlab", harness, WORK_TOKEN + harness, harness)
        reads = self.vault.reads
        for harness, home in (("Hermes", self.home), ("opencode", self.home), ("OMP", None), ("Pi", None)):
            with self.subTest(harness):
                found = setup.launch_mcp(self.s, harness, home)
                self.assertEqual((found["servers"], found["env"]), ([], {}))
                self.assertTrue(found["skipped"])
        self.assertEqual(self.vault.reads, reads)

    def test_project_setup_review_shows_accounts_without_reading_secrets(self):
        self.account("gitlab", "work", WORK_TOKEN, "claude")
        quiet, _ = self.account("github", "quiet", HUB_TOKEN, "codex")
        empty = integrations.save_account("github", "empty", {}, {})
        integrations.set_enabled(empty["id"], harness="claude", project=self.work)
        reads = self.vault.reads
        view = setup.resolve(self.work, "Claude Code", s=self.s)
        self.assertEqual(self.vault.reads, reads)
        rows = {row["name"]: row for row in view["mcp"]["launch"]}
        self.assertEqual(rows["gitlab-work"]["origin"], "integration")
        self.assertEqual(rows["gitlab-work"]["status"], "sent")
        self.assertEqual(rows["gitlab-work"]["summary"], "npx -y @zereight/mcp-gitlab@3.0.0")
        self.assertEqual(rows["github-quiet"]["status"], "off")
        self.assertEqual(rows["github-empty"]["status"], "skipped")
        self.assertIn("Save the Personal access token of github-empty", rows["github-empty"]["reason"])
        self.assertNotIn(WORK_TOKEN, json.dumps(view))

    def test_registered_servers_win_and_project_servers_yield(self):
        self.own = {"gitlab-work": {"type": "stdio", "command": "uvx", "args": ["other"]}}
        self.account("gitlab", "work", WORK_TOKEN, "claude")
        self.account("github", "work", HUB_TOKEN, "claude")
        setup_file = self.work / ".agent-workbench" / "project.json"
        setup_file.parent.mkdir()
        setup_file.write_text(
            json.dumps(
                {
                    "version": 1,
                    "mcp": {
                        "github-work": {
                            "transport": "stdio",
                            "command": "npx",
                            "args": ["-y", "@playwright/mcp@0.0.86"],
                            "enabled": True,
                        }
                    },
                }
            ),
            encoding="utf8",
        )
        setup.grant(self.work, setup.consent_status(self.work)["digest"])
        found = setup.launch_mcp(self.s, "Claude Code", self.home)
        self.assertEqual(found["servers"], ["gitlab-work", "github-work"])
        entries = json.loads((self.home / "claude-mcp" / "mcp.json").read_text(encoding="utf8"))["mcpServers"]
        self.assertEqual(entries["gitlab-work"]["args"], ["other"])
        self.assertEqual(entries["github-work"]["type"], "http")
        reasons = {row["name"]: row["reason"] for row in found["skipped"]}
        self.assertIn("registered server gitlab-work is used instead of the Plugins account", reasons["gitlab-work"])
        self.assertIn("registered server github-work is used instead of the project's", reasons["github-work"])
        self.assertNotIn(WORK_TOKEN, json.dumps(found["env"]))

    def test_a_secret_missing_from_the_vault_skips_only_that_server(self):
        view, lab = self.account("gitlab", "work", WORK_TOKEN, "claude")
        _, hub = self.account("github", "work", HUB_TOKEN, "claude")
        self.vault.items.pop(("Agent Workbench", f"integration:{view['id']}:token"))
        found = setup.launch_mcp(self.s, "Claude Code", self.home)
        self.assertEqual((found["servers"], found["env"]), (["github-work"], {hub: HUB_TOKEN}))
        self.assertIn("missing from the system credential vault", found["skipped"][0]["reason"])

    def test_a_damaged_list_stops_the_launch_but_not_the_review(self):
        self.account("gitlab", "work", WORK_TOKEN, "claude")
        (self.data / "integrations.json").write_text("{broken", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "integrations.json"):
            setup.launch_mcp(self.s, "Claude Code", self.home)
        view = setup.resolve(self.work, "Claude Code", s=self.s)
        self.assertTrue(any("integrations.json" in warning for warning in view["warnings"]))
        self.assertEqual(setup.omp_entries(self.s, set()), {})

    def test_folders_without_plugins_accounts_launch_as_before(self):
        other = self.tmp / "other"
        other.mkdir()
        view, _ = self.account("gitlab", "work", WORK_TOKEN, "claude")
        integrations.set_enabled(view["id"], project=self.work, on=False)
        integrations.set_enabled(view["id"], project=other)
        found = setup.launch_mcp(self.s, "Claude Code", self.home)
        self.assertEqual((found["argv"], found["env"], found["servers"], found["skipped"]), ([], {}, [], []))
        (self.data / "integrations.json").unlink()
        self.assertEqual(setup.launch_mcp(self.s, "Codex", self.home)["servers"], [])

    def test_no_launch_file_under_the_data_folder_holds_a_secret(self):
        self.account("gitlab", "work", WORK_TOKEN, "claude", "codex", "pi", "omp")
        self.account("github", "work", HUB_TOKEN, "claude", "codex", "pi", "omp")
        for harness in ("Claude Code", "Codex", "Pi", "OMP", "Hermes", "opencode"):
            setup.launch_mcp(self.s, harness, self.home)
            setup.resolve(self.work, harness, s=self.s)
        runtime.write_json(self.data / "omp-profile.json", {"mcpServers": setup.omp_entries(self.s, set())})
        self.assertTrue(any(p.name == "mcp.json" for p in self.files()))
        for file in self.files():
            raw = file.read_bytes()
            for token in (WORK_TOKEN, HUB_TOKEN):
                self.assertNotIn(token.encode("utf8"), raw, msg=str(file))
                self.assertNotIn(token.encode("utf-16-le"), raw, msg=str(file))


if __name__ == "__main__":
    unittest.main()
