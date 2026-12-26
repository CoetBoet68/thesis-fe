"""Synthetic account-bound routing tests. Never call a provider or production database."""
import base64
import json
import secrets
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException

import test_workspace as base
import auth
import connections
import main
from services.api_client import READ_ENDPOINTS, WRITE_ENDPOINTS


class PersonalBridgeTests(base.WorkspaceFixture):
    def setUp(self):
        super().setUp()
        main.app.dependency_overrides.clear()
        self.enterContext(patch.object(auth, "_current", side_effect=lambda request: self.user))
        self.user = self.user.model_copy(update={"id": str(uuid4()), "is_owner": False})
        self.revision = str(uuid4())
        self.session = secrets.token_bytes(32)
        self.enterContext(patch.object(auth, "_cookie_digest", side_effect=lambda request: self.session))
        self.client.headers.update({
            "X-Workspace-User": self.user.id, "X-Connections-Revision": self.revision,
        })
        self.targets = {
            "github": {"id": "installation:23:team", "label": "team · All repositories",
                       "owner": "team", "installation_id": "23"},
            "jira": {"id": "site", "label": "Office / LAB", "site": "https://office.atlassian.net",
                     "project": "LAB", "cloud_id": str(uuid4())},
            "calendar": {"id": "cal", "label": "Meetings", "calendar_id": "work@example.test",
                         "timezone": "Europe/Paris", "writable": True},
        }
        self.selected = set(self.targets)
        self.reconnect = set()
        self.tokens = {provider: secrets.token_urlsafe(32) for provider in self.targets}
        self.lookup = self.enterContext(patch.object(connections, "get_active", side_effect=self.resolve))
        self.mark = self.enterContext(patch.object(connections, "mark_reconnect"))
        self.provider_status = 200
        self.exposed = False

    def snapshot(self, user):
        groups = []
        for provider, target in self.targets.items():
            account = {
                "id": provider + "-account",
                "label": "Personal " + provider,
                "active": provider in self.selected,
                "reconnect": provider in self.reconnect,
                "target": {"id": target["id"], "label": target["label"]},
            }
            groups.append({"provider": provider, "configured": True, "accounts": [account]})
        return {"revision": self.revision, "providers": groups}

    def resolve(self, uid, provider, revision):
        self.assertEqual((uid, revision), (self.user.id, self.revision))
        self.assertIn(provider, self.selected)
        return {"credentials": {"access_token": self.tokens[provider]}, "target": self.targets[provider]}

    def service(self, method, url, **kwargs):
        path = urlsplit(url).path
        payload = kwargs.get("json")
        if any(value in json.dumps(payload) for value in self.tokens.values()):
            self.fail("A provider credential reached a request body")
        if not path.startswith("/personal/"):
            self.assertNotIn(path, READ_ENDPOINTS | WRITE_ENDPOINTS)
            self.assertNotIn("X-Provider-Token", kwargs.get("headers", {}))
            return super().service(method, url, **kwargs)
        self.assertIs(kwargs["allow_redirects"], False)
        self.assertIsNotNone(kwargs["auth"])
        route = path.removeprefix("/personal")
        service = route.split("/")[1]
        name = "calendar" if service == "gcal" else service
        self.assertTrue(kwargs["headers"]["X-Provider-Token"] == self.tokens[name])
        target = json.loads(base64.urlsafe_b64decode(kwargs["headers"]["X-Provider-Target"]))
        fields = {"github": ("owner", "installation_id"), "jira": ("cloud_id", "project"),
                  "calendar": ("calendar_id",)}
        self.assertEqual(target, {key: self.targets[name][key] for key in fields[name]})
        self.api_calls.append((route, payload))
        data = {
            "/github/pulls:list": [{"title": "Open", "repo": "private",
                                    "html_url": "https://github.com/team/private/pull/5"}],
            "/github/pulls/comments:create": {"body": payload.get("body")},
            "/jira/issues:search": {"issues": [{"key": "LAB-6", "summary": "Task"}]},
            "/gcal/events:list": {"events": [{"id": "event", "summary": "Review"}]},
        }.get(route, {"id": 3})
        if self.exposed:
            data = {"body": self.tokens[name]}
        return base.response({"upstream": data}, self.provider_status)

    def test_member_shortcuts_and_parallel_overview(self):
        response = self.client.get("/api/overview")
        self.assertEqual(response.status_code, 200)
        results = response.json()
        self.assertEqual(results["github"][0]["url"], "https://github.com/team/private/pull/5")
        self.assertEqual(results["jira"][0]["url"], "https://office.atlassian.net/browse/LAB-6")
        self.assertEqual(results["calendar"][0]["title"], "Review")
        self.assertEqual(len(self.api_calls), 3)
        for shortcut, expected in (("github", "private#5"), ("jira", "LAB-6"), ("calendar", "Review")):
            reply = self.stream(prompt="Read the selection", shortcut=shortcut)[-1]
            self.assertIn(expected, reply["message"]["content"])
        self.assertEqual(len(self.api_calls), 6)

    def test_member_write_uses_selection_and_once_only_consent(self):
        self.mapping = {"endpoint": "/github/pulls/comments:create", "repo": "other", "owner": "other",
                        "pull_number": 9, "body": "Invented"}
        self.unavailable = "/infer"
        text = "Hello: café!\n\nTest #99 next."
        review = self.stream(prompt="Comment on team/private#3: " + text)[-1]
        self.assertEqual(review["destination"], "Personal github · team · All repositories · team/private#3")
        self.assertEqual(review["body"], {"owner": "team", "repo": "private", "pull_number": 3, "body": text})
        self.assertFalse(self.api_calls)
        decision = {"token": review["token"], "approve": True}
        result = self.stream("confirm", **decision)
        self.assertEqual(result[-1]["type"], "done")
        self.assertIn("GitHub confirmed your comment on **team/private#3**", result[-1]["message"]["content"])
        self.assertEqual(self.stream("confirm", **decision)[-1]["type"], "error")
        self.assertEqual(self.api_calls, [(self.mapping["endpoint"], review["body"])])
        self.assertFalse(any(value in json.dumps([review, result, self.messages])
                             for value in self.tokens.values()))
        self.assertEqual(self.client.post("/api/training/bert", json={"prompt": "Hi", "label": "x"}).status_code, 403)

    def test_account_wide_reads_only_narrow_when_a_repository_is_explicit(self):
        self.mapping = {"endpoint": "/github/pulls:list", "repo": "guessed", "owner": "other",
                        "installation_id": "42", "state": "open"}
        for prompt, expected in (
            ("Which pull requests need my attention?", {"state": "open"}),
            ("Show open PRs across all repositories", {"state": "open"}),
            ("Can you list my GitHub PRs?", {"state": "open"}),
            ("List PRs for review", {"state": "open"}),
            ("List closed pull requests in TEAM/private", {"state": "closed", "repo": "private"}),
            ("Show PRs in project-2", {"state": "open", "repo": "project-2"}),
        ):
            with self.subTest(prompt=prompt):
                reply = self.stream(prompt=prompt)[-1]
                self.assertEqual(reply["type"], "done")
                self.assertEqual(self.api_calls.pop(), ("/github/pulls:list", {"owner": "team", **expected}))
        self.assertFalse(self.api_calls)

    def test_get_requires_the_exact_pull_request_in_the_selected_space(self):
        self.mapping = {"endpoint": "/github/pulls:get", "repo": "guessed", "pull_number": 10}
        for prompt in ("Show team/private#7", "Get PR #7 in private", "private#7"):
            self.assertEqual(self.stream(prompt=prompt)[-1]["type"], "done")
            self.assertEqual(self.api_calls.pop(), (
                "/github/pulls:get", {"owner": "team", "repo": "private", "pull_number": 7},
            ))
        for prompt in ("Show PR 7", "Show other/private#7", "Check my pull request",
                       "List open PRs in other/private", "Show ../private#7", "Get team/..#7"):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.stream(prompt=prompt)[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_model_cannot_invent_a_comment_body_or_choose_a_repository(self):
        self.mapping = {"endpoint": "/github/pulls/comments:create", "repo": "private",
                        "pull_number": 7, "body": "Guessed"}
        for prompt in (
            "Comment on PR 7: Ready.", "Comment on PR#7: Ready.", "Comment on private#7:",
            "Comment on private#7 saying ok",
            "Comment on private#7 or private#8: Ready.", "Comment on other/private#7: Ready.",
            "Comment on team/private#0: Ready.", "Comment on team/..#7: Ready.",
            "Comment on team/private#7", "Which PR should I comment on?", "Comment on #7: Ready.",
        ):
            with self.subTest(prompt=prompt):
                events = self.stream(prompt=prompt)
                self.assertEqual(events[-1]["type"], "error")
                self.assertNotIn("confirm", [event["type"] for event in events])
        self.assertFalse(self.api_calls)

    def test_bridge_rejects_stale_repository_or_inconsistent_installation_details(self):
        for target in (
            {"id": "23:47:team/private", "owner": "team", "repo": "private", "label": "team/private"},
            {**self.targets["github"], "installation_id": 23},
            {**self.targets["github"], "installation_id": "55"},
            {**self.targets["github"], "repo": "private"},
        ):
            self.targets["github"] = target
            self.assertEqual(self.stream(prompt="List open PRs")[-1]["type"], "error")
            self.assertEqual(self.stream(prompt="Comment on private#7: Ready.")[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_account_session_and_revision_are_bound_to_approval(self):
        self.mapping = {"endpoint": "/jira/issues:create", "summary": "Example", "issuetype": "Task"}
        review = self.stream()[-1]
        self.assertEqual(review["body"]["project"], "LAB")
        decision = {"token": review["token"], "approve": True}
        original = self.user
        self.user = self.user.model_copy(update={"id": str(uuid4())})
        self.client.headers["X-Workspace-User"] = self.user.id
        self.assertEqual(self.stream("confirm", **decision)[-1]["type"], "error")
        self.user = original
        self.client.headers["X-Workspace-User"] = original.id
        previous = self.session
        self.session = secrets.token_bytes(32)
        self.assertEqual(self.stream("confirm", **decision)[-1]["type"], "error")
        self.session = previous
        self.revision = str(uuid4())
        self.client.headers["X-Connections-Revision"] = self.revision
        self.assertEqual(self.stream("confirm", **decision)[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_stale_headers_fail_before_history_or_provider_work(self):
        for revision in ["stale", None]:
            if revision:
                self.client.headers["X-Connections-Revision"] = revision
            else:
                del self.client.headers["X-Connections-Revision"]
            self.assertEqual(self.client.get("/api/overview").status_code, 409)
            self.assertEqual(self.client.post("/api/chats/1/ask", json={"prompt": "Hello"}).status_code, 409)
            result = self.client.post("/api/chats/1/confirm", json={"token": "pending", "approve": True})
            self.assertEqual(result.status_code, 409)
        self.client.headers["X-Workspace-User"] = str(uuid4())
        self.assertEqual(self.client.get("/api/chats").status_code, 401)
        self.assertEqual(self.client.get("/api/connections").status_code, 401)
        self.assertEqual(self.client.post("/api/auth/logout", json={}).status_code, 401)
        del self.client.headers["X-Workspace-User"]
        self.assertEqual(self.client.post("/api/connections/github/start", json={}).status_code, 401)
        self.assertEqual(self.client.delete("/api/connections/github/example").status_code, 401)
        self.assertEqual(self.client.post("/api/connections/github/finish", json={}).status_code, 422)
        self.assertFalse(self.api_calls or self.messages)

    def test_changed_selection_during_execution_cannot_fall_back_to_owner(self):
        self.user = self.user.model_copy(update={"id": auth.OWNER_ID, "is_owner": True})
        self.client.headers["X-Workspace-User"] = self.user.id
        self.mapping = {"endpoint": "/jira/issues:create", "summary": "Example", "issuetype": "Task"}
        review = self.stream()[-1]
        self.lookup.side_effect = HTTPException(409, "internal detail")
        result = self.stream("confirm", token=review["token"], approve=True)
        self.assertEqual(result[-1]["type"], "error")
        self.assertNotIn("internal detail", json.dumps(result))
        self.lookup.side_effect = lambda *args: None
        self.assertEqual(self.stream()[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_write_cannot_silently_change_the_reviewed_target(self):
        self.mapping = {"endpoint": "/github/pulls/comments:create", "pull_number": 2, "body": "Hello"}
        review = self.stream(prompt="Comment on private#2: Hello")[-1]
        self.assertEqual(review["body"], {"owner": "team", "repo": "private", "pull_number": 2, "body": "Hello"})
        self.targets["github"]["owner"] = "changed"
        result = self.stream("confirm", token=review["token"], approve=True)
        self.assertEqual(result[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_calendar_writability_and_time_zone(self):
        self.mapping = {"endpoint": "/gcal/events:create", "summary": "Meeting",
                        "start": "2026-03-08T12:00:00", "end": "2026-03-08T13:00:00"}
        self.targets["calendar"]["writable"] = False
        self.assertEqual(self.stream()[-1]["type"], "error")
        self.targets["calendar"]["writable"] = True
        review = self.stream()[-1]
        self.assertEqual(review["body"]["calendarId"], "work@example.test")
        self.assertEqual(review["body"]["start"], "2026-03-08T12:00:00+01:00")
        self.targets["calendar"]["writable"] = False
        self.assertEqual(self.stream("confirm", token=review["token"], approve=True)[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_unavailable_providers_are_masked_and_no_fallback_is_possible(self):
        self.selected.remove("github")
        self.reconnect.add("calendar")
        data = self.client.get("/api/overview").json()
        self.assertIsNone(data["github"])
        self.assertIsNone(data["calendar"])
        self.assertEqual(len(self.api_calls), 1)
        self.mapping = {"endpoint": "/github/pulls:list"}
        self.assertEqual(self.stream()[-1]["type"], "error")
        self.assertEqual(self.client.post("/api/chats/1/ask",
                        json={"prompt": "Meetings", "shortcut": "calendar"}).status_code, 403)
        self.assertEqual(len(self.api_calls), 1)

    def test_scope_and_private_failures_on_jira_comments(self):
        self.mapping = {"endpoint": base.COMMENT_ENDPOINT, "issue_id": "KAN-1", "body": "Wrong"}
        self.assertEqual(self.stream(prompt="Comment on KAN-1: Wrong.")[-1]["type"], "error")
        review = self.stream(prompt="Comment on LAB-2: Verified.")[-1]
        self.assertEqual(review["body"], {"issue_id": "LAB-2", "body": "Verified."})
        self.provider_status = 401
        result = self.stream("confirm", token=review["token"], approve=True)
        self.assertEqual(result[-1]["type"], "error")
        self.mark.assert_called_once_with(self.user.id, "jira", self.revision)
        self.provider_status = 200
        self.mapping = {"endpoint": "/jira/issues:search"}
        self.exposed = True
        result = self.stream()
        self.assertEqual(result[-1]["type"], "error")
        self.assertFalse(any(value in json.dumps([result, self.messages]) for value in self.tokens.values()))
