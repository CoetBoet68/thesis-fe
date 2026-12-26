from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List

from dotenv import load_dotenv

load_dotenv()


def _split_list(value: str | None) -> List[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


@dataclass
class Settings:
    bert_base_url: str = os.getenv("BERT_BASE_URL", "http://thesis-bert.assistant.svc.cluster.local")
    mapper_base_url: str = os.getenv("MAPPER_BASE_URL", "http://thesis-mapper.assistant.svc.cluster.local")
    api_base_url: str = os.getenv("API_BASE_URL", "http://thesis-api.assistant.svc.cluster.local")

    api_basic_user: str | None = os.getenv("API_BASIC_USER")
    api_basic_password: str | None = os.getenv("API_BASIC_PASSWORD")

    bert_api_token: str | None = os.getenv("BERT_API_TOKEN")
    mapper_api_token: str | None = os.getenv("MAPPER_API_TOKEN")

    bert_auth_header: str = os.getenv("BERT_AUTH_HEADER", "X-API-Key")
    mapper_auth_header: str = os.getenv("MAPPER_AUTH_HEADER", "X-API-Key")

    llm_base_url: str = os.getenv("LLM_BASE_URL", "http://thesis-llm.assistant.svc.cluster.local")
    llm_api_token: str | None = os.getenv("LLM_API_TOKEN")
    llm_auth_header: str = os.getenv("LLM_AUTH_HEADER", "X-API-Key")

    history_base_url: str = os.getenv(
        "HISTORY_BASE_URL", "http://thesis-history.assistant.svc.cluster.local"
    )
    history_basic_user: str | None = os.getenv("HISTORY_BASIC_USER")
    history_basic_password: str | None = os.getenv("HISTORY_BASIC_PASSWORD")

    jira_base_url: str = os.getenv("JIRA_BASE_URL", "https://it-assistant.atlassian.net")
    jira_project_key: str | None = os.getenv("JIRA_PROJECT_KEY")
    github_owner: str | None = os.getenv("GITHUB_OWNER")
    gcal_calendar_id: str = os.getenv("GCAL_CALENDAR_ID", "primary")
    default_meeting_location: str | None = os.getenv("DEFAULT_MEETING_LOCATION")
    attendees_raw: str | None = os.getenv("DEFAULT_ATTENDEES")
    default_attendees: List[str] = field(default_factory=list)

    request_timeout_seconds: int = int(os.getenv("REQUEST_TIMEOUT_SECONDS", "20"))

    def __post_init__(self) -> None:
        self.default_attendees = _split_list(self.attendees_raw)


settings = Settings()
