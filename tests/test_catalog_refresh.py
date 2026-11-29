"""Catalog refresh check against a fake Hugging Face API, and the refreshed catalog data."""

import atexit
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import types
import unittest
from unittest.mock import patch

if "WORKBENCH_DATA" not in os.environ:
    os.environ["WORKBENCH_DATA"] = tempfile.mkdtemp(prefix="awb-test-")
    atexit.register(shutil.rmtree, os.environ["WORKBENCH_DATA"], ignore_errors=True)

import requests

import catalog
import recommend

OLD = "1111111111111111111111111111111111111111"
NEW = "2222222222222222222222222222222222222222"
LORA_OLD = "3333333333333333333333333333333333333333"
LORA_NEW = "4444444444444444444444444444444444444444"
SHA = {letter: letter * 64 for letter in "abcdef"}
INKLING_GGUF = "8078d149286eec7193795413b9e0643da6d11fa1"
STRATA = "5623ceb47d7a01db827460ce1c23e7818a75661b"
PI_LORA = "8d558df5eca20528aa20bba007308b23ab9eb873"
QWEN = "4af51b3542f775b0a8e4b310bfb3f17e01c306c9"


def data():
    return {
        "schema": 1,
        "updated": "2026-11-22",
        "engine_build": "b12633",
        "families": {
            "plain": {
                "kv_kib_per_token": 64,
                "kv_fixed_gib": 0.0,
                "compute_gib": 1.0,
                "compute_gib_metal": 2.0,
                "token_overhead_bytes": 0,
            }
        },
        "models": [
            {"id": "alpha", "label": "Alpha", "family": "plain", "repo": "org/Alpha", "revision": OLD,
             "engine": "llama.cpp", "licence": "Apache-2.0", "files": [
                 {"path": "Alpha-Q4.gguf", "bytes": 100, "sha256": SHA["a"], "role": "weights"},
                 {"path": "template.jinja", "bytes": 7, "sha256": None, "role": "companion"},
                 {"path": "Alpha-lora.gguf", "bytes": 9, "sha256": SHA["b"], "role": "lora",
                  "repo": "org/Lora", "revision": LORA_OLD},
             ]},
            {"id": "beta", "label": "Beta", "family": "plain", "repo": "org/Alpha", "revision": OLD,
             "engine": "llama.cpp", "licence": "Apache-2.0", "files": [
                 {"path": "sub/Beta-Q8.gguf_file", "bytes": 200, "sha256": SHA["c"], "role": "weights"},
             ]},
        ],
        "picks": [
            {"id": "alpha-pick", "model": "alpha", "backends": ["cuda"], "min_memory_gib": 0, "rank": 1,
             "status": "suggested", "tool_calling": "ok", "why": "A fixture pick.",
             "settings": {"context": 4096}},
            {"id": "beta-pick", "model": "beta", "backends": ["cuda"], "min_memory_gib": 0, "rank": 2,
             "status": "suggested", "tool_calling": "ok", "why": "A fixture pick.",
             "settings": {"context": 4096}},
        ],
    }


def sibling(name, size, sha=None, blob=None, license_=None):
    row = {"rfilename": name, "size": size, "blobId": blob or ("b" + name)[:40]}
    if sha:
        row["lfs"] = {"sha256": sha, "size": size, "pointerSize": 134}
    return row


def listing(sha, *rows, licence="apache-2.0"):
    return {"id": "x", "sha": sha, "siblings": list(rows), "cardData": {"license": licence}}


def alpha_files():
    return [
        sibling("Alpha-Q4.gguf", 100, SHA["a"]),
        sibling("template.jinja", 7, blob="t" * 40),
        sibling("sub/Beta-Q8.gguf_file", 200, SHA["c"]),
    ]


def lora_files():
    return [sibling("Alpha-lora.gguf", 9, SHA["b"])]


class Reply:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return copy.deepcopy(self.body)


class Hub:
    """A fake requests session: routes[(repo, revision or None)] -> (status, body)."""

    def __init__(self, routes):
        self.routes, self.asked = routes, []

    def get(self, url, params=None, headers=None, timeout=None):
        self.asked.append((url, params, headers, timeout))
        prefix = catalog.HUB + "/api/models/"
        assert url.startswith(prefix), url
        rest = url[len(prefix):]
        repo, _, revision = rest.partition("/revision/")
        answer = self.routes.get((repo, revision or None))
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            return Reply(404, {"error": "Repository not found"})
        return Reply(*answer)


def current_routes():
    return {
        ("org/Alpha", OLD): (200, listing(OLD, *alpha_files())),
        ("org/Alpha", None): (200, listing(OLD, *alpha_files())),
        ("org/Lora", LORA_OLD): (200, listing(LORA_OLD, *lora_files())),
        ("org/Lora", None): (200, listing(LORA_OLD, *lora_files())),
    }


def check(routes, raw=None):
    return catalog.check_catalog(raw or data(), session=Hub(routes), headers={})


def states(report):
    return {row["id"]: row["state"] for row in report["models"]}


def files(report, model):
    row = next(row for row in report["models"] if row["id"] == model)
    return {file["path"]: file for file in row["files"]}


class CheckTest(unittest.TestCase):
    def test_current_catalog(self):
        hub = Hub(current_routes())
        report = catalog.check_catalog(data(), session=hub, headers={"Authorization": "Bearer t"})
        self.assertEqual(states(report), {"alpha": "current", "beta": "current"})
        self.assertEqual(report["bumps"], [])
        self.assertEqual(report["summary"], dict(current=2, behind=0, changed=0, broken=0, unreachable=0))
        self.assertEqual(report["catalog_updated"], "2026-11-22")
        self.assertRegex(report["checked_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        shown = files(report, "alpha")
        self.assertEqual(shown["Alpha-Q4.gguf"]["checked"], "sha256")
        self.assertEqual(shown["template.jinja"]["checked"], "size")
        self.assertEqual(report["models"][0]["hub_licence"], "apache-2.0")
        self.assertEqual(len(hub.asked), 4)
        for url, params, headers, timeout in hub.asked:
            self.assertEqual(params, {"blobs": "true"})
            self.assertEqual(headers, {"Authorization": "Bearer t"})
            self.assertEqual(timeout, (10, 30))

    def test_new_head_with_the_same_files_proposes_bumps(self):
        routes = current_routes()
        routes[("org/Alpha", None)] = (200, listing(NEW, *alpha_files()))
        routes[("org/Lora", None)] = (200, listing(LORA_NEW, *lora_files()))
        report = check(routes)
        self.assertEqual(states(report), {"alpha": "behind", "beta": "behind"})
        self.assertEqual(
            report["bumps"],
            [
                dict(model="alpha", file=None, repo="org/Alpha", old=OLD, new=NEW),
                dict(model="alpha", file="Alpha-lora.gguf", repo="org/Lora", old=LORA_OLD, new=LORA_NEW),
                dict(model="beta", file=None, repo="org/Alpha", old=OLD, new=NEW),
            ],
        )
        self.assertEqual(files(report, "alpha")["template.jinja"]["state"], "same")
        moved = catalog.apply_bumps(data(), report["bumps"], today="2026-11-28")
        self.assertEqual(moved["updated"], "2026-11-28")
        self.assertEqual([m["revision"] for m in moved["models"]], [NEW, NEW])
        self.assertEqual(moved["models"][0]["files"][2]["revision"], LORA_NEW)
        self.assertEqual(moved["models"][0]["files"][0], data()["models"][0]["files"][0])
        meta, entries = catalog.parse_catalog(moved, catalog.ROOT)
        self.assertEqual(len(entries), 2)
        self.assertEqual(data()["models"][0]["revision"], OLD)

    def test_changed_or_gone_files_block_the_bump(self):
        routes = current_routes()
        head = alpha_files()
        head[0] = sibling("Alpha-Q4.gguf", 101, SHA["d"])
        routes[("org/Alpha", None)] = (200, listing(NEW, head[0], head[1]))
        report = check(routes)
        self.assertEqual(states(report), {"alpha": "changed", "beta": "changed"})
        alpha = files(report, "alpha")
        self.assertEqual(alpha["Alpha-Q4.gguf"]["state"], "changed")
        self.assertEqual((alpha["Alpha-Q4.gguf"]["head_bytes"], alpha["Alpha-Q4.gguf"]["head_sha256"]), (101, SHA["d"]))
        self.assertEqual(files(report, "beta")["sub/Beta-Q8.gguf_file"]["state"], "gone")
        self.assertEqual(report["bumps"], [])
        self.assertEqual(report["summary"]["changed"], 2)

    def test_a_changed_blob_counts_for_files_without_a_digest(self):
        routes = current_routes()
        head = alpha_files()
        head[1] = sibling("template.jinja", 7, blob="u" * 40)
        routes[("org/Alpha", None)] = (200, listing(NEW, *head))
        report = check(routes)
        self.assertEqual(files(report, "alpha")["template.jinja"]["state"], "changed")
        self.assertEqual(states(report), {"alpha": "changed", "beta": "behind"})
        self.assertEqual([b["model"] for b in report["bumps"]], ["beta"])

    def test_a_catalog_that_disagrees_with_its_own_revision_is_broken(self):
        routes = current_routes()
        pinned = alpha_files()
        pinned[0] = sibling("Alpha-Q4.gguf", 100, SHA["e"])
        routes[("org/Alpha", OLD)] = (200, listing(OLD, pinned[0], pinned[1]))
        report = check(routes)
        self.assertEqual(states(report), {"alpha": "broken", "beta": "broken"})
        self.assertEqual(files(report, "alpha")["Alpha-Q4.gguf"]["state"], "mismatch")
        self.assertEqual(files(report, "beta")["sub/Beta-Q8.gguf_file"]["state"], "missing")
        self.assertEqual(report["summary"]["broken"], 2)

    def test_failures_are_one_sentence_per_model(self):
        cases = {
            "gone": (None, "Hugging Face no longer lists org/Lora at revision 333333333333"),
            "refused": ((401, {}), "Hugging Face refused to list org/Lora"),
            "busy": ((503, {}), "Hugging Face answered with HTTP 503 for org/Lora"),
            "offline": (requests.ConnectionError("down"), "Hugging Face did not answer for org/Lora"),
            "garbled": ((200, ValueError("not json")), "cannot read"),
            "shapeless": ((200, {"sha": "main", "siblings": []}), "cannot read"),
            "bad sibling": ((200, listing(LORA_OLD, {"size": 3})), "cannot read"),
        }
        for name, (answer, words) in cases.items():
            with self.subTest(name):
                routes = current_routes()
                if answer is None:
                    del routes[("org/Lora", LORA_OLD)]
                else:
                    routes[("org/Lora", LORA_OLD)] = answer
                report = check(routes)
                self.assertEqual(states(report), {"alpha": "unreachable", "beta": "current"})
                message = report["models"][0]["message"]
                self.assertIn(words, message)
                self.assertTrue(message.endswith("."))
                self.assertNotIn("\n", message)
                self.assertEqual(files(report, "alpha")["Alpha-lora.gguf"]["state"], "unreachable")
                self.assertEqual(report["bumps"], [])

    def test_hub_revision_reads_one_listing(self):
        hub = Hub({("org/Alpha", OLD): (200, listing(OLD, *alpha_files(), licence="mit"))})
        commit, found, licence = catalog.hub_revision("org/Alpha", OLD, hub, {})
        self.assertEqual((commit, licence), (OLD, "mit"))
        self.assertEqual(found["Alpha-Q4.gguf"], dict(bytes=100, sha256=SHA["a"], blob="bAlpha-Q4.gguf"))
        self.assertIsNone(found["template.jinja"]["sha256"])
        self.assertEqual(hub.asked[0][0], catalog.HUB + "/api/models/org/Alpha/revision/" + OLD)
        upper = Hub({("org/Alpha", None): (200, listing(OLD, sibling("x.gguf", 1, "AB" * 32)))})
        self.assertEqual(catalog.hub_revision("org/Alpha", None, upper, {})[1]["x.gguf"]["sha256"], "ab" * 32)

    def test_a_damaged_catalog_is_refused(self):
        raw = data()
        raw["models"][0]["revision"] = "main"
        with self.assertRaises(ValueError) as caught:
            check(current_routes(), raw)
        self.assertEqual(str(caught.exception), catalog.DAMAGED)

    def test_apply_bumps_only_moves_matching_pins(self):
        bumps = [
            dict(model="alpha", file=None, repo="org/Alpha", old=LORA_OLD, new=NEW),
            dict(model="missing", file=None, repo="org/Alpha", old=OLD, new=NEW),
            dict(model="alpha", file="Alpha-lora.gguf", repo="org/Lora", old=OLD, new=NEW),
        ]
        self.assertEqual(catalog.apply_bumps(data(), bumps, today="2026-11-28"), data())
        self.assertEqual(catalog.apply_bumps(data(), []), data())

    def test_command_line_check(self):
        out = Path(tempfile.mkdtemp(prefix="awb-refresh-"))
        self.addCleanup(shutil.rmtree, out, ignore_errors=True)
        source = out / "model_catalog.json"
        source.write_text(json.dumps(data()), encoding="utf8")
        routes = current_routes()
        routes[("org/Alpha", None)] = (200, listing(NEW, *alpha_files()))
        written = out / "proposed.json"

        def offline(hub):
            web = types.SimpleNamespace(get=hub.get, RequestException=requests.RequestException)
            stack = contextlib.ExitStack()
            stack.enter_context(patch.object(catalog, "CATALOG_FILE", source))
            stack.enter_context(patch.object(catalog, "requests", web))
            stack.enter_context(patch.object(catalog, "_hub_headers", return_value={}))
            return stack

        printed = io.StringIO()
        with offline(Hub(routes)), contextlib.redirect_stdout(printed):
            code = catalog.main(["check", "--write", str(written)])
        self.assertEqual(code, 0)
        shown = json.loads(printed.getvalue())
        self.assertEqual(shown["summary"]["behind"], 2)
        proposed = json.loads(written.read_text(encoding="utf8"))
        self.assertEqual([m["revision"] for m in proposed["models"]], [NEW, NEW])
        routes[("org/Alpha", None)] = (200, listing(NEW, sibling("Alpha-Q4.gguf", 1, SHA["f"])))
        with offline(Hub(routes)), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(catalog.main(["check"]), 1)
        with offline(Hub(routes)), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                catalog.main(["check", "--write", str(out / "missing" / "x.json")])
        self.assertIn("could not be written", str(caught.exception))
        source.write_text("{", encoding="utf8")
        with patch.object(catalog, "CATALOG_FILE", source):
            with self.assertRaises(SystemExit) as caught:
                catalog.main(["check"])
        self.assertEqual(str(caught.exception), catalog.DAMAGED)


class ShippedCatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = json.loads(catalog.CATALOG_FILE.read_text(encoding="utf8"))
        cls.models = {model["id"]: model for model in cls.raw["models"]}
        cls.entries = {e["id"]: e for e in catalog.parse_catalog(cls.raw, catalog.ROOT, list)[1]}

    def test_revisions_are_the_heads_of_the_refresh(self):
        self.assertEqual(self.raw["updated"], "2026-11-28")
        self.assertIn("2026-11-28", self.raw["note"])
        for ident in ("inkling-2-mini-ud-iq3_xxs", "inkling-2-mini-ud-q4_k_xl", "inkling-2-mini-ud-q8_k_xl"):
            model = self.models[ident]
            self.assertEqual(model["revision"], INKLING_GGUF, ident)
            drafter = next(f for f in model["files"] if f["role"] == "draft")
            self.assertEqual(drafter["revision"], model["revision"], ident)
            self.assertTrue(model["files"][0]["path"].startswith("Mainline_Support/"), ident)
        for ident in ("inkling-2-mini-sq-10", "inkling-2-mini-sq-15", "inkling-2-mini-sq-20"):
            self.assertEqual(self.models[ident]["revision"], STRATA, ident)
        lora = next(f for f in self.models["qwen3.8-27b-ud-q4_k_xl"]["files"] if f["role"] == "lora")
        self.assertEqual(lora["revision"], PI_LORA)

    def test_added_qwen_files(self):
        expected = {
            "qwen3.8-27b-ud-q5_k_xl": ("Qwen3.8-27B-UD-Q5_K_XL.gguf", 20976962464,
                                       "a9c4a1d9f7298dfb00c95dd83241530bc07b141ee01ec6962cd31b39d746837c"),
            "qwen3.8-27b-ud-q6_k_m": ("Qwen3.8-27B-UD-Q6_K_M.gguf", 23087180704,
                                      "3e253088108e612dac4fe845d73945234afb4e7095638711402b8317f8f65ca7"),
        }
        for ident, (path, size, digest) in expected.items():
            model = self.models[ident]
            self.assertEqual((model["repo"], model["revision"]), ("unsloth/Qwen3.8-27B-GGUF", QWEN))
            self.assertEqual(model["files"], [dict(path=path, bytes=size, sha256=digest, role="weights")])

    def test_added_picks_fit_their_tier(self):
        for ident, tier, context in (("gpu-24-qwen3.8-q5", 24, 32768), ("gpu-32-qwen3.8-q6", 32, 65536)):
            entry = self.entries[ident]
            self.assertEqual((entry["min_memory_gib"], entry["status"]), (tier, "suggested"))
            self.assertEqual((entry["settings"]["context"], entry["kv"]), (context, "q8_0"))
            for backend in ("cuda", "vulkan"):
                hardware = dict(backend=backend, memory_gib=float(tier), ram_gib=64.0, free_gib=None)
                rated = recommend.rate(entry, hardware)
                self.assertEqual(rated["sizing"]["fit"], "comfortable", (ident, backend))
                self.assertIn(f"{rated['sizing']['need_gib']:.2f} GiB", entry["why"])

    def test_every_pin_is_one_listing(self):
        routes = {}
        for model in self.raw["models"]:
            for file in model["files"]:
                repo = file.get("repo", model["repo"])
                revision = file.get("revision", model["revision"])
                for key in ((repo, revision), (repo, None)):
                    body = routes.setdefault(key, (200, listing(revision, licence="apache-2.0")))[1]
                    if all(row["rfilename"] != file["path"] for row in body["siblings"]):
                        body["siblings"].append(sibling(file["path"], file["bytes"], file.get("sha256")))
        report = catalog.check_catalog(self.raw, session=Hub(routes), headers={})
        self.assertEqual(report["summary"]["current"], len(self.raw["models"]))
        self.assertEqual(report["bumps"], [])


if __name__ == "__main__":
    unittest.main()
