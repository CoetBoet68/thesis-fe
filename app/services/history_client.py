from __future__ import annotations

from contextvars import ContextVar
from typing import Any, Dict, List, Optional

import config
import requests
from requests.auth import HTTPBasicAuth
from services.http import require_success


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
        self.base_url = (base_url or s.history_base_url).rstrip("/")
        self.user = user or s.history_basic_user
        self.password = password or s.history_basic_password
        self.timeout = timeout_seconds or s.request_timeout_seconds
        self.auth: Optional[HTTPBasicAuth]
        if self.user and self.password:
            self.auth = HTTPBasicAuth(self.user, self.password)
        else:
            self.auth = None

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def create_chat(self, name: Optional[str] = None) -> Dict[str, Any]:
        payload: Dict[str, Any] = {}
        if name is not None:
            payload["name"] = name
        resp = requests.post(
            self._url("/chats"),
            json=payload or {},
            headers={"X-Workspace-Owner": history_owner.get()},
            auth=self.auth,
            allow_redirects=False,
            timeout=self.timeout,
        )
        require_scoped(resp)
        return resp.json()

    def list_chats(self) -> List[Dict[str, Any]]:
        resp = requests.get(
            self._url("/chats"),
            headers={"X-Workspace-Owner": history_owner.get()},
            auth=self.auth,
            allow_redirects=False,
            timeout=self.timeout,
        )
        require_scoped(resp)
        return resp.json()

    def get_chat(self, chat_id: int) -> Dict[str, Any]:
        resp = requests.get(
            self._url(f"/chats/{chat_id}"),
            headers={"X-Workspace-Owner": history_owner.get()},
            auth=self.auth,
            allow_redirects=False,
            timeout=self.timeout,
        )
        require_scoped(resp)
        return resp.json()

    def update_chat_name(self, chat_id: int, name: str) -> Dict[str, Any]:
        payload = {"name": name}
        resp = requests.patch(
            self._url(f"/chats/{chat_id}"),
            json=payload,
            headers={"X-Workspace-Owner": history_owner.get()},
            auth=self.auth,
            allow_redirects=False,
            timeout=self.timeout,
        )
        require_scoped(resp)
        return resp.json()

    def delete_chat(self, chat_id: int) -> None:
        resp = requests.delete(
            self._url(f"/chats/{chat_id}"),
            headers={"X-Workspace-Owner": history_owner.get()},
            auth=self.auth,
            allow_redirects=False,
            timeout=self.timeout,
        )
        require_scoped(resp)

    def list_messages(self, chat_id: int) -> List[Dict[str, Any]]:
        resp = requests.get(
            self._url(f"/chats/{chat_id}/messages"),
            headers={"X-Workspace-Owner": history_owner.get()},
            auth=self.auth,
            allow_redirects=False,
            timeout=self.timeout,
        )
        require_scoped(resp)
        return resp.json()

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
        resp = requests.post(
            self._url(f"/chats/{chat_id}/messages"),
            json=payload,
            headers={"X-Workspace-Owner": history_owner.get()},
            auth=self.auth,
            allow_redirects=False,
            timeout=self.timeout,
        )
        require_scoped(resp)
        return resp.json()
