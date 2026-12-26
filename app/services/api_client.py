from __future__ import annotations

import base64
import json
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import auth
import connections
import providers
import requests
from config import PROVIDER_API_ORIGIN, settings
from fastapi import HTTPException
from models import ApiCallResult
from requests.auth import HTTPBasicAuth

TLS_CA = "/run/assistant-api-tls/ca.crt"
TLS_CLIENT = ("/run/assistant-api-tls/tls.crt", "/run/assistant-api-tls/tls.key")

READ_ENDPOINTS = frozenset(
    {
        "/jira/issues:search",
        "/jira/issues/comments:list",
        "/github/pulls:get",
        "/github/pulls:list",
        "/gcal/events:list",
    }
)
WRITE_ENDPOINTS = frozenset(
    {
        "/jira/issues:create",
        "/jira/issues/comments:add",
        "/github/pulls/comments:create",
        "/gcal/events:create",
    }
)
_TARGET_FIELDS = {
    "github": ("owner", "installation_id"),
    "jira": ("cloud_id", "project"),
    "calendar": ("calendar_id",),
}


class Unavailable(RuntimeError):
    """Fixed messages safe to display without exposing the provider exception."""


@dataclass(frozen=True)
class Scope:
    user_id: str
    revision: str
    accounts: dict[str, dict]
    session: bytes | None = field(repr=False)

    @property
    def binding(self):
        return self.user_id, self.revision, self.session

    @classmethod
    def from_snapshot(cls, user: auth.User, snapshot: dict, session: bytes | None):
        selected = {}
        for provider in snapshot["providers"]:
            rows = [item for item in provider["accounts"] if item["active"]]
            if len(rows) != 1 or rows[0]["reconnect"]:
                continue
            account = rows[0]
            if not provider["configured"] or not account["target"] or account["id"] == "workspace":
                continue
            selected[provider["provider"]] = account
        return cls(user.id, snapshot["revision"], selected, session)


# Deliberately no default. A worker without an authenticated scope cannot call
# the integration API. No provider credentials are stored in the context.
provider_scope: ContextVar[Scope] = ContextVar("provider_scope")


def _provider(endpoint: str) -> str:
    if not isinstance(endpoint, str) or endpoint not in READ_ENDPOINTS | WRITE_ENDPOINTS:
        raise ValueError("Unsupported mapping endpoint")
    name = endpoint.split("/")[1]
    return "calendar" if name == "gcal" else name


def _resolve(provider: str) -> dict:
    scope = provider_scope.get()
    account = scope.accounts.get(provider)
    if not account:
        raise Unavailable("Connect this provider and select a destination first.")
    try:
        current = connections.get_active(scope.user_id, provider, scope.revision)
    except HTTPException:
        raise Unavailable("This connection changed or is unavailable. Check Connections.") from None
    if not current or not current.get("target") or current["target"]["id"] != account["target"]["id"]:
        raise Unavailable("The selected destination changed. Check Connections.")
    return current


def target_for(provider: str) -> dict:
    return _resolve(provider)["target"]


def jira_project() -> str:
    return target_for("jira")["project"].upper()


def destination(endpoint: str, body: dict) -> str:
    account = provider_scope.get().accounts[_provider(endpoint)]
    label = f"{account['label']} · {account['target']['label']}"
    if endpoint == "/github/pulls/comments:create":
        label += f" · {body['owner']}/{body['repo']}#{body['pull_number']}"
    return label


def valid_repo(name) -> bool:
    return isinstance(name, str) and name not in (".", "..") and bool(re.fullmatch(r"[A-Za-z0-9._-]{1,100}", name))


def _tls_files_present() -> bool:
    # Check at call time so a missing or rotating Secret cannot break app startup.
    try:
        return all(Path(path).is_file() for path in (TLS_CA, *TLS_CLIENT))
    except OSError:
        return False


def _personal_headers(provider: str, connection: dict) -> dict[str, str]:
    target = {key: connection["target"][key] for key in _TARGET_FIELDS[provider]}
    token = connection["credentials"]["access_token"]
    if not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", token):
        raise Unavailable("Reconnect the selected provider.")
    return {
        "X-Provider-Token": token,
        "X-Provider-Target": base64.urlsafe_b64encode(json.dumps(target).encode()).decode(),
    }


class ApiClient:
    def __init__(self) -> None:
        self.base_url = settings.api_base_url
        self.timeout = settings.request_timeout_seconds
        self.auth = None
        if settings.api_basic_user and settings.api_basic_password:
            self.auth = HTTPBasicAuth(settings.api_basic_user, settings.api_basic_password)

    def _apply_target(self, endpoint: str, body: dict, target: dict) -> dict:
        normalized = dict(body)
        if endpoint.startswith("/gcal/"):
            calendar = target["calendar_id"]
            if not calendar:
                raise Unavailable("Select a calendar in Connections.")
            normalized["calendarId"] = calendar
            normalized.pop("location", None)
            normalized.pop("attendees", None)
            if endpoint in WRITE_ENDPOINTS:
                if target.get("writable") is not True:
                    raise Unavailable("This calendar is read-only. Select a writable calendar.")
                for key in ("start", "end"):
                    when = datetime.fromisoformat(normalized[key])
                    if when.tzinfo is None:
                        try:
                            zone = ZoneInfo(target["timezone"])
                        except (ZoneInfoNotFoundError, ValueError):
                            raise Unavailable("Check the selected calendar time zone.") from None
                        normalized[key] = when.replace(tzinfo=zone).isoformat()

        if endpoint.startswith("/github/"):
            if not providers.github_installation(target.get("id"), target):
                raise Unavailable("Choose a GitHub account or organization in Connections.")
            owner = target["owner"]
            requested = normalized.get("owner", owner)
            if not isinstance(requested, str) or requested.lower() != owner.lower():
                raise Unavailable("Use a repository under the selected GitHub account or organization.")
            normalized["owner"] = owner
            if "repo" in normalized and not valid_repo(normalized["repo"]):
                raise Unavailable("Specify a valid GitHub repository name.")
            if endpoint != "/github/pulls:list":
                number = normalized.get("pull_number")
                if "repo" not in normalized or type(number) is not int or number < 1:
                    raise Unavailable("Include the repository and pull request number, for example repo#5.")

        if endpoint.startswith("/jira/"):
            project = target["project"]
            if endpoint == "/jira/issues:create":
                if not project:
                    raise Unavailable("Select a Jira project in Connections.")
                normalized = {
                    "summary": (normalized.get("summary") or "").strip(),
                    "issuetype": (normalized.get("issuetype") or "").strip(),
                    "project": project,
                }
            else:
                normalized.pop("jql", None)
                normalized.pop("cloud_id", None)
                normalized.pop("project", None)
                if "/comments:" in endpoint and not re.fullmatch(
                    re.escape(project) + r"-[1-9][0-9]*", normalized.get("issue_id", ""), re.I | re.ASCII
                ):
                    raise Unavailable("Use an issue from the selected Jira project.")
        return normalized

    def _prepare(self, mapping: dict):
        endpoint = mapping.get("endpoint")
        provider = _provider(endpoint)
        current = _resolve(provider)
        body = {k: v for k, v in mapping.items() if k != "endpoint"}
        return endpoint, self._apply_target(endpoint, body, current["target"]), current

    def prepare_mapping(self, mapping_json: dict) -> tuple[str, dict]:
        endpoint, body, _ = self._prepare(mapping_json)
        return endpoint, body

    def call_from_mapping(self, mapping_json: dict) -> ApiCallResult:
        if self.base_url != PROVIDER_API_ORIGIN or not self.auth or not _tls_files_present():
            raise Unavailable("The secure integration service is unavailable.")
        endpoint, body, current = self._prepare(mapping_json)
        if endpoint in WRITE_ENDPOINTS and mapping_json != {"endpoint": endpoint, **body}:
            raise Unavailable("The proposed action changed. Review it again before submitting.")
        provider = _provider(endpoint)
        full_url = PROVIDER_API_ORIGIN + "/personal" + endpoint
        headers = {"Content-Type": "application/json", **_personal_headers(provider, current)}

        start = time.perf_counter()
        try:
            with requests.Session() as session:
                session.trust_env = False
                resp = session.post(
                    full_url,
                    json=body,
                    headers=headers,
                    auth=self.auth,
                    timeout=self.timeout,
                    verify=TLS_CA,
                    cert=TLS_CLIENT,
                    allow_redirects=False,
                )
        except requests.exceptions.SSLError:
            raise Unavailable("The secure integration connection could not be verified.") from None
        except requests.RequestException:
            raise
        except OSError:
            # The mounted certificate files can change between the check and handshake.
            raise Unavailable("The secure integration service is unavailable.") from None
        latency = time.perf_counter() - start
        if 300 <= resp.status_code < 400:
            raise Unavailable("The integration service returned an unexpected redirect.")

        if (resp.status_code == 401
                and not resp.headers.get("WWW-Authenticate", "").lower().startswith("basic")):
            scope = provider_scope.get()
            try:
                connections.mark_reconnect(scope.user_id, provider, scope.revision)
            except HTTPException:
                pass
        try:
            resp_json: Any = resp.json() if 200 <= resp.status_code < 300 else {}
        except ValueError:
            resp_json = {}
        if headers["X-Provider-Token"] in json.dumps(resp_json):
            raise Unavailable("The integration returned an invalid response.")
        return ApiCallResult(
            endpoint=endpoint,
            url=full_url,
            request_body=body,
            status_code=resp.status_code,
            response_json=resp_json,
            latency_seconds=latency,
        )
