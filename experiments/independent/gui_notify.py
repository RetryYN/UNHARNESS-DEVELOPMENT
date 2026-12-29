"""Opt-in host notifications for a *bound* GUI. No automatic model launch, login or fallback."""
from collections.abc import Callable
from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "unharness"))
from gui_mail import wait
from runtime import transaction


@dataclass(frozen=True)
class Signal:
    # Pin one transport to a single host-observed recipient and connection generation.
    scope: str
    actor: str
    epoch: int
    expires: int
    deliver: Callable[[str], bool | None]


def reserve_signal(db, session, seq, batch, *, reconnected=False):
    """One wake per mailbox entry, even when a hook and an idle monitor race."""
    db.execute("""CREATE TABLE IF NOT EXISTS gui_signals(
        scope TEXT, actor TEXT, epoch INTEGER, seq INTEGER, batch TEXT, state TEXT,
        PRIMARY KEY(scope,actor,epoch,seq))""")
    return db.execute("""INSERT INTO gui_signals VALUES(?,?,?,?,?,'unknown')
        ON CONFLICT(scope,actor,epoch,seq) DO UPDATE SET batch=excluded.batch, state='unknown'
        WHERE gui_signals.state='unavailable' AND ?""",
        (session.host.scope, session.peer.actor, session.peer.epoch, seq, batch,
         reconnected is True)).rowcount == 1


def notify(session, signal, *, approved, reconnected=False):
    """Each batch is attempted once. Reconciliation uses the mailbox, never the send exit code."""
    host, peer = session.host, session.peer
    if (not isinstance(signal, Signal) or signal.scope != host.scope or signal.actor != peer.actor
            or type(signal.epoch) is not int or signal.epoch != peer.epoch
            or type(signal.expires) is not int or not callable(signal.deliver)):
        return "unbound"
    if approved is not True or host.clock() >= signal.expires:
        return "not-authorized"
    batch = uuid.uuid4().hex
    with transaction(host.path) as db:
        queued = []
        for msg in session._pending(db):
            if msg["kind"] == "progress":
                continue
            job = session._notice(db, msg)
            if not job or job["channel"] != "gui":
                continue
            if reserve_signal(db, session, msg["seq"], batch, reconnected=reconnected):
                queued.append(msg["seq"])
        if not queued:
            return "no-new-notices"
    # Keep an uncertain outcome if the process stops here. An advisory wake is never a grant.
    state = "unknown"
    try:
        remaining = {r["seq"] for r in session.listen()}
        if host.clock() >= signal.expires or not remaining.intersection(queued):
            state = "withdrawn"
        else:
            outcome = signal.deliver(batch)
            if outcome is None:
                state = "unavailable"
            elif outcome is True:
                state = "signalled"
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    with transaction(host.path) as db:
        db.execute("UPDATE gui_signals SET state=? WHERE batch=?", (state, batch))
    return state


def file_signal(directory):
    """A private directory per session, watched by its own already-running GUI tool."""
    root = Path(directory).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("expected a session directory")

    def write(batch):
        if not re.fullmatch("[0-9a-f]{32}", batch):
            raise ValueError("bad signal")
        with (root / (batch + ".notice")).open("xb") as handle:
            handle.write(b"check-inbox\n")
        return True
    return write


def listen_files(directory, known, seconds):
    """Used only by an existing monitor. A marker has no payload or command to execute."""
    def changes():
        return sorted(p.name for p in Path(directory).glob("*.notice")
                      if re.fullmatch("[0-9a-f]{32}\\.notice", p.name) and p.name not in known)
    return wait(changes, seconds)


def ag_context(conversation):
    """Inspect only this process's own context, without returning an address or secret."""
    if not (isinstance(conversation, str) and
            re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,127}", conversation)
            and os.getenv("ANTIGRAVITY_CONVERSATION_ID") == conversation):
        return "unbound"
    address = re.fullmatch(r"(?:localhost|127\.0\.0\.1):([0-9]{1,5})", os.getenv("ANTIGRAVITY_LS_ADDRESS", ""))
    if not address or not 0 < int(address[1]) < 65536 or not os.getenv("ANTIGRAVITY_CSRF_TOKEN"):
        return "no-hub"
    return "local-hub"


def ag_check_text(acknowledgment):
    if not isinstance(acknowledgment, str) or not re.fullmatch("[a-f0-9]{24}", acknowledgment):
        raise ValueError("invalid AG acknowledgment challenge")
    return ("UNHARNESS delivery check. No tools, changes or delegation. "
            "Reply here with one plain line only. Start with ACK UH- and append "
            f"these 24 characters directly after the hyphen: {acknowledgment}")


def ag_signal(executable, conversation, *, run=subprocess.run, acknowledgment=None, notice=None):
    """Only fixed control messages in the already bound AG shell, never agent-supplied prompts."""
    binary = Path(executable)
    if not binary.is_absolute() or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,127}", conversation):
        raise ValueError("unbound AG destination")
    if notice is not None:
        from gui_delivery import letter
        from gui_wake import ACK, control_text
        if (acknowledgment is not None or type(notice) is not tuple or len(notice) != 2
                or type(notice[0]) is not str or notice[0] not in ACK or type(notice[1]) is not str
                or not re.fullmatch("[a-f0-9]{24}", notice[1])):
            raise ValueError("unexpected AG control message")
        text = letter(control_text(notice[0]), notice[1])
    else:
        text = ("UNHARNESS: check your pending notifications." if acknowledgment is None
                else ag_check_text(acknowledgment))

    def send(_batch):
        # Never discover credentials from other processes. No untrusted text in system messages.
        if ag_context(conversation) != "local-hub":
            return None
        env = {key: os.environ[key] for key in ("SystemRoot", "ANTIGRAVITY_LS_ADDRESS",
               "ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_CSRF_TOKEN") if key in os.environ}
        result = run([str(binary), "agentapi", "send-message", conversation, text],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     timeout=10, check=False, env=env)
        return result.returncode == 0
    return send


if __name__ == "__main__":
    # Local presence check for the shell of an already open GUI, no model invocation.
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--ag-context", action="store_true", required=True)
    parser.parse_args()
    print(ag_context(os.getenv("ANTIGRAVITY_CONVERSATION_ID")))
