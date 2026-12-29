"""One AG Stop boundary. No hook installation, ACP session, extra permission or agent launch.

The application owns the binding, ledger and lease. Only the event comes from stdin.
An already idle conversation needs a separate live receiver (see gui_notify.ag_signal).
"""
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3

from gui_ag_idle import completed_turn
from gui_delivery import Reply, digest
from gui_wake import ACK, Branch, StopObserver, local_path, reserve_notice


def _last_step(record, model):
    step = record.get("step_index")
    if type(step) is not int or step < 0 or not completed_turn(record, model):
        raise ValueError("missing completed AG turn")
    return step


@dataclass(frozen=True)
class StopBoundary(StopObserver):
    workspace: Path
    transcript: Path
    destination: str  # hash of the GUI conversation with a host-observed visible branch
    branch: Branch

    def _matches(self, event, permit):
        # VS Code can run the hook in .agents. The trusted host and the Stop
        # event carry the workspace, independently of the process directory.
        if not isinstance(event, dict) or event.get("hookEventName") != "Stop":
            return False
        sid = event.get("conversationId")
        return (
            isinstance(sid, str) and sid and digest(sid) == self.destination == permit.destination
            and event.get("rootConversationId") in (None, "", sid)
            and event.get("modelName") == permit.model and permit.model.startswith("gemini-")
            and permit.family == "gemini" and permit.purpose in ACK
            and permit.required_lines == ("ACK",)
            and event.get("terminationReason") == "NO_TOOL_CALL" and not event.get("error")
            and type(event.get("executionNum")) is int and event["executionNum"] == 0
            and event.get("continuationActive") is False and event.get("fullyIdle") is True
            and local_path(event.get("cwd"), self.workspace)
            and type(event.get("workspacePaths")) is list and len(event["workspacePaths"]) == 1
            and local_path(event["workspacePaths"][0], self.workspace)
            and local_path(event.get("transcriptPath"), self.transcript)
            and self.transcript.is_file() and not self.transcript.is_symlink())

    def stop(self, event, session, permit):
        """Return one system notice at normal turn end. No answer means no ACK."""
        if not self._matches(event, permit):
            return {}
        cursor = self.transcript.stat().st_size
        _last_step(self.branch.last(self.transcript, cursor), permit.model)
        note = reserve_notice(session, permit, cursor)
        return {"decision": "continue", "reason": note} if note else {}

    async def observe(self, permit, note, marker, cursor):
        """Verify only the new slice. Refuse another turn, edited history or a non-final reply."""
        if (not self.transcript.is_file() or self.transcript.is_symlink() or
                self.transcript.stat().st_size <= cursor or permit.purpose not in ACK):
            raise ValueError("no new AG history")
        last = _last_step(self.branch.last(self.transcript, cursor), permit.model)
        matches = []
        for row in self.branch.appended(self.transcript, cursor):
            step = row.get("step_index")
            if type(step) is not int or step <= last or row.get("type") == "USER_INPUT":
                raise ValueError("intervening turn or diverged AG history")
            last = step
            if (row.get("type") == "SYSTEM_MESSAGE" and row.get("source") == "SYSTEM"
                    and row.get("status") == "DONE" and not row.get("tool_calls")):
                continue
            content = row.get("content", "")
            if (not completed_turn(row, permit.model) or not isinstance(content, str)
                    or content.strip().splitlines() != [marker, "ACK " + ACK[permit.purpose][1]]):
                raise ValueError("AG reply mismatch")
            usage = {k: row[k] for k in ("input_tokens", "cache_read_tokens", "output_tokens")
                     if type(row.get(k)) is int and row[k] >= 0}
            matches.append(Reply(self.destination, permit.model, "gemini", content.strip(),
                                 usage or None, completed=True))
        if len(matches) != 1:
            raise ValueError("no unique AG reply")
        return matches[0]


def run_hook(stream, output, boundary, session, permit):
    """One synchronous stdin/stdout adapter. Do not log event text or credentials."""
    try:
        raw = stream.read(1_048_577)
        result = boundary.stop(json.loads(raw), session, permit) if len(raw) <= 1_048_576 else {}
    except (ValueError, OSError, sqlite3.Error, TypeError, KeyError):
        result = {}
    output.write(json.dumps(result) + "\n")
