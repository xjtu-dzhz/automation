"""Only /toissue, for issue conversations, PR conversations and review threads."""
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import discussion_commands as dc


class ReportedRejection(dc.RequestRejected):
    """The failure was already recorded in the original receipt."""


class Uncertain(Exception):
    """The existing reservation must survive a retry."""


def request(client, method, path, body=None):
    status, data = client.rest(method, path, body)
    if status not in (200, 201):
        raise dc.GitHubError(f"HTTP {status}")
    return data


def pages(client, path):
    separator = "&" if "?" in path else "?"
    page = 1
    while True:
        rows = request(client, "GET", f"{path}{separator}per_page=100&page={page}")
        if not isinstance(rows, list):
            raise dc.GitHubError("Invalid list")
        yield from rows
        if len(rows) < 100:
            return
        page += 1


@dataclass
class Thread:
    base: str
    number: int
    root: int
    inline: bool

    @property
    def collection(self):
        return self.base + ("/pulls" if self.inline else "/issues")

    @property
    def comments(self):
        return f"{self.collection}/{self.number}/comments"

    def reply(self, client, text):
        path = self.comments + (f"/{self.root}/replies" if self.inline else "")
        return request(client, "POST", path, {"body": text})["id"]

    def edit(self, client, reply_id, text):
        request(client, "PATCH", f"{self.collection}/comments/{reply_id}", {"body": text})


def command(body):
    # A positive grammar: only blank lines and an optional quote may precede
    # the command. A fence opener, prose, HTML or indented code cannot qualify.
    lines = body.splitlines()
    for i, line in enumerate(lines):
        if not line.strip() or re.match(r"^ {0,3}>", line):
            continue
        if i and lines[i-1].strip():  # lazy continuation of a blockquote
            return None
        match = re.fullmatch(r" {0,3}/toissue(?:[ \t]+(.*))?", line)
        if match:
            return (match[1] or "").split(), i
        break
    return None


def source_for(client, thread, comment, index):
    body = comment["body"]
    lines = body.splitlines()
    tail = dc.parse_tail(body, index)
    quote, _ = dc.split_leading_quote("\n".join(lines[:index]))
    link = comment["html_url"]
    source_id = comment["id"]
    fallback = f"#{thread.number} 评论"
    if tail:
        title, content = tail.title, tail.body
    elif "\n".join(lines[index+1:]).strip():
        raise dc.CommandFailure("请在命令、\x60## 标题\x60 和正文之间各留一行空行。")
    elif quote:
        title, content = dc.first_content_line(quote), quote
    elif thread.inline and thread.root != source_id:
        parent = request(client, "GET", f"{thread.collection}/comments/{thread.root}")
        if parent["pull_request_url"] != comment["pull_request_url"]:
            raise dc.CommandFailure("无法确认行内评论来源。")
        source_id, link, content = thread.root, parent["html_url"], parent["body"]
        title = dc.first_content_line(content)
    else:
        raise dc.CommandFailure("请在命令前引用评论并留空行，或在命令后空一行写 \x60## 标题\x60 和正文。")
    if thread.inline:
        kind = "review-comment"
    else:
        issue = request(client, "GET", f"{thread.base}/issues/{thread.number}")
        kind = "pr-comment" if "pull_request" in issue else "issue-comment"
    return dc.Source(f"{kind}:{source_id}", content, title, link, "评论", fallback)


def bot(row):
    return row["user"]["login"] == "github-actions[bot]"


def receipts(client, thread):
    for row in pages(client, thread.comments):
        if bot(row):
            match = re.match(r"<!-- toissue:receipt=((?:issue|pr|review)-comment:[0-9]+) -->\n",
                             row["body"] or "")
            if match:
                yield match[1], row


def original_command(row):
    # Only the standalone link before any optional parsing warnings counts.
    return row["body"].splitlines()[3]


def report_existing(client, thread, row, key, command_link):
    marker, result = row["body"].split("\n", 1)
    original = original_command(row)
    if not result.startswith("已创建 issue #"):
        # Never repeat a non-idempotent mutation after an ambiguous response.
        # List directly (including closed issues), without the search index.
        for issue in pages(client, thread.base + "/issues?state=all&sort=created&direction=desc"):
            if (bot(issue) and "pull_request" not in issue and
                    (issue["body"] or "").startswith(f"<!-- toissue:source={key} -->\n")):
                result = f"已创建 issue #{issue['number']}：{issue['html_url']}\n\n{original}"
                thread.edit(client, row["id"], marker + "\n" + result)
                break
        else:
            raise Uncertain()
    if command_link != original:
        thread.reply(client, result.splitlines()[0] + f"\n\n原{original} · 本次{command_link}")


def convert(client, repo, thread, comment, parsed, source):
    marker = f"<!-- toissue:receipt={source.key} -->\n"
    owner, name = repo.split("/")
    labels = dc.fetch_label_map(client, owner, name)
    desired = dc.desired_labels(parsed)
    missing = sorted(desired - labels.keys())
    if missing:
        raise dc.CommandFailure("仓库缺少标签：" + "、".join(missing))
    assignee = dc.lookup_user_id(client, parsed.assignee) if parsed.assignee else None
    repository_id = request(client, "GET", thread.base)["node_id"]
    title = dc.issue_title(parsed.type, source.raw_title, source.fallback_title)
    body = dc.build_issue_body(source.key, source.link, comment["user"]["login"],
                               comment["html_url"], source.content)
    link = f"\n\n[命令]({comment['html_url']})"
    receipt = thread.reply(client, marker + "正在建单。若中断，请重跑原工作流核对结果。" + link)
    try:
        issue = dc.create_issue(client, repository_id, title, body,
                                [labels[k] for k in sorted(desired)], assignee)
    except dc.RequestRejected:
        # Only a rejected creation can release the reservation. PATCH failure
        # after a successful creation must retain it.
        thread.edit(client, receipt, "建单请求被拒绝，检查权限后可重跑。" + link)
        raise ReportedRejection("Issue creation rejected") from None
    except Exception:
        raise Uncertain() from None
    try:
        result = f"已创建 issue #{issue['number']}：{issue['url']}"
        thread.edit(client, receipt, marker + result + link + dc.warning_suffix(parsed.warnings))
    except Exception:
        raise Uncertain() from None


def handle(client, repo, event, comment_id, actor):
    if event not in ("issue_comment", "pull_request_review_comment"):
        return
    inline = event == "pull_request_review_comment"
    base = f"/repos/{repo}"
    collection = base + ("/pulls" if inline else "/issues")
    comment = request(client, "GET", f"{collection}/comments/{comment_id}")
    user = comment["user"]
    if user["type"] != "User" or user["login"] != actor or comment["id"] != comment_id:
        return
    found = command(comment["body"])
    if not found and os.getenv("GITHUB_RUN_ATTEMPT", "1") == "1":
        return
    url = comment["pull_request_url" if inline else "issue_url"]
    match = re.fullmatch(re.escape(dc.REST_URL + collection) + r"/([1-9][0-9]*)", url, re.I)
    if not match:
        raise dc.GitHubError("Invalid source")
    thread = Thread(base, int(match[1]), comment.get("in_reply_to_id") or comment_id, inline)
    try:
        access = request(client, "GET", f"{base}/collaborators/{actor}/permission")
        # REST reports the legacy permission 'read' for the triage role.
        levels = dc.REPOSITORY_PERMISSION_LEVELS
        if max(levels.get(access.get(k), 0) for k in ("permission", "role_name")) < levels["triage"]:
            if not found:
                return
            raise dc.CommandFailure("需要仓库 triage 或更高权限。")
        # Reconcile by the original command before parsing edited text.
        link = f"[命令]({comment['html_url']})"
        existing = dict(receipts(client, thread))
        for key, row in existing.items():
            if link == original_command(row):
                return report_existing(client, thread, row, key, link)
        if not found:
            return
        args, index = found
        parsed = dc.parse_toissue(args)
        source = source_for(client, thread, comment, index)
        if source.key in existing:
            return report_existing(client, thread, existing[source.key], source.key, link)
        convert(client, repo, thread, comment, parsed, source)
    except (dc.UsageNeeded, dc.ParseError):
        thread.reply(client, "用法：\x60/toissue bug|feature 0|1|2|3 xs|s|m|l [qt] [@用户]\x60")
    except dc.CommandFailure as exc:
        thread.reply(client, exc.message)
    except ReportedRejection:
        raise
    except Uncertain:
        thread.reply(client, "建单结果待核对，已阻止重复提交。请重跑原工作流，勿另发命令。")
        raise
    except Exception:
        thread.reply(client, "无法确认权限或处理结果，请检查工作流并重跑原任务。")
        raise


def main():
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    repo = os.environ["GITHUB_REPOSITORY"]
    if payload["repository"]["full_name"] != repo:
        return
    event = os.environ["GITHUB_EVENT_NAME"]
    if event == "issue_comment" and payload["action"] == "created":
        comment_id = payload["comment"]["id"]
        actor = payload["sender"]["login"]
    elif event == "workflow_run":
        run = payload["workflow_run"]
        match = re.fullmatch(r"review-comment-([1-9][0-9]*)", run["display_title"])
        if not (match and payload["action"] == "completed" and run["conclusion"] == "success"
                and run["event"] == "pull_request_review_comment"
                and run["path"] == ".github/workflows/toissue-review.yml"
                and run["repository"]["full_name"] == repo):
            return
        event, comment_id, actor = run["event"], int(match[1]), run["actor"]["login"]
    else:
        return
    handle(dc.GitHub(os.environ["GITHUB_TOKEN"]), repo, event, comment_id, actor)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("处理 /toissue 失败，请检查来源、权限和机器人回执。")
