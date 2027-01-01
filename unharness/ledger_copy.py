"""Host only: backup DB ARCHIVE or restore ARCHIVE NEW_DB in trusted local storage.

Protect the archive like the original. Stop the old host before switching:
a copy cannot fence another machine. Reconcile before reissuing visibility and grants.
"""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import zipfile

import runtime
from supervised import RECORD


def require(ok):
    if not ok:
        raise ValueError("invalid ledger or archive")

def schema(db, name):
    return sorted(tuple(r) for r in db.execute(f"SELECT name,sql FROM {name}.sqlite_schema WHERE sql IS NOT NULL"))


def validate(db):
    paired = bool(db.execute("SELECT 1 FROM sqlite_schema WHERE name='watch_pair'").fetchone())
    with closing(sqlite3.connect(":memory:")) as model:
        if paired:
            model.execute("CREATE TABLE watch_pair(id TEXT PRIMARY KEY)")
            model.execute("CREATE TABLE " + RECORD)
            require(schema(db, "observer") == schema(model, "main"))
            require(db.execute("PRAGMA observer.integrity_check").fetchall()[0][0] == "ok")
            for a, b in (("main", "observer"), ("observer", "main")):
                require(not db.execute(f"SELECT * FROM {a}.watch_record EXCEPT "
                                       f"SELECT * FROM {b}.watch_record").fetchone())
            model.execute("CREATE INDEX watch_owner ON watch_record(owner)")
        model.executescript(runtime.SCHEMA)
        require(schema(db, "main") == schema(model, "main"))
    require(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
    for ns, actor, op, ticket in db.execute("SELECT ns,actor,op,ticket FROM tasks"):
        task = runtime.Ticket(**json.loads(ticket))
        require((ns, actor, op) == (task.namespace, task.actor, task.operation) and task.encode() == ticket)
    return paired

def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def check_output(path):
    require(not os.path.lexists(path))
    require(not path.name.lower().endswith((".", " ", ".watch", "-journal", "-wal", "-shm")))


def backup(source, output):
    source, output = Path(source), Path(output)
    require(source.is_file() and not source.is_symlink() and source.stat().st_size > 0)
    check_output(output)
    with TemporaryDirectory(dir=output.parent, prefix=".uh-copy-") as tmp:
        folder = Path(tmp)
        archive = folder / "archive"
        with runtime.transaction(source) as lock:
            names = ["ledger", "ledger.watch"] if validate(lock) else ["ledger"]
            for name in names:
                path = source if name == "ledger" else Path(str(source) + ".watch")
                with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as reader:
                    with closing(sqlite3.connect(":memory:")) as writer:
                        reader.backup(writer)
                        if name == "ledger":
                            hidden = list(writer.execute("SELECT ns,actor,op FROM hidden_history ORDER BY ns,actor,op"))
                            (folder / "hidden").write_text(json.dumps(hidden), encoding="ascii")
                            writer.execute("UPDATE live SET enabled=0")
                            writer.execute("INSERT OR IGNORE INTO hidden_history SELECT ns,actor,op FROM tasks")
                            writer.commit()
                        with closing(sqlite3.connect(folder / name)) as target:
                            writer.backup(target)
        names.append("hidden")
        with zipfile.ZipFile(archive, "x") as bundle:
            for name in names:
                bundle.write(folder / name, name)
            bundle.comment = json.dumps([digest(folder / n) for n in names]).encode()
        archive.chmod(0o600)
        os.link(archive, output)


def restore(source, output):
    output = Path(output)
    check_output(output)
    side = Path(str(output) + ".watch")
    for target in (output, side):
        for suffix in ("", "-journal", "-shm", "-wal"):
            require(not os.path.lexists(str(target) + suffix))
    with TemporaryDirectory(dir=output.parent, prefix=".uh-copy-") as tmp:
        folder = Path(tmp)
        with zipfile.ZipFile(source) as bundle:
            names = bundle.namelist()
            require(names in (["ledger", "hidden"], ["ledger", "ledger.watch", "hidden"]))
            for name in names:
                require(bundle.getinfo(name).compress_type == zipfile.ZIP_STORED)
                bundle.extract(name, folder)
                (folder / name).chmod(0o600)
            require(bundle.comment == json.dumps([digest(folder / n) for n in names]).encode())
        main = folder / "ledger"
        with runtime.transaction(main) as db:
            paired = validate(db)
            require(paired == (len(names) == 3))
            report = {"possibly_started_after_backup_reconcile": []}
            for ns, actor, op, hidden, launched in db.execute("""
                SELECT t.ns,t.actor,t.op,h.op IS NOT NULL,l.started IS NOT NULL FROM tasks t
                LEFT JOIN hidden_history h USING(ns,actor,op)
                LEFT JOIN launches l USING(ns,actor,op) ORDER BY t.ns,t.actor,t.op"""):
                require(hidden and all(isinstance(v, str) for v in (ns, actor, op)))
                if not launched:
                    report["possibly_started_after_backup_reconcile"].append([ns, actor, op])
            report["previously_hidden"] = json.loads((folder / "hidden").read_text(encoding="ascii"))
            require(not db.execute("SELECT 1 FROM live WHERE enabled IS NOT 0").fetchone())
        if paired:
            os.link(folder / "ledger.watch", side)
        try:
            os.link(main, output)
        except OSError:
            if paired:
                side.unlink()
            raise
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("backup", "restore"))
    parser.add_argument("source")
    parser.add_argument("output")
    args = parser.parse_args(argv)
    try:
        if args.action == "backup":
            backup(args.source, args.output)
        else:
            print(json.dumps(restore(args.source, args.output)))
    except (OSError, TypeError, ValueError, sqlite3.Error, zipfile.BadZipFile, RuntimeError):
        print("Ledger copy failed. Check source, pair and destination.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
