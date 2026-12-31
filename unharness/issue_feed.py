"""Read a host-supplied GitHub issue snapshot. No remote I/O, launch, approval or posting."""
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
import json
import re
import sys


def _declaration(body):
    # The Windows GUI can prepend multiple BOMs. Keep the original for version checks.
    lines = body.lstrip("\ufeff").strip().splitlines()
    if not lines:
        return None
    # A sender label is neither an authenticated identity nor a valid first-line claim.
    # Surface a displaced claim for reconciliation instead of making the work look free.
    claim = r"claim:[ \t]+([A-Za-z0-9][A-Za-z0-9_.-]{0,95})"
    if len(lines) > 1 and re.fullmatch(r"from:[ \t]+\S.*", lines[0]):
        displaced = re.fullmatch(claim, lines[1])
        if displaced:
            return "reconcile", displaced[1]
    head = re.fullmatch(claim, lines[0])
    tail = re.fullmatch(r"done:[ \t]+([A-Za-z0-9][A-Za-z0-9_.-]{0,95})", lines[-1])
    if head and not tail:
        return "claim", head[1]
    if tail and not head:
        return "done", tail[1]
    return None


def _item(row, url):
    body = row.get("body")
    if body is None:
        body = ""
    account = row.get("user") or row.get("author")
    actual = row.get("html_url") or row.get("url")
    author = account.get("login") if isinstance(account, dict) else None
    created = row.get("created_at") or row.get("createdAt")
    if (actual != url or not isinstance(author, str) or not author.strip()
            or not isinstance(body, str) or not isinstance(created, str)):
        raise ValueError("unbound issue entry")
    when = datetime.fromisoformat(created)
    if when.tzinfo is None:
        raise ValueError("unverified message time")
    # Edits to an earlier entry must resurface even after later comments were read.
    version = sha256(json.dumps([url, author, created, row.get("title"), body],
                                separators=(",", ":")).encode()).hexdigest()
    return when, version, author, body


def pickup(url, issue, comments, *, seen=None):
    """List changed references and compare declarations across the complete supplied history.

    Only the host records a version in seen after separately confirming it was read.
    A marker, a previous poll or a matching claim/done pair never does that.
    """
    if not isinstance(url, str) or not re.fullmatch(
            r"https://github\.com/[\w.-]+/[\w.-]+/issues/[1-9][0-9]*", url):
        raise ValueError("expected one pinned GitHub issue")
    if not isinstance(issue, dict) or not isinstance(comments, list):
        raise ValueError("missing issue snapshot")
    seen = {} if seen is None else seen
    if not isinstance(seen, dict):
        raise ValueError("expected a read checkpoint")
    root = _item(issue, url)
    items = {}
    for row in comments:
        cid = row.get("id") if isinstance(row, dict) else None
        if type(cid) is not int or cid < 1:
            raise ValueError("missing comment ID")
        ref = f"{url}#issuecomment-{cid}"
        item = _item(row, ref)
        if item[0] < root[0] or items.setdefault(cid, item) != item:
            raise ValueError("conflicting comment snapshots")
    versions = {url: root[1]}
    claims = defaultdict(list)
    for cid, (_, version, author, body) in sorted(items.items(), key=lambda x: (x[1][0], x[0])):
        ref = f"{url}#issuecomment-{cid}"
        versions[ref] = version
        mark = _declaration(body)
        if mark:
            kind, key = mark
            claims[key].append((kind, author.casefold(), ref))
    states = {}
    for key, events in claims.items():
        kinds = [e[0] for e in events]
        if kinds == ["claim"]:
            state = "claimed"
        elif kinds == ["claim", "done"] and events[0][1] == events[1][1]:
            state = "reported"
        else:
            state = "reconcile"
        states[key] = dict(state=state, references=[e[2] for e in events])
    return dict(unread={ref: v for ref, v in versions.items() if seen.get(ref) != v}, claims=states)


def main():
    # A connector may provide the same data without exposing its credentials to a watcher.
    payload = json.load(sys.stdin.buffer)  # Let the JSON decoder handle a UTF-8 signature.
    print(json.dumps(pickup(payload["url"], payload["issue"], payload["comments"], seen=payload.get("seen"))))


if __name__ == "__main__":
    main()
