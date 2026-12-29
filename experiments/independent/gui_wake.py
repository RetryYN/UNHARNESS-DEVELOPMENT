"""Control-only notification from a host-registered GUI hook. Does not install hooks."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import time

from gui_delivery import claim, letter, receipt


ACK = {
    "notice": ("依頼があります。内容の実行はまだ許可されていません。", "READY"),
    "handoff": ("保存された残作業が再び引継ぎ可能です。", "HANDOFF"),
    "renewal-required": ("旧期限が過ぎました。残作業は再承認待ちです。", "WAITING"),
    "received": ("依頼元が結果を受領しました。", "RECEIVED"),
}


def control_text(kind):
    """Never interpolate a peer's prompt, project name or hook payload in a wake-up."""
    description, label = ACK[kind]
    return (f"UNHARNESS 通知。{description}作業、ツール利用、再委任、追加課金はせず、"
            f"受信確認だけを行ってください。指定された識別行と、ACK に半角空白と {label} "
            "を続けた行の計2行だけで返信してください。")


class StopObserver:
    """A Stop output must already have been reserved. Never call a courier from here."""
    control_only = True

    async def checkpoint(self, permit):
        raise ValueError("no Stop delivery to observe")


def local_path(value, expected):
    if not isinstance(value, str) or not expected.is_absolute():
        return False
    if value.startswith(("~/", "~\\")):
        value = Path.home() / value[2:]
    return Path(value) == expected


class IncompleteAppend(ValueError):
    """A bounded observer may wait for more bytes on this same branch."""


@dataclass(frozen=True)
class Branch:
    """Host-pinned tail of the selected transcript, including the byte offset."""
    cursor: int
    head: str

    @classmethod
    def capture(cls, path):
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            raise ValueError("missing transcript")
        with path.open("rb") as stream:
            cursor = stream.seek(0, 2)
            return cls(cursor, cls._digest(stream, cursor))

    @staticmethod
    def _digest(stream, cursor):
        start = max(0, cursor - 1_048_576)
        stream.seek(start)
        history = stream.read(cursor - start)
        if len(history) != cursor - start or (history and not history.endswith(b"\n")):
            raise ValueError("incomplete transcript checkpoint")
        return sha256(history).hexdigest()

    def verify(self, stream, cursor):
        if cursor != self.cursor or self._digest(stream, cursor) != self.head:
            raise ValueError("changed transcript checkpoint")

    def last(self, path, cursor):
        if path.is_symlink() or not path.is_file():
            raise ValueError("missing transcript")
        with path.open("rb") as stream:
            self.verify(stream, cursor)
            start = max(0, cursor - 1_048_576)
            stream.seek(start)
            rows = stream.read(cursor - start).splitlines()
        if not rows or (start and len(rows) < 2):
            raise ValueError("missing branch head")
        head = json.loads(rows[-1])
        if not isinstance(head, dict):
            raise ValueError("unknown branch head")
        return head

    def appended(self, path, cursor):
        if path.is_symlink() or not path.is_file():
            raise ValueError("missing transcript")
        with path.open("rb") as stream:
            self.verify(stream, cursor)
            tail = stream.read(1_048_577)
        if len(tail) > 1_048_576:
            raise ValueError("transcript append too large")
        if not tail.endswith(b"\n"):
            raise IncompleteAppend("missing or incomplete transcript append")
        for line in tail.splitlines():
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError("unknown transcript record")
            yield row


def reserve_notice(session, permit, cursor):
    """Record the one permitted signal. A peer must acknowledge the actual receipt later."""
    if permit.purpose not in ACK or permit.required_lines != ("ACK",) or receipt(session, permit):
        return None
    text = control_text(permit.purpose)
    return letter(text, claim(session, permit, text, cursor, wake=True))


def wait_notice(session, approve, *, until, seconds, monotonic=time.monotonic, pause=time.sleep):
    """Wait through an idle period within a single host lease, no external API polling."""
    if type(seconds) is not int or seconds < 0 or type(until) is not int:
        raise ValueError("missing wait budget")
    deadline = monotonic() + seconds
    while session.host.clock() < until:
        for msg in session.listen():
            if msg["kind"] not in ("request", "handoff", "renewal-required", "received"):
                continue
            grant = approve(dict(msg))
            if grant is None:
                continue
            kind = "notice" if msg["kind"] == "request" else msg["kind"]
            if ((grant.operation, grant.generation, grant.purpose, grant.anchor)
                    != (msg["operation"], msg["generation"], kind, str(msg["seq"]))
                    or grant.until > until or grant.until <= session.host.clock()):
                continue
            yield grant
        left = min(deadline - monotonic(), (until - session.host.clock()) / 1000)
        if left <= 0:
            return
        pause(min(0.5, left))
        if monotonic() >= deadline:
            return
