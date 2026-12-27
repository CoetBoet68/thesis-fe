"""Small, read-only grammars. A generated issue key is never a Jira destination."""
import hashlib
import json
import re

from overview import _plain, pull_request_page
from services.api_client import Unavailable, WRITE_ENDPOINTS, provider_scope

COMMENTS = "/jira/issues/comments:list"
PULLS = "/github/pulls:list"
_KEY = re.compile(r"\b[A-Z][A-Z0-9_]*-[1-9][0-9]*\b", re.I | re.ASCII)
_PREFIX = re.compile(r"^(?:(?:can|could|would) you )?(?:please )?", re.I | re.ASCII)
_VIEW = r"(?:(?:list|show|get|display|find|fetch|read|give|bring up|pull up)(?: me)? )?"
_WEEK = r"(?:over |during |in |for )?(?:the )?(?:next|coming) (?:seven|7) days"
_ASK = re.compile(
    r"(?:what did (?:people|the team) comment|"
    r"(?:(?:show|display|list|read(?: out)?|get|fetch|pull up|give|find|see)(?: me)? |"
    r"(?:can i |i'd like to )(?:read|see) |(?:what|which|are there|who) )?"
    r"(?:all |any |the )?(?:jira )?(?:comments|replies|comment history))\b"
)
_LIST = re.compile(
    _ASK.pattern
    + r" (?:were (?:left|posted) |attached )?(?:on|for|from|to|of) "
    + r"(?:(?:the )?(?:jira )?(?:(?:issue|ticket) )?(?P<key>[a-z][a-z0-9_]*-[1-9][0-9]*)"
    + r"|(?:this|that|the same) (?:jira )?(?:issue|ticket|one)|it)"
)
_HELP = "Specify one Jira issue in the selected project, for example 'Show comments on ABC-123'."


def clean(prompt):
    return _PREFIX.sub("", " ".join(prompt.strip().lower().replace("’", "'").split())).rstrip("?.!")


# Allow small changes in word order without ignoring an unrecognised filter.
# A specific repository, person, project name, time or predicate stays outside
# these overview commands. Full GitHub commands are still handled separately.
_GENERAL = frozenset("""
a all an any are as at before bring can check could current currently did display do does
fetch find for from get give go got have has here i i'd in is it its let's list look me
meeting most my of on our out over please pull quick read review right now see share show
still tell the there this to up us want we what what's which will with would you
""".split())
_TASKS = frozenset("""
jira tasks task latest recently recent new newest project project's board added created came
overview rundown need take like
""".split())
_PRS = frozenset("github open prs requests repos repositories across space remain".split())
_PULL_DESCRIPTIONS = {
    "required": "requiring review before merge",
    "requested": "with a review requested directly from you",
    "authored": "authored by you",
    "assigned": "assigned to you",
    "unreviewed": "without any reviews",
}
_AGENDA = frozenset("calendar agenda meetings events scheduled planned next coming seven 7 days during".split())
_COMMENT_WORDS = frozenset("""
issue ticket task jira people team say said who written comments comment replies anybody
commented discussion thread someone anyone left posted been about those what were under like
""".split())


def overview_read(text):
    if not re.fullmatch(r"[a-z7' ,]+", text):
        return None
    words = set(text.replace(",", " ").split())
    if ("jira" in words and "tasks" in words and "my" not in words
            and words <= _GENERAL | _TASKS and not words.intersection({"before", "from", "with"})):
        return "jira"
    if (re.search(r"\b(?:prs|pull requests)\b", text) and "open" in words
            and words <= _GENERAL | _PRS
            and not words.intersection({"in", "from", "for", "before", "with", "my", "review"})):
        return "github"
    if (words.intersection({"calendar", "meetings", "events", "agenda"})
            and re.search(r"\b(?:next|coming) (?:seven|7) days\b", text)
            and words <= _GENERAL | _AGENDA and not words.intersection({"before", "with"})):
        return "calendar"
    return None


def additional_comment_read(text):
    if re.match(r"^(?:file|create|make|log|raise|open) (?:a |an )?(?:new )?(?:jira )?(?:task|issue|ticket|bug|story|feature)\b", text):
        return None
    passive = re.search(r"\b(?:been|was|were) posted (?:on|under|to)\b", text)
    if not passive and not re.search(r"\b(?:comments?|replies|commented|discussion|thread)\b", text):
        return None
    if re.match(r"^(?:(?:add|post|leave) (?:a )?)?comment (?:on|to) ", text):
        return None
    if re.search(r"\b(?:my|mine|by|write|wrote|post|add|leave|create|author|authored)\b", text):
        raise Unavailable("This read lists comments from all authors. Use an explicit comment command to write.")
    keys = _KEY.findall(text)
    if not keys and not re.search(r"\b(?:jira|ticket|issue|task|that one|that comment)\b", text):
        return None
    if len(keys) != 1 and re.search(r"\b(?:read|list|show|see|fetch|need|find|get)\b", text):
        raise Unavailable(_HELP)
    fronted = re.match(r"^(?:on|for) [a-z][a-z0-9_]*-[1-9][0-9]*,? ", text)
    question = text[fronted.end():] if fronted else text
    if not re.match(r"^(?:what|which|who|has|have|did|does|are|is|was|were|can|could|would|read|see|get|show|list|fetch|give|find|any|i'd like to (?:read|see))\b", question):
        return None
    stripped = _KEY.sub(" ", text)
    if (len(keys) != 1 or set(stripped.split()).intersection({"before", "from", "with"})
            or not re.fullmatch(r"[a-z' ,]+", stripped)
            or not set(stripped.replace(",", " ").split()) <= _GENERAL | _COMMENT_WORDS):
        raise Unavailable(_HELP)
    return {"endpoint": COMMENTS, "issue_id": keys[0].upper()}


def assigned_tasks(prompt):
    """Only explicit personal reads use the active Jira assignee filter."""
    text = clean(prompt)
    if re.fullmatch(r"(?:" + _VIEW + r"|what are |can i see |which are )"
                    r"(?:my (?:recent )?(?:jira tasks|tasks in jira)|"
                    r"(?:the )?(?:recent )?jira tasks assigned to me)", text):
        return {"endpoint": "/jira/issues:search", "assigned_to_me": True, "issue_types": ["Task"], "maxResults": 5}
    if (re.search(r"\bjira\b", text) and re.search(r"\btasks\b", text)
            and re.search(r"\b(?:my (?:\w+ )*tasks|assigned to me)\b", text)
            and not re.search(r"[:\"“]", text)):
        raise Unavailable("Use 'List my Jira tasks' to see recent assignments without other filters.")
    return None


def shortcut(prompt):
    """Reuse the actual overview filters only for equivalent requests."""
    text = clean(prompt)
    if re.fullmatch(r"(?:(?:can|could) we )?go over (?:the )?(?:latest |recent )?jira tasks"
                    r"(?: before we (?:wrap up|finish))?", text):
        return "jira"
    if re.fullmatch(r"(?:are there any|which|what) (?:open )?(?:github )?(?:prs|pull requests)"
                    r"(?: are open)? on github", text):
        return "github"
    if re.fullmatch(_VIEW + r"(?:the )?(?:(?:five|5) )?(?:(?:latest|recent) )?jira tasks"
                    r"(?: (?:in|for) (?:this|the current|our) project)?", text):
        return "jira"
    if re.fullmatch(_VIEW + r"(?:my |the )?(?:calendar )?(?:events|meetings)(?: are (?:planned|scheduled))?"
                    r"(?: (?:on|in) (?:my |the )?calendar)? " + _WEEK, text):
        return "calendar"
    if re.fullmatch(r"(?:what's|what is|what do i have|what events are) on my calendar " + _WEEK, text):
        return "calendar"
    if re.fullmatch(r"(?:what|which|are there|do i have) (?:any )?(?:events|meetings)(?: are (?:planned|scheduled))? " + _WEEK, text):
        return "calendar"
    if re.fullmatch(r"(?:which|what) (?:jira )?tasks (?:are there|are) (?:in|on) "
                    r"(?:(?:our|the|this|my) )?(?:current )?jira (?:project|board)", text):
        return "jira"
    return overview_read(text)


def scope_tag():
    scope = provider_scope.get()
    account = scope.accounts.get("jira")
    if not account:
        raise Unavailable("Connect Jira and select a project first.")
    # Revision changes on connection updates. No provider data or session token is saved.
    value = [scope.user_id, scope.revision, account["id"], account["target"]["id"]]
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


_SORT = re.compile(
    r"[, ]+(?:(?:sorted |ordered )?(?:by )?(?:created |creation date )?)"
    r"(?P<direction>newest first|latest first|oldest first|earliest first|"
    r"(?:in )?(?:reverse )?chronological order|asc(?:ending)?|desc(?:ending)?|"
    r"(?:in )?(?:increasing|decreasing|ascending|descending) order(?: of creation time)?)$"
)


def comments(prompt, previous):
    text = clean(prompt)
    if re.search(r"\b(?:github|pr|pull request)\b", text) or "/" in text or "#" in text:
        return None
    order = _SORT.search(text)
    if order:
        text = text[:order.start()]
    result = _comments(text, prompt, previous)
    if result and order:
        descending = re.search(r"newest|latest|reverse|desc|decreasing", order["direction"])
        result["orderBy"] = "created DESC" if descending else "created ASC"
    return result


def _comments(text, prompt, previous):
    if re.fullmatch(r"(?:(?:list|read|show|get|display) (?:me )?its (?:comments|replies)|"
                    r"(?:and )?what did (?:the team|people) say (?:on|about) (?:that|this) (?:ticket|issue))", text):
        return {"endpoint": COMMENTS, "issue_id": previous_issue(prompt, previous)}
    if feedback := re.fullmatch(
            r"what feedback did (?:the team|people) leave on (?:issue |ticket )?([a-z][a-z0-9_]*-[1-9][0-9]*)", text):
        return {"endpoint": COMMENTS, "issue_id": feedback[1].upper()}
    # Keep an explicit issue in a meeting preface. A possessive without
    # a key must go through the same account and chat checks as a pronoun.
    named = re.fullmatch(
        r"(?:(?:the )?(?:issue|ticket)(?: key)?(?: you need)? is )?"
        r"(?P<key>[a-z][a-z0-9_]*-[1-9][0-9]*)(?: came up earlier)?[.!] "
        r"(?:(?:can|could) (?:we|i) |(?:please )?go ahead and |please )?"
        r"(?:see|read|list|show|display|get|fetch) its (?:comments|replies|comment history)", text,
    )
    if named:
        return {"endpoint": COMMENTS, "issue_id": named["key"].upper()}
    text = re.sub(
        r"^(?:read|list|show|display|get|fetch) ((?:this|that|the same) (?:jira )?(?:issue|ticket))'s "
        r"(comments|replies|comment history)$", r"read \2 on \1", text,
    )
    match = _LIST.fullmatch(text)
    if not match:
        extra = additional_comment_read(text)
        if not extra and _ASK.match(text):
            raise Unavailable(_HELP)
        return extra
    if match["key"]:
        key = match["key"].upper()
    else:
        key = previous_issue(prompt, previous)
    return {"endpoint": COMMENTS, "issue_id": key}


def previous_issue(prompt, previous):
    """Resolve a single verified read on this connection. Never parse generated prose."""
    rows = previous()
    if (len(rows) < 3 or rows[-1].get("role") != "user" or rows[-1].get("content") != prompt
            or rows[-2].get("role") != "assistant" or rows[-3].get("role") != "user"):
        raise Unavailable(_HELP)
    meta = rows[-2].get("meta") or {}
    key = meta.get("read_issue", "")
    api = meta.get("api") or {}
    if (meta.get("read_scope") != scope_tag() or not isinstance(key, str)
            or not _KEY.fullmatch(key) or api.get("endpoint") not in (COMMENTS, "/jira/issues:search")
            or api.get("status_code") != 200):
        raise Unavailable(_HELP)
    return key


_DETAIL = re.compile(
    r"(?:(?:in one sentence,? )?(?:summari[sz]e|give me a (?:short )?summary of)"
    r"|(?:what is|what's|get|show|check|read|tell me) the (?:state|status) of|(?:what is|what's) happening with)"
    r" (?:(?:the )?(?:jira )?(?:(?:issue|task|ticket) )?(?P<key>[a-z][a-z0-9_]*-[1-9]\d*)"
    r"|(?:this|that|the same) (?:jira )?(?:issue|task|ticket)|it)(?: in (?:a|one) sentence)?", re.ASCII
)


def issue_read(prompt, previous):
    text = re.sub(r"^(what's|what is) its (state|status)$", r"\1 the \2 of it", clean(prompt))
    if (re.match(r"^(?:get|show|check|read|tell me|what is|what's|list|compare|summari[sz]e)\b", text)
            and len(_KEY.findall(text)) > 1):
        raise Unavailable(_HELP)
    match = _DETAIL.fullmatch(text)
    if not match:
        # A model-proposed project overview cannot answer an unresolved request for one issue.
        if (re.match(r"^(?:(?:in (?:one|a) sentence,? )?summari[sz]e|give me a (?:short )?summary of|"
                     r"(?:what is|what's) (?:the (?:state|status) of|happening with))\b", text)
                and re.search(r"\w[-‐‑–—]\d", text)
                and not re.search(r"\b(?:github|pull request|pr)\b", text)):
            raise Unavailable(_HELP)
        if (re.match(r"^(?:delete|remove|edit|erase|modify|move|close|reopen)\b", text)
                and re.search(r"\b(?:jira|ticket|issue|comments?|replies)\b", text)):
            raise Unavailable("This Jira action is unavailable. No changes were made.")
        if re.search(r"\bjira\b", text) and re.search(
                r"\b(?:another|other|different|all|multiple|every|second|old|previous) projects?\b", text
                ) and not re.search(r'[:“"]', text):
            raise Unavailable("Only the selected Jira project is available.")
        return None
    key = match["key"].upper() if match["key"] else previous_issue(prompt, previous)
    return {"endpoint": "/jira/issues:search", "issue_id": key}


def require_issue(data, key):
    rows = data.get("issues") if isinstance(data, dict) else None
    if (not isinstance(rows, list) or len(rows) != 1 or data.get("issue_id") != key
            or not isinstance(rows[0], dict) or rows[0].get("key") != key
            or not all(isinstance(rows[0].get(k), str) and rows[0][k].strip() for k in ("status", "summary"))):
        raise Unavailable("Jira did not return the exact issue requested. No results were shown.")


def jira_intent(prompt):
    """Route explicit single-provider commands. Leave any literal title or body alone."""
    header = re.split(r'[:“"]', clean(prompt), maxsplit=1)[0]
    if (not re.search(r"\bjira\b", header)
            or re.search(r"\b(?:github|prs?|pull requests?|calendar|meetings?|events?)\b", header)):
        return None
    if re.match(r"^(?:add|post|create|file|make|open|raise|log|leave|write|submit|report)\b", header):
        if re.search(r"\b(?:issue|ticket|task|feature|story|bug|comment|reply)\b", header):
            return "jira_action"
    if re.search(r"\b(?:issues?|tickets?|tasks?|bugs?|features?|stories|comments?|replies)\b", header):
        if re.match(r"^(?:what|which|who|are|has|how|find|search|list|give|show|display|"
                    r"read|look|bring|check|pull|get|fetch|retrieve|jira)\b", header):
            return "jira_context"
    return None


def validate(prompt, mapping):
    if mapping.get("endpoint") == "/jira/issues:search" and "issue_id" in mapping:
        raise Unavailable(_HELP)  # Only an explicit command or a scoped follow-up may set this.
    # requested_mapping has already validated the explicit Jira comment command,
    # including the literal user-supplied body. Its prose is not an instruction.
    if mapping.get("endpoint") in WRITE_ENDPOINTS and mapping["endpoint"] != "/jira/issues/comments:add":
        text = clean(prompt)
        question = re.match(r"^(?:what|which|who|where|when|are|do|list|show|fetch|find|read|display)\b", text)
        read = re.search(r"\b(?:see|list|look|check|review|overview|show|fetch|find|read|display)\b", text)
        write = re.search(r"\b(?:add|new|create|file|make|book|schedule|post|leave|set up)\b", text)
        if question or (read and not write):
            raise Unavailable("The proposed action did not match your question. No change was made.")
    if (mapping.get("endpoint") in (PULLS, "/gcal/events:list", "/jira/issues:search")
            and _KEY.search(prompt) and re.search(r"\b(?:comments?|replies)\b", clean(prompt))):
        raise Unavailable(_HELP)
    if mapping.get("endpoint") == COMMENTS:
        # A model prediction cannot choose even an in-project ticket.
        if re.search(r"\b(?:my|mine|by|write|wrote|post|add|leave|create|author|authored)\b", clean(prompt)):
            raise Unavailable(_HELP)
        keys = _KEY.findall(prompt)
        if len(keys) != 1 or keys[0].upper() != mapping.get("issue_id"):
            raise Unavailable(_HELP)


def requested_issue(prompt, endpoint, data):
    """Only a single returned issue can supply an unambiguous key for a prose answer."""
    if endpoint != "/jira/issues:search" or not isinstance(data, dict):
        return None
    issues = data.get("issues")
    if not isinstance(issues, list) or len(issues) != 1 or not isinstance(issues[0], dict):
        return None
    row = issues[0]
    key = row.get("key")
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        return None
    if re.search(r"\b(?:without|hide|omit|exclude|no|do not|don't)\b", clean(prompt)):
        return None
    if not re.search(r"\b(?:issue|ticket|jira) keys?\b|\b(?:include|preserve|keep|with) (?:the |its )?keys?\b", clean(prompt)):
        return None
    return row


def checked_issue_answer(row, content):
    """Validate before sending a single-record answer that explicitly asks for a key."""
    key = row["key"]
    keys = set(_KEY.findall(content))
    if keys - {key}:
        title = _plain(row.get("summary") or "Untitled")
        status = _plain(row.get("status") or "Status unavailable")
        return f"**{key}** · {title} · {status}"
    return content if keys else f"**{key}** · {content}"


def grounded(endpoint, body, data, direct):
    """Return only observed data for supported reads and known empty pages."""
    if endpoint == PULLS:
        if not isinstance(data, list):
            raise Unavailable("GitHub did not return a list of pull requests.")
        if body.get("pull_filter"):
            description = _PULL_DESCRIPTIONS[body["pull_filter"]]
            where = body["owner"] + ("/" + body["repo"] if "repo" in body else "")
            scope = f"open pull requests {description} in {_plain(where)}"
            if not data:
                return f"GitHub returned no {scope}."
            return f"Showing {scope}.\n\n" + pull_request_page(data, body["owner"])
        if not data:
            return "GitHub returned no pull requests for this query."
        return pull_request_page(data, body["owner"]) if direct else None
    if not isinstance(data, dict):
        if endpoint in (COMMENTS, "/jira/issues:search", "/gcal/events:list"):
            raise Unavailable("The service returned an unexpected list response.")
        return None
    if endpoint == "/jira/issues:search" and body.get("assigned_to_me"):
        rows = data.get("issues")
        if not isinstance(rows, list) or not all(isinstance(item, dict) for item in rows):
            raise Unavailable("Jira did not return a task list.")
        if not rows:
            return "Jira returned no tasks assigned to you in the selected project."
        lines = ["**Recent Jira tasks assigned to you**", ""]
        for item in rows:
            key = _plain(item.get("key") or "No key")
            title = _plain(item.get("summary") or "Untitled")
            status = _plain(item.get("status") or "Status unavailable")
            lines.append(f"- **{key}** · {title} · {status}")
        return "\n".join(lines)
    if endpoint == "/jira/issues:search" and data.get("issues") == []:
        return "Jira returned no issues for this query."
    if endpoint == "/gcal/events:list" and data.get("events") == []:
        return "Google Calendar returned no events for this query."
    if endpoint == COMMENTS:
        key = body["issue_id"]
        rows = data.get("comments")
        if not isinstance(rows, list):
            raise Unavailable("Jira did not return a list of comments.")
        if not rows:
            return f"Jira returned no comments on this page for **{key}**."
        lines = [f"**{key}** · {len(rows)} comment previews on this page", ""]
        for row in rows:
            author = _plain(row.get("author") or "Unknown author")
            excerpt = _plain(row.get("body") or "Preview unavailable")
            lines.append(f"- **{author}** — {excerpt}")
        return "\n".join(lines)
    return None
