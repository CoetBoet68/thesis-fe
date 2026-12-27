from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


PROVIDER_API_ORIGIN = "https://thesis-api.assistant.svc.cluster.local"
HISTORY_ORIGIN = "https://thesis-history.assistant.svc.cluster.local"
BERT_ORIGIN = "https://thesis-bert.assistant.svc.cluster.local"
MAPPER_ORIGIN = "https://thesis-mapper.assistant.svc.cluster.local"
LLM_ORIGIN = "https://thesis-llm.assistant.svc.cluster.local"


@dataclass
class Settings:
    bert_base_url: str = os.getenv("BERT_BASE_URL", BERT_ORIGIN)
    mapper_base_url: str = os.getenv("MAPPER_BASE_URL", MAPPER_ORIGIN)
    api_base_url: str = os.getenv("API_BASE_URL", PROVIDER_API_ORIGIN)

    api_basic_user: str | None = os.getenv("API_BASIC_USER")
    api_basic_password: str | None = os.getenv("API_BASIC_PASSWORD")

    bert_api_token: str | None = os.getenv("BERT_API_TOKEN")
    mapper_api_token: str | None = os.getenv("MAPPER_API_TOKEN")

    bert_auth_header: str = os.getenv("BERT_AUTH_HEADER", "X-API-Key")
    mapper_auth_header: str = os.getenv("MAPPER_AUTH_HEADER", "X-API-Key")

    llm_base_url: str = os.getenv("LLM_BASE_URL", LLM_ORIGIN)
    llm_api_token: str | None = os.getenv("LLM_API_TOKEN")
    llm_auth_header: str = os.getenv("LLM_AUTH_HEADER", "X-API-Key")

    history_base_url: str = os.getenv("HISTORY_BASE_URL", HISTORY_ORIGIN)
    history_basic_user: str | None = os.getenv("HISTORY_BASIC_USER")
    history_basic_password: str | None = os.getenv("HISTORY_BASIC_PASSWORD")

    request_timeout_seconds: int = int(os.getenv("REQUEST_TIMEOUT_SECONDS", "20"))


settings = Settings()
