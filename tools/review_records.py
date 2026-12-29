"""Append per-PR verdicts and prepare pr_check.py --evidence. No network access."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys


@contextmanager
def journal(root, pr):
    if type(pr) is not int or pr <= 0:
        raise ValueError("invalid PR")
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    # Closing the sidecar releases the OS lock even on an exception or crash.
    with (root / f"{pr}.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        with (root / f"{pr}.jsonl").open("a+b") as stream:
            stream.seek(0)
            yield stream


def encode(row):
    return (json.dumps(row, sort_keys=True, allow_nan=False) + "\n").encode("ascii")


def append(root, pr, row):
    if not isinstance(row, dict) or type(row.get("pr")) is not int or row["pr"] != pr:
        raise ValueError("wrong PR")
    line = encode(row)
    with journal(root, pr) as stream:
        for old in stream:
            if not old.endswith(b"\n"):
                raise ValueError("torn journal")
            if line == old:
                return False
        stream.write(line)
        stream.flush()
        os.fsync(stream.fileno())
    return True


def version(base, head, tree):
    if not all(isinstance(s, str) and re.fullmatch("[0-9a-f]{40}", s) for s in (base, head, tree)):
        raise ValueError("expected full Git identifiers")
    return base, head, tree


def normalized(name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("missing name or reference")
    return name.strip().casefold()


FAMILIES = {
    "claude": "claude", "claude code": "claude", "anthropic claude": "claude",
    "codex": "codex", "openai codex": "codex", "codex cli": "codex",
    "ag": "antigravity", "antigravity": "antigravity", "google antigravity": "antigravity",
}


def family(name):
    key = normalized(name)
    return FAMILIES.get(key, key)  # Preserve unknown issuers for objections.


ABSENT = object()  # The caller named no writers. None is a value somebody wrote, and it is not usable.


def named(writers):
    """Families the caller named: empty if nothing was named, None if what was given cannot be used."""
    if writers is ABSENT:
        return set()
    if isinstance(writers, (list, tuple)) and writers and all(isinstance(n, str) and n.strip() for n in writers):
        return {family(n) for n in writers}
    return None


def authorship(declared, head, given):
    """Families that wrote this head, and whether that list is settled."""
    if given is None:
        return set(), False  # No journal record makes up for an unusable list.
    if not declared:
        return given, bool(given) and given <= FAMILIES.keys()
    rows = [(r, when) for r, when in declared.values() if r["head"] == head]
    # A withdrawal ends every declaration up to its time, so a duplicate cannot stand in.
    ended = max((when for r, when in rows if "withdraws" in r), default=None)
    live = [r for r, when in rows if "withdraws" not in r and (ended is None or when > ended)]
    lists = {frozenset(map(family, r["families"])) for r in live} | ({frozenset(given)} if given else set())
    names = set(given).union(*lists)
    complete = (bool(live) and len(lists) == 1 and bool(names) and names <= FAMILIES.keys()
                and all(r["verified"] and r["complete"] for r in live))
    return names, complete


def reconcile(lines, pr, current, given, *, as_of=None):
    records, latest, revoked, declared = {}, {}, set(), {}
    for line in lines:
        r = json.loads(line)
        if not isinstance(r, dict) or encode(r) != line or type(r["pr"]) is not int or r["pr"] != pr:
            raise ValueError("broken record")
        key = r["id"]
        normalized(key)
        normalized(r["source"])
        if key in records or key in declared or r["kind"] not in ("github", "external", "check", "writers"):
            raise ValueError("conflicting id or unknown channel")
        when = datetime.fromisoformat(r["at"])
        if when.tzinfo is None or type(r["verified"]) is not bool:
            raise ValueError("missing time zone or provenance")
        when = when.astimezone(timezone.utc)
        if as_of is not None and when > as_of:
            raise ValueError("future journal entry")
        if r["kind"] == "writers":
            version(r["head"], r["head"], r["head"])
            if "withdraws" not in r:
                if type(r["complete"]) is not bool or not isinstance(r["families"], list):
                    raise ValueError("invalid writers")
                for name in r["families"]:
                    normalized(name)
            declared[key] = r, when
            continue
        who = family(r["family"])
        for field in ("findings", "removals"):
            if field in r and not isinstance(r[field], list):
                raise ValueError("invalid list")
        for finding in r.get("findings", []):
            normalized(finding["severity"])
        for removal in r.get("removals", []):
            normalized(removal)
        if type(r["independent"]) is not bool:
            raise ValueError("missing time zone or provenance")
        target = version(r["base"], r["head"], r["tree"])
        if r["result"] not in ("pass", "reject", "withdrawn", "resolved") or ("withdraws" in r) != (r["result"] == "withdrawn"):
            raise ValueError("invalid decision")
        if r["result"] == "resolved":
            refs = r["resolves"]
            if (not isinstance(refs, list) or not refs or len(set(refs)) != len(refs)
                    or r["kind"] == "check" or r["independent"] or r.get("findings") or r.get("removals")):
                raise ValueError("a resolution only names prior rejections")
        elif "resolves" in r:
            raise ValueError("resolves requires a resolution")
        records[key] = r, who, when, target
        if r["kind"] != "check" and r["result"] in ("pass", "reject"):
            latest[who] = max(when, latest.get(who, when))

    for r, who, when, target in records.values():
        if r["result"] == "withdrawn":
            old, issuer, issued, original = records[r["withdraws"]]
            if (old["result"] not in ("pass", "resolved") or issuer != who or original != target
                    or old["kind"] != r["kind"] or issued >= when or not r["verified"]):
                raise ValueError("withdrawal does not match decision")
            revoked.add(old["id"])
        elif r["result"] == "resolved":
            for ref in r["resolves"]:
                old, issuer, issued, _ = records[ref]
                if (old["result"] != "reject" or issuer != who or issued >= when
                        or old["kind"] != r["kind"] or not old["verified"]):
                    raise ValueError("resolution does not match a verified prior rejection")

    for r, when in declared.values():
        if "withdraws" in r:
            old, issued = declared[r["withdraws"]]
            if "withdraws" in old or old["head"] != r["head"] or issued >= when or not r["verified"]:
                raise ValueError("withdrawal does not match writers")

    authors, complete = authorship(declared, current[1], given)
    usable = authors if complete else set()
    verdicts = []
    for r, who, when, target in records.values():
        if r["kind"] == "check":
            continue
        # A writer can confirm their own fixes, never approve the change.
        eligible = r["verified"] and current == target and r["id"] not in revoked
        approval = (r["result"] == "pass" and r["independent"] and complete
                    and who in FAMILIES and who not in usable and latest[who] == when)
        resolution = r["result"] == "resolved" and who in usable
        verified = r["verified"] if r["result"] == "reject" else eligible and (approval or resolution)
        verdicts.append(r | {"family": who, "verified": verified})
    return verdicts, authors, complete


def evidence(root, pr, base, head, tree, writers=ABSENT, *, as_of=None):
    """tree is None for a conflicted pull request: it matches no record, so only objections stay."""
    current = version(base, head, base if tree is None else tree)[:2] + (tree,)
    given = named(writers)
    with journal(root, pr) as stream:
        try:
            rows, authors, complete = reconcile(stream, pr, current, given, as_of=as_of)
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
            # pr_check treats this as unreadable for this PR alone.
            rows, authors, complete = [{"pr": pr}], given or set(), False
    return {"writers": {str(pr): {"families": sorted(authors), "complete": complete}},
            "verdicts": rows}


def export_all(root, report, writers):
    """One evidence file for every pull request in a pr_check.py --json report."""
    # A mistyped key would silently count as "nothing named", so the whole table is refused.
    if not isinstance(writers, dict) or not all(
            isinstance(key, str) and re.fullmatch("[1-9][0-9]*", key) for key in writers):
        raise ValueError("writers must be a JSON object keyed by PR number")
    pulls = report.get("pulls") if isinstance(report, dict) else None
    if not isinstance(pulls, list) or not all(
            isinstance(row, dict) and type(row.get("pr")) is int and row["pr"] > 0 for row in pulls
    ) or len({row["pr"] for row in pulls}) != len(pulls):
        raise ValueError("report needs a list of pulls, each with its own PR number")
    merged = {"writers": {}, "verdicts": []}
    for row in pulls:
        pr = row["pr"]
        try:
            base, head, tree = row["base"], row["head"], row["tree"]
            version(base, head, base if tree is None else tree)
        except (KeyError, ValueError):
            # Without its version nothing can be matched. Hold this pull request and no other.
            merged["writers"][str(pr)] = {"families": [], "complete": False}
            merged["verdicts"].append({"pr": pr})
            continue
        one = evidence(root, pr, base, head, tree, writers.get(str(pr), ABSENT))
        merged["writers"].update(one["writers"])
        merged["verdicts"] += one["verdicts"]
    return merged


def unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("duplicate JSON key")
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("pr", type=lambda value: value if value == "all" else int(value))
    commands = parser.add_subparsers(required=True, dest="command")
    commands.add_parser("append", help="read one decision from stdin")
    export = commands.add_parser("export")
    for arg in ("base", "head", "tree"):
        export.add_argument(arg)
    export.add_argument("--writer", action="append", help="repeat for ALL contributing families")
    every = commands.add_parser("export-report", help="with pr 'all': versions from pr_check.py --json")
    every.add_argument("report", type=Path)
    every.add_argument("--writers", type=Path, help='{"123": ["Codex"]}, ALL contributing families per PR')
    args = parser.parse_args()
    if (args.command == "export-report") != (args.pr == "all"):
        parser.error("use pr 'all' with export-report, and a number otherwise")
    if args.command == "export-report":
        def load(path):
            return json.loads(path.read_text("utf-8-sig"), object_pairs_hook=unique)
        try:
            writers = load(args.writers) if args.writers else {}
            print(json.dumps(export_all(args.directory, load(args.report), writers)))
        except ValueError as error:
            parser.error(str(error))
    elif args.command == "append":
        append(args.directory, args.pr, json.load(sys.stdin.buffer, object_pairs_hook=unique))
    else:
        print(json.dumps(evidence(args.directory, args.pr, args.base, args.head, args.tree,
                                  args.writer or ABSENT)))


if __name__ == "__main__":
    main()
