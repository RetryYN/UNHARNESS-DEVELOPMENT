"""One-shot GUI transport probe. This cannot delegate work, approve it or launch a model."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "unharness"))
from gui_mail import acknowledge, install, pending, post, wait
from runtime import now_ms, transaction

PEERS = ("codex", "claude", "ag")


def create():
    folder = Path(tempfile.mkdtemp(prefix="uh-probe-"))
    with transaction(folder / "probe.db") as db:
        install(db)
        db.execute("CREATE TABLE probe(root TEXT, expires INTEGER)")
        db.execute("INSERT INTO probe VALUES (?,?)", (str(ROOT), now_ms() + 3600000))
        db.execute("CREATE TABLE joined(actor TEXT PRIMARY KEY, at INTEGER, marker INTEGER)")
    return folder.name


def probe(trial, action, actor=None, codes=(), seconds=0):
    if not re.fullmatch("uh-probe-[a-zA-Z0-9_-]{8,40}", trial):
        raise ValueError("invalid trial")
    path = Path(tempfile.gettempdir()) / trial / "probe.db"
    if not path.is_file() or path.is_symlink() or path.parent.resolve() != path.parent:
        raise ValueError("missing trial")
    if action != "status" and actor not in PEERS:
        raise ValueError("unknown peer")
    with transaction(path) as db:
        root, expires = db.execute("SELECT * FROM probe").fetchone()
        if root != str(ROOT) or (action != "status" and expires <= now_ms()):
            raise ValueError("wrong workspace or expired")
        if action == "status":
            rows = db.execute("""SELECT q.sender,q.recipient,q.acknowledged AS read_at,
                a.acknowledged AS received_at FROM gui_mail q LEFT JOIN gui_mail a
                ON q.operation=a.operation AND a.kind='result' AND q.item=a.item
                AND q.sender=a.recipient AND q.recipient=a.sender WHERE q.kind='request'
                ORDER BY q.sender,q.recipient""")
            return dict(joined=[dict(r) for r in db.execute("SELECT * FROM joined ORDER BY actor")],
                        directions=[dict(r) for r in rows])
        if action == "join":
            marker = {"ag": "ANTIGRAVITY_CONVERSATION_ID", "codex": "CODEX_THREAD_ID",
                      "claude": "CLAUDECODE"}[actor]
            if db.execute("INSERT OR IGNORE INTO joined VALUES(?,?,?)",
                          (actor, now_ms(), bool(os.getenv(marker)))).rowcount:
                for other in PEERS:
                    if other != actor:
                        post(db, trial, actor+"-"+other, 1, actor, other, "request", secrets.token_hex(5))
        elif not db.execute("SELECT 1 FROM joined WHERE actor=?", (actor,)).fetchone():
            raise ValueError("join first")
        elif action == "reply":
            requests = db.execute("""SELECT * FROM gui_mail WHERE recipient=? AND kind='request'
                                     ORDER BY seq""", (actor,)).fetchall()
            if len(codes) == 1:
                requests = [r for r in requests if r["item"] == codes[0]]
            if len(codes) not in (1, 2) or list(codes) != [r["item"] for r in requests]:
                raise ValueError("expected the received codes in the displayed order")
            for row in requests:
                acknowledge(db, trial, actor, row["seq"], now_ms())
                post(db, trial, row["operation"], 1, actor, row["sender"], "result", row["item"])
        elif action != "collect":
            raise ValueError("unknown operation")

    progress = {"waiting": "join" if action == "join" else "collect"}

    def read():
        with transaction(path) as db:
            if expires <= now_ms():
                raise ValueError("expired")
            if action == "join":
                items = [r for r in pending(db, trial, actor) if r["kind"] == "request"]
                answered = db.execute("SELECT count(*) FROM gui_mail WHERE sender=? AND kind='result'",
                                      (actor,)).fetchone()[0]
                if answered == 2:
                    return dict(already_replied=True)
                if items:
                    progress["reply_with"] = [r["item"] for r in items]
                if answered + len(items) == 2:
                    return dict(reply_with=[r["item"] for r in items])
            else:
                results = db.execute("""SELECT a.seq,a.sender FROM gui_mail a JOIN gui_mail q
                    ON a.operation=q.operation AND a.item=q.item AND a.sender=q.recipient
                    AND a.recipient=q.sender WHERE a.recipient=? AND a.kind='result'
                    AND q.kind='request'""", (actor,)).fetchall()
                for row in results:
                    acknowledge(db, trial, actor, row["seq"], now_ms())
                if results:
                    progress["received"] = sorted(r["sender"] for r in results)
                if len(results) == 2:
                    return dict(received=progress["received"])
        return None

    return wait(read, seconds) or progress


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("create", "join", "reply", "collect", "status"))
    p.add_argument("trial", nargs="?")
    p.add_argument("actor", nargs="?", choices=PEERS)
    p.add_argument("codes", nargs="*")
    p.add_argument("--wait", type=int, default=90)
    a = p.parse_args()
    value = create() if a.action == "create" else probe(a.trial, a.action, a.actor, a.codes, a.wait)
    print(json.dumps(value))
