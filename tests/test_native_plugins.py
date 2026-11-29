"""Tests for native MCP plugins, encrypted connection backup, and Slack/mail message delivery."""

import atexit
import base64
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

if "WORKBENCH_DATA" not in os.environ:
    os.environ["WORKBENCH_DATA"] = tempfile.mkdtemp(prefix="awb-native-")
    atexit.register(shutil.rmtree, os.environ["WORKBENCH_DATA"], ignore_errors=True)

import factory_engine
import integrations
from native_plugins import browser_control_mcp, notify_hooks, notify_mcp, voice_call_mcp, work_board_mcp
import runtime


class VoicePluginTest(unittest.TestCase):
    def test_allowlist_is_fail_closed_and_rejects_empty_caller(self):
        allow = voice_call_mcp.parse_allowlist("+15551234567, +1 (555) 987-6543")
        self.assertTrue(voice_call_mcp.caller_allowed("+15551234567", allow))
        self.assertTrue(voice_call_mcp.caller_allowed("+15559876543", allow))
        self.assertFalse(voice_call_mcp.caller_allowed("", allow))
        self.assertFalse(voice_call_mcp.caller_allowed("   ", allow))
        self.assertFalse(voice_call_mcp.caller_allowed(None, allow))
        self.assertFalse(voice_call_mcp.caller_allowed("+15550000000", allow))
        self.assertFalse(voice_call_mcp.caller_allowed("+15551234567", set()))

    def test_twilio_signature_enforced_with_no_fallback_secret(self):
        url = "https://example.com/voice"
        params = {"From": "+15551234567", "CallSid": "CA123"}
        secret = "test-twilio-auth-token"
        data = url + "CallSidCA123From+15551234567"
        valid = base64.b64encode(hmac.new(secret.encode(), data.encode(), hashlib.sha1).digest()).decode()
        self.assertTrue(voice_call_mcp.verify_twilio_signature(url, params, valid, secret))
        self.assertFalse(voice_call_mcp.verify_twilio_signature(url, params, "bad-sig", secret))
        self.assertFalse(voice_call_mcp.verify_twilio_signature(url, params, "", secret))
        with self.assertRaises(ValueError):
            voice_call_mcp.verify_twilio_signature(url, params, valid, "")

    def test_place_call_enforces_read_only_and_allowlist(self):
        env = {
            "AW_VOICE_PROVIDER": "twilio",
            "AW_VOICE_ACCOUNT_ID": "AC123",
            "AW_VOICE_API_KEY": "tok-secret",
            "AW_VOICE_FROM_NUMBER": "+15550001111",
            "AW_VOICE_ALLOWLIST": "+15551234567",
        }
        calls = []

        def fake_http(url, method="GET", headers=None, data=None, timeout=20):
            calls.append((url, method, data))
            return 201, {"sid": "CA999", "status": "queued"}

        res = voice_call_mcp.place_call("+15551234567", "Build passed", env=env, http_fn=fake_http)
        self.assertEqual(res["call_id"], "CA999")
        self.assertEqual(len(calls), 1)
        with self.assertRaisesRegex(ValueError, "allowlist"):
            voice_call_mcp.place_call("+15559998888", "Hi", env=env, http_fn=fake_http)
        with self.assertRaisesRegex(ValueError, "read-only"):
            voice_call_mcp.place_call("+15551234567", "Hi", env=env | {"AW_VOICE_READ_ONLY": "1"}, http_fn=fake_http)

    def test_mcp_stdio_roundtrip(self):
        srv = voice_call_mcp.build_server({"AW_VOICE_PROVIDER": "twilio"})
        init = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init["result"]["serverInfo"]["name"], "workbench-voice")
        tools = srv.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, {"place_call", "speak_reminder", "call_status", "verify_webhook"})


class BrowserPluginTest(unittest.TestCase):
    def test_loopback_and_scheme_restrictions(self):
        self.assertEqual(browser_control_mcp.validate_cdp_endpoint("http://127.0.0.1:9222"), "http://127.0.0.1:9222")
        self.assertEqual(browser_control_mcp.validate_cdp_endpoint("http://localhost:9333"), "http://localhost:9333")
        with self.assertRaises(ValueError):
            browser_control_mcp.validate_cdp_endpoint("http://192.168.1.10:9222")
        with self.assertRaises(ValueError):
            browser_control_mcp.validate_nav_url("file:///etc/passwd")
        with self.assertRaises(ValueError):
            browser_control_mcp.validate_nav_url("javascript:alert(1)")
        self.assertEqual(browser_control_mcp.validate_nav_url("https://example.com/a"), "https://example.com/a")

    def test_read_only_blocks_navigate(self):
        srv = browser_control_mcp.build_server({"AW_BROWSER_READ_ONLY": "1"})
        res = srv.call_tool("navigate", {"url": "https://example.com"})
        self.assertTrue(res["isError"])
        self.assertIn("read-only", res["content"][0]["text"])
        for tool, args in (
            ("click", {"index": 0}),
            ("type_text", {"index": 0, "text": "hello"}),
            ("launch_browser", {"url": "https://example.com"}),
        ):
            r = srv.call_tool(tool, args)
            self.assertTrue(r["isError"], tool)
            self.assertIn("read-only", r["content"][0]["text"])
        names = {t["name"] for t in srv.list_tools()}
        self.assertTrue({"snapshot_dom", "click", "type_text", "launch_browser", "screenshot"} <= names)


class WorkBoardPluginTest(unittest.TestCase):
    def test_leases_expiry_and_dead_letter(self):
        with tempfile.TemporaryDirectory() as tmp:
            board = work_board_mcp.WorkBoard(Path(tmp) / "wb.sqlite3")
            item = board.create("Fix login bug", {"ticket": "T-1"}, max_attempts=2)
            self.assertEqual(item["state"], "queued")
            claimed = board.claim_next("worker-1", lease_seconds=60)
            self.assertEqual(claimed["id"], item["id"])
            self.assertEqual(claimed["attempts"], 1)
            self.assertIsNone(board.claim_next("worker-2"))
            # First failure requeues
            failed1 = board.fail(claimed["id"], claimed["lease_token"], "transient error")
            self.assertEqual(failed1["state"], "queued")
            # Second attempt fails -> dead-letter
            claimed2 = board.claim_next("worker-2", lease_seconds=60)
            self.assertEqual(claimed2["attempts"], 2)
            failed2 = board.fail(claimed2["id"], claimed2["lease_token"], "still broken")
            self.assertEqual(failed2["state"], "dead-letter")
            # Another item completes cleanly
            item2 = board.create("Ship release")
            c = board.claim_next("worker-1", lease_seconds=30)
            renewed = board.renew_lease(c["id"], c["lease_token"], lease_seconds=120)
            self.assertGreater(renewed["lease_until"], c["lease_until"])
            done = board.complete(c["id"], c["lease_token"], "Shipped v1")
            self.assertEqual(done["state"], "done")
            self.assertEqual(done["result"], "Shipped v1")


class NotifyPluginTest(unittest.TestCase):
    def test_hooks_save_and_fire_without_shipping_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "notify.json"
            srv = notify_mcp.build_server({"AW_NOTIFY_CONFIG": str(cfg)})
            res = srv.call_tool("configure_hook", {"enabled": True, "event": "run.succeeded", "desktop": True})
            self.assertFalse(res["isError"])
            with patch.object(notify_hooks, "notify_desktop", return_value=True) as mock_desk:
                out = notify_hooks.notify_event("run.succeeded", {"factory_name": "Tests", "message": "Green"}, path=cfg)
                self.assertTrue(out["fired"])
                self.assertTrue(out["desktop"])
                mock_desk.assert_called_once()
            # Rejects unsupported sound extension
            bad = srv.call_tool("configure_hook", {"event": "run.failed", "sound": "/tmp/run.sh"})
            self.assertTrue(bad["isError"])


class EncryptedBackupAndDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aw-native-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.vault = integrations.MemoryVault()
        integrations.use_vault(self.vault)
        self.addCleanup(integrations.use_vault, None)
        p_data = patch.object(integrations, "DATA", self.tmp)
        p_data.start()
        self.addCleanup(p_data.stop)

    def test_encrypted_export_and_import_roundtrip_restores_secrets(self):
        saved = integrations.save_account("slack", "Bot", {}, {"bot_token": "xoxb-super-secret-value"})
        bundle = integrations.export_bundle([saved["id"]], passphrase="correct-horse-battery")
        self.assertEqual(bundle["schema"], integrations.ENCRYPTED_EXPORT_SCHEMA)
        self.assertNotIn("xoxb-super-secret-value", json.dumps(bundle))

        # Delete original account & vault secret
        integrations.delete_account(saved["id"])
        self.assertEqual(integrations.list_accounts(), [])

        # Wrong passphrase refused
        with self.assertRaisesRegex(ValueError, "decrypt"):
            integrations.import_plan(bundle, passphrase="wrong-passphrase")

        # Correct passphrase plans without leaking secrets, then restores to vault on apply
        plan = integrations.import_plan(bundle, passphrase="correct-horse-battery")
        self.assertTrue(plan["encrypted"])
        self.assertNotIn("xoxb-super-secret-value", json.dumps(plan))
        self.assertEqual(plan["items"][0]["restores_secrets"], ["bot_token"])

        applied = integrations.import_apply(plan["id"], ["1"])
        self.assertEqual(len(applied["created"]), 1)
        self.assertEqual(applied["reenter"], [])
        restored_id = applied["created"][0]["id"]
        self.assertEqual(integrations.secret(restored_id, "bot_token"), "xoxb-super-secret-value")

    def test_slack_message_delivery_uses_fixed_target_and_thread_ts(self):
        saved = integrations.save_account("slack", "Alerts", {}, {"bot_token": "xoxb-live-token"})
        sent = {}

        def fake_slack(account_id, channel, text, thread_ts=""):
            sent.update(account_id=account_id, channel=channel, text=text, thread_ts=thread_ts)
            return {"service": "slack", "channel": channel, "ts": "1700000001.000200"}

        with patch.object(factory_engine, "_deliver_slack", side_effect=fake_slack):
            res = factory_engine._deliver_message(
                {"service": "slack", "account": saved["id"], "target": "C0123456789", "reply_to_trigger": True},
                "Approved summary.",
                {"id": "run-1", "factory_name": "Triage"},
                {"ts": "1700000000.000100"},
            )
        self.assertEqual(res["channel"], "C0123456789")
        self.assertEqual(sent["thread_ts"], "1700000000.000100")

    def test_exclusive_project_toggle_switches_sibling_accounts(self):
        proj = self.tmp / "proj"
        proj.mkdir()
        a1 = integrations.save_account("slack", "Work", {}, {"bot_token": "xoxb-work-token-1"})
        a2 = integrations.save_account("slack", "Personal", {}, {"bot_token": "xoxb-pers-token-2"})
        integrations.set_enabled(a1["id"], project=str(proj), on=True)
        integrations.set_enabled(a2["id"], project=str(proj), on=True, exclusive=True)
        listed = {a["id"]: a for a in integrations.list_accounts(str(proj))}
        self.assertFalse(listed[a1["id"]]["project_on"])
        self.assertTrue(listed[a2["id"]]["project_on"])

    def test_github_oauth_connect_saves_token_to_vault_only(self):
        from types import SimpleNamespace

        def fake_run(argv, **kwargs):
            if argv[1:] == ["auth", "token"]:
                return SimpleNamespace(returncode=0, stdout="gho_fake_oauth_token_12345\n", stderr="")
            if argv[1:3] == ["api", "user"]:
                return SimpleNamespace(returncode=0, stdout="octocat\n", stderr="")
            return SimpleNamespace(returncode=1, stdout="", stderr="")

        with patch("shutil.which", return_value="/usr/bin/gh"), patch("subprocess.run", side_effect=fake_run):
            res = integrations.dispatch("integration-github-oauth", {})
        self.assertTrue(res["connected"])
        self.assertEqual(res["account"]["label"], "octocat")
        self.assertNotIn("gho_fake_oauth_token_12345", json.dumps(res))
        self.assertEqual(integrations.secret(res["account"]["id"], "token"), "gho_fake_oauth_token_12345")


if __name__ == "__main__":
    unittest.main()
