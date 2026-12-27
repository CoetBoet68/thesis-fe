"""Use explicit repository names and pull numbers, never model guesses."""

import re

from services.api_client import Unavailable

COMMENT = "/github/pulls/comments:create"
GET = "/github/pulls:get"
LIST = "/github/pulls:list"

_FLAGS = re.I | re.ASCII
_REPO = r"(?:(?P<owner>[a-z0-9][a-z0-9-]{0,38})/)?(?P<repo>[a-z0-9._-]{1,100})"
_NUMBER = r"(?P<number>[1-9][0-9]{0,14})"
_PR = r"(?:PR|pull\s+request)"
_REFERENCES = (
    re.compile(rf"(?:{_PR}\s+)?{_REPO}#{_NUMBER}", _FLAGS),
    re.compile(rf"{_PR}\s+#?{_NUMBER}\s+(?:in|on)\s+{_REPO}", _FLAGS),
)
_COMMENT = re.compile(
    r"^(?:please\s+)?(?:(?:add|post|leave)\s+(?:a\s+)?)?comment\s+(?:on|to)\s+", _FLAGS
)
_REQUEST = r"(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?"
_GET = re.compile(rf"^{_REQUEST}(?:show|get|summarize|read|fetch|review)\s+(?:me\s+)?", _FLAGS)
_LABEL = re.compile(r"^(?:the\s+)?(?:github\s+)?", _FLAGS)
_SCOPE = (
    r"(?:anywhere )?(?:in|on|across|from|for) "
    r"(?:github|(?:all |the whole |the entire )?(?:the |our |my |this |your )?"
    r"(?:github )?(?:account|organi[sz]ation|org|space|workspace|repos|repositories)"
    r"(?: we have on github)?)"
)
_LIST = re.compile(
    rf"(?:{_SCOPE},? )?"
    r"(?:(?:can|could|would) (?:you|we|i) )?(?:please )?"
    r"(?:(?:show|list|get|read|find|fetch|display|check|see|give|bring up|pull up)(?: me| us)? "
    r"|(?:(?:which|what)(?: of)?|are there|are|do (?:we|i) have) |i'd like (?:to see )?)?"
    r"(?:only )?"
    r"(?:(?:a list|an overview|a summary) of )?(?:the |any |our )?"
    r"(?:all (?=(?:my |github )?(?:open|closed|unreviewed) ))?"
    r"(?P<mine>my )?(?:github )?(?:(?P<state>open|closed|all|unreviewed) )?"
    r"(?:github )?(?:PRs|pull requests)(?P<tail> .*)?",
    _FLAGS,
)
_ACCOUNT = re.compile(rf"(?:,? {_SCOPE})$", _FLAGS)
_SINGLE_REPO = re.compile(rf" (?P<prep>in|from|for|on) (?P<label>repo |repository )?{_REPO}$", _FLAGS)
_NAMED_REPO = re.compile(rf" in (?:the )?{_REPO} (?:repository|repo)(?= |$)", _FLAGS)
_FRONT_REPO = re.compile(
    rf"^ in (?:(?:repo|repository) )?{_REPO}"
    r"(?= (?:that|still|are|need|require|awaiting|waiting|pending|for|assigned|authored|without)\b)",
    _FLAGS,
)
_OPEN = re.compile(r"(?:(?:that )?are |do (?:we|i) have )?(?:still |currently )?open\b ?")
_FILTERS = (
    ("required", r"(?:still )?(?:(?:need|require) (?:a )?review(?: before merge)?|"
                 r"for review|requiring review|needing review|awaiting review|pending review|waiting for review)"),
    ("requested", r"(?:still )?(?:(?:need|require) my review|(?:awaiting|pending|for) my review|"
                  r"waiting for my review|for me to review|(?:am i|was i) asked to review|"
                  r"have i been asked to review|should i review|do i need to review|"
                  r"did github ask me to review(?: directly)?)"),
    ("assigned", r"(?:assigned to me|for me)"),
    ("authored", r"(?:(?:authored|opened|created) by me|i (?:opened|created|authored))"),
    ("unreviewed", r"(?:unreviewed|without (?:a |any )?reviews?|with no reviews?|"
                   r"(?:haven't|have not) been reviewed(?: yet)?)"),
)
_LIST_HELP = (
    "Use one GitHub filter, such as 'List PRs requiring review', "
    "'Which PRs need my review?' or 'List open PRs in owner/repo'."
)
_COMMENT_HELP = "Specify one pull request and the exact comment, for example 'Comment on owner/repo#5: Ready.'"
_GET_HELP = "Specify one repository and pull request, for example 'Show owner/repo#5'."
RESOURCE_HELP = ("Which GitHub pull requests would you like to see? "
                 "GitHub issues are unavailable here. Choose a view below.")


def _listing(prompt: str) -> dict | None:
    # Parse the complete question. Extra words may be a filter, a person or
    # a repository. Never strip arbitrary words to make a broader query.
    text = " ".join(prompt.replace("’", "'").split()).rstrip("?.!")
    match = _LIST.fullmatch(text)
    if not match:
        if re.match(r"^(?:what(?:'s| is)|(?:is there )?anything) (?:still )?open\b", text, _FLAGS) and re.search(
            r"\bgithub\b", text, _FLAGS
        ):
            if re.fullmatch(r"(?:what(?:'s| is)|(?:is there )?anything) (?:still )?open "
                            r"(?:on github|(?:in|across) (?:all )?(?:my |our |the )?github "
                            r"(?:repos|repositories|account|space))(?: right now)?", text, _FLAGS):
                raise Unavailable(RESOURCE_HELP)
            raise Unavailable("Please specify pull requests or another GitHub resource.")
        return None
    tail = match["tail"] or ""
    if not match["mine"] and re.fullmatch(r" (?:need|deserve) (?:my |our )?attention", tail, _FLAGS):
        # The free-form analysis path uses the mapper and summariser.
        return None
    fields = {}
    if account := _ACCOUNT.search(tail):
        tail = tail[:account.start()]
        if tail.lower().endswith(" on github"):
            tail = tail[:-len(" on github")]
    elif repository := _NAMED_REPO.search(tail) or _FRONT_REPO.match(tail):
        # A pronoun is not a repository. Even for a named scope, require
        # the remaining predicate to match a supported filter in full.
        if not repository["owner"] and repository["repo"].lower() in {
            "other", "another", "same", "previous", "this", "that", "current",
            "the", "a", "our", "my", "your", "all", "every", "any",
        }:
            raise Unavailable(_LIST_HELP)
        fields = {k: repository[k] for k in ("owner", "repo") if repository[k]}
        tail = tail[:repository.start()] + tail[repository.end():]
    elif repository := _SINGLE_REPO.search(tail):
        # "for me", "from Jo" and "on Monday" are not repository names.
        # Only "in" accepts an unqualified repository without a marker.
        if repository["prep"].lower() == "in" or repository["owner"] or repository["label"]:
            fields = {k: repository[k] for k in ("owner", "repo") if repository[k]}
            tail = tail[:repository.start()]

    state = (match["state"] or "open").lower()
    choices = {"authored"} if match["mine"] else set()
    if state == "unreviewed":
        choices.add("unreviewed")
        state = "open"
    tail = re.sub(r" (?:right )?now$", "", tail.lower()).strip()
    if _OPEN.match(tail):
        if state != "open":
            raise Unavailable(_LIST_HELP)
        tail = _OPEN.sub("", tail)
    if tail:
        tail = re.sub(r"^(?:(?:that )?are |that )", "", tail)
        if tail == "to review" and re.match(r"do i have ", text, _FLAGS):
            tail = "for me to review"
        choice = next((name for name, pattern in _FILTERS if re.fullmatch(pattern, tail)), None)
        if not choice:
            raise Unavailable(_LIST_HELP)
        choices.add(choice)
    if choices:
        if len(choices) > 1 or state != "open":
            raise Unavailable(_LIST_HELP)
        fields["pull_filter"] = choices.pop()
    return {"endpoint": LIST, "state": state, **fields}


def parse(prompt: str) -> dict | None:
    prompt = prompt.strip()
    if listing := _listing(prompt):
        return listing

    comment = _COMMENT.match(prompt)
    if comment:
        raw, _, body = prompt[comment.end():].partition(":")
        # A Jira key or an ordinary comment request still belongs to the usual pipeline.
        if not re.search(rf"[/#]|\b(?:github|{_PR})(?:\s|$)", raw, _FLAGS):
            return None
        if not body.strip():
            raise Unavailable(_COMMENT_HELP)
    else:
        raw = _GET.sub("", prompt).removesuffix("?")
    target = _LABEL.sub("", raw.strip())
    # "PR#5" could be a pull number alone. An actual repository named PR
    # can still be addressed explicitly with "owner/PR#5".
    if re.match(r"PR#", target, _FLAGS):
        raise Unavailable(_COMMENT_HELP if comment else _GET_HELP)
    for pattern in _REFERENCES:
        fields = pattern.fullmatch(target)
        if fields:
            mapping = {"endpoint": COMMENT if comment else GET, "repo": fields["repo"],
                       "pull_number": int(fields["number"])}
            if fields["owner"]:
                mapping["owner"] = fields["owner"]
            if comment:
                mapping["body"] = body.strip()
            return mapping
    if comment:
        raise Unavailable(_COMMENT_HELP)
    if _GET.match(prompt) and re.match(rf"{_PR}\s+(?:#?[0-9]|[^\s]+#)", target, _FLAGS):
        raise Unavailable(_GET_HELP)
    return None


def from_model(prompt: str, predicted: dict) -> dict:
    """Unstructured lists default to the installation. Explicit PR actions are parsed above."""
    endpoint = predicted.get("endpoint")
    if endpoint == COMMENT:
        raise Unavailable(_COMMENT_HELP)
    if endpoint == GET:
        raise Unavailable(_GET_HELP)
    if endpoint == LIST:
        if re.search(
            r"[/#@]|\b(?:in|for|from|by|repo|repository|org|organization|organisation|"
            r"assigned|review|reviews|reviewed|unreviewed|reviewer|authored|my(?!\s+attention\b))\b",
            prompt,
            _FLAGS,
        ):
            raise Unavailable(_LIST_HELP)
        return {key: predicted[key] for key in ("endpoint", "state", "page", "per_page", "sort", "direction")
                if key in predicted}
    return predicted
