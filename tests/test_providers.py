"""OAuth provider contract tests with synthetic responses at the HTTP boundary."""

import copy
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import providers

ENV = {"github": "GITHUB_OAUTH", "jira": "JIRA_OAUTH", "calendar": "GOOGLE"}
AUTH = {
    "github": "https://github.com/login/oauth/authorize",
    "jira": "https://auth.atlassian.com/authorize",
    "calendar": "https://accounts.google.com/o/oauth2/v2/auth",
}
TOKEN = {
    "github": "https://github.com/login/oauth/access_token",
    "jira": "https://auth.atlassian.com/oauth/token",
    "calendar": "https://oauth2.googleapis.com/token",
}
CALENDAR = "https://www.googleapis.com/calendar/v3/users/me/calendarList"
CALENDAR_SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
]
JIRA_SCOPES = ["read:jira-work", "write:jira-work", "read:jira-user"]
SITE = {
    "id": "41b24473-e443-4840-9d32-5770a3f23962",
    "url": "https://example.atlassian.net",
    "scopes": JIRA_SCOPES,
}
API = "https://api.atlassian.com/ex/jira/" + SITE["id"] + "/rest/api/3"
SITES = "https://api.atlassian.com/oauth/token/accessible-resources"
REDIRECT = "https://workspace.test/oauth/callback/"
GRANT = {
    "access_token": "private-access",
    "refresh_token": "private-refresh",
    "expires_in": 3600,
    "scope": " ".join(CALENDAR_SCOPES),
}
OLD = {
    "access_token": "private-old",
    "refresh_token": "private-old-refresh",
    "subject": "identity",
    "label": "Personal",
    "expires_at": 100,
}


def reply(data, status=200):
    response = unittest.mock.Mock(status_code=status)
    if isinstance(data, Exception):
        response.json.side_effect = data
    else:
        response.json.return_value = data
    return response


class ProviderTests(unittest.TestCase):
    def setUp(self):
        env = {}
        for provider, prefix in ENV.items():
            env[prefix + "_CLIENT_ID"] = provider + "-id"
            env[prefix + "_CLIENT_SECRET"] = "private-" + provider
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(patch.object(providers.time, "time", return_value=1000))
        self.pending = []
        self.calls = []

        def send(session, method, url, **kwargs):
            self.assertFalse(session.trust_env)
            self.assertFalse(kwargs["allow_redirects"])
            self.assertTrue(kwargs["timeout"])
            self.assertNotIn("private-", url)
            self.calls.append((method, url, copy.deepcopy(kwargs)))
            self.assertTrue(self.pending, f"Unexpected request to {url}")
            result = self.pending.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        self.enterContext(patch.object(requests.Session, "request", autospec=True, side_effect=send))

    def tearDown(self):
        self.assertFalse(self.pending, "Expected HTTP calls did not occur")

    def exchange(self, name):
        return providers.exchange(name, REDIRECT + name, "private-code", "private-verifier")

    def test_normalizes_jira_site_root_without_accepting_untrusted_paths(self):
        self.pending.append(reply([{**SITE, "url": SITE["url"] + "/"},
                                   {**SITE, "url": SITE["url"] + "/subpath"}]))
        sites = list(providers._sites("private-access"))
        self.assertEqual(sites, [(SITE["id"], SITE["url"])])

    def test_diagnostics_never_log_credentials_or_raw_provider_errors(self):
        self.pending.append(reply({"error": "private-response", "description": "private-description"}, 400))
        with self.assertLogs("uvicorn.error", level="WARNING") as captured, self.assertRaises(providers.ProviderError):
            self.exchange("jira")
        self.assertIn("OAuth token status=400 reason=rejected", str(captured.output))
        self.assertNotIn("private-", str(captured.output))

    def test_authorization_urls_include_state_scopes_and_supported_pkce(self):
        for name, prefix in ENV.items():
            with self.subTest(provider=name):
                self.assertTrue(providers.configured(name))
                url = providers.authorization_url(name, REDIRECT + name, "random-state", "challenge")
                self.assertEqual(url.split("?")[0], AUTH[name])
                self.assertNotIn("private-", url)
                query = parse_qs(urlsplit(url).query)
                self.assertEqual(query["client_id"], [name + "-id"])
                self.assertEqual(query["redirect_uri"], [REDIRECT + name])
                self.assertEqual(query["response_type"], ["code"])
                self.assertEqual(query["state"], ["random-state"])
                scopes = set(query["scope"][0].split())
                if name != "jira":
                    self.assertEqual(query["code_challenge"], ["challenge"])
                    self.assertEqual(query["code_challenge_method"], ["S256"])
                if name == "github":
                    self.assertEqual(scopes, {"offline_access"})
                elif name == "jira":
                    self.assertEqual(query["audience"], ["api.atlassian.com"])
                    self.assertEqual(scopes, {*JIRA_SCOPES, "offline_access"})
                else:
                    self.assertEqual(scopes, {*CALENDAR_SCOPES, "openid", "email"})
                    self.assertEqual(query["access_type"], ["offline"])
                with patch.dict(os.environ, {prefix + "_CLIENT_SECRET": ""}):
                    self.assertFalse(providers.configured(name))
                    with self.assertRaises(providers.ProviderError):
                        providers.authorization_url(name, REDIRECT + name, "state", "challenge")

    def test_exchange_uses_fixed_hosts_and_separates_token_and_identity_requests(self):
        cases = {
            "github": ({"id": 42, "login": "tester"}, "https://api.github.com/user", "42", "@tester"),
            "jira": ({"accountId": "user-1", "displayName": "Test"}, API + "/myself", "user-1", "Test"),
            "calendar": (
                {"email_verified": True, "sub": "123", "email": "test@example.test"},
                "https://openidconnect.googleapis.com/v1/userinfo",
                "123",
                "test@example.test",
            ),
        }
        for name, (profile, endpoint, subject, label) in cases.items():
            with self.subTest(provider=name):
                self.calls.clear()
                self.pending.append(reply(GRANT))
                if name == "jira":
                    self.pending.append(reply([SITE]))
                self.pending.append(reply(profile))
                data = self.exchange(name)
                self.assertEqual(
                    data,
                    {
                        "subject": subject,
                        "label": label,
                        "access_token": "private-access",
                        "expires_at": 4600,
                        "refresh_token": "private-refresh",
                    },
                )
                method, url, params = self.calls[0]
                self.assertEqual((method, url), ("POST", TOKEN[name]))
                self.assertNotIn("Authorization", params["headers"])
                body = params["json" if name == "jira" else "data"]
                fields = {
                    "client_id": name + "-id",
                    "client_secret": "private-" + name,
                    "grant_type": "authorization_code",
                    "code": "private-code",
                    "redirect_uri": REDIRECT + name,
                }
                if name != "jira":
                    fields["code_verifier"] = "private-verifier"
                self.assertEqual(body, fields)
                self.assertEqual(self.calls[-1][:2], ("GET", endpoint))
                for _, _, options in self.calls[1:]:
                    self.assertEqual(options["headers"]["Authorization"], "Bearer private-access")
                    self.assertNotIn("client_secret", str(options))

    def test_refresh_rotates_credentials_and_preserves_omitted_google_refresh_token(self):
        for name in ENV:
            with self.subTest(provider=name):
                self.pending.append(reply(GRANT))
                refreshed = providers.refresh(name, OLD)
                self.assertEqual(refreshed["subject"], OLD["subject"])
                self.assertEqual(refreshed["expires_at"], 4600)
                self.assertEqual(refreshed["refresh_token"], GRANT["refresh_token"])
                self.assertEqual(OLD["refresh_token"], "private-old-refresh")
                method, url, params = self.calls[-1]
                self.assertEqual((method, url), ("POST", TOKEN[name]))
                body = params["json" if name == "jira" else "data"]
                self.assertEqual(body["grant_type"], "refresh_token")
                self.assertEqual(body["refresh_token"], OLD["refresh_token"])
                self.assertNotIn("code", body)
                self.pending.append(reply({**GRANT, "refresh_token": None}))
                if name == "calendar":
                    self.assertEqual(providers.refresh(name, OLD)["refresh_token"], OLD["refresh_token"])
                else:
                    with self.assertRaises(providers.ProviderError):
                        providers.refresh(name, OLD)
                with self.assertRaises(providers.ReconnectRequired):
                    providers.refresh(name, {})

    def test_incomplete_or_unverified_grants_fail_before_linking(self):
        for invalid in (
            [],
            "private-raw",
            {},
            {**GRANT, "access_token": "private-\r\nheader"},
            {**GRANT, "refresh_token": ""},
            {**GRANT, "scope": CALENDAR_SCOPES[0]},
            *({**GRANT, "expires_in": lifetime} for lifetime in (0, -1, "bad", None, 86401, True, 2.5)),
        ):
            with self.subTest(invalid=invalid):
                self.pending.append(reply(invalid))
                with self.assertRaises(providers.ProviderError) as failure:
                    self.exchange("calendar")
                self.assertNotIn("private-", str(failure.exception))
        for name, profile in (
            ("calendar", {"email_verified": "true", "sub": "123", "email": "test@example.test"}),
            ("github", {"id": "not-a-number", "login": "tester"}),
            ("jira", [{**SITE, "scopes": JIRA_SCOPES[:1]}]),
        ):
            self.pending.extend([reply(GRANT), reply(profile)])
            with self.assertRaises(providers.ProviderError):
                self.exchange(name)

    def test_github_discovery_filters_suspended_installations_and_bad_repositories(self):
        repo = {"id": 99, "owner": {"login": "tester"}, "name": "workspace"}
        self.pending.extend(
            [
                reply(
                    {"installations": [{"id": 1, "suspended_at": "yesterday"}, {"id": "../"}, {"id": 7}]}
                ),
                reply(
                    {
                        "repositories": [
                            repo,
                            {**repo, "disabled": True},
                            {**repo, "name": ".."},
                            {**repo, "owner": {"login": "../other"}},
                            {**repo, "id": None},
                        ]
                    }
                ),
            ]
        )
        self.assertEqual(
            providers.discover("github", OLD),
            [
                {
                    "id": "7:99:tester/workspace",
                    "label": "tester/workspace",
                    "owner": "tester",
                    "repo": "workspace",
                }
            ],
        )
        self.assertEqual(
            [url for _, url, _ in self.calls],
            [
                "https://api.github.com/user/installations",
                "https://api.github.com/user/installations/7/repositories",
            ],
        )

    def test_jira_uses_only_valid_clouds_scopes_and_server_side_pagination(self):
        self.pending.extend(
            [
                reply(
                    [
                        SITE,
                        {**SITE, "id": "invalid"},
                        {**SITE, "url": "https://example.atlassian.net.evil.test"},
                        {**SITE, "scopes": JIRA_SCOPES[:1]},
                    ]
                ),
                reply(
                    {
                        "values": [{"key": "KAN", "name": "Testing"}],
                        "isLast": False,
                        "nextPage": "https://untrusted.test",
                    }
                ),
                reply({"values": [{"key": "X/../", "name": "Hidden"}], "isLast": True}),
            ]
        )
        self.assertEqual(
            providers.discover("jira", OLD),
            [
                {
                    "id": SITE["id"] + ":KAN",
                    "label": "example / KAN · Testing",
                    "site": SITE["url"],
                    "cloud_id": SITE["id"],
                    "project": "KAN",
                }
            ],
        )
        self.assertEqual(
            [url for _, url, _ in self.calls], [SITES, API + "/project/search", API + "/project/search"]
        )
        self.assertEqual(self.calls[-1][2]["params"]["startAt"], 1)

    def test_calendar_discovery_filters_invalid_ids_and_marks_read_only_calendars(self):
        self.pending.extend(
            [
                reply(
                    {
                        "items": [
                            {"id": "team@example.test", "accessRole": "reader", "summary": "Team"},
                            {"id": "deleted", "accessRole": "owner", "deleted": True},
                            {"id": "limited", "accessRole": "freeBusyReader"},
                            {"id": "../other", "accessRole": "writer"},
                        ],
                        "nextPageToken": "opaque",
                    }
                ),
                reply(
                    {
                        "items": [
                            {
                                "id": "main",
                                "summaryOverride": "Agenda",
                                "accessRole": "owner",
                                "timeZone": "UTC",
                            }
                        ]
                    }
                ),
            ]
        )
        rows = providers.discover("calendar", OLD)
        self.assertEqual([row["calendar_id"] for row in rows], ["main", "team@example.test"])
        self.assertTrue(rows[0]["writable"])
        self.assertFalse(rows[1]["writable"])
        self.assertIn("read only", rows[1]["label"])
        self.assertEqual([url for _, url, _ in self.calls], [CALENDAR, CALENDAR])
        self.assertNotIn("pageToken", self.calls[0][2]["params"])
        self.assertEqual(self.calls[1][2]["params"]["pageToken"], "opaque")

    def test_malformed_provider_data_and_failures_do_not_disclose_secrets(self):
        for result, expected in (
            (requests.Timeout("private-timeout"), providers.ProviderError),
            (reply(ValueError("private-malformed")), providers.ProviderError),
            (reply({"items": ["private-data"]}), providers.ProviderError),
            (reply({"error": "private-redirect"}, 302), providers.ProviderError),
            (reply({"error": "private-forbidden"}, 403), providers.ProviderError),
            (reply({"error": "private-limited"}, 429), providers.ProviderError),
            (reply({"error": "private-denied"}, 401), providers.ReconnectRequired),
            (
                reply({"error": "invalid_grant", "error_description": "private-expired"}, 400),
                providers.ReconnectRequired,
            ),
        ):
            with self.subTest(result=result):
                self.pending.append(result)
                with self.assertRaises(expected) as failure:
                    providers.discover("calendar", OLD)
                self.assertNotIn("private-", str(failure.exception))

    def test_revocation_uses_provider_specific_transport(self):
        self.pending.extend([reply(None, 204), reply(None, 200)])
        self.assertTrue(providers.revoke("github", OLD))
        method, url, params = self.calls[0]
        self.assertEqual((method, url), ("DELETE", "https://api.github.com/applications/github-id/token"))
        self.assertEqual(params["auth"], ("github-id", "private-github"))
        self.assertEqual(params["json"], {"access_token": OLD["access_token"]})
        self.assertTrue(providers.revoke("calendar", OLD))
        method, url, params = self.calls[1]
        self.assertEqual((method, url), ("POST", "https://oauth2.googleapis.com/revoke"))
        self.assertEqual(params["data"], {"token": OLD["refresh_token"]})
        self.assertFalse(providers.revoke("jira", OLD))
        self.assertEqual(len(self.calls), 2)
