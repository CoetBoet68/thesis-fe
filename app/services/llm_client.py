from __future__ import annotations

from typing import Any, Dict, Iterator

import config
import requests
from services.http import require_success


class LlmClient:
    def __init__(
        self,
        base_url: str | None = None,
        api_token: str | None = None,
        auth_header: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        s = config.settings
        self.base_url = (base_url or s.llm_base_url).rstrip("/")
        self.api_token = api_token or s.llm_api_token
        self.auth_header = auth_header or s.llm_auth_header
        self.timeout = timeout_seconds or s.request_timeout_seconds

    def _headers(self) -> Dict[str, str]:
        headers: Dict[str, str] = {
            "Accept": "text/plain",
        }
        if self.api_token and self.auth_header:
            headers[self.auth_header] = self.api_token
        return headers

    def stream_summarization(self, payload: Dict[str, Any]) -> Iterator[str]:
        url = f"{self.base_url}/infer/stream"

        with requests.post(
            url,
            json=payload,
            headers=self._headers(),
            stream=True,
            allow_redirects=False,
            timeout=self.timeout,
        ) as resp:
            require_success(resp)
            # Requests' incremental decoder preserves characters split across chunks.
            resp.encoding = "utf-8"
            yield from resp.iter_content(chunk_size=1024, decode_unicode=True)
