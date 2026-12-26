"""Per-user provider connections. Browser responses contain display fields only."""

import base64
import hashlib
import math
import logging
import os
import re
import secrets
from time import time
from typing import Annotated, Literal
from uuid import UUID

import auth
import connections_store as store
import providers
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import Field, SecretStr

router = APIRouter()
Provider = Literal["github", "jira", "calendar"]
CurrentUser = Annotated[auth.User, Depends(auth.require_user)]


async def _revision(request: Request) -> str:
    values = request.headers.getlist("X-Connections-Revision")
    if len(values) != 1 or not values[0]:
        raise HTTPException(409, "Refresh the current connections and retry.")
    return values[0]


Revision = Annotated[str, Depends(_revision)]


def init_connections():
    store.init_connections()


class Finish(auth.Form):
    code: SecretStr = Field(min_length=1, max_length=8192)
    state: SecretStr = Field(min_length=43, max_length=43)


class Select(auth.Form):
    target_id: str | None = Field(max_length=1024)


def _configured(provider):
    return store.ready() and bool(providers.configured(provider))


def _require_configured(provider):
    if not _configured(provider):
        raise HTTPException(503, "This provider is not configured for connections.")


def _provider_info(name, accounts):
    info = {"provider": name, "configured": _configured(name), "accounts": accounts}
    if name == "github" and info["configured"]:
        slug = os.getenv("GITHUB_APP_SLUG", "")
        if re.fullmatch(r"[a-z0-9-]+", slug):
            info["install_url"] = f"https://github.com/apps/{slug}/installations/new"
    return info


def _snapshot(db, uid):
    accounts = {name: [] for name in store.PROVIDERS}
    selections = {
        row["provider"]: row
        for row in db.execute(
            """SELECT provider, connection_id, target_id, target_label
           FROM oauth_selections WHERE account_id=%s""",
            (uid,),
        )
    }
    if uid == auth.OWNER_ID:
        for provider in accounts:
            accounts[provider].append(
                {
                    "id": "workspace",
                    "label": "Project connection",
                    "active": provider not in selections,
                    "target": None,
                    "reconnect": False,
                }
            )
    for row in db.execute(
        """SELECT provider, id, label, reconnect FROM oauth_connections
           WHERE account_id=%s ORDER BY label, id""",
        (uid,),
    ):
        selected = selections.get(row["provider"], {})
        active = selected.get("connection_id") == row["id"]
        target = {"id": selected["target_id"], "label": selected["target_label"]} if active else None
        accounts[row["provider"]].append(
            {
                "id": str(row["id"]),
                "label": row["label"],
                "active": active,
                "target": target,
                "reconnect": row["reconnect"],
            }
        )
    return {
        "revision": store.revision(db, uid),
        "providers": [_provider_info(name, rows) for name, rows in accounts.items()],
    }


def snapshot(user: auth.User) -> dict:
    with auth._database() as db:
        if not db.execute("SELECT id FROM auth_accounts WHERE id=%s FOR SHARE", (user.id,)).fetchone():
            raise HTTPException(401, "Please sign in again.")
        return _snapshot(db, user.id)


@router.get("/api/connections")
def list_connections(user: CurrentUser):
    return snapshot(user)


def _session(request):
    digest = auth._cookie_digest(request)
    if not digest:
        raise HTTPException(401, "Please sign in again.")
    return digest


@router.post("/api/connections/{provider}/start")
def start(provider: Provider, user: CurrentUser, request: Request, revision: Revision):
    _require_configured(provider)
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    store.remember_state(user.id, _session(request), provider, revision, state, verifier)
    try:
        url = providers.authorization_url(provider, store.redirect_uri(provider), state, challenge)
    except providers.ProviderError as exc:
        raise HTTPException(502, str(exc)) from None
    return {"url": url}


@router.get("/oauth/callback/{provider}")
def callback(provider: Provider, request: Request):
    # This first cross-site navigation intentionally has no session dependency.
    # A same-origin fetch from this document includes the Strict session cookie.
    # Neither the code nor state is interpolated into this response or a new URL.
    request.scope["query_string"] = b""
    nonce = secrets.token_urlsafe(24)
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="referrer" content="no-referrer"><title>Connecting account</title>
<script nonce="{nonce}">
(async () => {{
    const params = new URLSearchParams(location.search);
    history.replaceState(null, "", location.pathname);
    let result = "error";
    try {{
        if (!params.has("error") && params.getAll("code").length === 1 && params.getAll("state").length === 1) {{
            const response = await fetch("/api/connections/{provider}/finish", {{
                method: "POST", mode: "same-origin", credentials: "same-origin", redirect: "error",
                cache: "no-store", referrerPolicy: "no-referrer",
                headers: {{"Content-Type": "application/json"}},
                body: JSON.stringify({{state: params.get("state"), code: params.get("code")}})
            }});
            if (response.ok) result = "success";
            else if ([401, 409].includes(response.status)) result = "expired";
            else if (response.status === 502) result = "provider";
            else if (response.status === 503) result = "unavailable";
        }}
    }} finally {{
        location.replace("/?connection={provider}&result=" + result);
    }}
}})();
</script></head><body>Finishing connection…</body></html>"""
    return HTMLResponse(
        html,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
            "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _validate(credentials):
    if not isinstance(credentials, dict) or not all(
        isinstance(credentials.get(key), str) and credentials[key].strip()
        for key in ("subject", "label", "access_token")
    ):
        raise HTTPException(502, "Provider returned an incomplete connection.")
    expiration = credentials.get("expires_at")
    if expiration is not None and (
        not isinstance(expiration, (float, int)) or not math.isfinite(expiration)
    ):
        raise HTTPException(502, "Provider returned an invalid token expiry.")


@router.post("/api/connections/{provider}/finish")
def finish(provider: Provider, body: Finish, request: Request, user: CurrentUser):
    _require_configured(provider)
    session = _session(request)
    expected, verifier = store.consume_state(user.id, session, provider, body.state.get_secret_value())
    with store.locked(user.id, expected) as db:
        try:
            credentials = providers.exchange(
                provider, store.redirect_uri(provider), body.code.get_secret_value(), verifier
            )
        except providers.ProviderError as exc:
            logging.getLogger("uvicorn.error").warning("OAuth %s exchange failed", provider)
            raise HTTPException(502, str(exc)) from None
        _validate(credentials)
        # A session may expire or be revoked while the provider request is in flight.
        if not db.execute(
            """SELECT 1 FROM auth_sessions WHERE account_id=%s AND digest=%s
               AND expires_at > clock_timestamp() FOR SHARE""",
            (user.id, session),
        ).fetchone():
            raise HTTPException(401, "Please sign in again.")
        store.save_connection(db, user.id, provider, credentials)
    logging.getLogger("uvicorn.error").info("OAuth %s connection saved", provider)
    return Response(status_code=204)


def _account(db, uid, provider, connection_id):
    try:
        key = UUID(str(connection_id))
    except ValueError:
        raise HTTPException(404, "Connection not found.") from None
    row = db.execute(
        """SELECT id, credentials, reconnect FROM oauth_connections
           WHERE account_id=%s AND provider=%s AND id=%s""",
        (uid, provider, key),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Connection not found.")
    return row


def _mark_reconnect(db, uid, provider, connection_id):
    db.execute(
        """UPDATE oauth_connections SET reconnect=true
           WHERE account_id=%s AND provider=%s AND id=%s""",
        (uid, provider, connection_id),
    )
    store.advance(db, uid)


def _credentials(uid, provider, revision, connection_id=None):
    """Refresh under an account lock, committing rotated tokens before further API calls."""
    with store.locked(uid, revision) as db:
        target = None
        if connection_id is None:
            current = db.execute(
                """SELECT connection_id, target FROM oauth_selections
                   WHERE account_id=%s AND provider=%s""",
                (uid, provider),
            ).fetchone()
            if not current or current["connection_id"] is None:
                return None
            connection_id = current["connection_id"]
            target = store.open_sealed(current["target"], "target", uid, provider, connection_id)

        account = _account(db, uid, provider, connection_id)
        if account["reconnect"]:
            raise HTTPException(409, "Reconnect this provider to continue.")
        _require_configured(provider)
        context = ("credentials", uid, provider, account["id"])
        credentials = store.open_sealed(account["credentials"], *context)
        expiry = credentials.get("expires_at")
        if expiry is None or expiry > time() + 60:
            return {"credentials": credentials, "target": target}
        try:
            updated = providers.refresh(provider, dict(credentials))
            _validate(updated)
            if updated["subject"] != credentials["subject"]:
                raise providers.ReconnectRequired("Provider identity changed.")
        except providers.ReconnectRequired:
            _mark_reconnect(db, uid, provider, account["id"])
        except providers.ProviderError as exc:
            raise HTTPException(502, str(exc)) from None
        else:
            db.execute(
                """UPDATE oauth_connections SET credentials=%s
                   WHERE account_id=%s AND provider=%s AND id=%s""",
                (store.seal(updated, *context), uid, provider, account["id"]),
            )
            return {"credentials": updated, "target": target}
    raise HTTPException(409, "Reconnect this provider to continue.")


def get_active(user_id: str, provider: str, revision: str) -> dict | None:
    if provider not in store.PROVIDERS:
        raise HTTPException(400, "Unknown provider.")
    return _credentials(user_id, provider, revision)


def mark_reconnect(user_id: str, provider: str, revision: str) -> None:
    """Never let an old request disable a connection the user has since selected."""
    if provider not in store.PROVIDERS:
        raise HTTPException(400, "Unknown provider.")
    with store.locked(user_id, revision) as db:
        selected = db.execute(
            """SELECT connection_id FROM oauth_selections
               WHERE account_id=%s AND provider=%s AND connection_id IS NOT NULL""",
            (user_id, provider),
        ).fetchone()
        if selected:
            _mark_reconnect(db, user_id, provider, selected["connection_id"])


def _targets(uid, provider, connection_id, revision):
    account = _credentials(uid, provider, revision, connection_id)
    try:
        return providers.discover(provider, account["credentials"])
    except providers.ReconnectRequired:
        with store.locked(uid, revision) as db:
            _mark_reconnect(db, uid, provider, connection_id)
        raise HTTPException(409, "Reconnect this provider to continue.") from None
    except providers.ProviderError as exc:
        raise HTTPException(502, str(exc)) from None


@router.post("/api/connections/{provider}/{connection_id}/targets")
def targets(provider: Provider, connection_id: str, user: CurrentUser, revision: Revision):
    items = _targets(user.id, provider, connection_id, revision)
    return {"targets": [{"id": item["id"], "label": item["label"]} for item in items]}


@router.post("/api/connections/{provider}/{connection_id}/select")
def select(provider: Provider, connection_id: str, body: Select, user: CurrentUser, revision: Revision):
    uid = user.id
    if connection_id == "workspace":
        if not user.is_owner or body.target_id is not None:
            raise HTTPException(403, "The project connection is unavailable.")
        with store.locked(uid, revision) as db:
            db.execute("DELETE FROM oauth_selections WHERE account_id=%s AND provider=%s", (uid, provider))
            store.advance(db, uid)
            return _snapshot(db, uid)

    if not body.target_id:
        raise HTTPException(422, "Select a target.")
    # Fetch fresh provider data. No repository URLs or target metadata supplied
    # by the browser may enter a connection, even with a valid target ID.
    items = _targets(uid, provider, connection_id, revision)
    matches = [item for item in items if item["id"] == body.target_id]
    if len(matches) != 1:
        raise HTTPException(422, "The selected target is unavailable.")
    target = matches[0]
    with store.locked(uid, revision) as db:
        account = _account(db, uid, provider, connection_id)
        db.execute(
            """INSERT INTO oauth_selections (account_id,provider,connection_id,target,target_id,target_label)
               VALUES (%s,%s,%s,%s,%s,%s)
               ON CONFLICT (account_id,provider) DO UPDATE SET
               connection_id=EXCLUDED.connection_id, target=EXCLUDED.target,
               target_id=EXCLUDED.target_id, target_label=EXCLUDED.target_label""",
            (
                uid,
                provider,
                account["id"],
                store.seal(target, "target", uid, provider, account["id"]),
                target["id"],
                target["label"],
            ),
        )
        store.advance(db, uid)
        return _snapshot(db, uid)


@router.delete("/api/connections/{provider}/{connection_id}")
def unlink(provider: Provider, connection_id: str, user: CurrentUser, revision: Revision):
    uid = user.id
    with store.locked(uid, revision) as db:
        account = _account(db, uid, provider, connection_id)
        store.forget_selection(db, uid, provider, account["id"])
        db.execute(
            "DELETE FROM oauth_connections WHERE account_id=%s AND provider=%s AND id=%s",
            (uid, provider, account["id"]),
        )
        store.advance(db, uid)
    # Local deletion has committed, even when provider-side revocation is unavailable.
    try:
        credentials = store.open_sealed(account["credentials"], "credentials", uid, provider, account["id"])
        providers.revoke(provider, credentials)
    except (HTTPException, providers.ProviderError):
        pass
    return Response(status_code=204)
