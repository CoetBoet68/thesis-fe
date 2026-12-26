"""OAuth callback, credential storage, and selection tests. No real providers."""

import base64
import hashlib
import os
import secrets
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg
from argon2 import PasswordHasher
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import auth
import connections
import connections_store as store
import providers
import test_auth

app = FastAPI()
app.include_router(auth.router)
app.include_router(connections.router)
ORIGIN = "https://localhost"
BASE = "/api/connections"
KEY = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
TOKEN = {
    "access_token": "private-access",
    "refresh_token": "private-refresh",
    "subject": "provider-identity",
    "label": "Personal",
    "expires_at": 1000,
}
TARGET = {"id": "installation:7:tester", "label": "tester · All repositories", "private": "provider-only",
          "owner": "tester", "installation_id": "7"}


class CallbackTests(unittest.TestCase):
    def test_only_a_configured_github_app_can_offer_an_install_link(self):
        with (
            patch.object(connections, "_configured", return_value=True),
            patch.dict(os.environ, GITHUB_APP_SLUG="meeting-workspace-42"),
        ):
            expected = "https://github.com/apps/meeting-workspace-42/installations/new"
            self.assertEqual(connections._provider_info("github", [])["install_url"], expected)
            self.assertNotIn("install_url", connections._provider_info("jira", []))
            for value in ("", "Workspace", "x/y", "x?redirect=example", "workspace\n"):
                os.environ["GITHUB_APP_SLUG"] = value
                self.assertNotIn("install_url", connections._provider_info("github", []))
        with (
            patch.object(connections, "_configured", return_value=False),
            patch.dict(os.environ, GITHUB_APP_SLUG="meeting-workspace"),
        ):
            self.assertNotIn("install_url", connections._provider_info("github", []))

    def test_strict_cookie_landing_page_needs_no_cookie_and_does_not_reflect_codes(self):
        with TestClient(app, base_url=ORIGIN) as browser:
            page = browser.get("/oauth/callback/github?state=sentinel-state&code=sentinel-code")
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.headers["referrer-policy"], "no-referrer")
            self.assertEqual(page.headers["cache-control"], "no-store")
            self.assertIn("script-src 'nonce-", page.headers["content-security-policy"])
            self.assertNotIn("sentinel-", page.text)
            self.assertLess(page.text.index("history.replaceState"), page.text.index("fetch("))
            self.assertIn("/api/connections/github/finish", page.text)
            self.assertIn("/?connection=github&result=", page.text)
            self.assertEqual(browser.get(BASE).status_code, 401)

    def test_no_database_or_key_never_accepts_credentials(self):
        with patch.object(auth, "_dsn", None), patch.object(store, "_cipher", None):
            connections.init_connections()
            with self.assertRaises(HTTPException):
                store.seal(TOKEN, "credentials", "account", "github", "row")


@unittest.skipUnless(
    test_auth.PG and hasattr(os, "getuid") and os.getuid() != 0,
    "needs local PostgreSQL binaries and non-root user",
)
class ConnectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Use the same private-socket fixture as the login tests. Each test
        # gets a fresh database and the whole cluster disappears after the run.
        folder = cls.enterClassContext(tempfile.TemporaryDirectory(prefix="oauth-pg-", dir="/tmp"))
        data = str(Path(folder) / "data")
        cls.enterClassContext(
            patch.dict(os.environ, {"PATH": os.environ.get("PATH", ""), "LC_ALL": "C"}, clear=True)
        )
        subprocess.run(
            [
                test_auth.PG / "initdb",
                "-D",
                data,
                "-U",
                "workspace_test",
                "-E",
                "UTF8",
                "--no-sync",
                "--auth-local=trust",
                "--auth-host=reject",
                "--no-locale",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        ctl = [test_auth.PG / "pg_ctl", "-D", data, "-w", "-s"]
        subprocess.run(
            ctl + ["-l", str(Path(folder) / "pg.log"), "-o", f"-k {folder} -h ''", "start"], check=True
        )
        cls.addClassCleanup(subprocess.run, ctl + ["-m", "fast", "stop"], check=True)
        cls.pg = {"host": folder, "port": "5432", "user": "workspace_test", "connect_timeout": "3"}

    def setUp(self):
        database = "test_" + uuid4().hex
        with psycopg.connect(**self.pg, dbname="postgres", autocommit=True) as db:
            db.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(database)))
        self.dsn = make_conninfo(**self.pg, dbname=database)
        hasher = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
        self.enterContext(
            patch.multiple(auth, _dsn=None, _google_client=None, _dummy_hash=None, _hasher=hasher)
        )
        self.enterContext(patch.multiple(store, _cipher=None, _origin=None))
        self.enterContext(
            patch.dict(
                os.environ,
                AUTH_DATABASE_URL=self.dsn,
                AUTH_OWNER_EMAIL=test_auth.OWNER,
                AUTH_OWNER_PASSWORD_HASH=hasher.hash(test_auth.PASSWORD),
                AUTH_DEV_OWNER_PROVISIONING="1",
                CONNECTIONS_KEY=KEY,
                OAUTH_PUBLIC_ORIGIN=ORIGIN,
            )
        )
        self.now = self.enterContext(patch.object(connections, "time", return_value=100))
        self.enterContext(patch.object(providers, "configured", return_value=True))
        self.authorize = self.enterContext(
            patch.object(providers, "authorization_url", return_value="https://provider.test")
        )
        self.exchange = self.enterContext(patch.object(providers, "exchange", return_value=TOKEN))
        self.refresh = self.enterContext(patch.object(providers, "refresh"))
        self.discover = self.enterContext(patch.object(providers, "discover", return_value=[TARGET]))
        self.revoke = self.enterContext(patch.object(providers, "revoke", return_value=True))
        auth.init_auth()
        connections.init_connections()
        self.owner = self.sign_in(test_auth.OWNER)
        created = self.owner.post(
            "/api/auth/accounts",
            json={"email": test_auth.MEMBER, "password": test_auth.PASSWORD, "name": "Member"},
        )
        self.member_id = created.json()["user"]["id"]
        self.member = self.sign_in(test_auth.MEMBER)

    def sign_in(self, email):
        client = self.enterContext(TestClient(app, base_url=ORIGIN))
        result = client.post("/api/auth/login", json={"email": email, "password": test_auth.PASSWORD})
        self.assertEqual(result.status_code, 200)
        return client

    def snapshot(self, client):
        result = client.get(BASE)
        self.assertEqual(result.status_code, 200)
        self.assertNotIn("private-", result.text)
        self.assertNotIn("provider-only", result.text)
        return result.json()

    def accounts(self, client):
        return next(
            item["accounts"] for item in self.snapshot(client)["providers"] if item["provider"] == "github"
        )

    def change(self, client, path, body=None, revision=None, method="POST"):
        if revision is None:
            revision = self.snapshot(client)["revision"]
        return client.request(
            method, BASE + "/github/" + path, json=body, headers={"X-Connections-Revision": revision}
        )

    def start(self, client):
        result = self.change(client, "start", {})
        self.assertEqual(result.json(), {"url": "https://provider.test"})
        return {"state": self.authorize.call_args.args[2], "code": "private-code"}

    def link(self, client):
        result = client.post(BASE + "/github/finish", json=self.start(client))
        self.assertEqual(result.status_code, 204)
        return next(
            a["id"] for a in self.accounts(client) if a["label"] == self.exchange.return_value["label"]
        )

    def select(self, client, cid):
        result = self.change(client, cid + "/select", {"target_id": TARGET["id"]})
        self.assertEqual(result.status_code, 200)
        return result.json()["revision"]

    def test_state_is_bound_to_session_provider_and_account_and_consumed_once(self):
        grant = self.start(self.owner)
        with psycopg.connect(self.dsn) as db:
            digest, encrypted = db.execute("SELECT digest,verifier FROM oauth_states").fetchone()
            self.assertEqual(digest, hashlib.sha256(grant["state"].encode()).digest())
        finish = BASE + "/github/finish"
        for other in (self.member, self.sign_in(test_auth.OWNER)):
            self.assertEqual(other.post(finish, json=grant).status_code, 409)
        self.assertEqual(self.owner.post(BASE + "/jira/finish", json=grant).status_code, 409)
        self.exchange.assert_not_called()
        self.assertEqual(self.owner.post(finish, json=grant).status_code, 204)
        self.assertEqual(self.owner.post(finish, json=grant).status_code, 409)
        self.exchange.assert_called_once()
        provider, uri, code, verifier = self.exchange.call_args.args
        self.assertEqual(
            (provider, uri, code), ("github", ORIGIN + "/oauth/callback/github", grant["code"])
        )
        self.assertNotIn(verifier.encode(), encrypted)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        )
        self.assertEqual(self.authorize.call_args.args[3], challenge)

    def test_workspace_middleware_binds_user_and_exempts_only_the_oauth_return(self):
        with patch("dotenv.load_dotenv"):
            import main
        with TestClient(main.app, base_url=ORIGIN) as browser:
            login = browser.post(
                "/api/auth/login", json={"email": test_auth.OWNER, "password": test_auth.PASSWORD}
            )
            self.assertEqual(login.status_code, 200)
            path = BASE + "/github/start"
            headers = {"X-Connections-Revision": "initial"}
            self.assertEqual(browser.post(path, headers=headers, json={}).status_code, 401)
            headers["X-Workspace-User"] = self.member_id
            self.assertEqual(browser.post(path, headers=headers, json={}).status_code, 401)
            headers["X-Workspace-User"] = auth.OWNER_ID
            duplicate = [*headers.items(), ("X-Connections-Revision", "stale")]
            self.assertEqual(browser.post(path, headers=duplicate, json={}).status_code, 409)
            self.assertEqual(browser.post(path, headers=headers, json={}).status_code, 200)
            grant = {"state": self.authorize.call_args.args[2], "code": "private-code"}
            finish = BASE + "/github/finish"
            self.assertEqual(
                browser.post(finish, json=grant, headers={"Origin": "https://other.test"}).status_code, 403
            )
            self.exchange.assert_not_called()
            self.assertEqual(browser.post(finish, json=grant, headers={"Origin": ORIGIN}).status_code, 204)
            self.exchange.assert_called_once()

    def test_fresh_revision_is_required_after_changes_during_authorization(self):
        cid = self.link(self.owner)
        self.exchange.reset_mock()
        grant = self.start(self.owner)
        self.select(self.owner, cid)
        self.assertEqual(self.owner.post(BASE + "/github/finish", json=grant).status_code, 409)
        self.exchange.assert_not_called()

    def test_missing_encryption_key_disables_connections_for_every_account(self):
        with patch.dict(os.environ, CONNECTIONS_KEY=""):
            connections.init_connections()
        self.assertTrue(all(not item["configured"] for item in self.snapshot(self.owner)["providers"]))
        self.assertEqual(self.accounts(self.owner), [])
        self.assertEqual(self.change(self.owner, "start", {}).status_code, 503)
        self.assertEqual(self.change(self.member, "start", {}).status_code, 503)
        self.assertIsNone(connections.get_active(self.member_id, "github", "initial"))
        self.authorize.assert_not_called()

    def test_expired_superseded_failed_and_logged_out_grants_are_not_replayed(self):
        finish = BASE + "/github/finish"
        stale, expired = self.start(self.owner), self.start(self.owner)
        self.assertEqual(self.owner.post(finish, json=stale).status_code, 409)
        with psycopg.connect(self.dsn) as db:
            db.execute("UPDATE oauth_states SET expires_at = now() - interval '1 minute'")
        self.assertEqual(self.owner.post(finish, json=expired).status_code, 409)
        self.exchange.assert_not_called()
        grant = self.start(self.owner)
        self.exchange.side_effect = providers.ProviderError("Provider unavailable.")
        self.assertEqual(self.owner.post(finish, json=grant).status_code, 502)
        self.assertEqual(self.owner.post(finish, json=grant).status_code, 409)
        self.exchange.assert_called_once()
        grant = self.start(self.owner)
        self.owner.post("/api/auth/logout", json={})
        self.assertEqual(self.sign_in(test_auth.OWNER).post(finish, json=grant).status_code, 409)

    def test_legacy_repository_selection_requires_new_explicit_installation_selection(self):
        cid = self.link(self.owner)
        revision = self.select(self.owner, cid)
        legacy = {"id": "7:99:tester/old", "owner": "tester", "repo": "old", "label": "tester/old"}
        with psycopg.connect(self.dsn) as db:
            db.execute(
                "UPDATE oauth_selections SET target=%s, target_id=%s, target_label=%s WHERE connection_id=%s",
                (store.seal(legacy, "target", auth.OWNER_ID, "github", cid), legacy["id"], legacy["label"], cid),
            )
        (row,) = self.accounts(self.owner)
        self.assertFalse(row["active"])
        self.assertIsNone(row["target"])
        self.assertFalse(row["reconnect"])
        with self.assertRaises(HTTPException) as stale:
            connections.get_active(auth.OWNER_ID, "github", revision)
        self.assertEqual(stale.exception.status_code, 409)
        self.assertEqual(self.change(self.owner, cid + "/select", {"target_id": legacy["id"]}).status_code, 422)
        revision = self.select(self.owner, cid)
        self.assertTrue(self.accounts(self.owner)[0]["active"])
        self.assertEqual(connections.get_active(auth.OWNER_ID, "github", revision)["target"], TARGET)

    def test_owner_selection_and_unlink_never_silently_restore_legacy(self):
        self.assertEqual(self.snapshot(self.owner)["revision"], "initial")
        self.assertEqual(self.accounts(self.owner), [])
        self.assertEqual(self.accounts(self.member), [])
        cid = self.link(self.owner)
        (personal,) = self.accounts(self.owner)
        self.assertFalse(personal["active"])
        self.assertEqual(personal["id"], cid)
        self.assertEqual(self.change(self.member, cid + "/targets").status_code, 404)
        self.assertEqual(self.change(self.member, cid, method="DELETE").status_code, 404)
        for user in (self.owner, self.member):
            self.assertEqual(self.change(user, "workspace/select", {"target_id": None}).status_code, 422)
            self.assertEqual(self.change(user, "workspace/select", {"target_id": TARGET["id"]}).status_code, 404)
        self.assertEqual(self.change(self.owner, "workspace/targets").status_code, 404)
        self.assertEqual(self.change(self.owner, "workspace", method="DELETE").status_code, 404)
        targets = self.change(self.owner, cid + "/targets").json()
        self.assertEqual(targets, {"targets": [{"id": TARGET["id"], "label": TARGET["label"]}]})
        self.assertEqual(self.change(self.owner, cid + "/select", {"target_id": "forged"}).status_code, 422)
        revision = self.select(self.owner, cid)
        self.assertEqual(
            connections.get_active(auth.OWNER_ID, "github", revision),
            {"credentials": TOKEN, "target": TARGET},
        )
        with psycopg.connect(self.dsn) as db:
            secret = db.execute("SELECT credentials FROM oauth_connections").fetchone()[0]
            target = db.execute("SELECT target FROM oauth_selections").fetchone()[0]
            self.assertNotIn(b"private-", secret)
            self.assertNotIn(b"provider-only", target)
        self.revoke.side_effect = providers.ProviderError("Revocation unavailable.")
        self.assertEqual(self.change(self.owner, cid, method="DELETE").status_code, 204)
        self.revoke.assert_called_once_with("github", TOKEN)
        self.assertFalse(any(item["active"] for item in self.accounts(self.owner)))
        with self.assertRaises(HTTPException) as stale:
            connections.get_active(auth.OWNER_ID, "github", revision)
        self.assertEqual(stale.exception.status_code, 409)
        self.assertEqual(self.accounts(self.owner), [])
        current = self.snapshot(self.owner)["revision"]
        self.assertIsNone(connections.get_active(auth.OWNER_ID, "github", current))

    def test_multiple_connections_and_stale_mutations(self):
        first = self.link(self.member)
        stale = self.snapshot(self.member)["revision"]
        self.exchange.return_value = {**TOKEN, "subject": "another", "label": "Work"}
        second = self.link(self.member)
        self.assertNotEqual(first, second)
        self.assertEqual(self.change(self.member, first, revision=stale, method="DELETE").status_code, 409)
        self.assertEqual(self.member.post(BASE + "/github/start", json={}).status_code, 409)
        self.select(self.member, first)
        self.select(self.member, second)
        self.assertEqual([a["id"] for a in self.accounts(self.member) if a["active"]], [second])
        self.assertEqual(self.link(self.member), second)
        self.assertFalse(any(a["active"] for a in self.accounts(self.member)))
        with psycopg.connect(self.dsn) as db:
            db.execute(
                "UPDATE oauth_connections SET credentials=(SELECT credentials FROM oauth_connections WHERE id=%s) WHERE id=%s",
                (first, second),
            )
        self.assertEqual(self.change(self.member, second + "/targets").status_code, 503)

    def test_refresh_is_serialized_and_new_refresh_token_is_persisted(self):
        revision = self.select(self.member, self.link(self.member))
        self.now.return_value = 980
        rotated = {**TOKEN, "refresh_token": "private-rotated", "expires_at": 2000}
        self.refresh.return_value = rotated
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [
                pool.submit(connections.get_active, self.member_id, "github", revision) for _ in range(2)
            ]
            for job in jobs:
                self.assertEqual(job.result()["credentials"], rotated)
        self.refresh.assert_called_once_with("github", TOKEN)
        self.now.return_value = 1999
        self.refresh.side_effect = providers.ReconnectRequired("Reconnect required.")
        with self.assertRaises(HTTPException):
            connections.get_active(self.member_id, "github", revision)
        self.refresh.assert_called_with("github", rotated)
        self.assertTrue(self.accounts(self.member)[0]["reconnect"])
        self.assertNotEqual(self.snapshot(self.member)["revision"], revision)

    def test_api_unauthorized_cannot_mark_a_subsequent_selection(self):
        connections.mark_reconnect(auth.OWNER_ID, "github", "initial")
        self.assertEqual(self.snapshot(self.owner)["revision"], "initial")
        cid = self.link(self.owner)
        old = self.select(self.owner, cid)
        current = self.select(self.owner, cid)
        with self.assertRaises(HTTPException) as stale:
            connections.mark_reconnect(auth.OWNER_ID, "github", old)
        self.assertEqual(stale.exception.status_code, 409)
        self.assertFalse(any(a["reconnect"] for a in self.accounts(self.owner)))
        connections.mark_reconnect(auth.OWNER_ID, "github", current)
        (personal,) = self.accounts(self.owner)
        self.assertTrue(personal["reconnect"])
