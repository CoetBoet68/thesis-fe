"""Small, independent read-only summaries for the workspace sidebar."""

import re
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

from config import settings
from services import ApiClient
from services.api_client import READ_ENDPOINTS


def _link(value: str, host: str, prefix: str) -> str | None:
    if not isinstance(value, str) or re.search(r"[\s\\\x00-\x1f]", value):
        return None
    parts = urlsplit(value)
    if parts.scheme == "https" and parts.netloc.lower() == host and parts.path.startswith(prefix):
        return value
    return None


def _jira(issue: dict) -> dict:
    key = issue["key"]
    base = settings.jira_base_url.rstrip("/")
    link = None
    if re.fullmatch(r"https://[A-Za-z0-9-]+\.atlassian\.net", base) and re.fullmatch(
        r"[A-Z][A-Z0-9_]*-[0-9]+", key
    ):
        link = f"{base}/browse/{key}"
    return {
        "id": key,
        "title": issue.get("summary") or key,
        "status": issue.get("status") or "",
        "url": link,
    }


def _github(pr: dict, repo: str) -> dict:
    path = f"/{settings.github_owner}/{repo}/pull/"
    link = _link(pr.get("html_url"), "github.com", "/")
    number = ""
    if link:
        match = re.fullmatch(re.escape(path) + r"([0-9]+)", urlsplit(link).path, re.IGNORECASE)
        if match:
            number = match[1]
    return {
        "id": f"{repo}#{number}" if number else repo,
        "title": pr.get("title") or "",
        "status": pr.get("state") or "",
        "url": f"https://github.com{path}{number}" if number else None,
    }


def _event(event: dict) -> dict:
    def when(key):
        value = event.get(key) or {}
        return value.get("dateTime") or value.get("date")

    link = event.get("htmlLink")
    return {
        "id": event["id"],
        "title": event.get("summary") or "Untitled event",
        "status": event.get("status") or "",
        "start": when("start"),
        "end": when("end"),
        "url": _link(link, "calendar.google.com", "/calendar/")
        or _link(link, "www.google.com", "/calendar/"),
    }


def _read(mapping, key, convert):
    if mapping["endpoint"] not in READ_ENDPOINTS:
        raise ValueError("Unsupported overview endpoint")
    client = ApiClient()
    client.timeout = min(5, client.timeout)
    result = client.call_from_mapping(mapping)
    if result.status_code != 200:
        return result, None
    raw = result.response_json["upstream"]
    rows = raw[key] if key else raw
    if not isinstance(rows, list):
        raise ValueError("Invalid overview result")
    return result, [convert(row) for row in rows[:5]]


# Limit concurrent reads across tabs as well as within a single overview.
_workers = ThreadPoolExecutor(max_workers=6, thread_name_prefix="overview")


def _sources() -> dict:
    now = datetime.now(timezone.utc)
    return {
        "jira": (
            {"endpoint": "/jira/issues:search", "maxResults": 5, "issue_types": ["Task"]},
            "issues",
            _jira,
        ),
        "thesis-fe": (
            {"endpoint": "/github/pulls:list", "repo": "thesis-fe", "state": "open", "per_page": 5},
            None,
            lambda pr: _github(pr, "thesis-fe"),
        ),
        "thesis-bert": (
            {"endpoint": "/github/pulls:list", "repo": "thesis-bert", "state": "open", "per_page": 5},
            None,
            lambda pr: _github(pr, "thesis-bert"),
        ),
        "calendar": (
            {
                "endpoint": "/gcal/events:list",
                "maxResults": 5,
                "singleEvents": True,
                "orderBy": "startTime",
                "timeMin": now.isoformat(),
                "timeMax": (now + timedelta(days=7)).isoformat(),
            },
            "events",
            _event,
        ),
    }


def overview() -> dict:
    jobs = {name: _workers.submit(_read, *args) for name, args in _sources().items()}
    done, pending = wait(jobs.values(), timeout=6)
    for job in pending:
        job.cancel()
    results = {
        name: job.result()[1] if job in done and not job.exception() else None for name, job in jobs.items()
    }
    # Interleave the two repositories so either can contribute to the first five.
    frontend = results.pop("thesis-fe")
    bert = results.pop("thesis-bert")
    results["github"] = None
    if frontend is not None or bert is not None:
        results["github"] = [
            rows[index] for index in range(5) for rows in (frontend, bert) if rows and index < len(rows)
        ][:5]
    return results


def shortcut_read(shortcut: str):
    source = {"github": "thesis-fe", "calendar": "calendar", "jira": "jira"}[shortcut]
    return _read(*_sources()[source])


def _plain(text: str) -> str:
    # Provider text should never become Markdown instructions, links or extra rows.
    text = " ".join(text.split())
    return re.sub(r"([\\`*_{}\[\]()<>!|~&:@])", r"\\\1", text)


def _event_time(row: dict) -> str:
    start, end = row["start"], row["end"]
    if not start:
        return "Time unavailable"
    try:
        if len(start) == 10:
            first = datetime.fromisoformat(start).date()
            # Google stores an exclusive end date for all-day events.
            last = datetime.fromisoformat(end).date() - timedelta(days=1) if end else first
            return f"{first} – {last} (all day)" if last > first else f"{first} (all day)"
        times = []
        for raw in (start, end):
            if raw:
                moment = datetime.fromisoformat(raw)
                if moment.tzinfo is None:
                    return "Time zone unavailable"
                times.append(moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M"))
        return " – ".join(times) + " UTC"
    except (ValueError, OverflowError):
        return "Time unavailable"


def shortcut_markdown(shortcut: str, items: list[dict]) -> str:
    project = _plain(settings.jira_project_key or "the configured project")
    heading, empty = {
        "jira": (f"Latest Jira tasks in {project}", f"No Jira tasks found in {project}."),
        "github": ("Open pull requests in thesis-fe", "No open pull requests in thesis-fe."),
        "calendar": ("Events in the next seven days", "No events in the next seven days."),
    }[shortcut]
    if not items:
        return empty
    lines = [f"**{heading}**", ""]
    for item in items:
        calendar = shortcut == "calendar"
        title = _plain(item["title"])
        label = title if calendar else _plain(item["id"])
        if item["url"]:
            url = quote(item["url"], safe=":/?%&=+@#,_-.~")
            label = f"[{label}]({url})"
        detail = _event_time(item) if calendar else title
        state = f" ({_plain(item['status'])})" if item["status"] else ""
        lines.append(f"- {label} — {detail}{state}")
    return "\n".join(lines)
