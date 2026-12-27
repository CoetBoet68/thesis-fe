from __future__ import annotations

from contextvars import ContextVar
from typing import Any, Dict, List, Optional

import config
import requests
from requests.auth import HTTPBasicAuth
from services.http import internal_request, require_success


# Set in an async dependency before handing off to the route or stream worker.
# No default identity exists in the frontend.
history_owner: ContextVar[str] = ContextVar("history_owner")


def require_scoped(response: requests.Response) -> None:
    require_success(response)
    if response.headers.get("X-Workspace-Owner") != history_owner.get():
        raise requests.RequestException("History service did not confirm the requested scope")


class HistoryClient:
    def __init__(
        self,
        base_url: str | None = None,
        user: str | None = None,
        password: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        s = config.settings
        self.base_url = s.history_base_url if base_url is None else base_url
        self.user = user or s.history_basic_user
        self.password = password or s.history_basic_password
        self.timeout = timeout_seconds or s.request_timeout_seconds
        self.auth: Optional[HTTPBasicAuth]
        if self.user and self.password:
            self.auth = HTTPBasicAuth(self.user, self.password)
        else:
            self.auth = None

    def _request(self, method: str, path: str, payload: dict | None = None) -> requests.Response:
        if not self.auth:
            raise requests.RequestException("History authentication unavailable")
        response = internal_request(
            config.HISTORY_ORIGIN, self.base_url, method, path, json=payload,
            headers={"X-Workspace-Owner": history_owner.get()}, auth=self.auth, timeout=self.timeout,
        )
        require_scoped(response)
        return response

    def create_chat(self, name: Optional[str] = None) -> Dict[str, Any]:
        return self._request("POST", "/chats", {"name": name} if name is not None else {}).json()

    def list_chats(self) -> List[Dict[str, Any]]:
        return self._request("GET", "/chats").json()

    def get_chat(self, chat_id: int) -> Dict[str, Any]:
        return self._request("GET", f"/chats/{chat_id}").json()

    def update_chat_name(self, chat_id: int, name: str) -> Dict[str, Any]:
        return self._request("PATCH", f"/chats/{chat_id}", {"name": name}).json()

    def delete_chat(self, chat_id: int) -> None:
        self._request("DELETE", f"/chats/{chat_id}")

    def list_messages(self, chat_id: int) -> List[Dict[str, Any]]:
        return self._request("GET", f"/chats/{chat_id}/messages").json()

    def create_message(
        self,
        chat_id: int,
        role: str,
        content: str,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        payload = {"role": role, "content": content}
        if meta is not None:
            payload["meta"] = meta
        return self._request("POST", f"/chats/{chat_id}/messages", payload).json()
