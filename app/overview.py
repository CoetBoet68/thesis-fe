"""Small, independent read-only summaries for the workspace sidebar."""

import re
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

from services import ApiClient
from services.api_client import READ_ENDPOINTS, jira_project, provider_scope, target_for, valid_repo


def _link(value: str, host: str, prefix: str) -> str | None:
    if not isinstance(value, str) or re.search(r"[\s\\\x00-\x1f]", value):
        return None
    parts = urlsplit(value)
    if parts.scheme == "https" and parts.netloc.lower() == host and parts.path.startswith(prefix):
        return value
    return None


def _jira(issue: dict, base: str) -> dict:
    key = issue["key"]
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


def _github(pr: dict, owner: str) -> dict:
    repo = pr.get("repo")
    if not valid_repo(repo):
        raise ValueError("Invalid repository in pull request")
    path = f"/{owner}/{repo}/pull/"
    link = _link(pr.get("html_url"), "github.com", "/")
    number = ""
    if link:
        match = re.fullmatch(re.escape(path) + r"([1-9][0-9]*)", urlsplit(link).path, re.I | re.ASCII)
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


def _read(mapping, key):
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
    if key == "issues":
        site = target_for("jira")["site"]
        return result, [_jira(row, site) for row in rows[:5]]
    if key == "events":
        return result, [_event(row) for row in rows[:5]]
    return result, [_github(row, result.request_body["owner"]) for row in rows[:5]]


# Limit concurrent reads across tabs as well as within a single overview.
_workers = ThreadPoolExecutor(max_workers=6, thread_name_prefix="overview")


def _sources() -> dict:
    accounts = provider_scope.get().accounts
    sources = {}
    if "jira" in accounts:
        sources["jira"] = (
            {"endpoint": "/jira/issues:search", "maxResults": 5, "issue_types": ["Task"]}, "issues",
        )
    if "github" in accounts:
        sources["github"] = ({"endpoint": "/github/pulls:list", "state": "open", "per_page": 5}, None)
    if "calendar" in accounts:
        now = datetime.now(timezone.utc)
        sources["calendar"] = (
            {
                "endpoint": "/gcal/events:list",
                "maxResults": 5,
                "singleEvents": True,
                "orderBy": "startTime",
                "timeMin": now.isoformat(),
                "timeMax": (now + timedelta(days=7)).isoformat(),
            },
            "events",
        )
    return sources


def overview() -> dict:
    # Executor workers do not inherit ASGI context. Each job needs its own copy.
    jobs = {name: _workers.submit(copy_context().run, _read, *args) for name, args in _sources().items()}
    done, pending = wait(jobs.values(), timeout=6)
    for job in pending:
        job.cancel()
    results = {"jira": None, "github": None, "calendar": None}
    for name, job in jobs.items():
        results[name] = job.result()[1] if job in done and not job.exception() else None
    return results


def shortcut_read(shortcut: str):
    return _read(*_sources()[shortcut])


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


def shortcut_markdown(shortcut: str, items: list[dict], owner: str = "") -> str:
    project = _plain(jira_project()) if shortcut == "jira" else ""
    owner = _plain(owner)
    heading, empty = {
        "jira": (f"Latest Jira tasks in {project}", f"No Jira tasks found in {project}."),
        "github": (f"Open pull requests for {owner}", f"No open pull requests for {owner}."),
        "calendar": ("Events in the next seven days", "No events in the next seven days."),
    }[shortcut]
    if not items:
        return empty
    lines = [f"**{heading}** · up to five results", ""]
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


def pull_request_page(data, owner):
    """Display GitHub's page in the returned order, with validated links only."""
    noun = "pull request" if len(data) == 1 else "pull requests"
    lines = [f"**{len(data)} {noun} returned by GitHub**", ""]
    for raw in data:
        row = _github(raw, owner)
        label = _plain(row["id"])
        if row["url"]:
            label = f"[{label}]({row['url']})"
        state = f" ({_plain(row['status'])})" if row["status"] else ""
        lines.append(f"- {label} — {_plain(row['title'])}{state}")
    return "\n".join(lines)
