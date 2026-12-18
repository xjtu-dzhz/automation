"""将 GitHub Release 附件下载量同步到插件市场，或只预览本次改动。"""

import argparse
import json
import os
import urllib.parse
from datetime import datetime, timezone

from discussion_commands import GitHub, GitHubError
from plugin_market import (
    Conflict, MarketError, _read_contents, _replace_plugin, invalidate_download_count, push_commit, source_for,
)

INDEX = "services/web/public/plugin-market.json"
PAGE_SIZE = 100


class NonPublicSource(MarketError):
    pass


def list_releases(rest, repository):
    status, metadata = rest("GET", f"/repos/{repository}", None)
    if status != 200 or not isinstance(metadata, dict):
        raise MarketError(f"无法确认 Release 仓库的公开性（HTTP {status}）")
    if metadata.get("private") is not False or metadata.get("visibility") != "public":
        raise NonPublicSource("仅统计公开仓库的附件")
    releases = []
    page = 1
    while True:
        status, batch = rest("GET", f"/repos/{repository}/releases?per_page={PAGE_SIZE}&page={page}", None)
        if status != 200 or not isinstance(batch, list):
            raise MarketError(f"读取 {repository} 的发布记录失败（HTTP {status}，第 {page} 页）")
        releases.extend(batch)
        if len(batch) < PAGE_SIZE:
            return releases
        page += 1


def download_count(plugin_id, source, releases):
    counts = {}
    for release in releases:
        if release["draft"] or release["prerelease"]:
            continue
        version = release["tag_name"].removeprefix("v")
        names = {name.replace("{id}", plugin_id).replace("{version}", version) for name in source.names}
        for asset in release["assets"]:
            if asset["name"] not in names:
                continue
            count = asset.get("download_count")
            if type(count) is not int or count < 0:
                raise MarketError("匹配到的附件缺少有效 download_count")
            counts[asset["id"]] = count
    return sum(counts.values()) if counts else None


def update_counts(raw, rest, updated_at):
    index = json.loads(raw)
    if index.get("schema") != 1 or not isinstance(index.get("plugins"), list):
        raise MarketError("市场目录格式不受支持")
    releases_by_repo = {}
    updated = raw
    failures = 0
    for entry in index["plugins"]:
        plugin_id = entry["id"]
        replacement = dict(entry)
        try:
            source = source_for(entry)
            origin = source.key() if source else None
            if "downloadCountOrigin" in entry and entry["downloadCountOrigin"] != origin:
                invalidate_download_count(replacement)
            if source is not None:
                key = source.repository.lower()
                if key not in releases_by_repo:
                    try:
                        releases_by_repo[key] = list_releases(rest, source.repository)
                    except (MarketError, GitHubError, ValueError) as error:
                        releases_by_repo[key] = error
                releases = releases_by_repo[key]
                if isinstance(releases, Exception):
                    raise releases
                count = download_count(plugin_id, source, releases)
                if count is None:
                    print(f"{plugin_id}：未匹配到正式发布的插件附件")
                else:
                    print(f"{plugin_id}：{count} 次")
                    replacement.update(downloadCount=count, downloadCountUpdatedAt=updated_at, downloadCountOrigin=origin)
        except (MarketError, GitHubError, KeyError, TypeError, ValueError) as error:
            if isinstance(error, NonPublicSource):
                invalidate_download_count(replacement)
            print(f"{plugin_id}：本次统计失败（{error}）")
            failures += 1
        if replacement != entry:
            updated = _replace_plugin(updated, replacement)
    return updated, failures


def sync(rest, repository, branch, updated_at, *, releases_rest, dry_run=False):
    ref = urllib.parse.quote(branch, safe="/")
    for attempt in range(3):
        status, data = rest("GET", f"/repos/{repository}/git/ref/heads/{ref}", None)
        if status != 200:
            raise MarketError(f"读取市场分支失败（HTTP {status}）")
        head = data["object"]["sha"]
        raw = _read_contents(rest, repository, INDEX, head)
        if raw is None:
            raise MarketError("找不到市场目录")
        updated, failures = update_counts(raw, releases_rest, updated_at)
        if dry_run or updated == raw:
            return failures
        try:
            print(push_commit(rest, repository, branch, head, {INDEX: updated}, "Sync plugin Release download counts"))
            return failures
        except Conflict:
            if attempt == 2:
                raise
            print("市场分支已更新，重新读取最新目录再统计")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    token = os.environ.get("MARKET_SYNC_TOKEN")
    if not token:
        parser.error("缺少 MARKET_SYNC_TOKEN")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    failures = sync(
        GitHub(token).rest, os.environ.get("MARKET_REPO", "xjtu-dzhz/dzhz-server"),
        "main", now, releases_rest=GitHub(os.environ.get("GITHUB_TOKEN", "")).rest, dry_run=args.dry_run,
    )
    return int(failures > 0)


if __name__ == "__main__":
    raise SystemExit(main())
