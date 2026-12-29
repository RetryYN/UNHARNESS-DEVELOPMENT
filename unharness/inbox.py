"""Host-owned request/reply index. A notice prompts inspection and never satisfies an approval."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Notice:
    key: str
    at: int
    author: str
    to: tuple = ()
    answers: tuple = ()  # original request IDs, not subject lines or provider-local call IDs

    def __post_init__(self):
        if (type(self.at) is not int or self.at < 0 or type(self.to) is not tuple or type(self.answers) is not tuple
                or not all(type(x) is str and x.strip() == x and x for x in
                           (self.key, self.author, *self.to, *self.answers))
                or self.key in self.answers or self.author in self.to or len(set(self.to)) != len(self.to)):
            raise ValueError("invalid notice")


class Inbox:
    """One verified, consecutive feed per scope. Rebuild from a fresh snapshot on a gap or edit."""
    def __init__(self, scope):
        if not isinstance(scope, str) or not scope.strip():
            raise ValueError("scope")
        self.scope = scope
        self._events = {}
        self._responses = {}
        self._last = -1
        self.valid = True

    def push(self, scope, cursor, event):
        if scope != self.scope:
            raise ValueError("wrong scope")
        if not self.valid or not isinstance(event, Notice) or type(cursor) is not int:
            raise ValueError("need a complete feed")
        prior = self._events.get(event.key)
        if prior == (cursor, event):
            return ()
        if prior or cursor != len(self._events) or event.at < self._last:
            self.valid = False
            raise ValueError("edit, gap or late event")
        self._last = event.at
        self._events[event.key] = cursor, event
        for target in event.to:
            self._responses[event.key, target] = []
        touched = []
        for key in dict.fromkeys(event.answers):
            slot = (key, event.author)
            if slot in self._responses and self._events[key][1].at < event.at:
                self._responses[slot].append(event.key)
                touched.append(slot)  # Includes later corrections even if a first reply already exists.
        return tuple(touched)

    def snapshot(self):
        if not self.valid:
            raise ValueError("refresh required")
        return {key: tuple(ids) for key, ids in self._responses.items()}

    def waiting(self, now):
        if type(now) is not int or now < self._last or not self.valid:
            raise ValueError("invalid clock or feed")
        return {slot: now - self._events[slot[0]][1].at for slot, replies in self._responses.items()
                if not replies}


def next_check(deadline, notice_at=None):
    """A notice can bring forward a host check. Its absence cannot change the previous deadline."""
    if type(deadline) is not int or deadline < 0:
        raise ValueError("invalid deadline")
    if notice_at is None:
        return deadline
    if type(notice_at) is not int or notice_at < 0:
        raise ValueError("invalid notice time")
    return min(deadline, notice_at)
