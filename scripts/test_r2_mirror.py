import base64
import hashlib
import json
import subprocess
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from plugin_market import MarketError, MarketMirror, _sample_index, _sample_package, mirror_object_key, update_market
from r2_mirror import R2Config


SOURCE = "https://github.com/example/plugin/releases/download/v1.0.2/plugin.zip"
MIRROR = "https://plugins.example.com/plugins/top.dzhz.plugin.template/14/example.zip"


class MarketTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.staged = {}
        self.pending = {}
        self.head = "first"
        self.conflict = False
        self.reject_staging = False
        self.reject_ref = False
        self.index = _sample_index()
        self.keys = {"schema": 1, "plugins": {"top.dzhz.plugin.template": "3" * 64}}

    def rest(self, method, path, body):
        self.calls.append((method, path, body))
        if method == "GET" and "/git/ref/heads/" in path:
            return 200, {"object": {"sha": self.head}}
        if method == "GET" and "/contents/" in path:
            self.assertTrue(path.endswith(f"?ref={self.head}"))
            data = json.dumps(self.keys) if "/keys.json" in path else self.index
            return 200, {"encoding": "base64", "content": base64.b64encode(data.encode()).decode()}
        if path.endswith(f"/git/commits/{self.head}"):
            return 200, {"tree": {"sha": "base-tree"}}
        if path.endswith("/git/blobs"):
            if self.reject_staging:
                return 403, {"message": "Contents write denied"}
            self.staged[len(self.calls)] = json.loads(body["content"])
            return 201, {"sha": len(self.calls)}
        if path.endswith("/git/trees"):
            return 201, {"sha": "tree"}
        if path.endswith("/git/commits"):
            self.assertEqual(body["parents"], [self.head])
            commit = f"from-{self.head}"
            self.pending[commit] = list(self.staged.values())
            self.staged.clear()
            return 201, {"sha": commit}
        if method == "PATCH" and "/git/refs/heads/" in path:
            if self.reject_ref:
                return 403, {"message": "Branch write denied"}
            if self.conflict:
                self.conflict = False
                self.head = "second"
                index = json.loads(self.index)
                index["plugins"].append({"id": "another.plugin", "name": "Concurrent update"})
                self.index = json.dumps(index, ensure_ascii=False, indent=2)
                self.keys["plugins"]["another.plugin"] = "a" * 64
                return 422, {"message": "Non-fast-forward"}
            for item in self.pending.pop(body["sha"]):
                if isinstance(item["plugins"], list):
                    self.index = json.dumps(item, ensure_ascii=False, indent=2)
                else:
                    self.keys = item
            self.head = body["sha"]
            return 200, {}
        self.fail((method, path))

    def update(self, upload, *, dry_run=False, package=None, use_mirror=True, repair_mirror=False):
        return update_market(
            rest=self.rest, repo="owner/repo", branch="main", index_path="index.json", keys_path="keys.json",
            package=package or _sample_package(), download_url=SOURCE, project_url_fallback="",
            tags=None, featured=None, dry_run=dry_run, mirror=MarketMirror(MIRROR, upload) if use_mirror else None,
            repair_mirror=repair_mirror,
        )

    def test_mirror_verified_before_commit_and_original_is_retained(self):
        def upload():
            self.assertEqual(json.loads(self.index)["plugins"][0]["download"], SOURCE)
            self.assertEqual(json.loads(self.index)["plugins"][0]["versionCode"], 14)
            self.assertTrue(any(method == "PATCH" for method, _, _ in self.calls))
        result = self.update(upload)
        self.assertEqual(result.entry["download"], MIRROR)
        self.assertEqual(result.entry["mirrors"], [SOURCE])
        self.assertTrue(any(call[0] == "PATCH" for call in self.calls))

    def test_mirror_failure_keeps_verified_source_in_index(self):
        def upload():
            raise MarketError("download verification failed")
        with self.assertRaises(MarketError):
            self.update(upload)
        self.assertEqual(json.loads(self.index)["plugins"][0]["download"], SOURCE)
        self.assertEqual(sum(method == "PATCH" for method, _, _ in self.calls), 1)

    def test_github_write_failure_prevents_r2_upload(self):
        self.reject_staging = True
        with self.assertRaises(MarketError):
            self.update(lambda: self.fail("Unexpected R2 upload"))
        self.assertTrue(all(call[0] != "PATCH" for call in self.calls))

    def test_branch_protection_prevents_r2_upload(self):
        self.reject_ref = True
        with self.assertRaises(MarketError):
            self.update(lambda: self.fail("Unexpected R2 upload"))
        self.assertEqual(json.loads(self.index)["plugins"][0]["versionCode"], 13)

    def test_dry_run_and_invalid_packages_do_not_upload(self):
        def upload():
            self.fail("Unexpected R2 upload")
        self.assertEqual(self.update(upload, dry_run=True).entry["download"], MIRROR)
        with self.assertRaises(MarketError):
            self.update(upload, package=replace(_sample_package(), key_sha256="f" * 64))
        with self.assertRaises(MarketError):
            self.update(upload, package=_sample_package(code=12))
        self.assertTrue(all(call[0] == "GET" for call in self.calls))

    def test_can_add_mirror_to_already_indexed_version(self):
        package = _sample_package(version="1.0.1", code=13, sha="0" * 64)
        result = self.update(lambda: None, package=package)
        self.assertEqual(result.entry["download"], MIRROR)
        self.assertEqual(result.entry["mirrors"], [SOURCE, "https://example.com/old.zip"])

    @patch("plugin_market.time.sleep")
    def test_conflict_keeps_same_uploaded_object_but_uses_new_index_snapshot(self, _sleep):
        self.keys["plugins"].clear()
        uploaded = []

        def upload():
            uploaded.append(True)
            self.conflict = True

        self.update(upload)
        self.assertEqual(uploaded, [True])
        commits = [body for method, path, body in self.calls if method == "POST" and path.endswith("/git/commits")]
        self.assertEqual([body["parents"] for body in commits], [["first"], ["from-first"], ["second"]])
        self.assertEqual(json.loads(self.index)["plugins"][-1]["name"], "Concurrent update")
        self.assertEqual(self.keys["plugins"]["another.plugin"], "a" * 64)
        self.assertEqual(self.keys["plugins"]["top.dzhz.plugin.template"], "3" * 64)

    def index_existing_version(self, url, mirrors):
        index = json.loads(self.index)
        index["plugins"][0].update(download=url, mirrors=mirrors)
        self.index = json.dumps(index, ensure_ascii=False, indent=2)

    def test_disabling_r2_restores_verified_source_for_same_version(self):
        package = _sample_package(version="1.0.1", code=13, sha="0" * 64)
        old_mirror = f"https://plugins.example.com/{mirror_object_key(package)}"
        other = "https://example.com/current.zip"
        self.index_existing_version(old_mirror, [SOURCE, old_mirror, other])
        result = self.update(None, package=package, use_mirror=False)
        self.assertEqual(result.entry["download"], SOURCE)
        self.assertEqual(result.entry["mirrors"], [other])

    def test_disabling_r2_clears_previous_version_fallbacks(self):
        package = _sample_package(version="1.0.1", code=13, sha="0" * 64)
        old_mirror = f"https://plugins.example.com/{mirror_object_key(package)}"
        self.index_existing_version(old_mirror, ["https://example.com/old.zip"])
        result = self.update(None, use_mirror=False)
        self.assertEqual(result.entry["download"], SOURCE)
        self.assertEqual(result.entry["mirrors"], [])

    def test_disabling_r2_keeps_same_version_manual_fallbacks(self):
        package = _sample_package(version="1.0.1", code=13, sha="0" * 64)
        fallbacks = ["https://example.com/current.zip"]
        self.index_existing_version(SOURCE, fallbacks)
        result = self.update(None, package=package, use_mirror=False)
        self.assertTrue(result.unchanged)
        self.assertEqual(result.entry["mirrors"], fallbacks)

    def test_existing_mirror_is_not_uploaded_for_noop_or_key_only_update(self):
        package = _sample_package(version="1.0.1", code=13, sha="0" * 64)
        self.index_existing_version(MIRROR, [SOURCE])

        def upload():
            self.fail("Unexpected R2 upload")

        self.assertTrue(self.update(upload, package=package).unchanged)
        self.assertTrue(all(call[0] == "GET" for call in self.calls))

        self.keys["plugins"].clear()
        self.calls.clear()
        result = self.update(upload, package=package)
        self.assertTrue(result.unchanged)
        self.assertTrue(result.key_recorded)
        blobs = [json.loads(body["content"]) for method, path, body in self.calls
                 if method == "POST" and path.endswith("/git/blobs")]
        self.assertEqual(blobs, [{"schema": 1, "plugins": {"top.dzhz.plugin.template": "3" * 64}}])


    def test_explicit_repair_reuploads_existing_mirror_without_changing_index(self):
        package = _sample_package(version="1.0.1", code=13, sha="0" * 64)
        self.index_existing_version(MIRROR, [SOURCE])
        uploaded = []
        self.assertTrue(self.update(lambda: uploaded.append(True), package=package, repair_mirror=True).unchanged)
        self.assertEqual(uploaded, [True])
        self.assertTrue(all(method == "GET" for method, _, _ in self.calls))


class R2Tests(unittest.TestCase):
    def setUp(self):
        self.config = R2Config("a" * 32, "plugin-bucket", "https://plugins.example.com", "access", "secret")
        self.data = b"verified example bytes"
        self.package = replace(
            _sample_package(), payload=self.data, size=len(self.data), sha256=hashlib.sha256(self.data).hexdigest(),
        )

    @patch("r2_mirror.subprocess.run")
    @patch("r2_mirror.fetch_bytes")
    def test_sends_immutable_put_then_checks_public_bytes(self, fetch, run):
        def execute(args, **options):
            self.assertEqual(args[args.index("--key") + 1],
                             f"plugins/top.dzhz.plugin.template/14/{self.package.sha256}.zip")
            self.assertEqual(args[args.index("--if-none-match") + 1], "*")
            self.assertEqual(Path(args[args.index("--body") + 1]).read_bytes(), self.data)
            self.assertEqual(options["env"]["AWS_ACCESS_KEY_ID"], "access")
            self.assertNotIn("secret", args)
            return subprocess.CompletedProcess(args, 0, b"", b"")
        run.side_effect = execute
        fetch.return_value = self.data
        mirror = self.config.for_package(self.package)
        mirror.upload()
        fetch.assert_called_once_with(mirror.url, len(self.data))

    @patch("r2_mirror.subprocess.run")
    @patch("r2_mirror.fetch_bytes")
    def test_existing_object_is_reused_only_if_public_hash_matches(self, fetch, run):
        run.return_value = subprocess.CompletedProcess([], 1, b"", b"Error (PreconditionFailed)")
        mirror = self.config.for_package(self.package)
        fetch.return_value = self.data
        mirror.upload()
        fetch.return_value = b"!" * len(self.data)
        with self.assertRaises(MarketError):
            mirror.upload()

    @patch("r2_mirror.subprocess.run")
    @patch("r2_mirror.fetch_bytes")
    def test_failed_put_does_not_publish_a_link(self, fetch, run):
        run.return_value = subprocess.CompletedProcess([], 1, b"", b"Error (AccessDenied)")
        with self.assertRaises(MarketError):
            self.config.for_package(self.package).upload()
        fetch.assert_not_called()

    def test_empty_configuration_disables_mirror_partial_configuration_fails(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(R2Config.from_env())
        with patch.dict("os.environ", {"MARKET_R2_BUCKET": "plugin-bucket"}, clear=True):
            with self.assertRaises(MarketError):
                R2Config.from_env()
