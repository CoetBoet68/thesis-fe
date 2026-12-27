"""One chat turn, paused before provider writes and resumed once on approval."""

import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from time import monotonic

import meeting_plan as plan
from collections import Counter
import requests
from config import settings
from overview import _event, _event_time, _github, _jira, _plain
from services import ApiClient, BertClient, HistoryClient, LlmClient, MapperClient
from services.api_client import (
    WRITE_ENDPOINTS,
    Unavailable,
    destination,
    target_for,
    provider_scope,
)
from services.history_client import history_owner

history = HistoryClient()
bert = BertClient()
mapper = MapperClient()
api = ApiClient()
llm = LlmClient()
SERVICE_ERRORS = (
    requests.RequestException,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    RuntimeError,
)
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
                if item[0] > now
                and (item[1].chat_id, item[1].binding[0])
                != (turn.chat_id, turn.binding[0])
            }
            if len(self._items) >= 128:
                self._items.pop(next(iter(self._items)))
            token = secrets.token_urlsafe(32)
            self._items[token] = (now + 300, turn)
            return token

    def take(
        self, chat_id: int, token: str, binding: tuple[str, str, bytes | None]
    ) -> Turn | None:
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
                key: item
                for key, item in self._items.items()
                if (item[1].chat_id, item[1].binding[0]) != (chat_id, user)
            }


pending = Confirmations()


def public_data(value):
    """Exclude credential fields, including any from older history entries."""
    if isinstance(value, dict):
        return {
            key: public_data(item)
            for key, item in value.items()
            if not _CREDENTIAL_FIELD.search(key)
        }
    if isinstance(value, list):
        return [public_data(item) for item in value]
    if isinstance(value, str):
        for credential in _CREDENTIALS:
            value = value.replace(credential, "[redacted]")
    return value


def line(event: dict) -> bytes:
    return (json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n").encode(
        "utf-8"
    )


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


_END_TOKEN = r"(?:</?\|assistant\|?>|<\|(?:im_end|endoftext|eot_id)\|>|</s>)"
# Keep a partial token at the end of one packet until the next packet arrives.
_TRAILING_MARKERS = re.compile(
    rf"(?:{_END_TOKEN}\s*)+(?:<[^<>]{{0,30}})?\Z|<[^<>]{{0,30}}\Z", re.I
)
_COMPLETE_MARKERS = re.compile(rf"(?:{_END_TOKEN}\s*)+\Z", re.I)
_ASSISTANT_MARKER = "</|assistant|>"


def _truncated_marker(tail):
    # The model can stop at its token cap in the middle of a delimiter.
    final = tail[tail.rfind("<") :].strip().lower()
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


def _scope_key(chat_id):
    return {"scope": plan.scope(chat_id)}


def _records(mapping, data):
    """Project provider results before they reach a model, history, diagnostics or Markdown."""
    endpoint = mapping["endpoint"]
    if endpoint == plan.SEARCH:
        target = target_for("jira")
        if any(
            data.get(k) != mapping[k]
            for k in ("assigned_to_me", "work_view", "issue_id")
            if k in mapping
        ):
            raise Unavailable("Jira did not acknowledge the requested filter")
        rows = [_jira(x, target["site"]) for x in data["issues"]]
        if any(
            not x["url"] or not x["id"].startswith(target["project"] + "-")
            for x in rows
        ):
            raise Unavailable("Jira returned another project")
        if "issue_id" in mapping and [x["id"] for x in rows] != [mapping["issue_id"]]:
            raise Unavailable("Jira returned another issue")
        title = {
            "outstanding": "Unfinished issues assigned to you",
            "unassigned_created": "Unassigned unfinished issues you created",
            "recent": "Jira issues you created or were assigned · updated in the last 14 days",
        }.get(
            mapping.get("work_view"),
            "Assigned to you" if mapping.get("assigned_to_me") else "Jira issues",
        )
        if data.get("more"):
            title += " · first page"
        return title, rows, "issue" if "issue_id" in mapping else "issues"
    if endpoint == plan.COMMENTS:
        key = mapping["issue_id"]
        return (
            "Comments on " + key,
            [
                {
                    "title": str(item.get("body") or "")[:500],
                    "id": str(item.get("author") or ""),
                    "status": "",
                }
                for item in data["comments"][:10]
            ],
            None,
        )
    if endpoint in (plan.PULLS, plan.PULL):
        owner = target_for("github")["owner"]
        items = [{**data, "repo": mapping["repo"]}] if endpoint == plan.PULL else data
        rows = [_github(x, owner) for x in items]
        if any(
            not x["url"]
            or (
                "repo" in mapping
                and x["id"].split("#")[0].casefold() != mapping["repo"].casefold()
            )
            for x in rows
        ):
            raise Unavailable("GitHub did not verify the repository")
        if (
            endpoint == plan.PULL
            and rows[0]["id"].casefold()
            != f"{mapping['repo']}#{mapping['pull_number']}".casefold()
        ):
            raise Unavailable("GitHub returned another pull request")
        title = {
            "requested": "Pull requests awaiting your review",
            "required": "Pull requests requiring review",
            "assigned": "Pull requests assigned to you",
            "authored": "Your open pull requests",
            "recent_authored": "Pull requests you authored · updated in the last 14 days",
        }.get(mapping.get("pull_filter"), "GitHub pull requests")
        return title, rows, "pull" if endpoint == plan.PULL else "pulls"
    if endpoint == plan.EVENTS:
        return "Calendar", [_event(item) for item in data["events"]], None
    raise Unavailable("Unsupported read")


def _link(row):
    title = _plain(row["title"])
    text = _plain(row["id"]) if "start" not in row else _plain(_event_time(row))
    if row.get("url"):
        text = f"[{text}]({row['url']})"
    return "- " + " · ".join(s for s in (text, title, _plain(row["status"])) if s)


def _compose(turn, mode, evidence, records="", preview=False):
    """Only generated language is used for answers. Source links remain literal evidence."""
    yield status("llm")
    req = {
        "input": {
            "prompt": public_data(turn.prompt),
            "ref_date": turn.ref_date,
            "intent": turn.intent,
            "errors": {},
            "api": {
                "endpoint": "workspace_assist",
                "status_code": 200,
                "response": {"mode": mode, "evidence": public_data(evidence)},
            },
        }
    }
    if mode == "notes":
        req["input"]["api"] = {
            "endpoint": "local_notes",
            "status_code": 200,
            "response": {"notes": public_data(turn.prompt)},
        }
        req["input"]["prompt"] = (
            "Summarize these meeting notes. Preserve names, decisions and action items."
        )
        req["input"]["intent"] = "meeting_notes"
    start = monotonic()
    answer = "".join(clean_chunks(llm.stream_summarization(req))).strip()
    if not answer or (mode != "notes" and re.search(r"https?://|<[^>]+>", answer)):
        raise Unavailable("No usable model response")
    answer = public_data(answer)
    elapsed = monotonic() - start
    turn.meta["llm"] = {"mode": mode, "latency_seconds": elapsed}
    yield phase("llm", {"mode": mode}, {"text": answer}, elapsed)
    if preview:
        yield line(
            {
                "type": "confirm",
                "preview": answer,
                "token": pending.add(turn),
                "destination": public_data(destination(turn.endpoint, turn.body)),
                "endpoint": turn.endpoint,
                "body": turn.body,
            }
        )
        return
    content = "\n\n".join(x for x in (answer, public_data(records)) if x)
    yield line({"type": "delta", "text": content})
    yield finish(turn.chat_id, content, turn.meta)


def _read(turn, op, calls, context):
    facts = {}
    cards = []
    turn.meta["calls"] = []
    total = 0
    work_items = []
    if op == "draft":
        proposal = calls[0]
        dest = target_for("github")
        if proposal.get("owner", dest["owner"]).casefold() != dest["owner"].casefold():
            raise plan.Missing("a repository in your selected GitHub account")
        if public_data(proposal) != proposal:
            raise plan.Missing("comment text without any credentials")
        calls = [
            dict(
                endpoint=plan.PULLS,
                repo=proposal["repo"],
                state="all",
                sort="updated",
                per_page=5,
            )
        ]
        facts.update(
            {
                "missing": "pull request number for " + proposal["repo"],
                "draft saved": True,
            }
        )
        turn.meta["context"] = dict(
            _scope_key(turn.chat_id), kind="draft", proposal=proposal
        )
        cards.append("**Draft** · " + _plain(proposal["body"]))
    for mapping in calls:
        if mapping["endpoint"] in WRITE_ENDPOINTS:
            raise ValueError("A read cannot execute a write")
        service = mapping["endpoint"].split("/")[1]
        yield status("api")
        try:
            result = api.call_from_mapping(mapping)
            if result.status_code != 200:
                raise Unavailable("Read failed")
            title, rows, kind = _records(mapping, result.response_json["upstream"])
        except SERVICE_ERRORS:
            facts[service + " " + mapping.get("work_view", "")] = "unavailable"
            turn.meta["calls"].append({"mapping": mapping, "available": False})
            continue
        total += result.latency_seconds
        turn.meta["calls"].append(
            {"mapping": mapping, "available": True, "count": len(rows)}
        )
        yield phase("api", mapping, {"items": rows}, result.latency_seconds)
        facts[title] = len(rows)
        if op == "remaining":
            work_items.extend(rows)
        if len(calls) == 1 and rows and kind and op != "draft":
            turn.meta["context"] = dict(
                _scope_key(turn.chat_id),
                kind=kind,
                ids=[x["id"] for x in rows],
                counts=dict(Counter(x["status"] for x in rows)),
            )
        if rows:
            cards.append(f"**{title} ({len(rows)})**\n\n" + "\n".join(map(_link, rows)))
            if len(calls) == 1 and op != "draft":
                facts["items"] = [
                    {k: v for k, v in x.items() if k not in ("url",)} for x in rows[:4]
                ]
    if work_items:
        turn.meta["context"] = dict(
            _scope_key(turn.chat_id),
            kind="issues",
            ids=[x["id"] for x in work_items],
            counts=dict(Counter(x["status"] for x in work_items)),
        )
    unavailable = [k.strip() for k, v in facts.items() if v == "unavailable"]
    if unavailable:
        cards.append("**Unavailable** · " + ", ".join(map(_plain, unavailable)))
    turn.meta["api"] = {
        "endpoint": calls[0]["endpoint"] if len(calls) == 1 else op,
        "status_code": 207 if unavailable else 200,
        "latency_seconds": total,
    }
    mode = (
        "clarify"
        if op == "draft"
        else "answer"
        if op in ("pull", "issue", "repeat", "select")
        else "list"
    )
    if not cards or all(not x["available"] for x in turn.meta["calls"]):
        mode = "clarify" if op == "draft" else "answer"
    yield from _compose(turn, mode, facts, "\n\n".join(cards))


def _propose(turn, mapping):
    endpoint, body = api.prepare_mapping(mapping)
    if endpoint not in WRITE_ENDPOINTS or public_data(body) != body:
        raise plan.Missing("safe, confirmed fields for the proposed change")
    turn.endpoint, turn.body = endpoint, body
    turn.meta["proposal"] = mapping
    actions = {
        plan.ADD: "post a Jira comment",
        plan.POST: "post a GitHub pull request comment",
        plan.CREATE: "create a Jira task",
        plan.BOOK: "add a calendar event",
    }
    yield from _compose(
        turn,
        "preview",
        {"action": actions[endpoint], "outcome": "awaiting permission"},
        preview=True,
    )


def ask(chat_id, prompt, shortcut=None):
    """One path for typed text, suggestions and disconnected members."""
    pending.discard(chat_id)
    stage = "history"
    try:
        # Capture before saving this message. Only a scoped immediately preceding
        # assistant turn can provide a reference, never arbitrary transcript text.
        context = plan.previous(chat_id, history.list_messages(chat_id))
        history.create_message(
            chat_id, role="user", content=prompt, meta={"type": "user"}
        )
        stage = "bert"
        yield status(stage)
        # Long notes may be classified by their opening, but never dispatched as an action.
        head = prompt[:350] if len(prompt) > 480 else prompt
        prediction = bert.infer_intent(head)
        intent = prediction.prediction
        yield phase(stage, {"text": head}, prediction.raw, prediction.latency_seconds)
        stage = "mapper"
        yield status(stage)
        mapped = mapper.infer_mapping(
            intent=intent,
            prompt=prompt,
            context=context.get("kind"),
            ref_date=datetime.now(timezone.utc),
            max_new_tokens=128,
        )
        yield phase(
            stage,
            {
                "intent": intent,
                "prompt": prompt,
                "context": context.get("kind"),
                "ref_date": mapped.ref_date_iso,
            },
            mapped.raw,
            mapped.latency_seconds,
        )
        meta = {
            "bert": {"intent": intent, "latency_seconds": prediction.latency_seconds},
            "mapper": {
                "mapping": mapped.output_json,
                "ref_date": mapped.ref_date_iso,
                "latency_seconds": mapped.latency_seconds,
            },
        }
        turn = Turn(
            chat_id,
            prompt,
            intent,
            mapped.ref_date_iso,
            "",
            {},
            meta,
            provider_scope.get().binding,
        )
        stage = "llm"
        try:
            if mapped.raw.get("protocol") != "meeting-v1":
                raise plan.Missing("the request after the mapper update")
            op, calls = plan.bind(mapped.output_json, intent, prompt, context)
            if head != prompt and op != "notes":
                raise plan.Missing(
                    "the one operation to perform from this long message"
                )
            if shortcut and any(
                m["endpoint"].split("/")[1]
                != {"calendar": "gcal"}.get(shortcut, shortcut)
                or m["endpoint"] in WRITE_ENDPOINTS
                for m in calls
            ):
                raise plan.Missing("the scope of the selected read")
            if op == "draft":
                yield from _read(turn, op, calls, context)
            elif calls and calls[0]["endpoint"] in WRITE_ENDPOINTS:
                if len(calls) != 1:
                    raise plan.Missing("one change")
                yield from _propose(turn, calls[0])
            elif calls:
                yield from _read(turn, op, calls, context)
            elif op == "group":
                turn.meta["context"] = context
                yield from _compose(
                    turn,
                    "answer",
                    {"status totals for the displayed page": context["counts"]},
                )
            elif op in ("chat", "notes"):
                yield from _compose(
                    turn, op, {"available sources": list(provider_scope.get().accounts)}
                )
            else:
                raise plan.Missing(
                    "date and start time"
                    if op == "missing time"
                    else "the specific record or supported operation"
                )
        except (plan.Missing, Unavailable, ValueError, KeyError, IndexError) as exc:
            detail = (
                str(exc)
                if isinstance(exc, plan.Missing)
                else "the exact record or connection to use"
            )
            yield from _compose(
                turn,
                "clarify",
                {"missing": detail, "connected": list(provider_scope.get().accounts)},
            )
    except SERVICE_ERRORS:
        yield line(
            {
                "type": "error",
                "message": f"The {stage} service could not complete this request. No changes were submitted.",
            }
        )


def private_notes(chat_id, prompt):
    yield from ask(chat_id, prompt)


def confirm(chat_id, token, approve):
    turn = pending.take(chat_id, token, provider_scope.get().binding)
    if not turn:
        yield line(
            {
                "type": "error",
                "message": "Confirmation expired or already used. Check the provider before trying again.",
            }
        )
        return
    try:
        if not approve:
            turn.meta["api"] = {"endpoint": turn.endpoint, "cancelled": True}
            yield from _compose(
                turn,
                "answer",
                {"result": "cancelled by the user, nothing was submitted"},
            )
            return
        yield status("api")
        result = api.call_from_mapping({"endpoint": turn.endpoint, **turn.body})
        ok = (
            200 <= result.status_code < 300
            and isinstance(result.response_json, dict)
            and "upstream" in result.response_json
        )
        turn.meta["api"] = {
            "endpoint": turn.endpoint,
            "status_code": result.status_code,
            "latency_seconds": result.latency_seconds,
        }
        status_data = {
            "outcome": "provider accepted the request"
            if ok
            else "provider did not confirm the change",
            "operation": turn.endpoint,
            "status": result.status_code,
        }
        yield phase(
            "api", {"endpoint": turn.endpoint}, status_data, result.latency_seconds
        )
        yield from _compose(turn, "answer", status_data)
    except SERVICE_ERRORS:
        yield line(
            {
                "type": "error",
                "message": "Check the provider before trying again. The action may already have succeeded.",
            }
        )
