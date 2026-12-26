from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import requests
from config import settings
from models import MapperResult
from services.http import require_success


class MapperClient:
    def __init__(self) -> None:
        self.base_url = settings.mapper_base_url.rstrip("/")
        self.timeout = settings.request_timeout_seconds
        self.api_token = settings.mapper_api_token
        self.auth_header = settings.mapper_auth_header

    def _headers(self) -> Dict[str, str]:
        headers: Dict[str, str] = {"Content-Type": "application/json"}
        if self.api_token:
            headers[self.auth_header] = self.api_token
        return headers

    def infer_mapping(
        self,
        intent: str,
        prompt: str,
        ref_date: Optional[datetime] = None,
        max_new_tokens: int = 256,
    ) -> MapperResult:
        url = f"{self.base_url}/infer"
        ref_date = ref_date or datetime.now(timezone.utc)
        ref_date_iso = ref_date.isoformat().replace("+00:00", "Z")

        payload: Dict[str, Any] = {
            "intent": intent,
            "prompt": prompt,
            "ref_date": ref_date_iso,
            "max_new_tokens": max_new_tokens,
        }

        start = time.perf_counter()
        resp = requests.post(
            url, json=payload, headers=self._headers(), allow_redirects=False, timeout=self.timeout
        )
        latency = time.perf_counter() - start

        require_success(resp)
        data: Dict[str, Any] = resp.json()

        return MapperResult(
            intent=data["intent"],
            ref_date_iso=data["ref_date"],
            prompt=data["prompt"],
            raw_output=data["raw_output"],
            output_json=data.get("output_json"),
            latency_seconds=latency,
            raw=data,
        )

    def add_training_example(
        self,
        ref_date: datetime | str,
        intent: str,
        prompt: str,
        target: Dict[str, Any],
        source: str = "chat",
        created_at: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/training-examples"

        if isinstance(ref_date, datetime):
            ref_date_payload: Any = ref_date.isoformat().replace("+00:00", "Z")
        else:
            ref_date_payload = ref_date

        payload: Dict[str, Any] = {
            "ref_date": ref_date_payload,
            "intent": intent,
            "prompt": prompt,
            "target": target,
            "source": source,
        }
        if created_at is not None:
            payload["created_at"] = created_at.isoformat().replace("+00:00", "Z")

        resp = requests.post(
            url, json=payload, headers=self._headers(), allow_redirects=False, timeout=self.timeout
        )
        require_success(resp)
        return resp.json()
