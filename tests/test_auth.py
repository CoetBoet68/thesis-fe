"""Private sign-in tests. No external Google requests or existing databases."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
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

app = FastAPI()
app.include_router(auth.router)
CLIENT = "synthetic-client.apps.googleusercontent.com"
OWNER = "workspace-test-owner@gmail.com"
MEMBER = "member@example.test"
PASSWORD = "a local test passphrase"
NEW_ACCOUNT = {"name": "Member", "email": MEMBER, "password": PASSWORD}
CLAIMS = {
    "iss": "https://accounts.google.com",
    "aud": CLIENT,
    "email": OWNER,
    "email_verified": True,
    "sub": "synthetic-subject",
}


class IdentityTests(unittest.TestCase):
    def test_google_checks_client_subject_verified_email_and_domain(self):
        with (
            patch.object(auth, "_google_client", CLIENT),
            patch.object(auth.id_token, "verify_oauth2_token", return_value=CLAIMS) as verify,
        ):
            self.assertEqual(auth._google_identity("credential"), (OWNER, CLAIMS["sub"]))
            self.assertEqual(verify.call_args.kwargs["audience"], CLIENT)
            verify.return_value = {**CLAIMS, "email": MEMBER, "hd": "example.test"}
            self.assertEqual(auth._google_identity("credential")[0], MEMBER)
            for invalid in (
                {"email_verified": False},
                {"email_verified": "true"},
                {"sub": ""},
                {"sub": " "},
                {"sub": None},
                {"iss": "invalid"},
                {"aud": "other-client"},
                {"azp": "other-client"},
                {"email": MEMBER},
                {"email": MEMBER, "hd": "other.test"},
            ):
                with self.subTest(invalid=invalid):
                    verify.return_value = {**CLAIMS, **invalid}
                    with self.assertRaises(HTTPException) as failure:
                        auth._google_identity("credential")
                    self.assertEqual(failure.exception.status_code, 401)
            verify.side_effect = ValueError("private verification data")
            with self.assertRaises(HTTPException) as failure:
                auth._google_identity("credential")
            self.assertNotIn("private", failure.exception.detail)

    def test_missing_configuration_fails_closed(self):
        with (
            patch.object(auth, "_dsn", None),
            patch.object(auth, "_google_client", None),
            patch.object(auth.id_token, "verify_oauth2_token") as verify,
        ):
            with self.assertRaises(HTTPException):
                auth._google_identity("credential")
            verify.assert_not_called()
            with TestClient(app, base_url="https://localhost") as client:
                self.assertEqual(client.get("/api/auth/me").status_code, 503)
                result = client.post("/api/auth/login", json={"email": OWNER, "password": PASSWORD})
                self.assertEqual(result.status_code, 503)
                self.assertNotIn("set-cookie", result.headers)


def postgres_bin():
    command = shutil.which("initdb")
    paths = ([Path(command).parent] if command else []) + sorted(Path("/usr/lib/postgresql").glob("*/bin"))
    return next((p for p in paths if (p / "pg_ctl").is_file() and (p / "postgres").is_file()), None)


PG = postgres_bin()


@unittest.skipUnless(
    PG and hasattr(os, "getuid") and os.getuid() != 0, "needs local PostgreSQL binaries and non-root user"
)
class AccountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Private socket only. Deliberately never accept a developer's real database URL.
        folder = cls.enterClassContext(tempfile.TemporaryDirectory(prefix="workspace-pg-", dir="/tmp"))
        data = str(Path(folder) / "data")
        env = {"PATH": os.environ.get("PATH", ""), "LC_ALL": "C"}
        cls.enterClassContext(patch.dict(os.environ, env, clear=True))
        subprocess.run(
            [
                PG / "initdb",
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
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        ctl = [PG / "pg_ctl", "-D", data, "-w", "-s"]
        subprocess.run(
            ctl + ["-l", str(Path(folder) / "pg.log"), "-o", f"-k {folder} -h ''", "start"],
            env=env,
            check=True,
        )
        cls.addClassCleanup(subprocess.run, ctl + ["-m", "fast", "stop"], env=env, check=True)
        cls.pg = {"host": folder, "port": "5432", "user": "workspace_test", "connect_timeout": "3"}

    def setUp(self):
        self.fresh_database()
        # Keep test-only hashing cheap without changing production Argon2 settings.
        hasher = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
        self.enterContext(
            patch.multiple(auth, _dsn=None, _google_client=None, _dummy_hash=None, _hasher=hasher)
        )
        self.enterContext(
            patch.dict(
                os.environ,
                clear=True,
                AUTH_DATABASE_URL=self.dsn,
                AUTH_OWNER_EMAIL=OWNER,
                AUTH_OWNER_NAME="Test Owner",
                AUTH_OWNER_PASSWORD_HASH=hasher.hash(PASSWORD),
                GOOGLE_CLIENT_ID=CLIENT,
            )
        )
        self.verify = self.enterContext(
            patch.object(auth.id_token, "verify_oauth2_token", return_value=CLAIMS)
        )
        auth.init_auth()
        self.browser = self.new_browser()

    def fresh_database(self):
        database = "workspace_test_" + uuid4().hex
        with psycopg.connect(**self.pg, dbname="postgres", autocommit=True) as conn:
            conn.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(database)))
        self.dsn = make_conninfo(**self.pg, dbname=database)

    def new_browser(self):
        return self.enterContext(TestClient(app, base_url="https://localhost"))

    def login(self, browser=None, email=OWNER, password=PASSWORD):
        return (browser or self.browser).post(
            "/api/auth/login", json={"email": email, "password": password}
        )

    def create_member(self):
        with patch.dict(os.environ, AUTH_DEV_OWNER_PROVISIONING="1"):
            return self.browser.post("/api/auth/accounts", json=NEW_ACCOUNT)

    def test_auth_inherits_database_tls_policy_from_libpq_environment(self):
        # A local socket checks the effective options without connecting to a deployed database.
        with patch.dict(os.environ, PGSSLMODE="verify-full", PGSSLROOTCERT="/test/ca.crt"):
            auth.init_auth()
            with auth._database() as conn:
                tls = {opt.keyword: opt.val for opt in conn.pgconn.info
                       if opt.keyword in {b"sslmode", b"sslrootcert"}}
        self.assertEqual(tls, {b"sslmode": b"verify-full", b"sslrootcert": b"/test/ca.crt"})

    def test_login_rotates_host_only_cookie_and_revocation_survives_restart(self):
        self.assertEqual(
            self.browser.get("/api/auth/me").json(),
            {"user": None, "google_client_id": CLIENT, "registration_enabled": False},
        )
        denied = self.login(password="incorrect")
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.json(), self.login(email=MEMBER).json())
        result = self.login(email=OWNER.upper())
        self.assertEqual(result.status_code, 200)
        self.assertEqual(
            result.json()["user"],
            {
                "id": auth.OWNER_ID,
                "email": OWNER,
                "name": "Test Owner",
                "is_owner": True,
                "has_password": True,
            },
        )
        cookie = result.headers["set-cookie"].lower()
        for part in ("__host-", "secure", "httponly", "samesite=strict", "path=/", "max-age="):
            self.assertIn(part, cookie)
        self.assertNotIn("domain=", cookie)
        first = self.browser.cookies[auth.COOKIE]
        self.assertNotIn(first, result.text)
        with psycopg.connect(self.dsn) as conn:
            stored = conn.execute("SELECT digest FROM auth_sessions").fetchone()[0]
            self.assertEqual(stored, hashlib.sha256(first.encode()).digest())
        auth.init_auth()
        self.assertEqual(self.browser.get("/api/auth/me").json(), result.json())
        self.login()
        self.assertNotEqual(first, self.browser.cookies[auth.COOKIE])
        replay = self.new_browser()
        replay.cookies.set(auth.COOKIE, first)
        self.assertIsNone(replay.get("/api/auth/me").json()["user"])
        replay.cookies.set(auth.COOKIE, self.browser.cookies[auth.COOKIE])
        self.assertEqual(self.browser.post("/api/auth/logout", json={}).status_code, 200)
        self.assertIsNone(replay.get("/api/auth/me").json()["user"])

    def test_expired_sessions_and_private_account_creation(self):
        self.assertEqual(self.create_member().status_code, 401)
        self.login()
        member = self.create_member().json()["user"]
        self.assertFalse(member["is_owner"])
        self.assertNotEqual(member["id"], auth.OWNER_ID)
        self.assertEqual(self.create_member().status_code, 409)
        self.assertTrue(self.browser.get("/api/auth/me").json()["user"]["is_owner"])
        self.assertEqual(self.login(email=MEMBER).json()["user"], member)
        self.assertEqual(self.create_member().status_code, 403)
        with psycopg.connect(self.dsn) as conn:
            conn.execute("UPDATE auth_sessions SET expires_at = now() - interval '1 minute'")
        self.assertIsNone(self.browser.get("/api/auth/me").json()["user"])

    def test_registration_and_developer_provisioning_are_disabled_by_default(self):
        self.assertEqual(self.browser.post("/api/auth/register", json=NEW_ACCOUNT).status_code, 404)
        self.login()
        self.assertEqual(self.browser.post("/api/auth/accounts", json=NEW_ACCOUNT).status_code, 404)
        with patch.dict(os.environ, AUTH_DEV_OWNER_PROVISIONING="1"):
            result = self.browser.post(
                "/api/auth/accounts", headers={"Host": "it-assistant.dev"}, json=NEW_ACCOUNT
            )
            self.assertEqual(result.status_code, 404)
        self.assertEqual(self.login(self.new_browser(), email=MEMBER).status_code, 401)

    def test_registration_requires_explicit_flag_and_an_exact_allowlist(self):
        for flag, allowlist in (
            ("", MEMBER),
            ("true", MEMBER),
            ("1", ""),
            ("1", OWNER),
            ("1", "*"),
            ("1", MEMBER + ",*@example.test"),
        ):
            with (
                self.subTest(flag=flag, allowlist=allowlist),
                patch.dict(
                    os.environ, AUTH_REGISTRATION_ENABLED=flag, AUTH_REGISTRATION_EMAIL_ALLOWLIST=allowlist
                ),
            ):
                self.assertFalse(self.browser.get("/api/auth/me").json()["registration_enabled"])
                self.assertEqual(self.browser.post("/api/auth/register", json=NEW_ACCOUNT).status_code, 404)

    def test_registration_creates_a_local_member_session_without_google_linking(self):
        os.environ.update(
            AUTH_REGISTRATION_ENABLED="1",
            AUTH_REGISTRATION_EMAIL_ALLOWLIST=f"{OWNER}, {MEMBER.upper()}, next@example.test",
        )
        self.assertTrue(self.browser.get("/api/auth/me").json()["registration_enabled"])
        for address in (OWNER, "other@example.test", "member+alias@example.test"):
            result = self.browser.post("/api/auth/register", json={**NEW_ACCOUNT, "email": address})
            self.assertEqual(result.status_code, 403)
            self.assertNotIn("set-cookie", result.headers)
        result = self.browser.post("/api/auth/register", json=NEW_ACCOUNT)
        self.assertEqual(result.status_code, 200)
        self.assertFalse(result.json()["registration_enabled"])
        self.assertIn(auth.COOKIE, self.browser.cookies)
        self.assertEqual(self.browser.get("/api/auth/me").json(), result.json())
        user = result.json()["user"]
        self.assertFalse(user["is_owner"])
        self.assertTrue(user["has_password"])
        self.assertEqual(user["email"], MEMBER)
        self.assertNotEqual(user["id"], auth.OWNER_ID)
        blocked = self.browser.post(
            "/api/auth/register", json={**NEW_ACCOUNT, "email": "next@example.test"}
        )
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(self.browser.get("/api/auth/me").json()["user"], user)
        self.browser.post("/api/auth/logout", json={})
        duplicate = self.browser.post(
            "/api/auth/register", json={**NEW_ACCOUNT, "password": "another passphrase"}
        )
        self.assertEqual(duplicate.status_code, 403)
        self.assertIsNone(self.browser.get("/api/auth/me").json()["user"])
        auth.init_auth()
        self.verify.return_value = {**CLAIMS, "email": MEMBER, "hd": "example.test", "sub": "new-identity"}
        google = self.browser.post("/api/auth/google", json={"credential": "synthetic"})
        self.assertEqual(google.status_code, 403)
        self.assertEqual(self.login(email=MEMBER).json()["user"], user)

    def test_password_change_revokes_every_old_session_and_bootstrap_never_reverts_it(self):
        other = self.new_browser()
        self.login()
        self.login(other)
        old = self.browser.cookies[auth.COOKIE]
        change = {"new_password": "updated local test passphrase"}
        for wrong in ({}, {"current_password": "wrong"}):
            result = self.browser.post("/api/auth/password", json={**change, **wrong})
            self.assertEqual(result.status_code, 403)
        result = self.browser.post("/api/auth/password", json={**change, "current_password": PASSWORD})
        self.assertEqual(result.status_code, 200)
        self.assertNotEqual(old, self.browser.cookies[auth.COOKIE])
        self.assertIsNone(other.get("/api/auth/me").json()["user"])
        auth.init_auth()
        self.assertEqual(self.login(other).status_code, 401)
        self.assertEqual(self.login(other, password=change["new_password"]).status_code, 200)

    def test_google_never_creates_accounts_or_rebinds_identities(self):
        def google(**claims):
            self.verify.return_value = {**CLAIMS, **claims}
            return self.browser.post("/api/auth/google", json={"credential": "synthetic"})

        self.assertEqual(google(email=MEMBER, hd="example.test").status_code, 403)
        self.assertEqual(google().json()["user"]["id"], auth.OWNER_ID)
        self.assertEqual(self.create_member().status_code, 200)
        self.browser.post("/api/auth/logout", json={})
        self.assertEqual(google(sub="someone-else").status_code, 403)
        self.assertEqual(google(email=MEMBER, hd="example.test").status_code, 403)
        self.assertIsNone(self.browser.get("/api/auth/me").json()["user"])
        self.assertFalse(google(email=MEMBER, hd="example.test", sub="unique").json()["user"]["is_owner"])

    def test_google_only_owner_can_set_first_password(self):
        self.fresh_database()
        os.environ["AUTH_DATABASE_URL"] = self.dsn
        del os.environ["AUTH_OWNER_PASSWORD_HASH"]
        auth.init_auth()
        self.assertEqual(self.login().status_code, 401)
        signed_in = self.browser.post("/api/auth/google", json={"credential": "synthetic"})
        self.assertFalse(signed_in.json()["user"]["has_password"])
        change = self.browser.post(
            "/api/auth/password", json={"current_password": "", "new_password": PASSWORD}
        )
        self.assertTrue(change.json()["user"]["has_password"])
        self.assertEqual(self.login(self.new_browser()).status_code, 200)

    def test_owner_identity_is_not_reassigned_by_configuration(self):
        os.environ["AUTH_OWNER_EMAIL"] = MEMBER
        with self.assertRaises(RuntimeError):
            auth.init_auth()
        self.assertEqual(self.login().status_code, 503)

    def test_throttle_persists_across_restarts(self):
        for _ in range(8):
            self.assertEqual(self.login(password="wrong").status_code, 401)
        auth.init_auth()
        self.assertEqual(self.login().status_code, 429)
        with psycopg.connect(self.dsn) as conn:
            conn.execute("UPDATE auth_attempts SET expires_at = now() - interval '1 minute'")
        self.assertEqual(self.login().status_code, 200)
