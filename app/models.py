from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass
class BertScoreItem:
    label: str
    score: float


@dataclass
class BertResult:
    prediction: Optional[str]
    scores: List[BertScoreItem]
    raw: Dict[str, Any]
    latency_seconds: float


@dataclass
class MapperResult:
    intent: str
    ref_date_iso: str
    prompt: str
    raw_output: str
    output_json: Optional[Dict[str, Any]]
    latency_seconds: float
    raw: Dict[str, Any]


@dataclass
class ApiCallResult:
    endpoint: str
    url: str
    request_body: Dict[str, Any]
    status_code: int
    response_json: Any
    latency_seconds: float


@dataclass
class PhaseDebug:
    name: str
    meta: Dict[str, Any]
