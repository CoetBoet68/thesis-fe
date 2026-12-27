from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from config import BERT_ORIGIN, settings
from models import BertResult, BertScoreItem
from services.http import internal_request, model_headers, require_success


class BertClient:
    def __init__(self) -> None:
        self.base_url = settings.bert_base_url
        self.timeout = settings.request_timeout_seconds
        self.api_token = settings.bert_api_token
        self.auth_header = settings.bert_auth_header

    def infer_intent(self, text: str, top_k: Optional[int] = None) -> BertResult:
        payload: Dict[str, Any] = {"text": text}
        if top_k is not None:
            payload["top_k"] = top_k

        start = time.perf_counter()
        resp = internal_request(
            BERT_ORIGIN, self.base_url, "POST", "/infer", json=payload,
            headers=model_headers(self.auth_header, self.api_token), timeout=self.timeout,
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
        payload: Dict[str, Any] = {
            "prompt": prompt,
            "label": label,
            "source": source,
        }

        resp = internal_request(
            BERT_ORIGIN, self.base_url, "POST", "/training-examples", json=payload,
            headers=model_headers(self.auth_header, self.api_token), timeout=self.timeout,
        )
        require_success(resp)
        return resp.json()
