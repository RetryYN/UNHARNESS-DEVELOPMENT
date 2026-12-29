"""Host adapter for one AG inbox notification, without a resident process or GUI controls.

Use gui_dispatch.acknowledge with control_text(permit.purpose). The host supplies
one already bound AG shell, the observed idle pane, clock and transport. This
module never locates a shell, installs hooks or grants a work start.
"""
import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
import time

from gui_ag_idle import completed_turn, verified_exchange
from gui_delivery import Reply, digest, letter
from gui_notify import ag_context, ag_signal
from gui_wake import ACK, Branch, IncompleteAppend, control_text


@dataclass(frozen=True)
class IdleInbox:
    executable: Path
    conversation: str = field(repr=False)
    transcript: Path = field(repr=False)
    branch: Branch
    idle: Callable[[str, Branch], bool]
    clock: Callable[[], int]
    run: Callable
    seconds: int = 0
    control_only = True

    @property
    def destination(self):
        return digest(self.conversation)

    def _check(self, permit):
        if (permit.destination != self.destination or permit.purpose not in ACK
                or permit.family != "gemini" or permit.required_lines != ("ACK",)
                or permit.approved_text != digest(control_text(permit.purpose))
                or type(self.seconds) is not int or self.seconds < 0
                or self.clock() >= permit.until):
            raise ValueError("wrong or expired AG notification")

    def _ready(self, permit):
        self._check(permit)
        if (not self.executable.is_absolute() or not callable(self.run)
                or ag_context(self.conversation) != "local-hub"
                or self.idle(self.destination, self.branch) is not True
                or self.transcript.stat().st_size != self.branch.cursor):
            raise ValueError("AG pane not ready")
        head = self.branch.last(self.transcript, self.branch.cursor)
        index = head.get("step_index")
        if type(index) is not int or index < 0 or not completed_turn(head, permit.model):
            raise ValueError("unconfirmed AG model or turn")

    async def checkpoint(self, permit):
        self._ready(permit)
        return self.branch.cursor

    async def deliver(self, permit, note, marker, cursor, revalidate):
        challenge = marker.removeprefix("UH-")
        self._ready(permit)
        if cursor != self.branch.cursor or note != letter(control_text(permit.purpose), challenge):
            raise ValueError("changed AG notification")
        send = ag_signal(self.executable, self.conversation, run=self.run,
                         notice=(permit.purpose, challenge))

        def once():
            revalidate()
            if send(challenge) is not True:
                raise ValueError("unconfirmed AG send")

        await asyncio.to_thread(once)
        return await self.observe(permit, note, marker, cursor)

    async def observe(self, permit, note, marker, cursor):
        # Reopening the same journal permits observation only. No live hub or
        # running sender is required to reconcile an already recorded reply.
        self._check(permit)
        if cursor != self.branch.cursor:
            raise ValueError("different AG checkpoint")
        deadline = time.monotonic() + min(self.seconds, (permit.until - self.clock()) / 1000)
        response = marker + "\nACK " + ACK[permit.purpose][1]
        while True:
            try:
                _, _, answer = verified_exchange(self.transcript, self.branch,
                                                  marker.removeprefix("UH-"), permit.model,
                                                  note, response)
                break
            except IncompleteAppend:
                left = min(deadline - time.monotonic(), (permit.until - self.clock()) / 1000)
                if left <= 0:
                    raise
                await asyncio.sleep(min(.25, left))
        usage = {key: answer[key] for key in ("input_tokens", "output_tokens", "cache_read_tokens")
                 if type(answer.get(key)) is int and answer[key] >= 0}
        return Reply(self.destination, permit.model, permit.family, response, usage or None, completed=True)
