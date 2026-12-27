"""Resolve references to displayed records only. Never infer a destination for a write."""
import hashlib
from collections import Counter
import json
import re

from overview import _github, _plain, overview, shortcut_markdown
from read_commands import COMMENTS, PULLS, clean
from services.api_client import Unavailable, jira_project, provider_scope, valid_repo, target_for

DETAIL = "/github/pulls:get"
SEARCH = "/jira/issues:search"
ORDER = ("first", "second", "third", "fourth", "fifth")
POSITION = r"(?P<ordinal>first|second|third|fourth|fifth|last)"
CHOOSE = re.compile(
    r"(?P<action>(?:show|display|summari[sz]e|read|get|open|tell me about)(?: me)?"
    r"|(?:what is|what's) the (?:state|status) of)"
    r" (?P<comments>(?:the )?comments (?:on|for) )?(?:the )?" + POSITION +
    r" (?P<kind>(?:jira )?(?:issue|ticket|task)|(?:github )?(?:pull request|pr)|one|item)"
)
REPEAT = re.compile(
    r"(?:(?:what's|what is) its (?:state|status)"
    r"|(?:show|read|summari[sz]e|get)(?: me)? (?:this|that|the same) (?:github )?(?:pr|pull request)"
    r"|(?:who (?:opened|authored)|what is the (?:status|state) of|what's the (?:status|state) of)"
    r" (?:it|(?:this|that|the same) (?:pr|pull request)))"
)
HELP = "Select one record from the last list or include its full Jira key or repository and pull request number."
BRIEF = re.compile(
    r"(?:(?:give me|create|show|make|prepare|build)(?: me)? )?(?:(?:a|the|my) )?"
    r"(?:(?:team|weekly) )?meeting (?:brief|briefing)"
    r"(?: (?:with|covering|for|from) jira,? github(?:,? and|,) (?:google )?calendar)?"
)


def scope(chat, provider):
    current = provider_scope.get()
    acc = current.accounts.get(provider)
    if not acc:
        raise Unavailable(HELP)
    target = acc["target"]
    values = [chat, current.user_id, current.revision, provider, acc["id"], target["id"],
              target.get("project"), target.get("owner"), target.get("installation_id")]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def remember(meta, chat, source, ids, *, single=False, statuses=None):
    """Preserve positions, including any invalid entry. Only these ids can be read back."""
    if ids and source in ("jira", "github"):
        meta["selection"] = dict(source=source, scope=scope(chat, source), ids=ids[:5],
                                 truncated=len(ids) > 5, single=single)
        if not single and statuses is not None:
            meta["selection"]["counts"] = dict(Counter(
                " ".join((s or "unavailable").split()).casefold()[:60] for s in statuses))


def record(turn, data):
    if turn.endpoint == PULLS and turn.meta.get("source") == "github":
        remember(turn.meta, turn.chat_id, "github",
                 [_github(row, turn.body["owner"])["id"] for row in data[:6]],
                 statuses=[row.get("state") for row in data])
    elif turn.endpoint == SEARCH and turn.body.get("assigned_to_me"):
        remember(turn.meta, turn.chat_id, "jira", [row.get("key") for row in data["issues"][:6]],
                 statuses=[row.get("status") for row in data["issues"]])
    elif turn.endpoint == DETAIL and isinstance(data, dict):
        body = turn.body
        key = f"{body['repo']}#{body['pull_number']}"
        expected = f"https://github.com/{body['owner']}/{body['repo']}/pull/{body['pull_number']}"
        if (valid_repo(data.get("repo")) and data["repo"].lower() == body["repo"].lower()
                and isinstance(data.get("html_url"), str) and data["html_url"].lower() == expected.lower()):
            remember(turn.meta, turn.chat_id, "github", [key], single=True)
        elif turn.meta.get("selected"):
            raise Unavailable("GitHub did not confirm the selected pull request.")
    if turn.meta.get("selected") and turn.endpoint == DETAIL:
        if not turn.meta.get("selection"):
            raise Unavailable("GitHub did not confirm the selected pull request.")
        author = _plain(data.get("user") or "unknown author")
        status = _plain(data.get("state") or "status unavailable")
        return f"**{_plain(key)}** · {_plain(data.get('title') or 'Untitled')} · {status} · {author}"
    if turn.meta.get("selected") and turn.endpoint == SEARCH:
        row = data["issues"][0]
        return f"**{row['key']}** · {_plain(row['summary'])} · {_plain(row['status'])}"


def resolve(prompt, chat, previous):
    text = clean(prompt)
    choice = CHOOSE.fullmatch(text)
    repeat = REPEAT.fullmatch(text)
    count = re.fullmatch(r"(?:how many (?:of (?:those|these|them) )?(?:are (?:there|open|closed|blocked|done)|"
                         r"were shown|did you (?:show|find))|group (?:them|the results|those) by status)"
                         r"(?: on (?:the|this) page)?", text)
    if not choice and not repeat and not count:
        # Never pass an unsupported positional selector to a model which might guess.
        if (re.search(r"\b(?:first|second|third|fourth|fifth|sixth|last|next) "
                      r"(?:(?:jira|github) )?(?:issue|ticket|task|pr|pull request|one|item)\b", text)
                and not re.search(r'[:"]', text)):
            raise Unavailable(HELP)
        return None
    rows = previous()
    if (len(rows) < 3 or rows[-1].get("role") != "user" or rows[-1].get("content") != prompt
            or rows[-2].get("role") != "assistant" or rows[-3].get("role") != "user"):
        raise Unavailable(HELP)
    meta = rows[-2].get("meta") or {}
    sel = meta.get("selection") or {}
    if repeat and not sel and (text.endswith(" of it") or re.fullmatch(r"what(?:'s| is) its (?:status|state)", text)):
        return None  # The existing Jira single-issue path has its own scope check.
    api = meta.get("api") or {}
    source = sel.get("source")
    ids = sel.get("ids")
    expected = DETAIL if repeat else (SEARCH if source == "jira" else PULLS)
    if (source not in ("github", "jira") or sel.get("scope") != scope(chat, source)
            or api.get("endpoint") != expected or api.get("status_code") != 200
            or sel.get("single") is not bool(repeat) or not isinstance(ids, list)
            or not 1 <= len(ids) <= 5):
        raise Unavailable(HELP)
    if count:
        counts = sel.get("counts")
        if (not isinstance(counts, dict) or not counts
                or not all(isinstance(s, str) and type(n) is int and n > 0 for s, n in counts.items())):
            raise Unavailable(HELP)
        target = re.search(r"\bare (open|closed|blocked|done)\b", text)
        if target and "unavailable" in counts:
            raise Unavailable("Some statuses on the last page are missing.")
        values = {target[1]: counts.get(target[1], 0)} if target else counts
        summary = ", ".join(f"{n} {_plain(s)}" for s, n in sorted(values.items()))
        return (f"On the last page of {sum(counts.values())} results, I found {summary}.",
                {"source": "page_count", "selection": sel, "api": {"endpoint": expected, "status_code": 200},
                 "shortcut": meta.get("shortcut")})
    if repeat:
        if source != "github" or len(ids) != 1:
            raise Unavailable(HELP)
        key = ids[0]
    else:
        pos = choice["ordinal"]
        if pos == "last" and sel.get("truncated"):
            raise Unavailable(HELP)  # A longer page may have been truncated in metadata.
        idx = -1 if pos == "last" else ORDER.index(pos)
        if idx >= len(ids):
            raise Unavailable(HELP)
        key = ids[idx]
        kind = choice["kind"]
        if kind not in ("one", "item") and ("pr" == kind.split()[-1] or "pull request" in kind) != (source == "github"):
            raise Unavailable(HELP)
    if not isinstance(key, str):
        raise Unavailable(HELP)
    if source == "jira":
        if not re.fullmatch(re.escape(jira_project() or "!") + r"-[1-9][0-9]*", key, re.ASCII):
            raise Unavailable(HELP)
        return {"endpoint": COMMENTS if choice["comments"] else SEARCH, "issue_id": key}
    repo, _, number = key.partition("#")
    if (choice and choice["comments"] or not valid_repo(repo)
            or not re.fullmatch(r"[1-9][0-9]{0,14}", number, re.ASCII)):
        raise Unavailable(HELP)
    return {"endpoint": DETAIL, "repo": repo, "pull_number": int(number)}


def brief():
    accounts = provider_scope.get().accounts
    pages = overview()
    sources = ("jira", "github", "calendar")
    if not any(pages.get(name) is not None for name in sources):
        raise Unavailable("No sources are available for this briefing. Check Connections.")
    sections = ["## Meeting brief"]
    for name in sources:
        page = pages.get(name)
        if page is None:
            label = {"jira": "Jira", "github": "GitHub", "calendar": "Calendar"}[name]
            sections.append(label + (" unavailable." if name in accounts else " disconnected."))
        else:
            owner = target_for(name)["owner"] if name == "github" else ""
            sections.append(shortcut_markdown(name, page, owner))
    return "\n\n".join(sections), {"source": "brief", "available": [s for s in sources if pages.get(s) is not None]}
