"""Host-only correspondence. Never grants access or changes either operation."""
from functools import wraps
import re

import gui_relay as gui
import mcp_project as mcp
import project_manifest as manifest
import runtime


def _identity(operation, generation, target, ticket):
    if (type(ticket) is not runtime.Ticket or type(generation) is not int or generation < 1
            or type(operation) is not str or not operation.strip() or type(target) is not str or not target.strip()):
        raise ValueError("invalid link")
    return (ticket.namespace, operation, generation, target, ticket.actor, ticket.operation, ticket.encode())


def register(path, operation, generation, target, ticket):
    """Bind two existing operations. A run can contain multiple distinct checks."""
    values = _identity(operation, generation, target, ticket)
    scope = gui._encode([ticket.tenant, ticket.contract, ticket.project])
    with runtime.transaction(path) as db:
        job = gui._load(db, scope, operation, generation)
        if (not gui._complete(job) or job["actor"] != ticket.actor or job["target"] != target
                or ticket.step != "test" or not re.fullmatch(manifest.CHECK + ":[a-f0-9]{64}", ticket.target)
                or not mcp._bound_directory(db, ticket.namespace)
                or not runtime.available_task(db, (ticket.namespace, ticket.actor, ticket.operation), expected=ticket)):
            raise ValueError("unmatched operations")
        db.execute("""CREATE TABLE IF NOT EXISTS operation_links(
            ns TEXT NOT NULL, gui_op TEXT NOT NULL, generation INTEGER NOT NULL, gui_target TEXT NOT NULL,
            actor TEXT NOT NULL, op TEXT NOT NULL, ticket TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(ns,gui_op,generation), UNIQUE(ns,actor,op))""")
        row = db.execute("""SELECT * FROM operation_links WHERE ns=? AND gui_op=? AND generation=?""",
                         values[:3]).fetchone()
        if row:
            if tuple(row) != (*values, 0):
                raise ValueError("conflicting or revoked link")
            return
        if db.execute("SELECT 1 FROM operation_links WHERE ns=? AND actor=? AND op=?",
                      (ticket.namespace, ticket.actor, ticket.operation)).fetchone():
            raise ValueError("check already linked")
        db.execute("INSERT INTO operation_links VALUES(?,?,?,?,?,?,?,0)", values)


def revoke(path, operation, generation, target, ticket):
    """Retire the exact binding even after either source has disappeared."""
    values = _identity(operation, generation, target, ticket)
    with runtime.transaction(path) as db:
        row = db.execute("SELECT * FROM operation_links WHERE ns=? AND gui_op=? AND generation=?",
                         values[:3]).fetchone()
        if not row or tuple(row)[:-1] != values:
            raise ValueError("link mismatch")
        if row["revoked"] == 0:
            db.execute("UPDATE operation_links SET revoked=1 WHERE ns=? AND gui_op=? AND generation=?", values[:3])


def observation(db, receiver, operation, generation, target, ticket, allowed, now):
    """A host-supplied policy must authorize this exact pair for this viewer on every read."""
    import sqlite3
    values = _identity(operation, generation, target, ticket)
    if receiver.identity != (ticket.namespace, ticket.actor):
        return None
    try:
        if allowed(*values) is not True:
            return None
    except Exception:  # No positive decision, no additional output.
        return None
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='operation_links'").fetchone():
        return None
    row = db.execute("SELECT * FROM operation_links WHERE ns=? AND gui_op=? AND generation=?", values[:3]).fetchone()
    if not row or tuple(row) != (*values, 0) or receiver._elsewhere(db):
        return None
    key = (*receiver.identity, ticket.operation)
    if db.execute("SELECT 1 FROM hidden_history WHERE ns=? AND actor=? AND op=?", key).fetchone():
        return None
    scope = gui._encode([ticket.tenant, ticket.contract, ticket.project])
    invalid = (ValueError, TypeError, KeyError, RecursionError, sqlite3.Error, OSError, AttributeError)
    detail = {}
    try:
        job = gui._load(db, scope, operation)
        if not gui._complete(job):
            phase = "invalid_assignment"
        elif job["generation"] != generation:
            phase = "generation_changed"
        elif job["actor"] != ticket.actor or job["target"] != target:
            phase = "assignment_changed"
        else:
            phase = job["phase"]
            if phase in gui._UNSTARTED and not gui._open(job, now):
                phase = "expired-unsettled"
            if job["phase"] in (*gui._UNSTARTED, *gui._RUNNING):
                try:
                    peer = gui._current(db, scope, gui.Peer(job["actor"], job["epoch"]), now)
                    if type(peer["expires"]) is not int:
                        detail["connection"] = "unverified"
                except ValueError:
                    try:
                        record = db.execute("SELECT epoch,expires FROM gui_peers WHERE scope=? AND actor=?",
                                            (scope, job["actor"])).fetchone()
                        broken = record is not None and (type(record["epoch"]) is not int or record["epoch"] < 1
                                                         or type(record["expires"]) is not int)
                        detail["connection"] = "unverified" if broken else "disconnected"
                    except invalid:
                        detail["connection"] = "unverified"
                except invalid:
                    detail["connection"] = "unverified"
    except invalid:
        phase = "invalid_assignment"
    try:
        if not runtime.available_task(db, key, expected=ticket):
            check = "invalid_ticket"
        else:
            try:
                current = manifest.target(receiver.directory)
            except invalid:
                current = None
            if current != ticket.target:
                detail["target_status"] = "changed" if current else "unverified"
            receipt = receiver._receipt(db, ticket.operation)
            if receipt is None:
                check = "unprocessed"
            elif receipt.get("verdict") in ("pass", "fail"):
                check = receipt["verdict"]
            elif receipt.get("state") in ("running", "claimed", "stopped", "unused"):
                check = receipt["state"]
            else:
                check = "unverified"
                state = receipt.get("state")
                detail["reason"] = state if state in ("finished", "reconcile") else "unknown"
    except invalid:
        check = "unverified"
        detail["reason"] = "unreadable"
    return dict(gui=phase, mcp=check, same_revision=None, **detail)


def _diagnose(method):
    @wraps(method)
    def checked(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception:
            self.comparison_failed = True
            raise
    return checked


class View:
    """Trusted host adapter for one correspondence. Never constructed from tool input."""
    def __init__(self, receiver, operation, generation, target, ticket, allowed, *, clock=runtime.now_ms):
        self.clock = clock
        self.comparison_failed = False
        self.receiver = receiver
        self.args = operation, generation, target, ticket, allowed

    @_diagnose
    def read(self, db, receiver, operation):
        if receiver is self.receiver and operation == self.args[3].operation:
            return observation(db, self.receiver, *self.args, self.clock())
        return None

    @_diagnose
    def for_gui(self, db, path, tenant, contract, project, operation, now):
        from pathlib import Path
        t = self.args[3]
        if (path == Path(self.receiver.path).resolve() and operation == self.args[0]
                and (tenant, contract, project) == (t.tenant, t.contract, t.project)):
            return observation(db, self.receiver, *self.args, now)
        return None
