"""One chat turn, paused before provider writes and resumed once on approval."""

import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from time import monotonic

import github_commands
import read_commands
import selections
import requests
from config import settings
from overview import shortcut_markdown, shortcut_read
from services import ApiClient, BertClient, HistoryClient, LlmClient, MapperClient
from services.api_client import WRITE_ENDPOINTS, Unavailable, destination, jira_project, provider_scope
from services.history_client import history_owner

history = HistoryClient()
bert = BertClient()
mapper = MapperClient()
api = ApiClient()
llm = LlmClient()
SERVICE_ERRORS = (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, RuntimeError)
_CREDENTIAL_FIELD = re.compile(
    r"password|authorization|cookie|secret|token$|api[_-]?key|headers?", re.IGNORECASE
)
_CREDENTIALS = tuple(
    value
    for value in (
        settings.api_basic_password,
        settings.history_basic_password,
        settings.bert_api_token,
        settings.mapper_api_token,
        settings.llm_api_token,
    )
    if value
)


@dataclass
class Turn:
    chat_id: int
    prompt: str
    intent: str
    ref_date: str
    endpoint: str
    body: dict
    meta: dict
    binding: tuple[str, str, bytes | None] = field(repr=False)


class Confirmations:
    """Single worker. Restart invalidates pending writes without executing them."""

    def __init__(self):
        self._lock = Lock()
        self._items: dict[str, tuple[float, Turn]] = {}

    def add(self, turn: Turn) -> str:
        with self._lock:
            now = monotonic()
            self._items = {
                key: item
                for key, item in self._items.items()
                if item[0] > now and (item[1].chat_id, item[1].binding[0]) != (turn.chat_id, turn.binding[0])
            }
            if len(self._items) >= 128:
                self._items.pop(next(iter(self._items)))
            token = secrets.token_urlsafe(32)
            self._items[token] = (now + 300, turn)
            return token

    def take(self, chat_id: int, token: str, binding: tuple[str, str, bytes | None]) -> Turn | None:
        with self._lock:
            item = self._items.get(token)
            if item is None or item[1].chat_id != chat_id or item[1].binding != binding:
                return None
            del self._items[token]
            return item[1] if item[0] > monotonic() else None

    def discard(self, chat_id: int):
        user = history_owner.get()
        with self._lock:
            self._items = {
                key: item for key, item in self._items.items()
                if (item[1].chat_id, item[1].binding[0]) != (chat_id, user)
            }


pending = Confirmations()


def public_data(value):
    """Exclude credential fields, including any from older history entries."""
    if isinstance(value, dict):
        return {key: public_data(item) for key, item in value.items() if not _CREDENTIAL_FIELD.search(key)}
    if isinstance(value, list):
        return [public_data(item) for item in value]
    if isinstance(value, str):
        for credential in _CREDENTIALS:
            value = value.replace(credential, "[redacted]")
    return value


def line(event: dict) -> bytes:
    return (json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def status(name):
    return line({"type": "status", "phase": name})


def phase(name, request, response, seconds):
    return line(
        {
            "type": "phase",
            "phase": name,
            "request": public_data(request),
            "response": public_data(response),
            "ms": round(seconds * 1000, 2),
        }
    )


def finish(chat_id: int, content: str, meta: dict) -> bytes:
    message = {"role": "assistant", "content": content, "meta": public_data(meta)}
    try:
        history.create_message(chat_id, **message)
    except SERVICE_ERRORS:
        return line(
            {
                "type": "error",
                "message": "Reply could not be saved. Check history and the provider before retrying.",
            }
        )
    return line({"type": "done", "message": message})


def fail(chat_id, stage, message):
    meta = {"error": {"phase": stage, "detail": message}}
    if message == github_commands.RESOURCE_HELP:
        meta["clarify"] = "github_pulls"
    try:
        history.create_message(
            chat_id, role="assistant", content=message, meta=meta
        )
    except SERVICE_ERRORS:
        message += " Chat history could not be updated."
    return line({"type": "error", "message": message})


def run_shortcut(chat_id: int, shortcut: str):
    yield status("api")
    try:
        result, rows = shortcut_read(shortcut)
        yield phase(
            "api",
            {"endpoint": result.endpoint, "body": result.request_body},
            {"status_code": result.status_code, "body": {"items": rows}},
            result.latency_seconds,
        )
        if rows is None:
            yield fail(chat_id, "api", f"Could not load {shortcut} results (HTTP {result.status_code}).")
            return
        meta = {
            "shortcut": shortcut,
            "api": {
                "endpoint": result.endpoint,
                "status_code": result.status_code,
                "latency_seconds": result.latency_seconds,
                "error": None,
            },
        }
        content = shortcut_markdown(shortcut, rows, result.request_body.get("owner", ""))
        selections.remember(meta, chat_id, shortcut, [row["id"] for row in rows],
                            statuses=[row.get("status") for row in rows])
        yield finish(chat_id, public_data(content), meta)
    except Unavailable as exc:
        yield fail(chat_id, "api", str(exc))
    except SERVICE_ERRORS:
        yield fail(chat_id, "api", "Live results are unavailable. Try refreshing the overview.")


_COMMENT = "/jira/issues/comments:add"
_COMMENT_PREFIX = re.compile(
    r"^(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?(?:(?:add|post|leave)\s+(?:a\s+)?)?comment\s+(?:to|on)\s+"
    r"(?:(?:the\s+)?jira\s+)?(?:(?:issue|ticket)\s+)?",
    re.I | re.ASCII,
)
_COMMENT_FIELDS = re.compile(
    r"(?P<key>[A-Z][A-Z0-9_]*-[1-9][0-9]*)[ \t]*:\s*(?P<text>.+)",
    re.I | re.ASCII | re.DOTALL,
)


def requested_mapping(prompt: str, predicted: dict) -> dict | None:
    """Treat the issue key and text as user input, never generated values."""
    prefix = _COMMENT_PREFIX.match(prompt)
    target = prompt[prefix.end():] if prefix else ""
    jira_target = prefix and (
        "jira" in prefix[0].lower() or re.match(r"[A-Z][A-Z0-9_]*-\d+", target, re.I | re.ASCII)
    )
    if not jira_target and predicted.get("endpoint") != _COMMENT:
        return github_commands.from_model(prompt, predicted)
    fields = _COMMENT_FIELDS.fullmatch(target)
    if not fields or not fields["text"].strip():
        return None
    key = fields["key"].upper()
    if key.split("-")[0] != jira_project():
        return None
    return {"endpoint": _COMMENT, "issue_id": key, "body": fields["text"].strip()}


def _submit(turn: Turn):
    if turn.endpoint not in WRITE_ENDPOINTS:
        yield from execute(turn)
        return
    if public_data(turn.body) != turn.body:
        yield fail(turn.chat_id, "mapper", "The proposed change contains private fields and cannot be confirmed.")
        return
    yield line({
        "type": "confirm",
        "destination": public_data(destination(turn.endpoint, turn.body)),
        "token": pending.add(turn),
        "endpoint": turn.endpoint,
        "body": turn.body,
    })


def ask(chat_id: int, prompt: str, shortcut: str | None = None):
    try:
        history.create_message(
            chat_id,
            role="user",
            content=prompt,
            meta={"type": "user", "timestamp": datetime.now(timezone.utc).isoformat()},
        )
    except SERVICE_ERRORS:
        yield line(
            {"type": "error", "message": "Could not save your question. Check that the chat still exists."}
        )
        return
    pending.discard(chat_id)
    if shortcut:
        yield from run_shortcut(chat_id, shortcut)
        return
    stage = "bert"
    try:
        if selections.BRIEF.fullmatch(read_commands.clean(prompt)):
            yield status("api")
            content, meta = selections.brief()
            yield finish(chat_id, public_data(content), meta)
            return
        selected = selections.resolve(prompt, chat_id, lambda: history.list_messages(chat_id))
        if isinstance(selected, tuple):
            yield finish(chat_id, public_data(selected[0]), selected[1])
            return
        if selected:
            endpoint, body = api.prepare_mapping(selected)
            source = "github" if endpoint == selections.DETAIL else "jira"
            yield from execute(Turn(
                chat_id, prompt, source + "_context", datetime.now(timezone.utc).isoformat(),
                endpoint, body, {"source": source, "selected": True}, provider_scope.get().binding,
            ))
            return
        command = github_commands.parse(prompt)
        match = None if command else read_commands.shortcut(prompt)
        if match:
            if match not in provider_scope.get().accounts:
                raise Unavailable("Connect the requested service first.")
            yield from run_shortcut(chat_id, match)
            return
        read = None if command else (
            read_commands.assigned_tasks(prompt)
            or read_commands.issue_read(prompt, lambda: history.list_messages(chat_id))
            or read_commands.comments(prompt, lambda: history.list_messages(chat_id))
        )
        if read:
            endpoint, body = api.prepare_mapping(read)
            yield from execute(Turn(
                chat_id, prompt, "jira_context", datetime.now(timezone.utc).isoformat(),
                endpoint, body, {"source": "jira"}, provider_scope.get().binding,
            ))
            return
        if command:
            endpoint, body = api.prepare_mapping(command)
            intent = "github_action" if endpoint == github_commands.COMMENT else "github_context"
            yield from _submit(Turn(
                chat_id, prompt, intent, datetime.now(timezone.utc).isoformat(), endpoint, body,
                {"source": "github"}, provider_scope.get().binding,
            ))
            return
        yield status(stage)
        try:
            prediction = bert.infer_intent(prompt)
        except requests.HTTPError as error:
            if error.response is not None and error.response.status_code == 422:
                yield fail(chat_id, stage, "Please shorten the request and ask about one task at a time. No changes were made.")
                return
            raise
        yield phase(stage, {"text": prompt, "top_k": None}, prediction.raw, prediction.latency_seconds)
        # Resolve a literal comment independently of the model, while
        # retaining the prediction for the conversation and feedback trace.
        comment = requested_mapping(prompt, {"endpoint": _COMMENT}) if _COMMENT_PREFIX.match(prompt) else None
        explicit = "jira_action" if comment else read_commands.jira_intent(prompt)
        intent = explicit or prediction.prediction
        if not intent:
            yield fail(chat_id, stage, "No intent detected. Try describing one task at a time.")
            return

        stage = "mapper"
        yield status(stage)
        result = mapper.infer_mapping(
            intent=intent,
            prompt=prompt,
            ref_date=datetime.now(timezone.utc),
            max_new_tokens=256,
        )
        request = {
            "intent": intent,
            "prompt": prompt,
            "ref_date": result.ref_date_iso,
            "max_new_tokens": 256,
        }
        yield phase(stage, request, result.raw, result.latency_seconds)
        if not comment and not isinstance(result.output_json, dict):
            hint = "The mapper could not identify an action. Try a more specific request."
            if intent in ("jira_context", "jira_action"):
                hint = ("Specify one Jira request with a title, search term or issue key. "
                        "For a comment use 'Comment on PROJECT-123: Your text'. No changes were made.")
            yield fail(chat_id, stage, hint)
            return
        mapping = comment or requested_mapping(prompt, result.output_json)
        if mapping is None:
            example = (jira_project() or "PROJECT") + "-123"
            yield fail(
                chat_id, stage,
                "Use one issue from this project, then a colon and the exact comment. "
                f"Try `Comment on {example}: Ready for review.` No changes were made.",
            )
            return
        if explicit and (not str(mapping.get("endpoint")).startswith("/jira/")
                         or (mapping["endpoint"] in WRITE_ENDPOINTS) != (explicit == "jira_action")):
            raise Unavailable("The proposed action did not match the Jira request. No changes were made.")
        read_commands.validate(prompt, mapping)
        endpoint, body = api.prepare_mapping(mapping)
        meta = {
            "bert": {
                "intent": prediction.prediction,
                "latency_seconds": prediction.latency_seconds,
                "error": None,
            },
            "mapper": {
                "mapping": mapping,
                "ref_date": result.ref_date_iso,
                "latency_seconds": result.latency_seconds,
                "error": None,
            },
        }
        if mapping != result.output_json:
            meta["mapper"]["model_mapping"] = result.output_json
        if explicit:
            meta["mapper"]["explicit_intent"] = explicit
        turn = Turn(
            chat_id, prompt, intent, result.ref_date_iso, endpoint, body, meta,
            provider_scope.get().binding,
        )
    except Unavailable as exc:
        yield fail(chat_id, "api", str(exc))
        return
    except SERVICE_ERRORS:
        message = (
            "Intent detection failed. Check BERT availability."
            if stage == "bert"
            else "The mapper did not produce a supported action. Check the request and integration settings."
        )
        yield fail(chat_id, stage, message)
        return
    yield from _submit(turn)


def confirm(chat_id: int, token: str, approve: bool):
    turn = pending.take(chat_id, token, provider_scope.get().binding)
    if not turn:
        yield line(
            {
                "type": "error",
                "message": "Confirmation expired or already used. Check the provider before trying again.",
            }
        )
    elif not approve:
        turn.meta["api"] = {"endpoint": turn.endpoint, "cancelled": True}
        yield finish(chat_id, "Cancelled. No changes were made.", turn.meta)
    else:
        yield from execute(turn)


_END_TOKEN = r"(?:</?\|assistant\|?>|<\|(?:im_end|endoftext|eot_id)\|>|</s>)"
# Keep a partial token at the end of one packet until the next packet arrives.
_TRAILING_MARKERS = re.compile(rf"(?:{_END_TOKEN}\s*)+(?:<[^<>]{{0,30}})?\Z|<[^<>]{{0,30}}\Z", re.I)
_COMPLETE_MARKERS = re.compile(rf"(?:{_END_TOKEN}\s*)+\Z", re.I)
_ASSISTANT_MARKER = "</|assistant|>"


def _truncated_marker(tail):
    # The model can stop at its token cap in the middle of a delimiter.
    final = tail[tail.rfind("<"):].strip().lower()
    return final.startswith("</|") and _ASSISTANT_MARKER.startswith(final)


def clean_chunks(chunks):
    tail = ""
    for chunk in chunks:
        combined = tail + chunk
        match = _TRAILING_MARKERS.search(combined)
        cut = match.start() if match else len(combined)
        if cut:
            yield combined[:cut]
        tail = combined[cut:]
    if tail and not _COMPLETE_MARKERS.fullmatch(tail) and not _truncated_marker(tail):
        yield tail


def display_messages(rows):
    """Apply the same output formatting to older replies without updating the database."""
    for row in rows:
        if row.get("role") == "assistant" and isinstance(row.get("content"), str):
            source = row["content"]
            clean = "".join(clean_chunks([source]))
            if clean != source:
                row = {**row, "content": clean.rstrip()}
        yield row


def execute(turn: Turn):
    stage = "api"
    write = turn.endpoint in WRITE_ENDPOINTS
    try:
        yield status(stage)
        result = api.call_from_mapping({"endpoint": turn.endpoint, **turn.body})
        code = result.status_code
        ok = (
            200 <= code < 300
            and isinstance(result.response_json, dict)
            and "upstream" in result.response_json
        )
        response = public_data(result.response_json["upstream"]) if ok else None
        # A diagnostic phase is already visible to the caller. Verify the
        # selected repository and number before sending any of its data.
        selected_reply = None
        if ok and turn.endpoint == selections.DETAIL:
            selected_reply = selections.record(turn, response)
        if ok and turn.endpoint == "/jira/issues:search" and "issue_id" in turn.body:
            read_commands.require_issue(response, turn.body["issue_id"])
            turn.meta.update(read_scope=read_commands.scope_tag(), read_issue=turn.body["issue_id"])
        if (ok and turn.endpoint == "/jira/issues:search" and turn.body.get("assigned_to_me")
                and (not isinstance(response, dict) or response.get("assigned_to_me") is not True)):
            # A rolled-back API can silently ignore newer search fields.
            raise Unavailable("Jira did not confirm the assignee filter. No results were shown.")
        yield phase(
            stage,
            {"endpoint": turn.endpoint, "body": turn.body},
            {"status_code": code, "body": {"upstream": response} if ok else {}},
            result.latency_seconds,
        )
        if not ok:
            message = f"The integration returned an unexpected response (HTTP {code})."
            if code in (401, 403):
                message = f"Integration access denied (HTTP {code}). Check the service credentials and permissions."
            if write:
                message += " Verify the provider before retrying."
            yield fail(turn.chat_id, stage, message)
            return
        turn.meta["api"] = {
            "endpoint": turn.endpoint,
            "status_code": code,
            "latency_seconds": result.latency_seconds,
            "error": None,
        }
        answer = read_commands.grounded(turn.endpoint, turn.body, response, turn.meta.get("source") == "github")
        if turn.endpoint != selections.DETAIL:
            answer = selections.record(turn, response) or answer
        else:
            answer = selected_reply or answer
        if answer is not None:
            if turn.endpoint == read_commands.COMMENTS:
                turn.meta.update(read_scope=read_commands.scope_tag(), read_issue=turn.body["issue_id"])
            yield finish(turn.chat_id, public_data(answer), turn.meta)
            return
        if turn.endpoint in (_COMMENT, github_commands.COMMENT):
            if turn.endpoint == _COMMENT:
                provider, key = "Jira", turn.body["issue_id"]
            else:
                provider = "GitHub"
                key = f"{turn.body['owner']}/{turn.body['repo']}#{turn.body['pull_number']}"
            if isinstance(response, dict) and response.get("body") == turn.body["body"]:
                receipt = f"{provider} confirmed your comment on **{key}**."
            else:
                receipt = f"{provider} accepted the request. Check the comment on **{key}** before retrying."
            yield finish(turn.chat_id, receipt, turn.meta)
            return

        stage = "llm"
        yield status(stage)
        payload = {
            "input": {
                "prompt": turn.prompt,
                "ref_date": turn.ref_date,
                "intent": turn.intent,
                "errors": {"bert": None, "mapper": None, "api": None},
                "api": {"response": response, "endpoint": turn.endpoint, "status_code": code},
            },
            "output": "",
        }
        start = monotonic()
        text = []
        issue = read_commands.requested_issue(turn.prompt, turn.endpoint, response)
        for chunk in clean_chunks(llm.stream_summarization(payload)):
            if chunk:
                text.append(chunk)
                if issue is None:
                    yield line({"type": "delta", "text": chunk})
        content = "".join(text).rstrip()
        if not content.strip():
            raise ValueError("Empty summary")
        elapsed = monotonic() - start
        turn.meta["llm"] = {"latency_seconds": elapsed, "error": None}
        if issue is not None:
            answer = read_commands.checked_issue_answer(issue, content)
            turn.meta["llm"]["issue_key_corrected"] = answer != content
            content = answer
            yield line({"type": "delta", "text": content})
        yield phase(stage, payload, {"text": content}, elapsed)
        yield finish(turn.chat_id, content, turn.meta)
    except Unavailable as exc:
        yield fail(turn.chat_id, "api", str(exc))
    except SERVICE_ERRORS:
        message = (
            "The integration could not be reached."
            if stage == "api"
            else "The summarizer could not finish the reply."
        )
        if write:
            message += " The provider may already have applied this change. Check before retrying."
        yield fail(turn.chat_id, stage, message)

def private_notes(chat_id: int, prompt: str):
    """Member chats can summarize their own notes without any provider access."""
    try:
        history.create_message(chat_id, role="user", content=prompt, meta={"type": "user"})
    except SERVICE_ERRORS:
        yield line({"type": "error", "message": "Could not save your notes."})
        return
    pending.discard(chat_id)
    yield status("llm")
    start = monotonic()
    payload = {
        "input": {
            "prompt": "Summarize these meeting notes. Preserve names, decisions and action items.",
            "ref_date": datetime.now(timezone.utc).isoformat(),
            "intent": "meeting_notes",
            "errors": {"bert": None, "mapper": None, "api": None},
            "api": {"response": {"notes": prompt}, "endpoint": "local_notes", "status_code": 200},
        },
        "output": "",
    }
    try:
        text = []
        for chunk in clean_chunks(llm.stream_summarization(payload)):
            if chunk:
                text.append(chunk)
                yield line({"type": "delta", "text": chunk})
        summary = "".join(text).strip()
        if not summary:
            raise ValueError("Empty summary")
        yield finish(chat_id, summary, {"llm": {"latency_seconds": monotonic() - start}})
    except SERVICE_ERRORS:
        yield fail(chat_id, "llm", "The model could not finish summarizing these notes.")
