"""Same-origin HTTP interface for the meeting workspace."""

import ipaddress
import os
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import requests
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from overview import overview
from pipeline import ask, bert, confirm, display_messages, history, mapper, pending, public_data
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    StrictBool,
    StringConstraints,
)

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
dist = Path(__file__).resolve().parents[1] / "ui" / "dist"
hosts = {"localhost", "it-assistant.dev", "it-assistant.dev."}
hosts.update(
    host.strip().lower() for host in os.getenv("FRONTEND_ALLOWED_HOSTS", "").split(",") if host.strip()
)


def same_origin(request: Request) -> bool:
    # Validate the original Host. Cloudflare terminates HTTPS before the internal HTTP hop.
    headers = request.headers
    if len(headers.getlist("host")) != 1 or len(headers.getlist("origin")) > 1:
        return False
    host = headers["host"].lower()
    try:
        parts = urlsplit("//" + host)
        if not parts.hostname or parts.netloc != host or parts.username is not None or parts.port == 0:
            return False
        if parts.hostname not in hosts:
            ipaddress.ip_address(parts.hostname)
    except ValueError:
        return False
    if headers.get("sec-fetch-site", "none") not in {"same-origin", "none"}:
        return False
    origin = headers.get("origin")
    if origin is None or origin.lower() == f"https://{host}":
        return True
    return (
        request.url.scheme == "http"
        and parts.hostname.rstrip(".") != "it-assistant.dev"
        and origin.lower() == f"http://{host}"
    )


@app.middleware("http")
async def protect_api(request: Request, call_next):
    api_route = request.scope["path"].startswith("/api/")
    if api_route:
        if not same_origin(request):
            return JSONResponse({"detail": "Open the workspace on its original host."}, status_code=403)
        if request.method in {"POST", "PATCH", "PUT", "DELETE"}:
            length = request.headers.get("content-length", "0")
            if (
                not length.isascii()
                or not length.isdecimal()
                or len(length) > 10
                or int(length) > 256 * 1024
            ):
                return JSONResponse({"detail": "Request is too large."}, status_code=413)
            bodyless_delete = request.method == "DELETE" and not await request.body()
            if (
                not bodyless_delete
                and request.headers.get("content-type", "").split(";")[0].strip().lower()
                != "application/json"
            ):
                return JSONResponse({"detail": "Send an application/json body."}, status_code=415)
            if len(await request.body()) > 256 * 1024:
                return JSONResponse({"detail": "Request is too large."}, status_code=413)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if api_route:
        response.headers["Cache-Control"] = "no-store, no-transform"
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    return JSONResponse(
        {"detail": "Invalid request. Check the required fields and lengths."}, status_code=422
    )


def service_call(method, *args, **kwargs):
    try:
        return public_data(method(*args, **kwargs))
    except (requests.RequestException, ValueError, TypeError) as error:
        if (
            isinstance(error, requests.HTTPError)
            and error.response is not None
            and error.response.status_code == 404
        ):
            return JSONResponse({"detail": "The requested record was not found."}, status_code=404)
        return JSONResponse(
            {"detail": "The service could not complete the request. Check its availability."},
            status_code=502,
        )


class Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Chat(Fields):
    name: str = Field(min_length=1, max_length=255)


class Question(Fields):
    prompt: str = Field(min_length=1, max_length=16000)


class AskBody(Question):
    shortcut: Literal["jira", "github", "calendar"] | None = None


class Decision(Fields):
    token: str = Field(min_length=1, max_length=128)
    approve: StrictBool


Label = Annotated[str, StringConstraints(min_length=1, max_length=255)]


class BertExample(Question):
    label: Label


class MapperExample(Question):
    ref_date: datetime
    intent: Label
    target: dict = Field(min_length=1)


@app.get("/_stcore/health", response_class=PlainTextResponse)
def health():
    return "ok"


@app.get("/api/chats")
def list_chats():
    return service_call(history.list_chats)


@app.post("/api/chats")
def create_chat(chat: Chat):
    return service_call(history.create_chat, chat.name)


@app.patch("/api/chats/{chat_id}")
def rename_chat(chat_id: PositiveInt, chat: Chat):
    return service_call(history.update_chat_name, chat_id, chat.name)


@app.delete("/api/chats/{chat_id}")
def delete_chat(chat_id: PositiveInt):
    error = service_call(history.delete_chat, chat_id)
    if isinstance(error, Response):
        return error
    pending.discard(chat_id)
    return Response(status_code=204)


@app.get("/api/chats/{chat_id}/messages")
def messages(chat_id: PositiveInt):
    rows = service_call(history.list_messages, chat_id)
    return list(display_messages(rows)) if isinstance(rows, list) else rows


def stream(events):
    return StreamingResponse(events, media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})


@app.post("/api/chats/{chat_id}/ask")
def ask_question(chat_id: PositiveInt, question: AskBody):
    return stream(ask(chat_id, question.prompt, question.shortcut))


@app.post("/api/chats/{chat_id}/confirm")
def decide(chat_id: PositiveInt, decision: Decision):
    return stream(confirm(chat_id, decision.token, decision.approve))


def training(method, example):
    saved = service_call(method, **example.model_dump())
    if isinstance(saved, Response):
        return saved
    if not isinstance(saved, dict):
        return JSONResponse({"detail": "Unexpected training service response."}, status_code=502)
    return {"id": saved.get("id")}


@app.post("/api/training/bert")
def train_bert(example: BertExample):
    return training(bert.add_training_example, example)


@app.post("/api/training/mapper")
def train_mapper(example: MapperExample):
    return training(mapper.add_training_example, example)


@app.get("/api/overview")
def get_overview():
    return public_data(overview())


if dist.is_dir():
    app.mount("/", StaticFiles(directory=dist, html=True), name="workspace")
