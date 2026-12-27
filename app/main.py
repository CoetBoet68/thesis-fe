"""Same-origin HTTP interface for the meeting workspace."""

import ipaddress
from contextlib import asynccontextmanager
import os
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import requests
import auth
import connections
from fastapi import APIRouter, Depends, HTTPException, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from overview import overview
from services.api_client import Scope, provider_scope
from services.history_client import history_owner
from pipeline import private_notes, ask, bert, confirm, display_messages, history, mapper, pending, public_data
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    StrictBool,
    StringConstraints,
)

@asynccontextmanager
async def lifespan(app):
    auth.init_auth()
    connections.init_connections()
    yield


async def identity(user: auth.User = Depends(auth.require_user)):
    # ASGI tasks, including streaming workers, receive independent context.
    context = history_owner.set(user.id)
    try:
        yield user
    finally:
        history_owner.reset(context)


def owner_only(user: auth.User = Depends(identity)):
    if not user.is_owner:
        raise HTTPException(403, "Only the workspace owner can save training examples.")


def current_scope(request: Request, user: auth.User = Depends(identity)) -> Scope:
    snapshot = connections.snapshot(user)
    revisions = request.headers.getlist("X-Connections-Revision")
    if revisions != [snapshot["revision"]] and (revisions or snapshot["revision"] != "initial"):
        raise HTTPException(409, "Connections changed. Refresh and retry.")
    return Scope.from_snapshot(user, snapshot, auth._cookie_digest(request))


async def scoped(scope: Scope = Depends(current_scope)):
    token = provider_scope.set(scope)
    try:
        yield scope
    finally:
        provider_scope.reset(token)


workspace = APIRouter(dependencies=[Depends(identity)])
app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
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
            path = request.scope["path"]
            if (
                path.startswith("/api/connections/")
                and not (request.method == "POST" and path in {
                    "/api/connections/github/finish",
                    "/api/connections/jira/finish",
                    "/api/connections/calendar/finish",
                })
                and "X-Workspace-User" not in request.headers
            ):
                return JSONResponse({"detail": "Refresh the signed-in workspace."}, status_code=401)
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


def scope_check(chat_id: int | None = None):
    # Old history images do not enforce ownership. Check capability before any mutation.
    result = service_call(history.get_chat, chat_id) if chat_id else service_call(history.list_chats)
    if isinstance(result, Response):
        raise HTTPException(result.status_code, "History is unavailable for this account.")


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


@workspace.get("/api/chats")
def list_chats():
    return service_call(history.list_chats)


@workspace.post("/api/chats")
def create_chat(chat: Chat):
    scope_check()
    return service_call(history.create_chat, chat.name)


@workspace.patch("/api/chats/{chat_id}")
def rename_chat(chat_id: PositiveInt, chat: Chat):
    scope_check(chat_id)
    return service_call(history.update_chat_name, chat_id, chat.name)


@workspace.delete("/api/chats/{chat_id}")
def delete_chat(chat_id: PositiveInt):
    scope_check(chat_id)
    error = service_call(history.delete_chat, chat_id)
    if isinstance(error, Response):
        return error
    pending.discard(chat_id)
    return Response(status_code=204)


@workspace.get("/api/chats/{chat_id}/messages")
def messages(chat_id: PositiveInt):
    rows = service_call(history.list_messages, chat_id)
    return list(display_messages(rows)) if isinstance(rows, list) else rows


def stream(events):
    return StreamingResponse(events, media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})


@workspace.post("/api/chats/{chat_id}/ask")
def ask_question(chat_id: PositiveInt, question: AskBody, scope: Scope = Depends(scoped)):
    scope_check(chat_id)
    if question.shortcut and question.shortcut not in scope.accounts:
        raise HTTPException(403, "Connect this provider and select a destination first.")
    if not scope.accounts:
        return stream(private_notes(chat_id, question.prompt))
    return stream(ask(chat_id, question.prompt, question.shortcut))


@workspace.post("/api/chats/{chat_id}/confirm")
def decide(chat_id: PositiveInt, decision: Decision, scope: Scope = Depends(scoped)):
    if not scope.accounts:
        raise HTTPException(403, "No provider is connected to this account.")
    scope_check(chat_id)
    return stream(confirm(chat_id, decision.token, decision.approve))


def training(method, example):
    try:
        saved = method(**example.model_dump())
    except requests.HTTPError as error:
        code = error.response.status_code if error.response is not None else None
        if code == 409:
            return JSONResponse({"detail": "A different correction already exists for this input. Review it before retrying."}, status_code=409)
        if code == 422:
            return JSONResponse({"detail": "Check the label, endpoint and required fields for this training example."}, status_code=422)
        return JSONResponse({"detail": "The training service could not save the example."}, status_code=502)
    except (requests.RequestException, ValueError, TypeError):
        return JSONResponse({"detail": "The training service could not save the example."}, status_code=502)
    if not isinstance(saved, dict):
        return JSONResponse({"detail": "Unexpected training service response."}, status_code=502)
    return {"id": public_data(saved.get("id"))}


@workspace.post("/api/training/bert", dependencies=[Depends(owner_only)])
def train_bert(example: BertExample):
    return training(bert.add_training_example, example)


@workspace.post("/api/training/mapper", dependencies=[Depends(owner_only)])
def train_mapper(example: MapperExample):
    return training(mapper.add_training_example, example)


@workspace.get("/api/overview")
def get_overview(scope: Scope = Depends(scoped)):
    if not scope.accounts:
        raise HTTPException(403, "No provider is connected to this account.")
    return public_data(overview())


app.include_router(auth.router)
app.include_router(connections.router)
app.include_router(workspace)

if dist.is_dir():
    app.mount("/", StaticFiles(directory=dist, html=True), name="workspace")
