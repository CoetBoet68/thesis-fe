"""OAuth clients for the workspace. All requests use fixed provider hosts.

Never follow a user-supplied link from a discovery response, even for pagination.
Raw provider errors, codes, tokens and request bodies stay out of responses.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from urllib.parse import urlencode
from uuid import UUID

import requests


_logger = logging.getLogger("uvicorn.error")


class ProviderError(Exception):
    """Only raise with a safe, fixed message suitable for an end user."""


class ReconnectRequired(ProviderError):
    pass


_AUTH = {
    "github": "https://github.com/login/oauth/authorize",
    "jira": "https://auth.atlassian.com/authorize",
    "calendar": "https://accounts.google.com/o/oauth2/v2/auth",
}
_TOKEN = {
    "github": "https://github.com/login/oauth/access_token",
    "jira": "https://auth.atlassian.com/oauth/token",
    "calendar": "https://oauth2.googleapis.com/token",
}
_ENV = {"github": "GITHUB_OAUTH", "jira": "JIRA_OAUTH", "calendar": "GOOGLE"}
_CAL_SCOPES = (
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
)
_JIRA_SCOPES = ("read:jira-work", "write:jira-work", "read:jira-user")
_GH = "https://api.github.com"
_AT = "https://api.atlassian.com"
_BAD = "The provider returned an incomplete response. Try connecting again."
_RECONNECT = "The authorization expired or was withdrawn. Reconnect this account."


def _client(provider):
    key = _ENV[provider]
    return tuple(os.environ.get(key + suffix, "").strip() for suffix in ("_CLIENT_ID", "_CLIENT_SECRET"))


def configured(provider):
    return provider in _ENV and all(_client(provider))


def authorization_url(provider, redirect_uri, state, code_challenge):
    if not configured(provider):
        raise ProviderError("This provider is not configured.")
    params = dict(client_id=_client(provider)[0], redirect_uri=redirect_uri, state=state, response_type="code")
    if provider == "jira":
        # Atlassian's confidential 3LO flow uses the client secret and one-time state.
        params.update(audience="api.atlassian.com", prompt="consent", scope=" ".join((*_JIRA_SCOPES, "offline_access")))
    else:
        params.update(code_challenge=code_challenge, code_challenge_method="S256")
        if provider == "github":
            params.update(prompt="select_account", scope="offline_access")
        else:
            params.update(prompt="consent select_account", access_type="offline",
                          scope=" ".join(("openid", "email", *_CAL_SCOPES)))
    return _AUTH[provider] + "?" + urlencode(params)


def _request(method, url, *, bearer=None, empty=False, **kwargs):
    # Report only a fixed operation and status. Never log the full URL, response,
    # account identifiers, tokens or exception messages from the HTTP client.
    operation = ("token" if url in _TOKEN.values() else "sites" if url.endswith("/accessible-resources")
                 else "identity" if url.endswith(("/myself", "/userinfo", "/user")) else "resource")
    headers = {"Accept": "application/json"}
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    if url.startswith(_GH + "/"):
        headers.update({"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.request(method, url, headers=headers, allow_redirects=False, timeout=(4, 12), **kwargs)
            if empty and response.status_code in (200, 204):
                return {}
            try:
                payload = response.json()
            except ValueError:
                payload = None
    except requests.RequestException:
        _logger.warning("OAuth %s transport failure", operation)
        raise ProviderError("Could not reach the provider. Please try again.") from None
    error = payload.get("error") if isinstance(payload, dict) else None
    if response.status_code != 200 or error:
        category = error if isinstance(error, str) and error in (
            "invalid_grant", "invalid_client", "bad_verification_code", "invalid_request",
            "access_denied", "invalid_scope", "incorrect_client_credentials", "unauthorized_client"
        ) else "rejected"
        _logger.warning("OAuth %s status=%d reason=%s", operation, response.status_code, category)
    if (response.status_code == 401 and bearer) or error in (
        "invalid_grant", "bad_refresh_token", "expired_token", "invalid_refresh_token"
    ):
        raise ReconnectRequired(_RECONNECT)
    if response.status_code == 429:
        raise ProviderError("The provider rate limit was reached. Please try again later.")
    if response.status_code == 403:
        raise ProviderError("The provider denied access. Check the app permissions and your access to this resource.")
    if response.status_code != 200 or error or not isinstance(payload, (dict, list)):
        raise ProviderError("The provider could not complete this request. Check the authorization and try again.")
    return payload


def _text(value, limit=1024):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ProviderError(_BAD)
    return value


def _object(value):
    if not isinstance(value, dict):
        raise ProviderError(_BAD)
    return value


def _rows(value):
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ProviderError(_BAD)
    return value


def _tokens(provider, data, old=None):
    cid, secret = _client(provider)
    data.update(client_id=cid, client_secret=secret)
    result = _object(_request("POST", _TOKEN[provider], **({"json": data} if provider == "jira" else {"data": data})))
    if any(not result.get(k) for k in ("access_token", "expires_in")) or (not old and not result.get("refresh_token")):
        _logger.warning("OAuth %s incomplete token response access=%s expiry=%s refresh=%s",
                        provider, bool(result.get("access_token")), bool(result.get("expires_in")),
                        bool(result.get("refresh_token")))
    access = _text(result.get("access_token"), 12288)
    if not re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", access):
        raise ProviderError(_BAD)
    if provider == "calendar" and not set(_CAL_SCOPES).issubset(str(result.get("scope", "")).split()):
        raise ProviderError("Grant both calendar permissions to connect this account.")
    if type(result.get("expires_in")) not in (str, int):
        raise ProviderError(_BAD)
    try:
        lifetime = int(result.get("expires_in", 0))
    except (ValueError, OverflowError, TypeError):
        raise ProviderError(_BAD) from None
    if lifetime <= 0 or lifetime > 86400:
        raise ProviderError(_BAD)
    refresh_token = result.get("refresh_token")
    if not refresh_token and provider == "calendar" and old:
        refresh_token = old["refresh_token"]
    return {**(old or {}), "access_token": access, "refresh_token": _text(refresh_token, 16384),
            "expires_at": int(time.time()) + lifetime}


def _sites(token):
    rows = _rows(_request("GET", _AT + "/oauth/token/accessible-resources", bearer=token))
    eligible = 0
    valid_sites = 0
    for site in rows:
        try:
            cloud = str(UUID(str(site.get("id"))))
        except ValueError:
            continue
        url = str(site.get("url")).removesuffix("/")
        if not re.fullmatch(r"https://[a-zA-Z0-9-]+\.atlassian\.net", url):
            continue
        valid_sites += 1
        scopes = site.get("scopes")
        if isinstance(scopes, list) and all(s in scopes for s in _JIRA_SCOPES):
            eligible += 1
            yield cloud, url
    if not eligible:
        _logger.warning("OAuth Jira no eligible sites returned=%d valid=%d", len(rows), valid_sites)


def exchange(provider, redirect_uri, code, code_verifier):
    data = dict(code=code, redirect_uri=redirect_uri, grant_type="authorization_code")
    if provider != "jira":
        data["code_verifier"] = code_verifier
    result = _tokens(provider, data)
    _logger.info("OAuth %s token exchanged, checking provider identity", provider)
    token = result["access_token"]
    if provider == "github":
        profile = _object(_request("GET", _GH + "/user", bearer=token))
        subject, label = str(profile.get("id") or ""), "@" + _text(profile.get("login"))
        if not subject.isdigit():
            raise ProviderError(_BAD)
    elif provider == "jira":
        first_site = next(_sites(token), None)
        if not first_site:
            raise ProviderError("No accessible Jira site has all required permissions.")
        profile = _object(_request("GET", f"{_AT}/ex/jira/{first_site[0]}/rest/api/3/myself", bearer=token))
        subject, label = profile.get("accountId"), profile.get("displayName")
    else:
        profile = _object(_request("GET", "https://openidconnect.googleapis.com/v1/userinfo", bearer=token))
        if profile.get("email_verified") is not True:
            raise ProviderError("Use a verified Google account.")
        subject, label = profile.get("sub"), profile.get("email")
    credentials = {**result, "subject": _text(subject, 255), "label": _text(label, 320)}
    _logger.info("OAuth %s provider identity verified", provider)
    return credentials


def refresh(provider, credentials):
    if not credentials.get("refresh_token"):
        raise ReconnectRequired(_RECONNECT)
    return _tokens(provider, {"grant_type": "refresh_token", "refresh_token": credentials["refresh_token"]}, credentials)


def revoke(provider, credentials):
    if provider == "calendar":
        _request("POST", "https://oauth2.googleapis.com/revoke", empty=True,
                 data={"token": credentials.get("refresh_token") or credentials["access_token"]})
    elif provider == "github":
        cid, secret = _client(provider)
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", cid):
            raise ProviderError(_BAD)
        _request("DELETE", f"{_GH}/applications/{cid}/token", empty=True, auth=(cid, secret),
                 json={"access_token": credentials["access_token"]})
    else:
        # Atlassian 3LO grants are removed from the user's Connected apps page.
        return False
    return True


_INSTALLATION = re.compile(r"installation:([1-9][0-9]{0,19}):([A-Za-z0-9][A-Za-z0-9-]{0,38})")


def github_installation(target_id, target=None):
    """A legacy repository selection is never consent to a whole account."""
    match = isinstance(target_id, str) and _INSTALLATION.fullmatch(target_id)
    if not match:
        return False
    return target is None or (
        target.get("id") == target_id and "repo" not in target
        and (target.get("installation_id"), target.get("owner")) == match.groups()
    )


def _installations(token):
    for page in range(1, 21):
        data = _object(_request("GET", _GH + "/user/installations", bearer=token,
                                params={"per_page": 100, "page": page}))
        rows = _rows(data.get("installations"))
        for item in rows:
            number, account = item.get("id"), item.get("account")
            if item.get("suspended_at") is not None or type(number) is not int or not isinstance(account, dict):
                continue
            owner = account.get("login")
            key = f"installation:{number}:{owner}"
            if not isinstance(owner, str) or not github_installation(key):
                continue
            scope = "All" if item.get("repository_selection") == "all" else "Selected"
            yield {"id": key, "owner": owner, "installation_id": str(number),
                   "label": f"{owner} · {scope} repositories"}
        if len(rows) < 100:
            return
    raise ProviderError("Too many GitHub installations to display.")


def _projects(token):
    for cloud, site in _sites(token):
        offset = 0
        for _ in range(20):
            page = _object(_request("GET", f"{_AT}/ex/jira/{cloud}/rest/api/3/project/search",
                                    bearer=token, params={"startAt": offset, "maxResults": 100, "status": "live"}))
            rows = _rows(page.get("values"))
            for project in rows:
                key = _text(project.get("key"), 255)
                if re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
                    yield {"id": f"{cloud}:{key}", "label": f"{site[8:-14]} / {key} · {_text(project.get('name'))}",
                           "site": site, "cloud_id": cloud, "project": key}
            offset += len(rows)
            if not rows or page.get("isLast") or offset == page.get("total"):
                break
        else:
            raise ProviderError("Too many Jira projects to display.")


def _calendars(token):
    params = {"maxResults": 250, "minAccessRole": "reader"}
    for _ in range(20):
        data = _object(_request("GET", "https://www.googleapis.com/calendar/v3/users/me/calendarList",
                                bearer=token, params=params))
        for cal in _rows(data.get("items")):
            if cal.get("deleted") or cal.get("accessRole") not in ("owner", "writer", "reader"):
                continue
            calendar = _text(cal.get("id"))
            if not re.fullmatch(r"[A-Za-z0-9._@+#-]+", calendar) or calendar in (".", ".."):
                continue
            name = _text(cal.get("summaryOverride") or cal.get("summary") or calendar)
            write = cal.get("accessRole") in ("owner", "writer")
            label = name if name == calendar else f"{name} · {calendar}"
            yield {"id": hashlib.sha256(calendar.encode()).hexdigest(),
                   "label": label if write else label + " (read only)", "calendar_id": calendar,
                   "writable": write, "timezone": cal.get("timeZone", "UTC")}
        if not data.get("nextPageToken"):
            return
        params["pageToken"] = _text(data["nextPageToken"], 4096)
    raise ProviderError("Too many calendars to display.")


def discover(provider, credentials):
    fetch = {"github": _installations, "jira": _projects, "calendar": _calendars}[provider]
    return sorted(fetch(credentials["access_token"]), key=lambda item: item["label"].casefold())
