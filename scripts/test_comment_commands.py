import unittest
from unittest.mock import patch

import comment_commands as commands
import discussion_commands as dc


COMMAND = "/toissue bug 1 m qt @dev"
EXPLICIT = COMMAND + "\n\n## Crash on launch\n\nOpen the app."


class FakeGitHub:
    def __init__(self, text, *, pr=False, inline=False, permission="triage"):
        self.event = "pull_request_review_comment" if inline else "issue_comment"
        self.permission = permission
        self.replies = []
        self.posts = []
        self.kind = "pulls" if inline else "issues"
        self.issue = {"number": 7, "title": "Unrelated", "body": "Do not copy this."}
        if pr or inline:
            self.issue["pull_request"] = {"url": "https://api.github.com/repos/o/r/pulls/7"}
        url = "https://github.com/o/r/" + ("pull/7" if pr or inline else "issues/7")
        anchor = "discussion_r" if inline else "issuecomment-"
        self.comment = {
            "id": 12, "body": text, "user": {"login": "alice", "type": "User"},
            "html_url": f"{url}#{anchor}12",
            "pull_request_url" if inline else "issue_url":
                f"https://api.github.com/repos/o/r/{self.kind}/7",
        }
        self.parent = dict(self.comment, id=11, body="Parent defect\n\nSteps to reproduce.",
                           html_url=f"{url}#{anchor}11", user={"login": "bob", "type": "User"})

    def run(self, actor="alice"):
        return commands.handle(self, "o/r", self.event, self.comment["id"], actor)

    def rest(self, method, path, body=None):
        path = path.split("?")[0].removeprefix("/repos/o/r")
        resource = f"/{self.kind}/comments"
        thread = f"/{self.kind}/7/comments"
        if method == "GET":
            if path == "":
                return 200, {"node_id": "REPO"}
            if path == "/collaborators/alice/permission":
                return 200, {"role_name": self.permission,
                             "permission": "read" if self.permission == "triage" else self.permission}
            if path == "/issues/7":
                return 200, self.issue
            if path == resource + f"/{self.comment['id']}":
                return 200, self.comment
            if path == resource + "/11":
                return 200, self.parent
            if path == thread:
                return 200, [self.comment, *self.replies]
            if path == "/issues":
                return 200, []
        if method == "POST" and path in ("/issues/7/comments", "/pulls/7/comments/11/replies",
                                         "/pulls/7/comments/12/replies"):
            self.posts.append(path)
            reply = dict(self.comment, id=100 + len(self.replies), body=body["body"],
                         user={"login": "github-actions[bot]", "type": "Bot"})
            self.replies.append(reply)
            return 201, reply
        if method == "PATCH":
            for reply in self.replies:
                if path == f"{resource}/{reply['id']}":
                    reply.update(body)
                    return 200, reply
        raise AssertionError((method, path))


class CommentTests(unittest.TestCase):
    def setUp(self):
        self.labels = {dc.TYPE_LABELS["bug"], dc.PRIORITY_LABELS["1"], dc.SIZE_LABELS["m"],
                       dc.LABEL_TRIAGE, dc.LABEL_QUESTION}
        self.mock_api("fetch_label_map", {name: name for name in dc.MANAGED_LABELS})
        self.lookup = self.mock_api("lookup_user_id", "USER")
        self.create = self.mock_api("create_issue", {"number": 42, "url": "https://github.com/o/r/issues/42"})

    def mock_api(self, name, value):
        mock = patch.object(dc, name, autospec=True, return_value=value)
        self.addCleanup(mock.stop)
        return mock.start()

    def test_explicit_content_on_all_surfaces(self):
        markers = set()
        for options in ({}, {"pr": True}, {"inline": True}):
            with self.subTest(options=options):
                client = FakeGitHub(EXPLICIT, **options)
                client.run()
                self.create.assert_called_once()
                _, repo, title, body, labels, assignee = self.create.call_args.args
                self.assertEqual(repo, "REPO")
                self.assertEqual(title, "[Bug] Crash on launch")
                self.assertIn("Open the app.", body)
                self.assertNotIn("Do not copy", body)
                self.assertIn("@alice", body)
                self.assertIn(client.comment["html_url"], body)
                self.assertEqual(set(labels), self.labels)
                self.lookup.assert_called_once_with(client, "dev")
                self.assertEqual(assignee, "USER")
                self.assertIn("42", client.replies[-1]["body"])
                markers.add(body.splitlines()[0])
                self.lookup.reset_mock()
                self.create.reset_mock()
        self.assertEqual(len(markers), 3)

    def test_state_with_and_without_assignee(self):
        for suffix, state in (("", dc.LABEL_ASSIGNMENT), (" @dev", dc.LABEL_IN_PROGRESS)):
            with self.subTest(suffix=suffix):
                client = FakeGitHub(EXPLICIT.replace(COMMAND, "/toissue feature 3 xs" + suffix))
                client.run()
                args = self.create.call_args.args
                self.assertEqual(args[2], "[功能] Crash on launch")
                self.assertEqual(set(args[4]), {dc.TYPE_LABELS["feature"], dc.PRIORITY_LABELS["3"],
                                                dc.SIZE_LABELS["xs"], state})
                self.assertEqual(args[5], "USER" if suffix else None)
                self.create.reset_mock()

    def test_leading_quote(self):
        client = FakeGitHub("> Save fails\n> Data lost\n\n" + COMMAND, pr=True)
        client.run()
        title, body = self.create.call_args.args[2:4]
        self.assertIn("Save fails", title)
        self.assertIn("Data lost", body)
        self.assertNotIn("Do not copy", body)

    def test_inline_reply_uses_parent_and_replies_to_thread(self):
        client = FakeGitHub(COMMAND, inline=True)
        client.comment["in_reply_to_id"] = 11
        client.run()
        title, body = self.create.call_args.args[2:4]
        self.assertIn("Parent defect", title)
        self.assertIn("Steps to reproduce.", body)
        self.assertIn(client.parent["html_url"], body)
        self.assertIn(client.comment["html_url"], body)
        self.assertIn("/pulls/7/comments/11/replies", client.posts)

    def test_no_implicit_whole_pr(self):
        client = FakeGitHub(COMMAND, pr=True)
        client.run()
        self.create.assert_not_called()
        self.assertTrue(client.replies)

    def test_permission_denied(self):
        client = FakeGitHub(EXPLICIT, permission="read")
        client.run()
        self.create.assert_not_called()
        self.assertTrue(client.replies)

    def test_ignore_unrelated_or_quoted_commands(self):
        for text in ("> " + EXPLICIT, "````md\n```\n" + EXPLICIT + "\n````",
                     "~~~\n" + EXPLICIT + "\n~~~", "/update-market", "/tally", "/attachcomment 7"):
            with self.subTest(text=text):
                client = FakeGitHub(text)
                client.run()
                self.create.assert_not_called()
                self.assertFalse(client.posts)

    def test_untrusted_sender_or_bot(self):
        client = FakeGitHub(EXPLICIT)
        client.run(actor="other")
        client.comment["user"]["type"] = "Bot"
        client.run()
        self.create.assert_not_called()
        self.assertFalse(client.posts)

    def test_explicit_content_overrides_quote_and_parent(self):
        client = FakeGitHub("> Quoted defect\n\n" + EXPLICIT, inline=True)
        client.comment["in_reply_to_id"] = 11
        client.run()
        title, body = self.create.call_args.args[2:4]
        self.assertEqual(title, "[Bug] Crash on launch")
        self.assertNotIn("Quoted defect", body)
        self.assertNotIn("Parent defect", body)

    def test_two_inline_commands_on_same_parent(self):
        client = FakeGitHub(COMMAND, inline=True)
        client.comment["in_reply_to_id"] = 11
        client.run()
        client.comment.update(id=13, html_url="https://github.com/o/r/pull/7#discussion_r13")
        client.run()
        self.create.assert_called_once()
        self.assertIn("42", client.replies[-1]["body"])

    def test_redelivery(self):
        client = FakeGitHub(EXPLICIT)
        client.run()
        client.run()
        self.create.assert_called_once()
        self.assertIn("42", client.replies[-1]["body"])

    def test_permission_and_receipt_lookup_fail_closed(self):
        for prefix in ("/repos/o/r/collaborators/", "/repos/o/r/issues/7/comments?"):
            client = FakeGitHub(EXPLICIT)
            original = client.rest

            def fail(method, path, body=None):
                if path.startswith(prefix):
                    return 503, {"message": "SENSITIVE"}
                return original(method, path, body)

            client.rest = fail
            with self.assertRaises(dc.GitHubError):
                client.run()
            self.create.assert_not_called()
            self.assertNotIn("SENSITIVE", client.replies[-1]["body"])

    def test_lost_create_response_then_delayed_visibility(self):
        client = FakeGitHub(EXPLICIT)
        self.create.side_effect = dc.GitHubError("SENSITIVE")
        with self.assertRaises(commands.Uncertain):
            client.run()
        with self.assertRaises(commands.Uncertain):
            client.run()
        self.assertNotIn("SENSITIVE", str(client.replies))
        original = client.rest
        issue = dict(user={"login": "github-actions[bot]"}, number=42,
                     body=self.create.call_args.args[3], html_url="https://github.com/o/r/issues/42")

        def recovered(method, path, body=None):
            if path.startswith("/repos/o/r/issues?"):
                if path.endswith("&page=1"):
                    return 200, [dict(issue, user={"login": "fake"})] * 100
                return 200, [issue]
            return original(method, path, body)

        client.rest = recovered
        client.run()
        client.run()
        self.assertIn(issue["html_url"], client.replies[0]["body"])
        self.create.assert_called_once()

    def test_failed_patch_retains_reservation(self):
        client = FakeGitHub(EXPLICIT, inline=True)
        original = client.rest

        def fail_patch(method, path, body=None):
            if method == "PATCH":
                return 500, {}
            return original(method, path, body)

        client.rest = fail_patch
        for _ in range(2):
            with self.assertRaises(commands.Uncertain):
                client.run()
        self.create.assert_called_once()

    def test_serialization_covers_lookup_and_creation(self):
        from pathlib import Path
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/comment-commands.yml"
        text = workflow.read_text()
        self.assertIn("    concurrency:\n      group: toissue-comments-v1\n      queue: max", text)
        self.assertNotIn("cancel-in-progress: true", text)

    def test_trusted_event_dispatch(self):
        import json
        import os
        repo = {"full_name": "o/r"}
        run = dict(display_title="review-comment-12", actor={"login": "alice"},
                   event="pull_request_review_comment", conclusion="success",
                   path=".github/workflows/toissue-review.yml", repository=repo)
        payload = dict(action="completed", repository=repo, workflow_run=run)

        def dispatch(event):
            with patch.dict(os.environ, GITHUB_EVENT_NAME=event, GITHUB_REPOSITORY="o/r",
                            GITHUB_EVENT_PATH="event.json", GITHUB_TOKEN="test"), \
                    patch.object(commands.Path, "read_text", return_value=json.dumps(payload)):
                commands.main()

        with patch.object(commands, "handle") as handle:
            dispatch("workflow_run")
            self.assertEqual(handle.call_args.args[1:], ("o/r", run["event"], 12, "alice"))
            handle.reset_mock()
            for change in (dict(display_title="review-comment-12;echo"),
                           dict(path="other.yml"), dict(event="push"),
                           dict(conclusion="failure"), dict(repository={"full_name": "fork/r"})):
                payload["workflow_run"] = dict(run, **change)
                dispatch("workflow_run")
            handle.assert_not_called()
            payload.update(action="created", comment={"id": 5}, sender={"login": "bob"})
            dispatch("issue_comment")
            self.assertEqual(handle.call_args.args[1:], ("o/r", "issue_comment", 5, "bob"))

    def test_rejected_create_allows_retry(self):
        client = FakeGitHub(EXPLICIT)
        self.create.side_effect = [dc.RequestRejected("SENSITIVE"), self.create.return_value]
        with self.assertRaises(dc.RequestRejected):
            client.run()
        self.assertEqual(len(client.replies), 1)
        self.assertIn("建单请求被拒绝", client.replies[0]["body"])
        self.assertNotIn("SENSITIVE", str(client.replies))
        client.run()
        client.run()
        self.assertEqual(self.create.call_count, 2)
        self.assertIn("#42", client.replies[-1]["body"])

    def test_recovery_keeps_original_command_after_edit_or_second_request(self):
        import os
        for edited in (True, False):
            client = FakeGitHub(COMMAND, inline=True)
            client.comment["in_reply_to_id"] = 11
            link = client.comment["html_url"]
            original = client.rest

            def delayed(method, path, body=None):
                if method == "PATCH" and not client.replies[0].get("visible"):
                    return 500, {}
                if path.startswith("/repos/o/r/issues?"):
                    return 200, [dict(user={"login": "github-actions[bot]"}, number=42,
                                      body=self.create.call_args.args[3],
                                      html_url="https://github.com/o/r/issues/42")]
                return original(method, path, body)

            client.rest = delayed
            with self.assertRaises(commands.Uncertain):
                client.run()
            client.replies[0]["visible"] = True
            if edited:
                client.comment["body"] = "Updated"
            else:
                client.comment.update(id=1, html_url=link[:-1])
            with patch.dict(os.environ, GITHUB_RUN_ATTEMPT="2"):
                client.run()
            self.assertIn(f"({link})", client.replies[0]["body"])
            self.assertIn("#42", client.replies[0]["body"])
            if not edited:
                self.assertIn(f"({link[:-1]})", client.replies[-1]["body"])
            self.create.assert_called_once()
            self.create.reset_mock()
