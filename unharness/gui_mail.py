"""Local, host-scoped GUI mailbox. Only opaque references, never prompts or credentials."""
import re
import time


def ref(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,191}", value):
        raise ValueError("expected an opaque reference")
    return value


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS gui_mail(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT, operation TEXT, generation INTEGER,
        sender TEXT, recipient TEXT, kind TEXT, item TEXT, acknowledged INTEGER,
        UNIQUE(scope,operation,generation,sender,recipient,kind))""")
    db.execute("""CREATE INDEX IF NOT EXISTS gui_inbox ON gui_mail(scope,recipient,kind,acknowledged)""")


def retire_resume(db, scope, operation, generation):
    """Remove a superseded wake-up only. Stop and accounting receipts live in the ledger."""
    db.execute("""DELETE FROM gui_mail WHERE scope=? AND operation=? AND generation=?
        AND kind IN ('handoff','renewal-required')""", (scope, operation, generation))


def post(db, scope, operation, generation, sender, recipient, kind, item):
    """Call in the transaction that owns the request, handoff or response."""
    if (sender == recipient or type(generation) is not int or generation < 1 or
            kind not in ("request", "progress", "result", "decision", "received",
                         "handoff", "renewal-required")):
        raise ValueError("invalid envelope")
    for field in (operation, sender, recipient, item):
        ref(field)
    key = scope, operation, generation, sender, recipient, kind
    old = db.execute("""SELECT seq,item FROM gui_mail WHERE scope=? AND operation=?
        AND generation=? AND sender=? AND recipient=? AND kind=?""", key).fetchone()
    if old:
        if old["item"] == item:
            return old["seq"]
        if kind != "progress":
            raise ValueError("changed message")
        db.execute("DELETE FROM gui_mail WHERE seq=?", (old["seq"],))
    return db.execute("INSERT INTO gui_mail VALUES(NULL,?,?,?,?,?,?,?,NULL)",
                      (*key, item)).lastrowid


def pending(db, scope, recipient):
    return [dict(r) for r in db.execute("""SELECT seq,operation,generation,sender,kind,item
        FROM gui_mail WHERE scope=? AND recipient=? AND acknowledged IS NULL ORDER BY seq""",
                                      (scope, recipient))]


def acknowledge(db, scope, recipient, seq, now):
    if type(seq) is not int or type(now) is not int or now < 0:
        raise ValueError("invalid acknowledgement")
    result = db.execute("""UPDATE gui_mail SET acknowledged=coalesce(acknowledged,?)
        WHERE scope=? AND recipient=? AND seq=?""", (now, scope, recipient, seq))
    if not result.rowcount:
        raise ValueError("wrong recipient or superseded notice")


def wait(read, seconds):
    """Bounded listen in an already running GUI tool. Never launches another model."""
    if type(seconds) is not int or not 0 <= seconds <= 600:
        raise ValueError("invalid wait")
    deadline = time.monotonic() + seconds
    while True:
        batch = read()
        left = deadline - time.monotonic()
        if batch or left <= 0:
            return batch
        time.sleep(min(0.5, left))
