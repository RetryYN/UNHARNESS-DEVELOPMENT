"""AT-15 standalone host. Only the pre-registered manifest check is exposed."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

import project_manifest as manifest
import runtime


def report(ticket, receipt, quantity):
    """Describe the originally recorded input, never the current contents of the project."""
    code = receipt["code"]
    verdict = "unverified"
    if receipt["state"] == "finished":
        verdict = {0: "pass", manifest.INVALID: "fail"}.get(code, "unverified")
    unknown = ["project_schema", "project_behavior"]
    if verdict == "unverified":
        unknown.append(manifest.CHECK)
    return dict(receipt, target=ticket.target, verdict=verdict,
                evidence={"check": manifest.CHECK, "exit_code": code},
                unverified=unknown, usage={"unit": ticket.unit, "quantity": quantity})


class ProjectReceiver(runtime.Receiver):
    def __init__(self, path, tenant, contract, project, actor, *, directory):
        self.directory = Path(directory).absolute()
        super().__init__(path, tenant, contract, project, actor, verify=lambda: manifest.target(self.directory))

    def _command(self, t):
        # No project imports, caller-chosen scripts or environment. The child
        # matches the input digest again, on the bytes it actually checks.
        return ("-I", "-S", str(Path(manifest.__file__).absolute()), str(self.directory), t.target)

    def _read(self, operation):
        key = (*self.identity, operation)
        try:
            with closing(sqlite3.connect(self.path, timeout=3)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                runtime.check_pair(db)
                row = runtime.available_task(db, key)
                if not row:
                    return {"state": "not_found"}
                t = runtime.Ticket(**json.loads(row["ticket"]))
                if ((t.namespace, t.actor, t.operation) != key or t.step != "test"
                        or not re.fullmatch(manifest.CHECK + ":[a-f0-9]{64}", t.target)):
                    return {"state": "not_found"}
                receipt = runtime.existing(db, key)
                if not receipt or receipt["state"] in ("claimed", "running"):
                    return receipt
                if receipt["state"] == "unused":
                    released = db.execute("""SELECT 1 FROM launches WHERE ns=? AND actor=? AND op=?
                                             AND pool IS NULL AND reservation=? AND started IS NULL
                                             AND finished IS NULL AND code IS NULL""",
                                          (*key, t.reservation)).fetchone()
                    if not released or t.encode() != row["ticket"]:
                        return {"state": "reconcile"}
                    return report(t, receipt, 0)
                count = db.execute("""SELECT count(*) FROM launches WHERE ns=? AND actor=? AND op=?
                                      AND pool=? AND reservation=?""", (*key, t.pool, t.reservation)).fetchone()[0]
                if (count != 1 or t.encode() != row["ticket"] or type(receipt["started"]) is not int
                        or type(receipt["finished"]) is not int or type(receipt["code"]) is not int):
                    return {"state": "reconcile"}
                return report(t, receipt, count)
        except (sqlite3.Error, OSError, TypeError, ValueError, KeyError):
            return {"state": "reconcile"}

    def status(self, operation):
        return self._read(operation) or {"state": "not_found"}

    def dispatch(self, operation):
        # Screen out tickets for unrelated checks. The common receiver still
        # owns the actual check of permissions, reservations and replay.
        prior = self._read(operation)
        if prior is not None:
            if prior["state"] in ("claimed", "running"):
                resumed = self._resume_deferred(operation)
                if resumed is not None:
                    return self.status(operation) if "code" in resumed else resumed
            return prior
        result = super().dispatch(operation)
        if "code" not in result:
            return result
        return self.status(operation)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", type=Path)
    parser.add_argument("directory", type=Path, help="host-pinned project containing manifest.json")
    parser.add_argument("identity", nargs=4, metavar="ID", help="host-bound tenant contract project actor")
    parser.add_argument("protocol", choices=("initialize", "per-request"))
    args = parser.parse_args()
    receiver = ProjectReceiver(args.db, *args.identity, directory=args.directory)
    if args.protocol == "initialize":
        runtime.serve(receiver)
    else:
        import mcp_stdio
        mcp_stdio.serve(receiver)
