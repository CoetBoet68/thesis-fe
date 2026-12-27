from __future__ import annotations

from typing import Any, Dict, Iterator

import config
from services.http import internal_request, model_headers, require_success


class LlmClient:
    def __init__(
        self,
        base_url: str | None = None,
        api_token: str | None = None,
        auth_header: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        s = config.settings
        self.base_url = s.llm_base_url if base_url is None else base_url
        self.api_token = api_token or s.llm_api_token
        self.auth_header = auth_header or s.llm_auth_header
        self.timeout = timeout_seconds or s.request_timeout_seconds

    def stream_summarization(self, payload: Dict[str, Any]) -> Iterator[str]:
        with internal_request(
            config.LLM_ORIGIN, self.base_url, "POST", "/infer/stream",
            json=payload,
            headers={"Accept": "text/plain", **model_headers(self.auth_header, self.api_token)},
            stream=True,
            timeout=self.timeout,
        ) as resp:
            require_success(resp)
            # Requests' incremental decoder preserves characters split across chunks.
            resp.encoding = "utf-8"
            yield from resp.iter_content(chunk_size=1024, decode_unicode=True)
