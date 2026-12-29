"""AT-09 rehearsal. Only neutral input reaches the fixture. No network or product access."""
import json
import sqlite3
import sys


def submit(db, key, payload, mode):
    old = db.execute("SELECT rowid, payload FROM receipt WHERE k=?", (key,)).fetchone()
    if old is None:
        rid = db.execute("INSERT INTO receipt VALUES (?, ?)", (key, payload)).lastrowid
        return [201, rid]
    if old[1] != payload:
        if mode == "replace":
            db.execute("UPDATE receipt SET payload=? WHERE rowid=?", (payload, old[0]))
        else:
            return [409, None]
    return [200, old[0]]


def run(data):
    db = sqlite3.connect(":memory:", isolation_level=None)
    try:
        db.execute("CREATE TABLE receipt(k TEXT UNIQUE, payload TEXT)")
        key, first, second = data["input"]
        submit(db, key, first, data["mode"])  # drop the response after commit
        saved = db.execute("SELECT rowid, payload FROM receipt").fetchall()
        retry = submit(db, key, first, data["mode"])
        changed = submit(db, key, second, data["mode"])
        final = db.execute("SELECT rowid, payload FROM receipt").fetchall()
        return {"trial": data["trial"], "input": data["input"], "mode": data["mode"],
                "sqlite": sqlite3.sqlite_version, "before": saved, "after": final,
                "retry": retry, "changed": changed}
    finally:
        db.close()


if __name__ == "__main__":
    print(json.dumps(run(json.load(sys.stdin))))
