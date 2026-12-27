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
_LIST = re.compile(
    rf"{_REQUEST}(?:(?:show|list|get|find|fetch)\s+(?:me\s+)?)?"
    r"(?:my\s+)?(?:github\s+)?(?:(?P<state>open|closed|all)\s+)?(?:github\s+)?(?:PRs|pull\s+requests)"
    r"(?:\s+(?:for\s+(?:me|review)|(?:in|for|from|across|on)\s+(?:github|(?:all\s+)?(?:my\s+)?(?:repos|repositories))"
    rf"|(?:in|for|from)\s+(?:(?:repo|repository)\s+)?{_REPO}))?\??",
    _FLAGS,
)
_COMMENT_HELP = "Specify one pull request and the exact comment, for example 'Comment on owner/repo#5: Ready.'"
_GET_HELP = "Specify one repository and pull request, for example 'Show owner/repo#5'."


def parse(prompt: str) -> dict | None:
    prompt = prompt.strip()
    listing = _LIST.fullmatch(prompt.removesuffix("."))
    if listing:
        return {"endpoint": LIST, "state": (listing["state"] or "open").lower(),
                **{k: listing[k] for k in ("owner", "repo") if listing[k]}}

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
        if re.search(r"[/#]|\b(?:in|for|from)\s+(?:repo(?:sitory)?\s+)?[a-z0-9._-]+\s*[?.]?$", prompt, _FLAGS):
            raise Unavailable("Use 'List open pull requests' or 'List open pull requests in owner/repo'.")
        return {key: predicted[key] for key in ("endpoint", "state", "page", "per_page", "sort", "direction")
                if key in predicted}
    return predicted
