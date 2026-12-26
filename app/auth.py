"""Private accounts and revocable browser sessions for the same-origin workspace."""

import hashlib
import os
import re
import secrets
from contextlib import contextmanager
from functools import partial
from threading import BoundedSemaphore
from uuid import uuid4

import psycopg
from argon2 import PasswordHasher, Type, extract_parameters
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from google.auth import exceptions as google_errors
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field, SecretStr

router = APIRouter(prefix="/api/auth")
OWNER_ID = "00000000-0000-0000-0000-000000000001"
COOKIE = "__Host-thesis-session"
SESSION_SECONDS = 12 * 60 * 60
_hasher = PasswordHasher()
# Bound concurrent Argon2 allocations in the 512 MiB frontend pod.
_hash_slots = BoundedSemaphore(2)
_dsn = None
_google_client = None
_dummy_hash = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS auth_accounts (
    id uuid PRIMARY KEY,
    email text NOT NULL UNIQUE CHECK (email = lower(email)),
    name text NOT NULL,
    password_hash text,
    google_subject text UNIQUE
);
-- Existing identities were explicitly provisioned by the owner. Never treat a
-- self-registered email as proof of ownership for Google identity linking.
ALTER TABLE auth_accounts ADD COLUMN IF NOT EXISTS local_only boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS auth_sessions (
    digest bytea PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES auth_accounts(id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS auth_sessions_account ON auth_sessions(account_id);
CREATE INDEX IF NOT EXISTS auth_sessions_expiry ON auth_sessions(expires_at);
CREATE TABLE IF NOT EXISTS auth_attempts (
    bucket bytea PRIMARY KEY,
    hits integer NOT NULL,
    expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS auth_attempts_expiry ON auth_attempts(expires_at);
"""


class User(BaseModel):
    id: str
    email: str
    name: str
    is_owner: bool
    has_password: bool


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Form):
    email: str = Field(min_length=3, max_length=254)
    password: SecretStr = Field(min_length=1, max_length=256)


class Account(Login):
    name: str = Field(min_length=1, max_length=100)


class Google(Form):
    credential: SecretStr = Field(min_length=1, max_length=8192)


class PasswordChange(Form):
    current_password: SecretStr | None = Field(default=None, max_length=256)
    new_password: SecretStr = Field(min_length=12, max_length=256)


def _email(value: str) -> str:
    value = value.strip()
    if (
        not value.isascii()
        or not re.fullmatch(r"[a-zA-Z0-9_+.%'-]{1,64}@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", value)
        or len(value) > 254
    ):
        raise ValueError("Invalid email")
    return value.lower()


def init_auth() -> None:
    """Bootstrap once. Restarts must never undo a password change or remap the owner."""
    global _dsn, _google_client, _dummy_hash
    _dsn = _google_client = _dummy_hash = None
    dsn = os.getenv("AUTH_DATABASE_URL")
    if not dsn:
        return  # Keep the health probe available. Authentication fails closed.
    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip() or None
    try:
        email = _email(os.getenv("AUTH_OWNER_EMAIL", ""))
        name = os.getenv("AUTH_OWNER_NAME", "").strip() or "Owner"
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            conn.execute(_SCHEMA)
            owner = conn.execute(
                "SELECT email, password_hash IS NOT NULL FROM auth_accounts WHERE id=%s", (OWNER_ID,)
            ).fetchone()
            if owner:
                if owner[0] != email or not (owner[1] or client_id):
                    raise ValueError("Owner configuration mismatch")
            else:
                password_hash = os.getenv("AUTH_OWNER_PASSWORD_HASH") or None
                if password_hash:
                    if extract_parameters(password_hash).type != Type.ID:
                        raise ValueError("Expected Argon2id")
                elif not client_id:
                    raise ValueError("Missing owner sign-in method")
                conn.execute(
                    "INSERT INTO auth_accounts (id, email, name, password_hash) VALUES (%s,%s,%s,%s)",
                    (OWNER_ID, email, name, password_hash),
                )
    except (psycopg.Error, ValueError, InvalidHashError):
        raise RuntimeError(
            "Account database setup failed. Check the database and owner configuration."
        ) from None
    _dummy_hash = _hasher.hash(secrets.token_urlsafe(32))
    _dsn, _google_client = dsn, client_id


@contextmanager
def _database():
    if not _dsn:
        raise HTTPException(503, "Workspace sign-in is not configured.")
    try:
        with psycopg.connect(_dsn, connect_timeout=5, row_factory=dict_row) as conn:
            yield conn
    except psycopg.Error:
        raise HTTPException(503, "The account service is temporarily unavailable.") from None


def _digest(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8")).digest()


def _throttle(request: Request, subject: str | None = None):
    # Use the transport peer, never caller-provided forwarded headers. Commit
    # counters separately so a rejected login cannot roll back its own attempt.
    peer = request.client.host if request.client else "unknown"
    limits = [("peer:" + peer, 60)]
    if subject:
        limits.append(("account:" + subject, 8))
    limited = False
    with _database() as conn:
        conn.execute("DELETE FROM auth_attempts WHERE expires_at <= now()")
        for key, limit in limits:
            row = conn.execute(
                """INSERT INTO auth_attempts VALUES (%s, 1, now() + interval '5 minutes')
                   ON CONFLICT (bucket) DO UPDATE SET hits = auth_attempts.hits + 1
                   RETURNING hits""",
                (_digest(key),),
            ).fetchone()
            if row["hits"] > limit:
                limited = True
                break
    if limited:
        raise HTTPException(
            429, "Too many sign-in attempts. Try again in five minutes.", headers={"Retry-After": "300"}
        )


def _public(row) -> User:
    account_id = str(row["id"])
    return User(
        id=account_id,
        email=row["email"],
        name=row["name"],
        is_owner=account_id == OWNER_ID,
        has_password=row["password_hash"] is not None,
    )


def _registration_emails() -> set[str]:
    """Local sign-up requires two explicit settings. A malformed list disables it."""
    if os.getenv("AUTH_REGISTRATION_ENABLED") != "1":
        return set()
    try:
        entries = os.getenv("AUTH_REGISTRATION_EMAIL_ALLOWLIST", "").split(",")
        return {_email(entry) for entry in entries} - {_email(os.getenv("AUTH_OWNER_EMAIL", ""))}
    except ValueError:
        return set()


def _profile(user: User | None):
    return {
        "user": user,
        "google_client_id": _google_client,
        "registration_enabled": user is None and bool(_registration_emails()),
    }


def _cookie_digest(request: Request):
    token = request.cookies.get(COOKIE, "")
    return _digest(token) if re.fullmatch(r"[a-zA-Z0-9_-]{43}", token) else None


def _current(request: Request):
    digest = _cookie_digest(request)
    if not digest:
        return None
    with _database() as conn:
        row = conn.execute(
            """SELECT a.* FROM auth_accounts AS a JOIN auth_sessions AS s ON a.id=s.account_id
               WHERE s.digest=%s AND s.expires_at > now()""",
            (digest,),
        ).fetchone()
        return _public(row) if row else None


def require_user(request: Request) -> User:
    user = _current(request)
    if user is None:
        raise HTTPException(401, "Please sign in to continue.")
    expected = request.headers.getlist("X-Workspace-User")
    if expected and expected != [user.id]:
        raise HTTPException(401, "The signed-in account changed. Reload the workspace.")
    return user


def require_owner(request: Request) -> User:
    user = require_user(request)
    if not user.is_owner:
        raise HTTPException(403, "Only the workspace owner can perform this action.")
    return user


def _start_session(conn, row, request, response):
    token = secrets.token_urlsafe(32)
    conn.execute(
        "DELETE FROM auth_sessions WHERE expires_at <= now() OR digest=%s", (_cookie_digest(request),)
    )
    conn.execute(
        """INSERT INTO auth_sessions (digest, account_id, expires_at)
           VALUES (%s, %s, now() + make_interval(secs => %s))""",
        (_digest(token), row["id"], SESSION_SECONDS),
    )
    response.set_cookie(
        COOKIE, token, max_age=SESSION_SECONDS, path="/", secure=True, httponly=True, samesite="strict"
    )
    return _profile(_public(row))


def _matches(password_hash, password):
    try:
        with _hash_slots:
            matched = _hasher.verify(password_hash or _dummy_hash, password)
        return bool(password_hash and matched)
    except (VerificationError, InvalidHashError):
        return False


def _new_hash(password: SecretStr) -> str:
    text = password.get_secret_value()
    if len(text) < 12 or not text.strip():
        raise HTTPException(422, "Use a password of 12 to 256 characters.")
    with _hash_slots:
        return _hasher.hash(text)


@router.get("/me")
def me(request: Request):
    if not _dsn:
        raise HTTPException(503, "Workspace sign-in is not configured.")
    return _profile(_current(request))


@router.post("/login")
def login(body: Login, request: Request, response: Response):
    try:
        email = _email(body.email)
    except ValueError:
        email = ""
    _throttle(request, email)
    with _database() as conn:
        row = conn.execute("SELECT * FROM auth_accounts WHERE email=%s FOR UPDATE", (email,)).fetchone()
        if not _matches(row and row["password_hash"], body.password.get_secret_value()):
            raise HTTPException(401, "Incorrect email or password.")
        return _start_session(conn, row, request, response)


@router.post("/logout")
def logout(request: Request, response: Response):
    if "X-Workspace-User" in request.headers:
        require_user(request)
    with _database() as conn:
        conn.execute("DELETE FROM auth_sessions WHERE digest=%s", (_cookie_digest(request),))
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return _profile(None)


@router.post("/password")
def change_password(
    body: PasswordChange, request: Request, response: Response, user: User = Depends(require_user)
):
    _throttle(request, user.id)
    with _database() as conn:
        row = conn.execute(
            """SELECT a.* FROM auth_accounts AS a JOIN auth_sessions AS s ON a.id=s.account_id
               WHERE a.id=%s AND s.digest=%s AND s.expires_at > now() FOR UPDATE OF a""",
            (user.id, _cookie_digest(request)),
        ).fetchone()
        if not row:
            raise HTTPException(401, "Please sign in again.")
        if row["password_hash"] and (
            not body.current_password
            or not _matches(row["password_hash"], body.current_password.get_secret_value())
        ):
            raise HTTPException(403, "Your current password is incorrect.")
        row = conn.execute(
            "UPDATE auth_accounts SET password_hash=%s WHERE id=%s RETURNING *",
            (_new_hash(body.new_password), user.id),
        ).fetchone()
        conn.execute("DELETE FROM auth_sessions WHERE account_id=%s", (user.id,))
        return _start_session(conn, row, request, response)


def _insert_account(conn, body: Account, email: str, *, local_only: bool):
    name = body.name.strip()
    if not name or "\x00" in name:
        raise HTTPException(422, "Enter a name.")
    return conn.execute(
        """INSERT INTO auth_accounts (id, email, name, password_hash, local_only)
           VALUES (%s, %s, %s, %s, %s) ON CONFLICT (email) DO NOTHING RETURNING *""",
        (uuid4(), email, name, _new_hash(body.password), local_only),
    ).fetchone()


@router.post("/register")
def register(body: Account, request: Request, response: Response):
    allowed = _registration_emails()
    if not allowed:
        raise HTTPException(404, "Registration is unavailable.")
    if _current(request):
        raise HTTPException(403, "Sign out before creating a new account.")
    _throttle(request)
    denied = "Registration is unavailable for this address."
    try:
        email = _email(body.email)
    except ValueError:
        raise HTTPException(403, denied) from None
    if email not in allowed:
        raise HTTPException(403, denied)
    with _database() as conn:
        row = _insert_account(conn, body, email, local_only=True)
        if not row:
            raise HTTPException(403, denied)
        return _start_session(conn, row, request, response)


@router.post("/accounts")
def create_account(body: Account, request: Request):
    # Keep trusted provisioning available to isolated developer fixtures only.
    if os.getenv("AUTH_DEV_OWNER_PROVISIONING") != "1" or request.url.hostname not in {
        "localhost",
        "127.0.0.1",
        "::1",
    }:
        raise HTTPException(404, "Account provisioning is unavailable.")
    owner = require_owner(request)
    _throttle(request, owner.id)
    try:
        email = _email(body.email)
    except ValueError:
        raise HTTPException(422, "Enter a valid email address.") from None
    with _database() as conn:
        row = _insert_account(conn, body, email, local_only=False)
        if not row:
            raise HTTPException(409, "That email is already in use.")
        return _profile(_public(row))


def _google_identity(credential: str) -> tuple[str, str]:
    if not _google_client:
        raise HTTPException(503, "Google sign-in is unavailable.")
    try:
        # The official verifier checks signature, issuer, expiration and audience.
        claims = id_token.verify_oauth2_token(
            credential, partial(GoogleRequest(), timeout=6), audience=_google_client
        )
        email = _email(claims["email"])
        subject = claims["sub"]
        domain = email.rpartition("@")[2]
        # An email_verified claim alone is not proof of continued control of
        # third-party mailboxes. Only bind managed Gmail/Workspace identities.
        if (
            claims.get("email_verified") is not True
            or claims.get("aud") != _google_client
            or claims.get("azp", _google_client) != _google_client
            or claims.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}
            or not isinstance(subject, str)
            or not re.fullmatch(r"[!-~]{1,255}", subject)
            or (domain != "gmail.com" and claims.get("hd") != domain)
        ):
            raise ValueError("Invalid identity")
        return email, subject
    except google_errors.TransportError:
        raise HTTPException(503, "Google sign-in is temporarily unavailable.") from None
    except (ValueError, KeyError, TypeError, AttributeError, google_errors.GoogleAuthError):
        raise HTTPException(401, "Could not verify this Google account.") from None


@router.post("/google")
def google_login(body: Google, request: Request, response: Response):
    _throttle(request)
    email, subject = _google_identity(body.credential.get_secret_value())
    with _database() as conn:
        # Bind once under a row lock. The unique constraint also prevents two
        # simultaneous sign-ins binding one Google subject to different accounts.
        row = conn.execute("SELECT * FROM auth_accounts WHERE email=%s FOR UPDATE", (email,)).fetchone()
        denied = "This Google account is not authorized for this workspace."
        if not row or row["local_only"] or row["google_subject"] not in (None, subject):
            raise HTTPException(403, denied)
        if row["google_subject"] is None:
            try:
                conn.execute("UPDATE auth_accounts SET google_subject=%s WHERE id=%s", (subject, row["id"]))
            except psycopg.errors.UniqueViolation:
                raise HTTPException(403, denied) from None
        return _start_session(conn, row, request, response)
