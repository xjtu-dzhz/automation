"""将 GitHub Release 附件下载量同步到插件市场，或只预览本次改动。"""

import argparse
import json
import os
import re
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone

from discussion_commands import GitHub, GitHubError
from plugin_market import Conflict, MarketError, _read_contents, _replace_plugin, push_commit

INDEX = "services/web/public/plugin-market.json"
PAGE_SIZE = 100
REPO = re.compile(r"[a-zA-Z0-9-]+/(?!\.{1,2}$)[\w.-]+", re.ASCII)
RELEASE_ASSET = re.compile(r"/([\w.-]+/[\w.-]+)/releases/(?:download/([^/]+)|latest/download)/([^/]+)")
ASSET_NAME = re.compile(r"(?:[\w.-]|\{id\}|\{version\})+\.(?i:zip)", re.ASCII)


@dataclass(frozen=True)
class Source:
    repository: str
    names: tuple[str, ...]


def source_for(entry):
    if "downloadCountSource" in entry:
        configured = entry["downloadCountSource"]
        if not isinstance(configured, dict):
            raise MarketError("downloadCountSource 必须是对象")
        repo, names = configured.get("repository"), configured.get("assetNames")
        if not isinstance(repo, str) or not REPO.fullmatch(repo) or not isinstance(names, list) or not names:
            raise MarketError("统计源须提供 repository 和 assetNames")
        if not all(isinstance(name, str) and ASSET_NAME.fullmatch(name) for name in names):
            raise MarketError("assetNames 仅支持 ZIP 文件名及 {id}、{version} 占位")
        return Source(repo, tuple(names))

    for url in [entry.get("download"), *(entry.get("mirrors") or [])]:
        if not isinstance(url, str):
            continue
        parsed = urllib.parse.urlsplit(url)
        match = RELEASE_ASSET.fullmatch(parsed.path)
        if parsed.scheme != "https" or parsed.netloc.lower() != "github.com" or not match:
            continue
        repo, tag, name = match.groups()
        name = urllib.parse.unquote(name)
        if not REPO.fullmatch(repo) or not ASSET_NAME.fullmatch(name) or "{" in name:
            continue
        if tag and name[:-4] == f"{entry['id']}-{urllib.parse.unquote(tag).removeprefix('v')}":
            name = "{id}-{version}" + name[-4:]
        return Source(repo, (name,))
    return None


def list_releases(rest, repository):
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
        try:
            source = source_for(entry)
            if source is None:
                continue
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
        except (MarketError, GitHubError, KeyError, TypeError, ValueError) as error:
            print(f"{plugin_id}：保留上次统计（{error}）")
            failures += 1
            continue
        if count is None:
            print(f"{plugin_id}：未匹配到正式发布的插件附件")
            continue
        print(f"{plugin_id}：{count} 次")
        replacement = dict(entry, downloadCount=count, downloadCountUpdatedAt=updated_at)
        if replacement != entry:
            updated = _replace_plugin(updated, replacement)
    return updated, failures


def sync(rest, repository, branch, updated_at, *, dry_run=False):
    ref = urllib.parse.quote(branch, safe="/")
    for attempt in range(3):
        status, data = rest("GET", f"/repos/{repository}/git/ref/heads/{ref}", None)
        if status != 200:
            raise MarketError(f"读取市场分支失败（HTTP {status}）")
        head = data["object"]["sha"]
        raw = _read_contents(rest, repository, INDEX, head)
        if raw is None:
            raise MarketError("找不到市场目录")
        updated, failures = update_counts(raw, rest, updated_at)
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
        "main", now, dry_run=args.dry_run,
    )
    return int(failures > 0)


if __name__ == "__main__":
    raise SystemExit(main())
