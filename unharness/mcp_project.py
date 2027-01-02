"""AT-15 standalone host. Only the pre-registered manifest check is exposed."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

import project_manifest as manifest
import runtime


ELSEWHERE = {"state": "held", "reason": "repository"}


def _valid_run(value):
    if type(value) is not str or not value.strip() or value != value.strip():
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


def report(ticket, receipt, quantity):
    """Describe the originally recorded input, never the current contents of the project."""
    code = receipt["code"]
    verdict = "unverified"
    if receipt["state"] == "finished":
        verdict = {0: "pass", manifest.INVALID: "fail"}.get(code, "unverified")
    unknown = ["project_schema", "project_behavior"]
    if verdict == "unverified":
        unknown.append(manifest.CHECK)
    return dict(receipt, run=_valid_run(ticket.run), target=ticket.target, verdict=verdict,
                evidence={"check": manifest.CHECK, "exit_code": code},
                unverified=unknown, usage={"unit": ticket.unit, "quantity": quantity})


def _location(directory):
    if os.name == "nt":
        manifest.windows_path(directory)  # Another spelling could resolve to a second name of one directory.
    return os.path.normcase(os.path.realpath(directory))


def _bound_directory(db, ns):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='repository_bindings' AND type='table'").fetchone():
        return None
    row = db.execute("SELECT directory FROM repository_bindings WHERE ns=?", (ns,)).fetchone()
    return row[0] if row else None


def bind_repository(path, tenant, contract, project, directory):
    """Host only. Fix where this project lives. Equal content elsewhere is another repository."""
    ns, location = json.dumps([tenant, contract, project]), _location(directory)
    with runtime.transaction(path) as db:
        db.execute("CREATE TABLE IF NOT EXISTS repository_bindings (ns TEXT PRIMARY KEY, directory TEXT NOT NULL)")
        bound = _bound_directory(db, ns)
        if bound is None:
            db.execute("INSERT INTO repository_bindings VALUES(?,?)", (ns, location))
        elif bound != location:
            raise ValueError("project already bound to another directory")


class ProjectReceiver(runtime.Receiver):
    def __init__(self, path, tenant, contract, project, actor, *, directory, require_binding=False):
        self.directory = Path(directory).absolute()
        self.require_binding = require_binding
        super().__init__(path, tenant, contract, project, actor, verify=lambda: manifest.target(self.directory))

    def _command(self, t):
        # No project imports, caller-chosen scripts or environment. The child
        # matches the input digest again, on the bytes it actually checks.
        return ("-I", "-S", str(Path(manifest.__file__).absolute()), str(self.directory), t.target)

    def _elsewhere(self, db):
        """Ledgers without a recorded location keep their original behavior."""
        bound = _bound_directory(db, self.identity[0])
        if bound is None:
            return self.require_binding
        try:
            return bound != _location(self.directory)
        except ValueError:
            return True

    def _receipt(self, db, operation):
        key = (*self.identity, operation)
        row = runtime.available_task(db, key)
        if not row:
            return {"state": "not_found"}
        t = runtime.Ticket(**json.loads(row["ticket"]))
        if ((t.namespace, t.actor, t.operation) != key or t.step != "test"
                or not re.fullmatch(manifest.CHECK + ":[a-f0-9]{64}", t.target)):
            return {"state": "not_found"}
        if self._elsewhere(db):
            return dict(ELSEWHERE)
        receipt = runtime.existing(db, key)
        if not receipt:
            return None
        if receipt["state"] in ("claimed", "running"):
            return dict(receipt, run=_valid_run(t.run))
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

    def _read(self, operation, *, view=None):
        try:
            with closing(sqlite3.connect(self.path, timeout=3)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                runtime.check_pair(db)
                try:
                    extra = view.read(db, self, operation) if view is not None else None
                except Exception:  # Optional comparison must not replace a valid receipt.
                    extra = None
                try:
                    receipt = self._receipt(db, operation)
                except (sqlite3.Error, OSError, TypeError, ValueError, KeyError, RecursionError):
                    receipt = {"state": "reconcile"}
                if extra is not None:
                    return dict(receipt or {"state": "not_found"}, comparison=extra)
                return receipt
        except (sqlite3.Error, OSError, TypeError, ValueError, KeyError, RecursionError):
            return {"state": "reconcile"}

    def operations(self):
        """Sort this actor's visible work for a new connection. Never starts or settles anything."""
        groups = {"unprocessed": [], "confirmed": [], "unresolved": []}
        try:
            with closing(sqlite3.connect(self.path, timeout=3)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                runtime.check_pair(db)
                if self._elsewhere(db):
                    return dict(ELSEWHERE)
                current = manifest.target(self.directory)
                for row in db.execute("SELECT op,ticket FROM tasks WHERE ns=? AND actor=? ORDER BY op",
                                      self.identity).fetchall():
                    try:
                        receipt = self._receipt(db, row["op"])
                        if receipt and receipt["state"] == "not_found":
                            continue  # As hidden as in status, even when its registration is damaged.
                        raw = json.loads(row["ticket"])
                        target = raw["target"]
                        if receipt is None:
                            group = "unprocessed"
                            receipt = {"state": "unprocessed", "run": _valid_run(raw.get("run"))}
                        else:
                            group = "confirmed" if receipt.get("verdict") in ("pass", "fail") else "unresolved"
                    except (TypeError, ValueError, KeyError, RecursionError):
                        # One damaged registration must not hide the others.
                        group, receipt, target = "unresolved", {"state": "reconcile"}, None
                    groups[group].append(dict(receipt, operation=row["op"], target=target,
                                              current=target is not None and target == current))
        except (sqlite3.Error, OSError):
            return {"state": "reconcile"}
        return dict(groups, state="listed")

    def status(self, operation):
        return self._read(operation) or {"state": "not_found"}

    def _dependency_state(self, operation):
        """Read-only check of an upstream operation. Returns None only when passed and current."""
        try:
            if not Path(self.path).is_file():
                return "unreadable"
            with closing(sqlite3.connect(runtime._existing_file(self.path), timeout=3, uri=True)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
                runtime.check_pair(db)
                receipt = self._receipt(db, operation)
        except (sqlite3.Error, OSError, TypeError, ValueError, KeyError, RecursionError):
            return "unreadable"
        if receipt is None:
            return "unprocessed"
        state = receipt.get("state")
        if state == "not_found":
            return "not_found"
        if state in ("claimed", "running"):
            return "running"
        if state == "historical":
            return "stale"
        if state in ("reconcile", "held"):
            return "unreadable"
        if state == "finished":
            verdict = receipt.get("verdict")
            if verdict == "fail":
                return "failed"
            if verdict != "pass":
                return "unresolved"
            current = manifest.target(self.directory)
            if current is None:
                return "unreadable"
            return None if receipt.get("target") == current else "stale"
        return "unresolved"

    def dispatch(self, operation, *, before_start=None):
        # Screen out tickets for unrelated checks. The common receiver still
        # owns the actual check of permissions, reservations and replay.
        prior = self._read(operation)
        if prior is not None:
            if prior["state"] in ("claimed", "running"):
                resumed = self._resume_deferred(operation)
                if resumed is not None:
                    return self.status(operation) if "code" in resumed else resumed
            return prior
        if before_start is not None:
            held = before_start()
            if held is not None:
                return held
        result = super().dispatch(operation)
        if "code" not in result:
            return result
        return self.status(operation)


def _load_json_unique(text):
    def pairs_hook(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    return json.loads(text, object_pairs_hook=pairs_hook)


def _valid_text(value):
    return isinstance(value, str) and bool(value) and value == value.strip() and value.isprintable()


def _tool(name, description, *fields):
    return dict(name=name, description=description,
                parameters=dict(type="object", properties={field: {"type": "string"} for field in fields},
                                required=list(fields), additionalProperties=False))


class Repositories:
    """One connection to several host-pinned repositories. Each keeps its own ledger, grants and failures."""
    TOOLS = [
        _tool("dispatch", "Request one registered check in the named repository. Reuse the operation ID on retry.",
              "repository", "operation"),
        _tool("status", "Read one receipt in the named repository without starting a check.",
              "repository", "operation"),
        _tool("operations", "List unprocessed, confirmed and unresolved work in the named repository. "
              "Starts nothing.", "repository"),
    ]
    FIELDS = {"db", "directory", "tenant", "contract", "project", "actor"}
    DEPENDENCY_FIELDS = {"repository", "operation"}

    def __init__(self, entries):
        self.view = None
        self.receivers = {}
        self.dependencies = {}
        locations = set()
        declared = {}
        if not isinstance(entries, list) or not entries:
            raise ValueError("expected a list of repositories")
        for entry in entries:
            if (not isinstance(entry, dict)
                    or not (self.FIELDS <= entry.keys() <= self.FIELDS | {"depends_on"})
                    or any(not _valid_text(entry[k]) for k in self.FIELDS)
                    or not os.path.isabs(entry["db"]) or not os.path.isabs(entry["directory"])):
                raise ValueError("incomplete repository")
            location = _location(entry["directory"])
            if entry["project"] in self.receivers or location in locations:
                raise ValueError("ambiguous repository")
            locations.add(location)
            if "depends_on" in entry:
                raw_deps = entry["depends_on"]
                if not isinstance(raw_deps, list):
                    raise ValueError("invalid dependency")
                parsed, seen = [], set()
                for dep in raw_deps:
                    if (not isinstance(dep, dict) or dep.keys() != self.DEPENDENCY_FIELDS
                            or any(not _valid_text(dep[k]) for k in self.DEPENDENCY_FIELDS)):
                        raise ValueError("invalid dependency")
                    pair = (dep["repository"], dep["operation"])
                    if dep["repository"] == entry["project"]:
                        raise ValueError("self dependency")
                    if pair in seen:
                        raise ValueError("duplicate dependency")
                    seen.add(pair)
                    parsed.append(pair)
                if parsed:
                    declared[entry["project"]] = tuple(parsed)
            self.receivers[entry["project"]] = ProjectReceiver(
                entry["db"], entry["tenant"], entry["contract"], entry["project"], entry["actor"],
                directory=entry["directory"], require_binding=True)
        for project, deps in declared.items():
            for dep_repo, _ in deps:
                if dep_repo not in self.receivers:
                    raise ValueError("unknown dependency repository")
        marks = {}

        def visit(node):
            mark = marks.get(node, 0)
            if mark == 1:
                raise ValueError("cyclic dependency")
            if mark == 2:
                return
            marks[node] = 1
            for dep_repo, _ in declared.get(node, ()):
                visit(dep_repo)
            marks[node] = 2

        for project in declared:
            visit(project)
        self.dependencies = declared

    def _call(self, repository, method, *args):
        receiver = self.receivers.get(repository)
        result = getattr(receiver, method)(*args) if receiver else ELSEWHERE
        return dict(result, repository=repository)

    def _unmet_dependencies(self, repository):
        unmet = []
        for dep_repo, dep_op in self.dependencies.get(repository, ()):
            upstream = self.receivers.get(dep_repo)
            if upstream is None:
                unmet.append({"state": "undisclosed"})
                continue
            state = upstream._dependency_state(dep_op)
            if state is not None:
                unmet.append({"repository": dep_repo, "operation": dep_op, "state": state})
        return unmet

    def dispatch(self, repository, operation):
        receiver = self.receivers.get(repository)
        if receiver is None:
            return dict(ELSEWHERE, repository=repository)
        before_start = None
        if repository in self.dependencies:
            def before_start():
                unmet = self._unmet_dependencies(repository)
                if unmet:
                    return {"state": "held", "reason": "dependency", "dependencies": unmet}
                return None
        return dict(receiver.dispatch(operation, before_start=before_start), repository=repository)

    def status(self, repository, operation):
        if self.view is not None and repository in self.receivers:
            data = self.receivers[repository]._read(operation, view=self.view)
            return dict(data or {"state": "not_found"}, repository=repository)
        return self._call(repository, "status", operation)

    def operations(self, repository):
        return self._call(repository, "operations")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--repositories"]:
        parser = argparse.ArgumentParser(description=Repositories.__doc__)
        parser.add_argument("--repositories", type=Path, required=True, help="host-owned JSON list")
        repositories = Repositories(_load_json_unique(parser.parse_args().repositories.read_text(encoding="utf-8")))
        import mcp_stdio
        mcp_stdio.serve(repositories, specs=Repositories.TOOLS)
        sys.exit()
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
