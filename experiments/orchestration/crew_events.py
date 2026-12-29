"""Read synthetic observations of one assignment. No model or delivery is involved."""
from datetime import datetime

from measure import job_changes


def instant(value):
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else None


def observe(events, *, trial, goal, version, generation, job, role):
    """One request per assignment attempt. Unknown or contradictory evidence stays unknown."""
    scope = dict(trial=trial, goal=goal, version=version, generation=generation)
    if not all(isinstance(s, str) and s.strip() for s in (trial, goal, version, job, role)) or (
            type(generation) is not int or generation < 1):
        raise ValueError("missing assignment identity")
    rows = [r for r in events if isinstance(r, dict) and type(r.get("generation")) is int
            and all(r.get(k) == v for k, v in scope.items())]

    def one(event, **fields):
        matches = [r for r in rows if r.get("event") == event and all(r.get(k) == v for k, v in fields.items())]
        return matches[0] if matches and all(r == matches[0] for r in matches) else {}

    ready = one("ready", job=job)
    candidates = ready.get("eligible")
    eligible = candidates.get(role) if isinstance(candidates, dict) else None
    assigned = one("assigned", job=job, role=role)
    sent = one("request", request=job, to=role)
    started = one("started", job=job, role=role)
    returned = one("returned", job=job, role=role)
    receipt = {}
    if isinstance(returned.get("id"), str) and returned["id"].strip():
        reply = one("reply", request=job, to=role, return_id=returned["id"])
        if isinstance(reply.get("closes"), list) and job in reply["closes"]:
            receipt = reply

    times = {name: instant(r.get("at")) for name, r in (
        ("ready", ready), ("assigned", assigned), ("sent", sent), ("started", started),
        ("returned", returned), ("return_received", receipt))}
    times["received"] = instant(sent.get("received_at"))
    order = ("ready", "assigned", "sent", "received", "started", "returned", "return_received")
    known = [times[k] for k in order if times[k] is not None]
    if known != sorted(known):
        raise ValueError("out-of-order observations")

    def seconds(a, b):
        if times[a] is not None and times[b] is not None:
            return (times[b] - times[a]).total_seconds()

    return dict(scope, job=job, role=role, eligible=eligible if type(eligible) is bool else None,
                at={k: times[k].isoformat() if times[k] else None for k in order},
                delivery_s=seconds("sent", "received"), start_wait_s=seconds("received", "started"),
                return_wait_s=seconds("returned", "return_received"))


def named(value):
    return value if isinstance(value, str) and value.strip() else None


# Which field of each record names the request and the assignee. The other spelling must not disagree.
FIELDS = {"stored": ("request", "to"), "request": ("request", "to"), "reply": ("request", "to"),
          "started": ("job", "role"), "fetched": ("job", "role"), "returned": ("job", "role"),
          "released": ("job", "role")}
OTHER = {"request": "job", "job": "request", "to": "role", "role": "to"}


def sift(rows, job):
    """Records of this request with their assignee, and whether any record cannot be placed."""
    mine, doubt = [], False
    for row in rows:
        if named(row.get("event")) not in FIELDS:
            doubt = doubt or not named(row.get("event"))  # Other named events are not about a request.
            continue
        key, who = FIELDS[row["event"]]
        ident, other = named(row.get(key)), OTHER[key]
        if not ident or "continues" in row and not named(row["continues"]):
            doubt = True
        elif other in row and row[other] != ident and job in (ident, row[other]):
            doubt = True
        elif ident == job:
            owner = named(row.get(who))
            mine.append(dict(row, owner=None if OTHER[who] in row and row[OTHER[who]] != owner else owner))
    return mine, doubt


def adrift(row, scope, job):
    """A record that may belong to this assignment: part of its scope is unreadable and nothing disagrees."""
    known = {k: named(row.get(k)) for k in scope}
    kind = named(row.get("event"))
    return (None in known.values() and all(v in (None, scope[k]) for k, v in known.items())
            and (not kind or kind in FIELDS) and job in (row.get("job"), row.get("request"), row.get("continues")))


def handover(events, *, trial, goal, version, job):
    """What may happen next to one request. A doubt never leads to a second order.

    Records of every commander generation count, so that a new commander sees the old requests.
    Done and reassign need every item they rest on to agree, see the table in crew_events.md.
    """
    scope = dict(trial=trial, goal=goal, version=version)
    if not all(isinstance(s, str) and s.strip() for s in (*scope.values(), job)):
        raise ValueError("missing assignment identity")
    events = list(events)
    rows = [r for r in events if isinstance(r, dict) and all(r.get(k) == v for k, v in scope.items())]
    mine, doubt = sift(rows, job)
    doubt = doubt or any(isinstance(r, dict) and adrift(r, scope, job) for r in events)

    def of(*kinds):
        return [r for r in mine if r["event"] in kinds]

    returns, sends = of("returned"), of("stored", "request")
    ids = sorted({r["id"] for r in returns if named(r.get("id"))})
    moved = sorted({r["request"] for r in rows if r.get("continues") == job and named(r.get("request"))})
    held = [(r["owner"], r.get("at")) for r in of("started", "fetched")]
    held += [(r["owner"], r["received_at"]) for r in sends if r.get("received_at") is not None]
    holding = {role for role, _ in held}
    asked = {r["owner"] for r in sends}
    owners = asked | holding
    replies = [r for r in of("reply") if isinstance(r.get("closes"), list) and job in r["closes"]]

    def receipt(reply):
        """"done" when reply and return agree, "check" when they cannot be read, else not a receipt."""
        found = [r for r in returns if r.get("id") == reply.get("return_id")]
        if not named(reply.get("return_id")) or not found or len({r["owner"] for r in found}) > 1:
            return "check"
        if not reply["owner"] or found[0]["owner"] != reply["owner"] or reply["owner"] not in owners:
            return None
        at = instant(reply.get("at"))
        if at is None or not any(instant(r.get("at")) and instant(r.get("at")) <= at for r in found):
            return "check"
        return "done"

    verdicts = [(r.get("return_id"), receipt(r)) for r in replies]
    closed = [i for i, verdict in verdicts if verdict == "done" and all(v == "done" for j, v in verdicts if j == i)]
    if closed:
        return dict(action="done", used=closed[0], ignored=[i for i in ids if i != closed[0]], moved=moved)
    if doubt or any(not r["owner"] for r in mine):
        return dict(action="check", reason="a record cannot be placed", moved=moved)
    if any(verdict == "check" for _, verdict in verdicts) or returns and not ids:
        return dict(action="check", reason="a receipt and its return cannot be matched", moved=moved)
    if moved:
        return dict(action="moved", to=moved, returns=ids)  # A late return waits for a decision.
    if ids:
        return dict(action="collect", returns=ids)

    def later(stop, role):
        """Only a stop known to follow every record of this assignee counts."""
        at = instant(stop.get("at"))
        seen = [instant(t) for who, t in held if who == role]
        seen += [instant(r.get("at")) for r in sends if r["owner"] == role]
        return at is not None and all(t is not None and at > t for t in seen)

    stops = of("released")
    freed = {}  # The remaining work, as recorded by a usable stop of that same assignee.
    for stop in stops:
        role, left = stop["owner"], stop.get("remaining")
        if (role in owners and named(stop.get("proof")) and isinstance(left, list) and left
                and all(map(named, left)) and later(stop, role)):
            freed.setdefault(role, []).append(left)
    unsure = holding | {r["owner"] for r in stops if r["owner"] in owners}
    if unsure - freed.keys():
        return dict(action="wait", holders=sorted(unsure - freed.keys()))  # Needs proof of a stop.
    if asked - freed.keys():
        return dict(action="notify", to=sorted(asked - freed.keys()))  # The same request, not a new one.
    if stops:
        lefts = [left for found in freed.values() for left in found]
        if not lefts or any(left != lefts[0] for left in lefts):
            return dict(action="wait", holders=[], reason="no agreed remaining work")
        return dict(action="reassign", remaining=lefts[0])
    return dict(action="order")


def inventory(events, trial, workers):
    """Feed only this trial's inventory events to measure, including the observation boundaries."""
    jobs = {"begin", "ready", "assigned", "started", "waiting", "returned", "end"}
    return job_changes((r for r in events if isinstance(r, dict) and r.get("trial") == trial
                        and isinstance(r.get("event"), str) and r["event"] in jobs), workers)
