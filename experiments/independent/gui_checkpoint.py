"""Check Issue changes while Codex is busy, without waiting or dispatching work.

Read the existing local mailbox at a step boundary. The GUI may consume its
queued message later. Only the linked Issue can change the scope of an action.
A local check never moves the transport record, approves work or starts a turn.
"""
import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from time import sleep


FOLDER = Path(__file__).resolve().parents[2] / "work/gui-lane/codex"
KEY = re.compile(r"[0-9]{19}-[0-9a-f]{8}")
THREAD = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
REF = re.compile(r"https://github\.com/example/project/(?:issues|pull)/"
                 r"([1-9][0-9]{0,8})(?:#issuecomment-[1-9][0-9]{0,18})?")
# Transport completion is not an acknowledgement of the Issue contents.
STATES = ("", "sending", "sent", "shown", "unseen", "done")


@dataclass(frozen=True)
class Change:
    key: str
    sender: str
    ref: str

    def token(self, thread):
        # A recycled filename, registration or changed URL must not inherit a check.
        data = json.dumps([thread, self.key, self.sender, self.ref], separators=(",", ":"))
        return self.key + "." + sha256(data.encode()).hexdigest()


class IncompleteRead(OSError):
    """A partial result is useful for handling changes but cannot prove an empty inbox."""

    def __init__(self, pending):
        super().__init__("incomplete mailbox")
        self.pending = pending


def _registered(folder, thread):
    if (not thread or not THREAD.fullmatch(thread)
            or (folder / "thread").read_text("utf-8").strip() != thread):
        raise ValueError("use the registered Codex conversation")


def _changes(folder, thread, issue):
    _registered(folder, thread)
    found, missed = {}, set()
    listing_failed = False
    # A refused dispatch can move sending/ back into an already scanned inbox.
    # A second pass also retries transient Windows sharing violations.
    for index, state in enumerate(STATES * 2):
        if index == len(STATES) and (listing_failed or missed):
            sleep(.005)  # Give a transient Windows sharing violation a chance to clear.
        try:
            paths = list((folder / state).iterdir())
        except FileNotFoundError:
            continue  # State directories are created on demand.
        except OSError:
            # A later successful listing cannot recover a notice that moved backwards.
            listing_failed = True
            continue
        for path in paths:
            if path.suffix != ".json" or not KEY.fullmatch(path.stem):
                continue
            try:
                row = json.loads(path.read_text("utf-8"))
            except (OSError, ValueError):
                missed.add(path.stem)
                continue
            missed.discard(path.stem)
            if not isinstance(row, dict):
                missed.add(path.stem)
                continue
            if (row.get("to") != thread or row.get("update") is not True
                    or row.get("from") not in ("ag", "claude") or not isinstance(row.get("ref"), str)):
                continue
            ref = REF.fullmatch(row["ref"])
            if not ref or (issue is not None and int(ref[1]) != issue):
                continue
            item = Change(path.stem, row["from"], row["ref"])
            if found.setdefault(item.key, item) != item:
                raise ValueError("conflicting notices for one ID")
    _registered(folder, thread)
    current = {item.token(thread): item for _, item in sorted(found.items())}
    return current, listing_failed or bool(missed)


def checkpoint(folder, thread, *, issue=None, seen=()):
    """Return pending changes. Mark only exact, checked records for this conversation."""
    current, partial = _changes(folder, thread, issue)
    checked = folder / "checked"
    if seen:
        if not set(seen) <= current.keys():
            raise ValueError("unknown or changed notice")
        checked.mkdir(exist_ok=True)
        for token in set(seen):
            _registered(folder, thread)
            try:
                (checked / token).touch(exist_ok=False)
            except FileExistsError:
                pass  # A second check cannot close any other notice.
        current, partial = _changes(folder, thread, issue)
    pending = {token: item for token, item in current.items() if not (checked / token).is_file()}
    if partial:
        raise IncompleteRead(pending)
    return pending


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issue", type=int, help="only this Issue or PR number")
    parser.add_argument("--seen", nargs="+", default=(), metavar="TOKEN",
                        help="mark only the changes checked in the Issue")
    args = parser.parse_args(argv)
    partial = False
    try:
        if args.issue is not None and args.issue < 1:
            raise ValueError("expected a positive Issue number")
        changes = checkpoint(FOLDER, os.environ.get("CODEX_THREAD_ID"), issue=args.issue, seen=args.seen)
    except IncompleteRead as error:
        changes, partial = error.pending, True
    except (ValueError, OSError):
        print("checkpoint unavailable, check the registration and Issue directly", file=sys.stderr)
        return 1
    for token, item in changes.items():
        print(f"UH-CHANGE {token} from={item.sender} {item.ref}")
    if changes:
        print("Read the Issue before the next affected step. Skip answered work. No authority is granted.")
    if partial:
        print("checkpoint incomplete, check the Issue directly", file=sys.stderr)
        return 1
    print(f"unchecked changes {len(changes)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
