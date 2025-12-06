from __future__ import annotations

import time
from typing import Any, Dict

import requests
from requests.auth import HTTPBasicAuth

from config import settings
from models import ApiCallResult


class ApiClient:
    def __init__(self) -> None:
        self.base_url = settings.api_base_url.rstrip("/")
        self.timeout = settings.request_timeout_seconds
        self.auth = None
        if settings.api_basic_user and settings.api_basic_password:
            self.auth = HTTPBasicAuth(settings.api_basic_user, settings.api_basic_password)

    def _apply_domain_defaults(self, endpoint: str, body: Dict[str, Any]) -> Dict[str, Any]:
        normalized: Dict[str, Any] = dict(body or {})

        if endpoint.startswith("/gcal/"):
            if settings.gcal_calendar_id:
                cfg_id = settings.gcal_calendar_id
                normalized["calendarId"] = cfg_id
            else:
                raise RuntimeError("GCAL_CALENDAR_ID is not configured")

            normalized.pop("location", None)
            normalized.pop("attendees", None)

        if endpoint.startswith("/github/"):
            if settings.github_owner:
                normalized["owner"] = settings.github_owner
            else:
                raise RuntimeError("GITHUB_OWNER is not configured")

        if endpoint == "/jira/issues:create":
            if not settings.jira_project_key:
                raise RuntimeError("JIRA_PROJECT_KEY is not configured")

            normalized = {
                "summary": (normalized.get("summary") or "").strip(),
                "issuetype": (normalized.get("issuetype") or "").strip(),
                "project": settings.jira_project_key,
            }

        return normalized

    def call_from_mapping(self, mapping_json: Dict[str, Any]) -> ApiCallResult:
        if "endpoint" not in mapping_json:
            raise ValueError("Mapping JSON must contain 'endpoint' field")

        endpoint = mapping_json["endpoint"]
        if not isinstance(endpoint, str):
            raise ValueError("Mapping 'endpoint' must be a string")

        raw_body: Dict[str, Any] = {
            k: v for k, v in mapping_json.items() if k != "endpoint"
        }

        body = self._apply_domain_defaults(endpoint, raw_body)

        full_url = f"{self.base_url}{endpoint}"
        headers = {"Content-Type": "application/json"}

        start = time.perf_counter()
        resp = requests.post(
            full_url,
            json=body,
            headers=headers,
            timeout=self.timeout,
            auth=self.auth,
        )
        latency = time.perf_counter() - start

        try:
            resp_json: Any = resp.json()
        except ValueError:
            resp_json = {"raw": resp.text}

        return ApiCallResult(
            endpoint=endpoint,
            url=full_url,
            request_body=body,
            status_code=resp.status_code,
            response_json=resp_json,
            latency_seconds=latency,
        )
