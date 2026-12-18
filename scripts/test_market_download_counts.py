import base64
import json
import unittest
from unittest.mock import patch

from market_download_counts import INDEX, source_for, sync, update_counts
from plugin_market import Conflict, _sample_index, _sample_package, plan_update


NOW = "2026-12-17T02:12:00Z"
REPO = "owner/plugins"


def entry(plugin_id="group", **extra):
    return {
        "id": plugin_id, "version": "1.0", "versionCode": 1,
        "download": f"https://github.com/{REPO}/releases/download/v1.0/{plugin_id}-1.0.zip",
        "projectUrl": "https://github.com/owner/discussions/discussions/1",
        **extra,
    }


def release(tag, *assets, draft=False, prerelease=False):
    return {
        "tag_name": tag, "draft": draft, "prerelease": prerelease,
        "assets": [{"id": asset_id, "name": name, "download_count": count} for asset_id, name, count in assets],
    }


def catalog(*entries):
    return json.dumps({"schema": 1, "updatedAt": "unchanged", "plugins": entries}, indent=2) + "\n"


def public_releases(rest):
    def read(method, url, body):
        if "/releases?" not in url:
            return 200, {"visibility": "public", "private": False}
        return rest(method, url, body)
    return read


class MarketDownloadCountsTest(unittest.TestCase):
    def test_paginated_stable_zip_totals_and_known_zero(self):
        first = release("v1.0", (1, "group-1.0.zip", 3), (2, "checksums.txt", 40), (3, "other.zip", 99))
        older = release("v0.9", (4, "group-0.9.zip", 7), (5, "zero-0.9.zip", 0))
        pages = [
            [first, release("v2.0", (6, "group-2.0.zip", 900), prerelease=True)],
            [older, release("v3.0", (7, "group-3.0.zip", 700), draft=True)],
            [],
        ]
        requested = []

        def rest(method, url, body):
            requested.append(url)
            return 200, pages[int(url.rsplit("=", 1)[1]) - 1]

        with patch("market_download_counts.PAGE_SIZE", 2):
            updated, failures = update_counts(catalog(entry(), entry("zero"), entry("unknown")), public_releases(rest), NOW)
        data = json.loads(updated)
        self.assertEqual(len(requested), 3)  # 一个仓库只分页一次
        self.assertEqual(failures, 0)
        self.assertEqual(data["updatedAt"], "unchanged")
        group, zero, unknown = data["plugins"]
        self.assertEqual((group["downloadCount"], group["downloadCountUpdatedAt"]), (10, NOW))
        self.assertEqual(zero["downloadCount"], 0)
        self.assertNotIn("downloadCount", unknown)

    def test_explicit_source_and_github_fallback_for_mirror(self):
        github = f"https://github.com/{REPO}/releases/download/v1.0/plugin.zip"
        mirror = dict(entry(), download="https://cdn.example.org/pack.zip", mirrors=[github])
        self.assertEqual(source_for(mirror).repository, REPO)
        self.assertEqual(source_for(mirror).names, ("plugin.zip",))
        mirror["downloadCountSource"] = {"repository": "owner/previous", "assetNames": ["old.zip", "{id}-{version}.zip"]}
        self.assertEqual(source_for(mirror).repository, "owner/previous")
        self.assertEqual(source_for(mirror).names, ("old.zip", "{id}-{version}.zip"))

    def test_latest_alias_and_uppercase_zip_keep_the_exact_asset_name(self):
        latest = entry(download=f"https://github.com/{REPO}/releases/latest/download/plugin.ZIP")
        tagged = entry(download=f"https://github.com/{REPO}/releases/download/v1.0/group-1.0.ZiP")
        configured = dict(latest, downloadCountSource={"repository": REPO, "assetNames": ["plugin.ZIP"]})
        self.assertEqual(source_for(latest).names, ("plugin.ZIP",))
        self.assertEqual(source_for(configured), source_for(latest))
        self.assertEqual(source_for(tagged).names, ("{id}-{version}.ZiP",))
        releases = [release("v0.9", (1, "plugin.zip", 100), (2, "plugin.ZIP", 5), (3, "group-0.9.ZiP", 7))]
        for plugin, expected in ((latest, 5), (configured, 5), (tagged, 7)):
            updated, failures = update_counts(catalog(plugin), public_releases(lambda *_: (200, releases)), NOW)
            self.assertEqual(failures, 0)
            self.assertEqual(json.loads(updated)["plugins"][0]["downloadCount"], expected)

    def test_partial_repository_failure_keeps_previous_result(self):
        first = release("v1.0", (1, "group-1.0.zip", 3))
        previous = entry(downloadCount=27, downloadCountUpdatedAt="old", downloadCountOrigin=source_for(entry()).key())
        rest = public_releases(lambda _, url, __: (200, [first]) if url.endswith("page=1") else (503, {}))
        with patch("market_download_counts.PAGE_SIZE", 1):
            updated, failures = update_counts(catalog(previous), rest, NOW)
        self.assertEqual(failures, 1)
        self.assertEqual(updated, catalog(previous))

    def test_push_conflict_rereads_latest_catalog_and_keeps_new_version(self):
        previous = catalog(entry())
        latest_entry = dict(entry(), version="1.1", versionCode=2, notes="新版本")
        latest = catalog(latest_entry)
        heads = iter(["old", "new"])

        def rest(method, url, body):
            if "/git/ref/" in url:
                return 200, {"object": {"sha": next(heads)}}
            if "/contents/" in url:
                raw = latest if url.endswith("ref=new") else previous
                return 200, {"encoding": "base64", "content": base64.b64encode(raw.encode()).decode()}
            self.fail(f"Unexpected catalog request: {url}")

        with patch("market_download_counts.push_commit", side_effect=[Conflict(), "commit"]) as commit:
            read = public_releases(lambda *_: (200, [release("v1.0", (1, "group-1.0.zip", 4))]))
            self.assertEqual(sync(rest, "org/catalog", "main", NOW, releases_rest=read), 0)
        self.assertEqual([args.args[3] for args in commit.call_args_list], ["old", "new"])
        result = json.loads(commit.call_args.args[4][INDEX])["plugins"][0]
        self.assertEqual(result, dict(
            latest_entry, downloadCount=4, downloadCountUpdatedAt=NOW, downloadCountOrigin=source_for(latest_entry).key(),
        ))

    def test_market_version_update_retains_download_count_fields(self):
        index = json.loads(_sample_index())
        existing = index["plugins"][0]
        existing["download"] = f"https://github.com/{REPO}/releases/download/v1.0.1/plugin.zip"
        existing.update(downloadCount=7, downloadCountUpdatedAt=NOW, downloadCountOrigin=source_for(existing).key())
        package = _sample_package(version="1.0.3", code=15)
        updated = plan_update(
            json.dumps(index), index, {}, package, f"https://github.com/{REPO}/releases/download/v1.0.3/plugin.zip",
            project_url_fallback="", tags=None, featured=None,
        ).entry
        self.assertEqual(updated["downloadCount"], 7)
        self.assertEqual(updated["downloadCountUpdatedAt"], NOW)
        moved = plan_update(
            json.dumps(index), index, {}, package, "https://github.com/owner/moved/releases/download/v1.0.3/plugin.zip",
            project_url_fallback="", tags=None, featured=None,
        ).entry
        self.assertNotIn("downloadCount", moved)
        self.assertNotIn("downloadCountOrigin", moved)

    def test_does_not_query_releases_from_a_non_public_repository(self):
        def rest(_, url, __):
            self.assertEqual(url, f"/repos/{REPO}")
            return 200, {"private": True, "visibility": "private"}

        existing = entry(downloadCount=5, downloadCountUpdatedAt="old")
        updated, failures = update_counts(catalog(existing), rest, NOW)
        self.assertEqual(failures, 1)
        self.assertEqual(json.loads(updated)["plugins"], [entry()])

    def test_clears_stale_count_when_source_changes_even_if_new_query_fails(self):
        moved = entry(
            download="https://github.com/owner/moved/releases/latest/download/plugin.zip",
            downloadCount=5, downloadCountUpdatedAt="old", downloadCountOrigin=source_for(entry()).key(),
        )
        updated, failures = update_counts(catalog(moved), public_releases(lambda *_: (500, {})), NOW)
        self.assertEqual(failures, 1)
        current = json.loads(updated)["plugins"][0]
        self.assertNotIn("downloadCount", current)
        self.assertNotIn("downloadCountUpdatedAt", current)
        self.assertNotIn("downloadCountOrigin", current)


if __name__ == "__main__":
    unittest.main()
