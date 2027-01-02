"""Host-only correspondence. Never grants access or changes either operation."""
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
