from __future__ import annotations

import base64
import json
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import auth
import connections
import requests
from config import settings
from fastapi import HTTPException
from models import ApiCallResult
from requests.auth import HTTPBasicAuth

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
    "github": ("owner", "repo"),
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
            if account["id"] == "workspace":
                if not user.is_owner or user.id != auth.OWNER_ID:
                    continue
            elif not provider["configured"] or not account["target"]:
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


def _resolve(provider: str) -> dict | None:
    scope = provider_scope.get()
    account = scope.accounts.get(provider)
    if not account:
        raise Unavailable("Connect this provider and select a destination first.")
    # Check the revision under the database lock even for workspace selections.
    try:
        current = connections.get_active(scope.user_id, provider, scope.revision)
    except HTTPException:
        raise Unavailable("This connection changed or is unavailable. Check Connections.") from None
    if account["id"] == "workspace" and scope.user_id == auth.OWNER_ID and current is None:
        return None
    if not current or account["id"] == "workspace" or current["target"]["id"] != account["target"]["id"]:
        raise Unavailable("The selected destination changed. Check Connections.")
    return current


def target_for(provider: str) -> dict | None:
    active = _resolve(provider)
    return active["target"] if active is not None else None


def jira_project() -> str:
    target = target_for("jira")
    return (target["project"] if target is not None else settings.jira_project_key or "").upper()


def destination(endpoint: str, body: dict) -> str:
    provider = _provider(endpoint)
    account = provider_scope.get().accounts[provider]
    if account["id"] != "workspace":
        label = account["target"]["label"]
    elif provider == "github":
        label = body["owner"] + "/" + (body.get("repo") or "GitHub")
    elif provider == "jira":
        label = settings.jira_project_key
    else:
        label = "Project calendar"
    return f"{account['label']} · {label}"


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
        self.base_url = settings.api_base_url.rstrip("/")
        self.timeout = settings.request_timeout_seconds
        self.auth = None
        if settings.api_basic_user and settings.api_basic_password:
            self.auth = HTTPBasicAuth(settings.api_basic_user, settings.api_basic_password)

    def _apply_domain_defaults(self, endpoint: str, body: dict, target: dict | None) -> dict:
        normalized = dict(body)
        if endpoint.startswith("/gcal/"):
            calendar = target["calendar_id"] if target is not None else settings.gcal_calendar_id
            if not calendar:
                raise Unavailable("Select a calendar in Connections.")
            normalized["calendarId"] = calendar
            normalized.pop("location", None)
            normalized.pop("attendees", None)
            if target is not None and endpoint in WRITE_ENDPOINTS:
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
            owner = target["owner"] if target is not None else settings.github_owner
            if not owner:
                raise Unavailable("Select a GitHub repository in Connections.")
            normalized["owner"] = owner
            if target is not None:
                normalized["repo"] = target["repo"]

        if endpoint.startswith("/jira/"):
            project = target["project"] if target is not None else settings.jira_project_key
            if endpoint == "/jira/issues:create":
                if not project:
                    raise Unavailable("Select a Jira project in Connections.")
                normalized = {
                    "summary": (normalized.get("summary") or "").strip(),
                    "issuetype": (normalized.get("issuetype") or "").strip(),
                    "project": project,
                }
            elif target is not None:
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
        target = current["target"] if current is not None else None
        body = {k: v for k, v in mapping.items() if k != "endpoint"}
        return endpoint, self._apply_domain_defaults(endpoint, body, target), current

    def prepare_mapping(self, mapping_json: dict) -> tuple[str, dict]:
        endpoint, body, _ = self._prepare(mapping_json)
        return endpoint, body

    def call_from_mapping(self, mapping_json: dict) -> ApiCallResult:
        endpoint, body, current = self._prepare(mapping_json)
        if endpoint in WRITE_ENDPOINTS and mapping_json != {"endpoint": endpoint, **body}:
            raise Unavailable("The proposed action changed. Review it again before submitting.")
        provider = _provider(endpoint)
        full_url = self.base_url + ("/personal" if current is not None else "") + endpoint
        headers = {"Content-Type": "application/json"}
        if current is not None:
            if not self.auth:
                raise Unavailable("The integration service is unavailable.")
            headers.update(_personal_headers(provider, current))

        start = time.perf_counter()
        with requests.Session() as session:
            session.trust_env = False
            resp = session.post(
                full_url, json=body, headers=headers, timeout=self.timeout, auth=self.auth,
                allow_redirects=False,
            )
        latency = time.perf_counter() - start

        if (current is not None and resp.status_code == 401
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
        if current is not None and headers["X-Provider-Token"] in json.dumps(resp_json):
            raise Unavailable("The integration returned an invalid response.")
        return ApiCallResult(
            endpoint=endpoint,
            url=full_url,
            request_body=body,
            status_code=resp.status_code,
            response_json=resp_json,
            latency_seconds=latency,
        )
