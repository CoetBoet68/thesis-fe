"""HTTP contract tests. Replace all Requests transports with synthetic services."""

import io
import json
import os
import secrets
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import requests
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
with (
    patch.dict(
        os.environ,
        clear=True,
        API_BASIC_USER="synthetic",
        API_BASIC_PASSWORD="fake-secret",
        BERT_API_TOKEN="fake-secret",
        MAPPER_API_TOKEN="fake-secret",
        LLM_API_TOKEN="fake-secret",
        HISTORY_BASIC_USER="synthetic",
        HISTORY_BASIC_PASSWORD="fake-secret",
    ),
    patch("dotenv.load_dotenv"),
):
    import auth
    import main
    import hybrid_baseline as pipeline
    import pipeline as neural
    from services.api_client import READ_ENDPOINTS, WRITE_ENDPOINTS


COMMENT_ENDPOINT = "/jira/issues/comments:add"
COMMENT_PROMPT = "Add a comment to Jira issue KAN-5: Verified the live workspace."
COMMENT_BODY = {"issue_id": "KAN-5", "body": "Verified the live workspace."}


def response(payload, status=200):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(payload).encode()
    result._content_consumed = True
    return result


class WorkspaceFixture(unittest.TestCase):
    def snapshot(self, user):
        rows = []
        for name, target in self.targets.items():
            account = {
                "id": name + "-id", "label": "Personal " + name, "active": True, "reconnect": False,
                "target": {"id": target["id"], "label": target["label"]},
            }
            rows.append({"provider": name, "configured": True, "accounts": [account] if self.connected else []})
        return {"revision": "initial", "providers": rows}

    def resolve(self, uid, provider, revision):
        self.assertTrue(self.connected)
        self.assertEqual(uid, self.user.id)
        return {"credentials": {"access_token": secrets.token_urlsafe(32)}, "target": self.targets[provider]}

    def setUp(self):
        self.connected = True
        self.targets = {
            "github": {"id": "installation:7:demo", "label": "demo · All repositories",
                       "owner": "demo", "installation_id": "7"},
            "jira": {"id": "jira", "label": "Studio / KAN", "project": "KAN",
                     "site": "https://studio.atlassian.net", "cloud_id": "623b3ec5-39a4-4a19-b050-14184d774761"},
            "calendar": {"id": "cal", "label": "Calendar", "calendar_id": "personal@example.test",
                         "timezone": "UTC", "writable": True},
        }
        self.enterContext(patch("services.http._tls_files_present", return_value=True))
        self.enterContext(patch("auth.init_auth"))
        self.enterContext(patch("connections.init_connections"))
        self.enterContext(patch("connections.snapshot", side_effect=self.snapshot))
        self.enterContext(patch("connections.get_active", side_effect=self.resolve))
        self.user = auth.User(id=auth.OWNER_ID, email="owner@example.test", name="Owner",
                              is_owner=True, has_password=True)
        main.app.dependency_overrides[auth.require_user] = lambda: self.user
        self.addCleanup(main.app.dependency_overrides.clear)
        self.client = self.enterContext(TestClient(main.app, base_url="http://localhost:8501"))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=self.service))
        backend = pipeline if isinstance(self, HybridFixture) else neural
        self.enterContext(patch.object(backend, "pending", backend.Confirmations()))
        self.enterContext(patch.object(main, "pending", backend.pending))
        self.mapping = {"endpoint": "/jira/issues:search"}
        self.api_calls = []
        self.messages = []
        self.training = []
        self.unavailable = None
        self.redirect = None
        self.empty_source = None

    def service(self, method, url, **kwargs):
        self.assertIs(kwargs.get("allow_redirects"), False)
        path = urlsplit(url).path
        self.assertEqual(urlsplit(url).scheme, "https")
        self.assertEqual(kwargs["verify"], "/run/assistant-api-tls/ca.crt")
        self.assertEqual(kwargs["cert"], ("/run/assistant-api-tls/tls.crt", "/run/assistant-api-tls/tls.key"))
        if path.startswith("/personal/"):
            self.assertEqual(urlsplit(url).netloc, "thesis-api.assistant.svc.cluster.local")
            self.assertIsNotNone(kwargs["auth"])
            path = path.removeprefix("/personal")
        else:
            self.assertNotIn(path, READ_ENDPOINTS | WRITE_ENDPOINTS)
            if path.startswith("/chats"):
                name = "history"
                self.assertIsNotNone(kwargs["auth"])
            else:
                body = kwargs["json"]
                name = "llm" if path == "/infer/stream" else "mapper" if "intent" in body else "bert"
                self.assertTrue(kwargs["headers"].get("X-API-Key") == "fake-secret")
            self.assertEqual(urlsplit(url).netloc, f"thesis-{name}.assistant.svc.cluster.local")
        payload = kwargs.get("json")
        if path == self.unavailable:
            raise requests.Timeout("private downstream details fake-secret")
        if path == self.redirect:
            return response({"error": "private downstream details fake-secret"}, 302)
        def scoped(data):
            self.assertEqual(kwargs["headers"]["X-Workspace-Owner"], self.user.id)
            r = response(data)
            r.headers["X-Workspace-Owner"] = self.user.id
            return r

        if path in {"/chats", "/chats/1", "/chats/2"}:
            chat = {"id": 1, "name": (payload or {}).get("name", "Demo")}
            return scoped([chat] if method.lower() == "get" and path == "/chats" else chat)
        if path == "/chats/1/messages":
            if payload:
                self.messages.append(payload)
            return scoped(payload or self.messages)
        if path == "/training-examples":
            self.training.append(payload)
            return response({"id": 18, "token": "fake-secret"}, 201)
        if path == "/infer":
            if "text" in payload:
                return response({"prediction": "example", "headers": {"X-API-Key": "fake-secret"}})
            return response({**payload, "output_json": self.mapping, "raw_output": "example"})
        if path == "/infer/stream":
            result = requests.Response()
            result.status_code = 200
            # Split the first emoji between two reads.
            result.raw = io.BytesIO(("x" * 1023 + "🦊 café").encode())
            return result
        if path in READ_ENDPOINTS | WRITE_ENDPOINTS:
            self.api_calls.append((path, payload))
            if path == self.empty_source:
                upstream = {"issues": []}
            elif path == "/jira/issues:search":
                upstream = {"issues": [{"key": "KAN-9", "status": "Open", "summary": "Example"}]}
            elif path == "/github/pulls:list":
                upstream = [
                    {
                        "repo": "chosen", "html_url": "https://github.com/demo/chosen/pull/42",
                        "title": "Test",
                        "state": "open",
                    },
                    {"repo": "second", "html_url": "https://github.com/demo/second/pull/42",
                     "title": "Other project", "state": "open"},
                ]
            elif path == "/gcal/events:list":
                upstream = {
                    "events": [
                        {
                            "id": "sample",
                            "htmlLink": "https://calendar.google.com.evil.example/calendar/",
                            "start": {"date": "2026-03-01"},
                            "end": {"date": "2026-03-02"},
                        }
                    ]
                }
            else:
                upstream = {"id": 7}
            return response({"upstream": upstream})
        self.fail(f"Unknown service route {path}")

    def stream(self, action="ask", chat_id=1, **body):
        result = self.client.post(
            f"/api/chats/{chat_id}/{action}", json=body or {"prompt": "Can you help? 🦊"}
        )
        self.assertEqual(result.status_code, 200)
        self.assertIn("application/x-ndjson", result.headers["content-type"])
        self.assertIn("no-store", result.headers["cache-control"])
        self.assertNotIn("fake-secret", result.text)
        return [json.loads(line) for line in result.iter_lines()]


class HybridFixture(WorkspaceFixture):
    """Run historical command and response expectations only against the archived baseline."""
    def setUp(self):
        super().setUp()
        for name in ("ask","confirm","private_notes","history","bert","mapper"):
            self.enterContext(patch.object(main,name,getattr(pipeline,name)))


class WorkspaceTests(HybridFixture):
    def test_chat_crud_and_health(self):
        self.assertEqual(self.client.get("/_stcore/health").text, "ok")
        self.assertEqual(self.client.get("/api/chats").json(), [{"id": 1, "name": "Demo"}])
        self.assertEqual(self.client.post("/api/chats", json={"name": "Café"}).json()["name"], "Café")
        self.assertEqual(self.client.patch("/api/chats/1", json={"name": "New"}).json()["name"], "New")
        self.assertEqual(self.client.delete("/api/chats/1").status_code, 204)
        self.assertEqual(self.client.get("/api/chats/0/messages").status_code, 422)

    def test_origin_json_and_validation(self):
        url = "/api/chats"
        for headers in (
            {"Origin": "https://third-party.invalid"},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Host": "third-party.invalid"},
            {"Origin": "https://third-party.invalid", "X-Forwarded-Host": "third-party.invalid"},
        ):
            self.assertEqual(self.client.post(url, json={"name": "test"}, headers=headers).status_code, 403)
        self.assertEqual(self.client.post(url, content="{}").status_code, 415)
        self.assertEqual(self.client.post(url, json={"name": " "}).status_code, 422)
        self.assertEqual(
            self.client.post(
                url,
                json={"name": "Demo"},
                headers={"Origin": "https://it-assistant.dev", "Host": "it-assistant.dev"},
            ).status_code,
            200,
        )

    def test_pipeline_and_unicode_history(self):
        events = self.stream()
        phases = ["bert", "mapper", "api", "llm"]
        for kind in ("status", "phase"):
            self.assertEqual([e["phase"] for e in events if e["type"] == kind], phases)
        self.assertEqual(events[-1]["type"], "done")
        reply = events[-1]["message"]
        self.assertEqual(reply["content"], "x" * 1023 + "🦊 café")
        self.assertEqual(reply["content"], "".join(e["text"] for e in events if e["type"] == "delta"))
        self.assertEqual(self.messages[1], reply)
        self.assertEqual(self.messages[0]["role"], "user")
        self.assertEqual(self.client.get("/api/chats/1/messages").json(), self.messages)

    def test_all_writes_require_one_time_chat_specific_approval(self):
        for endpoint in sorted(WRITE_ENDPOINTS):
            with self.subTest(endpoint=endpoint):
                self.api_calls.clear()
                self.mapping = {
                    "endpoint": endpoint,
                    "project": "OTHER",
                    "summary": "Test",
                    "issuetype": "Task",
                    "owner": "other",
                    "calendarId": "other",
                    "start": "2026-03-08T09:00:00Z",
                    "end": "2026-03-08T10:00:00Z",
                    "attendees": ["other"],
                }
                if endpoint == COMMENT_ENDPOINT:
                    self.mapping.update(issue_id="KAN-99", body="Invented by the mapper.")
                    confirm = self.stream(prompt=COMMENT_PROMPT)[-1]
                elif endpoint.startswith("/github/"):
                    confirm = self.stream(prompt="Comment on demo/chosen#3: Review.")[-1]
                else:
                    confirm = self.stream()[-1]
                self.assertEqual(confirm["type"], "confirm")
                if endpoint == COMMENT_ENDPOINT:
                    self.assertEqual(confirm["endpoint"], COMMENT_ENDPOINT)
                    self.assertEqual(confirm["body"], COMMENT_BODY)
                decision = {"token": confirm["token"], "approve": True}
                self.assertEqual(self.stream("confirm", chat_id=2, **decision)[-1]["type"], "error")
                self.assertFalse(self.api_calls)
                self.assertEqual(self.stream("confirm", **decision)[-1]["type"], "done")
                self.assertEqual(self.stream("confirm", **decision)[-1]["type"], "error")
                self.assertEqual(self.api_calls, [(endpoint, confirm["body"])])
                if endpoint.startswith("/github/"):
                    self.assertEqual(confirm["body"]["owner"], "demo")
                elif endpoint.startswith("/gcal/"):
                    self.assertEqual(confirm["body"]["calendarId"], "personal@example.test")
                    self.assertNotIn("attendees", confirm["body"])
                elif endpoint == "/jira/issues:create":
                    self.assertEqual(confirm["body"]["project"], "KAN")

    def test_jira_comment_preserves_multiline_text_and_normalizes_the_explicit_key(self):
        self.mapping = {"endpoint": COMMENT_ENDPOINT, "issue_id": "KAN-99", "body": "Model guess"}
        text = "Verified: café loads. ✅\n\nNext step: check the mobile layout."
        events = self.stream(prompt=f"Add a comment to Jira issue kan-5: {text}")
        self.assertFalse(self.api_calls)
        review = events[-1]
        self.assertEqual(review["type"], "confirm")
        self.assertEqual(review["endpoint"], COMMENT_ENDPOINT)
        expected = {"issue_id": "KAN-5", "body": text}
        self.assertEqual(review["body"], expected)
        result = self.stream("confirm", token=review["token"], approve=True)
        self.assertEqual(result[-1]["type"], "done")
        self.assertEqual(self.api_calls, [(COMMENT_ENDPOINT, expected)])

    def test_jira_comment_requires_an_unambiguous_scoped_key_and_nonempty_text(self):
        self.mapping = {"endpoint": COMMENT_ENDPOINT, "issue_id": "KAN-5", "body": "Model guess"}
        for prompt in (
            "Should I add a comment to KAN-5?",
            "Add a comment to Jira issue KAN-5 or KAN-6: Reviewed.",
            "Please comment on KAN-8 saying it was reviewed.",
            "Add a comment to the last issue: Reviewed.",
            "Add a comment to Jira issue KAN-5:   \n",
            "Add a comment to Jira issue CPG-5: Reviewed.",
        ):
            with self.subTest(prompt=prompt):
                events = self.stream(prompt=prompt)
                self.assertNotIn("confirm", [event["type"] for event in events])
                self.assertFalse(self.api_calls)

    def test_cancelled_jira_comment_cannot_be_submitted_later(self):
        self.mapping = {"endpoint": COMMENT_ENDPOINT, "issue_id": "KAN-99", "body": "Model guess"}
        review = self.stream(prompt=COMMENT_PROMPT)[-1]
        self.assertEqual(review["type"], "confirm")
        self.assertEqual(review["body"], COMMENT_BODY)
        token = review["token"]
        self.assertEqual(self.stream("confirm", token=token, approve=False)[-1]["type"], "done")
        self.assertEqual(self.stream("confirm", token=token, approve=True)[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_github_comment_preserves_its_own_mapping(self):
        self.mapping = {
            "endpoint": "/github/pulls/comments:create",
            "repo": "chosen",
            "pull_number": 1,
            "body": "Ready.",
        }
        review = self.stream(prompt="Comment on PR 1 in chosen: Ready.")[-1]
        self.assertEqual(review["type"], "confirm")
        self.assertEqual(review["endpoint"], self.mapping["endpoint"])
        self.assertFalse(self.api_calls)

    def test_explicit_jira_comment_overrides_an_unrelated_action(self):
        self.mapping = {"endpoint": "/gcal/events:create", "summary": "Wrong action"}
        review = self.stream(prompt=COMMENT_PROMPT)[-1]
        self.assertEqual(review["endpoint"], COMMENT_ENDPOINT)
        self.assertEqual(review["body"], COMMENT_BODY)
        saved = self.stream("confirm", token=review["token"], approve=False)[-1]
        trace = saved["message"]["meta"]["mapper"]
        self.assertEqual(trace["model_mapping"], self.mapping)
        self.assertEqual(trace["mapping"]["body"], COMMENT_BODY["body"])
        self.assertFalse(self.api_calls)

    def test_reject_expire_and_race(self):
        self.mapping = {"endpoint": "/jira/issues:create", "summary": "Example", "issuetype": "Task"}
        token = self.stream()[-1]["token"]
        self.assertEqual(self.stream("confirm", token=token, approve=False)[-1]["type"], "done")
        self.assertEqual(self.stream("confirm", token=token, approve=True)[-1]["type"], "error")
        with patch("hybrid_baseline.monotonic", return_value=0):
            token = self.stream()[-1]["token"]
        with patch("hybrid_baseline.monotonic", return_value=301):
            self.assertEqual(self.stream("confirm", token=token, approve=True)[-1]["type"], "error")
        token = self.stream()[-1]["token"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            binding = (self.user.id, "initial", None)
            takes = list(pool.map(lambda _: pipeline.pending.take(1, token, binding), range(8)))
        self.assertEqual(sum(turn is not None for turn in takes), 1)
        self.assertFalse(self.api_calls)

    def test_failure_messages_and_unsupported_endpoints(self):
        for endpoint in (
            "https://example.invalid",
            "/jira/issues:search?x=1",
            "/../admin",
            "/gcal/events:delete",
        ):
            self.mapping = {"endpoint": endpoint}
            self.assertEqual(self.stream()[-1]["type"], "error")
        self.assertFalse(self.api_calls)
        self.unavailable = "/infer"
        self.assertEqual(self.stream()[-1]["type"], "error")
        self.unavailable = "/chats"
        response = self.client.get("/api/chats")
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("fake-secret", response.text)

    def test_training_examples_return_only_ids(self):
        for service, body in (
            ("bert", {"label": "example"}),
            ("mapper", {"intent": "example", "ref_date": "2026-01-02T00:00:00Z", "target": self.mapping}),
        ):
            result = self.client.post("/api/training/" + service, json={"prompt": "Hello", **body})
            self.assertEqual(result.json(), {"id": 18})
            self.assertEqual(self.training[-1]["source"], "chat")

    def test_redirect_is_never_treated_as_success(self):
        self.redirect = "/chats/1"
        self.assertEqual(self.client.delete("/api/chats/1").status_code, 502)
        self.redirect = "/jira/issues:search"
        self.assertEqual(self.stream()[-1]["type"], "error")

    def test_private_fields_are_not_replayed_or_confirmed(self):
        self.messages.append(
            {
                "role": "assistant",
                "content": "Legacy error fake-secret",
                "meta": {"Authorization": "fake-secret", "max_new_tokens": 256},
            }
        )
        result = self.client.get("/api/chats/1/messages")
        self.assertNotIn("fake-secret", result.text)
        self.assertEqual(result.json()[0]["meta"], {"max_new_tokens": 256})
        self.mapping = {
            "endpoint": "/github/pulls/comments:create",
            "headers": {"X-API-Key": "fake-secret"},
        }
        self.assertEqual(self.stream()[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_overview_bounded_reads_and_partial_failure(self):
        data = self.client.get("/api/overview").json()
        self.assertEqual([pr["id"] for pr in data["github"]], ["chosen#42", "second#42"])
        self.assertEqual(data["github"][0]["url"], "https://github.com/demo/chosen/pull/42")
        self.assertEqual(data["github"][1]["url"], "https://github.com/demo/second/pull/42")
        self.assertEqual(data["jira"][0]["url"], "https://studio.atlassian.net/browse/KAN-9")
        self.assertEqual(data["calendar"][0]["start"], "2026-03-01")
        self.assertIsNone(data["calendar"][0]["url"])
        calls = dict(self.api_calls)
        self.assertEqual(set(calls), {"/jira/issues:search", "/github/pulls:list", "/gcal/events:list"})
        self.assertEqual(calls["/github/pulls:list"], {"owner": "demo", "state": "open", "per_page": 5})
        self.assertEqual(calls["/jira/issues:search"]["issue_types"], ["Task"])
        self.assertEqual(calls["/jira/issues:search"]["maxResults"], 5)
        calendar = calls["/gcal/events:list"]
        self.assertEqual(
            (
                datetime.fromisoformat(calendar["timeMax"]) - datetime.fromisoformat(calendar["timeMin"])
            ).days,
            7,
        )
        self.assertEqual(calendar["calendarId"], "personal@example.test")
        self.unavailable = "/github/pulls:list"
        data = self.client.get("/api/overview").json()
        self.assertIsNone(data["github"])
        self.assertEqual(len(data["jira"]), 1)

    def test_github_overview_links_require_the_selected_owner_and_reported_repository(self):
        import overview

        for url in (
            "https://github.com/other/chosen/pull/42", "https://github.com/demo/other/pull/42",
            "https://github.com/demo/chosen/pull/0", "https://github.com.evil.example/demo/chosen/pull/42",
        ):
            self.assertIsNone(overview._github({"repo": "chosen", "html_url": url}, "demo")["url"])
        for repo in ("..", "demo/chosen", "", None):
            with self.assertRaises(ValueError):
                overview._github({"repo": repo}, "demo")

    def test_shortcuts_only_issue_the_expected_live_read(self):
        self.unavailable = "/infer"
        for shortcut, endpoint, expected in (
            ("jira", "/jira/issues:search", "[KAN-9](https://studio.atlassian.net/browse/KAN-9)"),
            (
                "github",
                "/github/pulls:list",
                "[chosen#42](https://github.com/demo/chosen/pull/42)",
            ),
            ("calendar", "/gcal/events:list", "2026-03-01 (all day)"),
        ):
            with self.subTest(shortcut=shortcut):
                self.api_calls.clear()
                events = self.stream(prompt="Choose the shortcut", shortcut=shortcut)
                self.assertEqual([event["type"] for event in events], ["status", "phase", "done"])
                self.assertEqual([event["phase"] for event in events[:2]], ["api", "api"])
                message = events[2]["message"]
                self.assertIn(expected, message["content"])
                self.assertNotIn("evil.example", message["content"])
                self.assertEqual(message["meta"]["shortcut"], shortcut)
                self.assertEqual(message["meta"]["api"]["endpoint"], endpoint)
                self.assertEqual(self.messages[-1], message)
                self.assertEqual(len(self.api_calls), 1)
                path, body = self.api_calls[0]
                self.assertEqual(path, endpoint)
                self.assertEqual(body, events[1]["request"]["body"])
                if shortcut == "jira":
                    self.assertEqual(body, {"issue_types": ["Task"], "maxResults": 5})
                elif shortcut == "github":
                    self.assertNotIn("repo", body)
                    self.assertEqual(body["owner"], "demo")
                    self.assertIn("Open pull requests for demo", message["content"])
                    self.assertIn("[second#42](https://github.com/demo/second/pull/42)", message["content"])
                    self.assertEqual(body["state"], "open")
                else:
                    self.assertEqual(
                        (
                            datetime.fromisoformat(body["timeMax"])
                            - datetime.fromisoformat(body["timeMin"])
                        ).days,
                        7,
                    )

    def test_shortcut_rejects_unknown_names_and_distinguishes_empty_from_failure(self):
        invalid = self.client.post(
            "/api/chats/1/ask", json={"prompt": "Example", "shortcut": "/jira/issues:create"}
        )
        self.assertEqual(invalid.status_code, 422)
        self.assertFalse(self.api_calls)
        self.assertFalse(self.messages)
        self.unavailable = "/jira/issues:search"
        events = self.stream(prompt="Example", shortcut="jira")
        self.assertEqual(events[-1]["type"], "error")
        self.unavailable = None
        self.empty_source = "/jira/issues:search"
        events = self.stream(prompt="Example", shortcut="jira")
        self.assertEqual(events[-1]["message"]["content"], "No Jira tasks found in KAN.")

    def test_shortcut_escapes_title_and_formats_times(self):
        text = pipeline.shortcut_markdown(
            "calendar",
            [
                {
                    "title": "[Open](https://evil.example)\n**spoof**",
                    "url": None,
                    "status": "confirmed",
                    "start": "2026-03-06T09:00:00+02:00",
                    "end": "2026-03-06T10:00:00+02:00",
                }
            ],
        )
        self.assertNotIn("[Open](", text)
        self.assertNotIn("**spoof**", text)
        self.assertIn("2026-03-06 07:00 – 2026-03-06 08:00 UTC", text)

    def test_plain_prompt_uses_models_and_strips_only_trailing_control_markers(self):
        chunks = ["An internal </|assistant> example.", "</|ass", "istant>", "<|im_end|>\n"]
        with patch.object(pipeline.llm, "stream_summarization", return_value=chunks):
            events = self.stream(prompt="Show me the latest Jira tasks in project KAN.")
        self.assertEqual(events[0]["phase"], "bert")
        expected = "An internal </|assistant> example."
        self.assertEqual(events[-1]["message"]["content"], expected)
        self.assertEqual(self.messages[-1]["content"], expected)
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "delta"), expected)

    def test_workspace_requires_authentication(self):
        main.app.dependency_overrides.clear()
        self.enterContext(patch.object(auth, "_dsn", "configured-no-cookie"))
        for path in ["chats", "chats/1/messages", "overview"]:
            self.assertEqual(self.client.get("/api/" + path).status_code, 401)
        self.assertEqual(self.client.post("/api/chats/1/ask", json={"prompt": "Hello"}).status_code, 401)
        self.assertFalse(self.api_calls or self.messages)

    def test_disconnected_owner_has_no_provider_access_even_with_legacy_settings(self):
        self.connected = False
        with patch.dict(os.environ, GITHUB_OWNER="legacy", JIRA_PROJECT_KEY="OLD", GCAL_CALENDAR_ID="primary"):
            self.assertEqual(self.client.get("/api/overview").status_code, 403)
            for shortcut in ("github", "jira", "calendar"):
                result = self.client.post(
                    "/api/chats/1/ask", json={"prompt": "Show results", "shortcut": shortcut}
                )
                self.assertEqual(result.status_code, 403)
            self.assertEqual(self.stream(prompt="Private meeting notes")[-1]["type"], "done")
        self.assertFalse(self.api_calls)

    def test_missing_mount_does_not_break_health_or_send_provider_requests(self):
        with patch("services.http._tls_files_present", return_value=False):
            self.assertEqual(self.client.get("/_stcore/health").text, "ok")
            self.assertEqual(self.client.get("/api/chats").status_code, 502)
            self.assertEqual(self.client.post("/api/chats/1/ask", json={"prompt": "Hi"}).status_code, 502)
            self.assertEqual(self.client.get("/api/overview").json(),
                             {"github": None, "jira": None, "calendar": None})
        self.assertFalse(self.api_calls)

    def test_member_has_scoped_history_and_local_summaries_only(self):
        self.connected = False
        self.user = self.user.model_copy(update={"id": "77895253-ecc2-4c36-9cf7-18e56b6b9956", "is_owner": False})
        self.assertEqual(self.client.get("/api/overview").status_code, 403)
        forged = {"X-Workspace-Owner": auth.OWNER_ID}
        self.assertEqual(self.client.get("/api/chats", headers=forged).status_code, 200)
        for route, payload in (
            ("chats/1/ask", {"prompt":"meetings", "shortcut":"calendar"}),
            ("chats/1/confirm", {"approve":True, "token":"copied"}),
            ("training/bert", {"prompt":"a", "label":"test"}),
            ("training/mapper", {}),
        ):
            self.assertEqual(self.client.post("/api/"+route, json=payload, headers=forged).status_code, 403)
        answer = self.stream(prompt="Release review notes")
        self.assertEqual(answer[-1]["type"], "done")
        self.assertFalse(self.api_calls or self.training)
        self.assertEqual([m["role"] for m in self.messages], ["user", "assistant"])

    def test_unscoped_history_server_cannot_supply_data_or_receive_writes(self):
        with patch("requests.sessions.Session.request", return_value=response([])) as transport:
            self.assertEqual(self.client.get("/api/chats").status_code, 502)
            self.assertEqual(self.client.post("/api/chats", json={"name":"Test"}).status_code, 502)
            self.assertTrue(all(c.kwargs["method"].lower() == "get" for c in transport.call_args_list))
