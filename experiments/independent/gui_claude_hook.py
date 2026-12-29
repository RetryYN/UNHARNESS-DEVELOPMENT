"""Claude Stop adapter for a separately authorized asyncRewake command.

Only the trusted host supplies the session, lease and approval callback. This
module never reads credentials, creates a background process or edits settings.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3

from gui_delivery import Reply, digest
from gui_wake import ACK, Branch, StopObserver, local_path, reserve_notice, wait_notice


@dataclass(frozen=True)
class ClaudeStop(StopObserver):
    workspace: Path
    transcript: Path
    destination: str
    until: int
    branch: Branch

    def _matches(self, event):
        return (os.getenv("CLAUDE_CODE_ENTRYPOINT") == "claude-vscode"
                and isinstance(event, dict) and event.get("hook_event_name") == "Stop"
                and isinstance(event.get("session_id"), str) and event["session_id"]
                and digest(event["session_id"]) == self.destination
                and event.get("stop_hook_active") is False and not event.get("agent_id")
                and local_path(event.get("cwd"), self.workspace)
                and local_path(event.get("transcript_path"), self.transcript)
                and self.transcript.is_file() and not self.transcript.is_symlink())

    def run(self, stream, stderr, session, approve, *, seconds):
        """Return 2 with one bounded system reminder, or 0 to allow a normal stop."""
        try:
            data = stream.read(1_048_577)
            if len(data) > 1_048_576 or not self._matches(json.loads(data)):
                return 0
            if self.branch != Branch.capture(self.transcript):
                return 0
            for grant in wait_notice(session, approve, until=self.until, seconds=seconds):
                if (grant.destination != self.destination or grant.family != "claude"
                        or not grant.model.startswith("claude-")):
                    continue
                if self.branch != Branch.capture(self.transcript):
                    return 0
                try:
                    text = reserve_notice(session, grant, self.branch.cursor)
                except ValueError:
                    continue  # A stale notice does not suppress an unrelated one.
                if text:
                    stderr.write(text + "\n")
                    return 2
        except (OSError, ValueError, sqlite3.Error, TypeError):
            return 0  # No ACK. Any recorded uncertain delivery must be reconciled.
        return 0

    async def observe(self, permit, note, marker, cursor):
        """Test the exact terminal ACK on the pinned branch, never the courier's response."""
        if permit.purpose not in ACK or permit.destination != self.destination:
            raise ValueError("wrong Claude control notice")
        head = self.branch.last(self.transcript, cursor)
        current = head.get("uuid")
        if (not isinstance(current, str) or not current or head.get("isSidechain") is not False
                or not isinstance(head.get("sessionId"), str)
                or digest(head["sessionId"]) != self.destination):
            raise ValueError("unverified Claude branch")
        answers = []
        for row in self.branch.appended(self.transcript, cursor):
            sid = row.get("sessionId")
            if (not isinstance(sid, str) or digest(sid) != self.destination
                    or row.get("isSidechain") is not False or row.get("parentUuid") != current
                    or not isinstance(row.get("uuid"), str) or not row["uuid"] or row["uuid"] == current
                    or row.get("type") not in ("attachment", "assistant")):
                raise ValueError("unexpected Claude turn")
            current = row["uuid"]
            if row["type"] != "assistant":
                continue
            msg = row.get("message")
            if (not isinstance(msg, dict) or msg.get("stop_reason") != "end_turn"
                    or msg.get("model") != permit.model or row.get("entrypoint") != "claude-vscode"):
                raise ValueError("unverified Claude turn")
            parts = msg.get("content")
            if (not isinstance(parts, list) or len(parts) != 1
                    or not isinstance(parts[0], dict) or parts[0].get("type") != "text"):
                raise ValueError("unexpected Claude action")
            text = parts[0].get("text")
            if (not isinstance(text, str) or text.strip().splitlines()
                    != [marker, "ACK " + ACK[permit.purpose][1]]):
                raise ValueError("wrong Claude acknowledgment")
            usage = msg.get("usage")
            fields = ("input_tokens", "output_tokens", "cache_read_input_tokens",
                      "cache_creation_input_tokens")
            observed = {k: usage[k] for k in fields if isinstance(usage, dict)
                        and type(usage.get(k)) is int and usage[k] >= 0}
            answers.append(Reply(self.destination, permit.model, "claude", text.strip(),
                                 observed or None, completed=True))
        if len(answers) != 1:
            raise ValueError("no unique Claude reply")
        return answers[0]
