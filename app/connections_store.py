"""Encrypted, account-scoped connection storage in the existing auth database."""

import base64
import hashlib
import json
import os
import secrets
from contextlib import contextmanager
from urllib.parse import urlsplit
from uuid import uuid4

import auth
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException

PROVIDERS = ("github", "jira", "calendar")
_cipher = None
_origin = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS oauth_states (
    digest bytea PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES auth_accounts(id) ON DELETE CASCADE,
    session_digest bytea NOT NULL REFERENCES auth_sessions(digest) ON DELETE CASCADE,
    provider text NOT NULL,
    revision text NOT NULL,
    verifier bytea NOT NULL,
    expires_at timestamptz NOT NULL,
    UNIQUE (session_digest, provider)
);
CREATE INDEX IF NOT EXISTS oauth_state_expiry ON oauth_states(expires_at);
CREATE TABLE IF NOT EXISTS oauth_versions (
    account_id uuid PRIMARY KEY REFERENCES auth_accounts(id) ON DELETE CASCADE,
    revision uuid NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_connections (
    account_id uuid NOT NULL REFERENCES auth_accounts(id) ON DELETE CASCADE,
    provider text NOT NULL,
    id uuid NOT NULL,
    subject_digest bytea NOT NULL,
    label text NOT NULL,
    credentials bytea NOT NULL,
    reconnect boolean NOT NULL DEFAULT false,
    PRIMARY KEY (account_id, provider, id),
    UNIQUE (account_id, provider, subject_digest)
);
-- A missing selection means the owner's original project account. A present
-- selection with a null connection means explicitly disconnected, even for the owner.
CREATE TABLE IF NOT EXISTS oauth_selections (
    account_id uuid NOT NULL REFERENCES auth_accounts(id) ON DELETE CASCADE,
    provider text NOT NULL,
    connection_id uuid,
    target bytea,
    target_id text,
    target_label text,
    PRIMARY KEY (account_id, provider),
    FOREIGN KEY (account_id, provider, connection_id)
        REFERENCES oauth_connections(account_id, provider, id)
);
"""


def init_connections():
    global _cipher, _origin
    _cipher = _origin = None
    if not auth._dsn:
        return
    with auth._database() as db:
        db.execute(_SCHEMA)
    key = os.getenv("CONNECTIONS_KEY", "")
    if not key:
        return
    try:
        raw = base64.b64decode(key + "=" * (-len(key) % 4), altchars=b"-_", validate=True)
        origin = os.getenv("OAUTH_PUBLIC_ORIGIN", "https://it-assistant.dev").rstrip("/")
        parsed = urlsplit(origin)
        if (
            len(raw) != 32
            or parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.port == 0
            or origin != f"https://{parsed.netloc}"
        ):
            raise ValueError
        _cipher, _origin = AESGCM(raw), origin
    except ValueError:
        raise RuntimeError("Invalid OAuth origin or connection encryption key.") from None


def ready():
    return _cipher is not None


def redirect_uri(provider):
    if not ready():
        raise HTTPException(503, "Connection storage is not configured.")
    return f"{_origin}/oauth/callback/{provider}"


def _context(*fields):
    # Bind ciphertext to its purpose and exact tenant, provider and record.
    return json.dumps(["v1", *map(str, fields)], separators=(",", ":")).encode()


def seal(data, *context):
    if not ready():
        raise HTTPException(503, "Connection storage is not configured.")
    nonce = secrets.token_bytes(12)
    return nonce + _cipher.encrypt(nonce, json.dumps(data, allow_nan=False).encode(), _context(*context))


def open_sealed(data, *context):
    if not ready():
        raise HTTPException(503, "Connection storage is not configured.")
    try:
        return json.loads(_cipher.decrypt(data[:12], data[12:], _context(*context)))
    except (InvalidTag, ValueError, TypeError):
        raise HTTPException(503, "Unable to open the saved connection.") from None


def revision(db, uid):
    row = db.execute("SELECT revision FROM oauth_versions WHERE account_id=%s", (uid,)).fetchone()
    return str(row["revision"]) if row else "initial"


def advance(db, uid):
    db.execute(
        """INSERT INTO oauth_versions VALUES (%s, %s)
           ON CONFLICT (account_id) DO UPDATE SET revision=EXCLUDED.revision""",
        (uid, uuid4()),
    )


@contextmanager
def locked(uid, expected):
    # Serialize preference changes and refresh-token rotation across processes.
    with auth._database() as db:
        row = db.execute("SELECT id FROM auth_accounts WHERE id=%s FOR UPDATE", (uid,)).fetchone()
        if not row:
            raise HTTPException(401, "Please sign in again.")
        if revision(db, uid) != expected:
            raise HTTPException(409, "Connections changed. Refresh and retry.")
        yield db


def remember_state(uid, session, provider, expected, state, verifier):
    digest = auth._digest(state)
    encrypted = seal(verifier, "pkce", uid, provider, session.hex(), digest.hex(), expected)
    with locked(uid, expected) as db:
        db.execute("DELETE FROM oauth_states WHERE expires_at <= now()")
        db.execute(
            """INSERT INTO oauth_states
                    (digest, account_id, session_digest, provider, revision, verifier, expires_at)
               VALUES (%s, %s, %s, %s, %s, %s, now() + interval '10 minutes')
               ON CONFLICT (session_digest, provider) DO UPDATE SET
                    digest=EXCLUDED.digest, revision=EXCLUDED.revision,
                    verifier=EXCLUDED.verifier, expires_at=EXCLUDED.expires_at""",
            (digest, uid, session, provider, expected, encrypted),
        )


def consume_state(uid, session, provider, state):
    digest = auth._digest(state)
    # Commit consumption before exchange, including when provider exchange fails.
    with auth._database() as db:
        row = db.execute(
            """DELETE FROM oauth_states st USING auth_sessions s
               WHERE st.account_id=%s AND st.session_digest=%s AND st.provider=%s AND st.digest=%s
               AND s.digest=st.session_digest AND s.account_id=st.account_id
               AND st.expires_at > now() AND s.expires_at > now()
               RETURNING st.verifier, st.revision""",
            (uid, session, provider, digest),
        ).fetchone()
    if not row:
        raise HTTPException(409, "This authorization has expired or was already used.")
    expected = row["revision"]
    return expected, open_sealed(
        row["verifier"], "pkce", uid, provider, session.hex(), digest.hex(), expected
    )


def forget_selection(db, uid, provider, connection_id):
    db.execute(
        """UPDATE oauth_selections SET connection_id=NULL, target=NULL, target_id=NULL, target_label=NULL
           WHERE account_id=%s AND provider=%s AND connection_id=%s""",
        (uid, provider, connection_id),
    )


def save_connection(db, uid, provider, credentials):
    subject = hashlib.sha256(credentials["subject"].encode()).digest()
    existing = db.execute(
        """SELECT id FROM oauth_connections
           WHERE account_id=%s AND provider=%s AND subject_digest=%s""",
        (uid, provider, subject),
    ).fetchone()
    connection_id = existing["id"] if existing else uuid4()
    encrypted = seal(credentials, "credentials", uid, provider, connection_id)
    db.execute(
        """INSERT INTO oauth_connections (account_id, provider, id, subject_digest, label, credentials)
           VALUES (%s,%s,%s,%s,%s,%s)
           ON CONFLICT (account_id, provider, id) DO UPDATE SET
               credentials=EXCLUDED.credentials, label=EXCLUDED.label, reconnect=false""",
        (uid, provider, connection_id, subject, credentials["label"], encrypted),
    )
    # Reauthorizing an existing account also requires a fresh target selection.
    forget_selection(db, uid, provider, connection_id)
    advance(db, uid)
