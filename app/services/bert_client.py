from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import requests
from config import settings
from models import BertResult, BertScoreItem
from services.http import require_success


class BertClient:
    def __init__(self) -> None:
        self.base_url = settings.bert_base_url.rstrip("/")
        self.timeout = settings.request_timeout_seconds
        self.api_token = settings.bert_api_token
        self.auth_header = settings.bert_auth_header

    def _headers(self) -> Dict[str, str]:
        headers: Dict[str, str] = {"Content-Type": "application/json"}
        if self.api_token:
            headers[self.auth_header] = self.api_token
        return headers

    def infer_intent(self, text: str, top_k: Optional[int] = None) -> BertResult:
        url = f"{self.base_url}/infer"
        payload: Dict[str, Any] = {"text": text}
        if top_k is not None:
            payload["top_k"] = top_k

        start = time.perf_counter()
        resp = requests.post(
            url, json=payload, headers=self._headers(), allow_redirects=False, timeout=self.timeout
        )
        latency = time.perf_counter() - start

        require_success(resp)
        data: Dict[str, Any] = resp.json()

        scores: List[BertScoreItem] = [
            BertScoreItem(label=item["label"], score=float(item["score"]))
            for item in data.get("scores", [])
        ]
        prediction = data.get("prediction")

        if prediction is None and scores:
            prediction = max(scores, key=lambda s: s.score).label

        return BertResult(
            prediction=prediction,
            scores=scores,
            raw=data,
            latency_seconds=latency,
        )

    def add_training_example(
        self,
        prompt: str,
        label: str,
        source: str = "chat",
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/training-examples"
        payload: Dict[str, Any] = {
            "prompt": prompt,
            "label": label,
            "source": source,
        }

        resp = requests.post(
            url, json=payload, headers=self._headers(), allow_redirects=False, timeout=self.timeout
        )
        require_success(resp)
        return resp.json()
