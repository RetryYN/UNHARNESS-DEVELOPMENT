"""Lifecycle tracker for design verification focus tests (phases 05-07).

Distinguishes five explicit states for every derived focus test:
  - expectation_pending (期待値未定)
  - pending             (未実施)
  - running             (実行中)
  - received            (結果受領)
  - held                (保留)

Design expectations and grading metadata are kept separate from blind
observation tickets. Unexecuted, ungraded, and conflicting items are never
counted as passed and remain unresolved across handoffs and retargets.
This module does not grant approval, merge, or deployment authority.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import NamedTemporaryFile
from typing import Any, Callable
import uuid

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]

SCHEMA = "design-verify-ledger/2"
_SQLITE_MAGIC = b"SQLite format 3\x00"
_SQLITE_SUFFIXES = (".db", ".sqlite", ".sqlite3")

VERIFY_PHASES = ("simulate", "incident", "derive")

STATE_EXPECTATION_PENDING = "expectation_pending"
STATE_PENDING = "pending"
STATE_RUNNING = "running"
STATE_RECEIVED = "received"
STATE_HELD = "held"

STATES = (
    STATE_EXPECTATION_PENDING,
    STATE_PENDING,
    STATE_RUNNING,
    STATE_RECEIVED,
    STATE_HELD,
)

STATE_LABELS = {
    STATE_EXPECTATION_PENDING: "期待値未定",
    STATE_PENDING: "未実施",
    STATE_RUNNING: "実行中",
    STATE_RECEIVED: "結果受領",
    STATE_HELD: "保留",
}

# Only these fields are exposed to independent observers.
_BLIND_KEYS = ("ticket_id", "target", "revision", "run_id", "action", "observe")


@contextmanager
def _design_cycle_imports():
    """Temporarily append local package directories without mutating sys.path[0]."""
    orig_path = list(sys.path)
    stashed: dict[str, Any] = {}
    here_str = str(_HERE)
    tools_str = str(_REPO_ROOT / "tools")
    for mod_name in ("engine", "cycle"):
        mod = sys.modules.get(mod_name)
        mod_file = getattr(mod, "__file__", None) if mod is not None else None
        if mod is not None and (mod_file is None or Path(mod_file).resolve().parent != _HERE):
            stashed[mod_name] = sys.modules.pop(mod_name)
    if here_str not in sys.path:
        sys.path.append(here_str)
    if tools_str not in sys.path:
        sys.path.append(tools_str)
    try:
        import engine  # type: ignore
        import cycle  # type: ignore

        yield engine, cycle
    finally:
        sys.path[:] = orig_path
        for mod_name, mod in stashed.items():
            sys.modules[mod_name] = mod


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _valid_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _initial_state(expect: Any) -> str:
    return STATE_PENDING if _valid_text(expect) else STATE_EXPECTATION_PENDING


def _is_sqlite_suffix(path: Path) -> bool:
    return path.suffix.lower() in _SQLITE_SUFFIXES


def _is_sqlite_file(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        with path.open("rb") as handle:
            return handle.read(len(_SQLITE_MAGIC)) == _SQLITE_MAGIC
    except OSError:
        return False


def compute_focus_id(model_id: str, row: dict[str, Any]) -> str:
    """Return a deterministic content-based ID for a derived focus test."""
    if not _valid_text(model_id):
        raise ValueError("model_id must be a non-empty string")
    action = row.get("action", "")
    observe = row.get("observe", "")
    if not _valid_text(action) or not _valid_text(observe):
        raise ValueError("focus test requires non-empty action and observe")
    material = {
        "pack": model_id.strip(),
        "tag": str(row.get("tag", "")).strip(),
        "action": action.strip(),
        "observe": observe.strip(),
    }
    return f"focus-{_digest(material)[:12]}"


def normalize_focus_items(model_id: str, focus_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace sequential IDs with deterministic content-based IDs."""
    normalized: list[dict[str, Any]] = []
    for row in focus_items:
        copy = deepcopy(row)
        if _valid_text(copy.get("id")):
            copy.setdefault("source_id", copy["id"])
        copy["id"] = compute_focus_id(model_id, copy)
        normalized.append(copy)
    return normalized


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    tmp_path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=path.name + ".",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _connect_sqlite(path: Path, timeout: float = 10.0) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=timeout, isolation_level=None)
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def _ensure_sqlite_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ledger (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            schema_version TEXT NOT NULL,
            payload TEXT NOT NULL,
            version INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )


def _check_no_expect_leak(item: dict[str, Any]) -> None:
    expect = item.get("expect")
    if not _valid_text(expect):
        return
    needle = expect.strip()
    for field in ("run_id", "action", "observe"):
        val = item.get(field)
        if isinstance(val, str) and needle in val:
            raise ValueError(f"observation ticket field {field!r} leaks expected value")


def _validate_ledger_data(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError("unknown verify ledger schema")
    if not _valid_text(data.get("model_id")):
        raise ValueError("ledger model_id must be a non-empty string")
    if not _valid_text(data.get("target")):
        raise ValueError("ledger target must be a non-empty string")
    revision = data.get("revision")
    if type(revision) is not int or revision <= 0:
        raise ValueError("ledger revision must be a positive integer")
    source_revision = data.get("source_revision", revision)
    if type(source_revision) is not int or source_revision <= 0:
        raise ValueError("ledger source_revision must be a positive integer")
    if type(data.get("proposal_only", True)) is not bool:
        raise ValueError("ledger proposal_only must be bool")
    phases = data.get("selected_phases", [])
    if not isinstance(phases, list) or any(p not in VERIFY_PHASES for p in phases):
        raise ValueError("ledger selected_phases contains invalid phase")
    items = data.get("items")
    if not isinstance(items, dict):
        raise ValueError("ledger items must be a dict")
    stale_items = data.get("stale_items", [])
    if not isinstance(stale_items, list):
        raise ValueError("ledger stale_items must be a list")
    history = data.get("history", [])
    if not isinstance(history, list):
        raise ValueError("ledger history must be a list")
    used_run_ids = data.get("used_run_ids", [])
    if not isinstance(used_run_ids, list) or any(not _valid_text(r) for r in used_run_ids):
        raise ValueError("ledger used_run_ids must be a list of non-empty strings")
    max_rev_map = data.get("max_revision_by_target", {data["target"]: revision})
    if not isinstance(max_rev_map, dict):
        raise ValueError("ledger max_revision_by_target must be a dict")
    for t_key, t_rev in max_rev_map.items():
        if not _valid_text(t_key) or type(t_rev) is not int or t_rev <= 0:
            raise ValueError("ledger max_revision_by_target contains invalid entry")
    if max_rev_map.get(data["target"], 0) < revision:
        raise ValueError("ledger max_revision_by_target inconsistent with current revision")
    late_results = data.get("late_results", [])
    if not isinstance(late_results, list):
        raise ValueError("ledger late_results must be a list")

    for test_id, item in items.items():
        if not isinstance(item, dict):
            raise ValueError(f"invalid ledger item {test_id}")
        if item.get("id") != test_id:
            raise ValueError(f"ledger item id mismatch for {test_id}")
        state = item.get("state")
        if state not in STATES:
            raise ValueError(f"invalid state for ledger item {test_id}")
        if item.get("target") != data["target"]:
            raise ValueError(f"target mismatch for ledger item {test_id}")
        if item.get("revision") != revision:
            raise ValueError(f"revision mismatch for ledger item {test_id}")
        launch_count = item.get("launch_count", 0)
        if type(launch_count) is not int or launch_count < 0:
            raise ValueError(f"invalid launch_count for ledger item {test_id}")
        conflicts = item.get("conflicts", [])
        if not isinstance(conflicts, list):
            raise ValueError(f"invalid conflicts for ledger item {test_id}")
        if state == STATE_PENDING and not _valid_text(item.get("expect")):
            raise ValueError(f"pending item {test_id} missing expectation")
        if state == STATE_RUNNING:
            if launch_count < 1 or not _valid_text(item.get("run_id")):
                raise ValueError(f"running item {test_id} missing launch record or run_id")
        if state == STATE_HELD and not _valid_text(item.get("hold_reason")):
            raise ValueError(f"held item {test_id} missing hold_reason")
        if state == STATE_RECEIVED:
            receipt = item.get("receipt")
            if launch_count < 1:
                raise ValueError(f"received item {test_id} has zero launch_count")
            if not isinstance(receipt, dict):
                raise ValueError(f"received item {test_id} missing receipt")
            if not _valid_text(receipt.get("run_id")):
                raise ValueError(f"received item {test_id} receipt missing run_id")
            if receipt.get("passed") not in (True, False, None):
                raise ValueError(f"received item {test_id} receipt has invalid passed value")
            obs = receipt.get("observation")
            if not isinstance(obs, dict) or not obs:
                raise ValueError(f"received item {test_id} receipt has empty or invalid observation")
            if not _valid_text(receipt.get("hash")) or item.get("result_hash") != receipt.get("hash"):
                raise ValueError(f"received item {test_id} receipt hash mismatch")
            if receipt.get("target") != data["target"] or receipt.get("revision") != revision:
                raise ValueError(f"received item {test_id} receipt scope mismatch")
    return data


def _validate_focus_row(row: Any) -> tuple[str, str, str, str]:
    if not isinstance(row, dict):
        raise ValueError("focus test row must be a dict")
    test_id = row.get("id")
    if not _valid_text(test_id):
        raise ValueError("focus test requires a non-empty id")
    action = row.get("action", "")
    observe = row.get("observe", "")
    expect = row.get("expect", "")
    if not _valid_text(action) or not _valid_text(observe):
        raise ValueError(f"focus test {test_id} requires non-empty action and observe")
    if expect is not None and not isinstance(expect, str):
        raise ValueError(f"focus test {test_id} expect must be a string")
    return test_id, action, observe, expect or ""


class VerifyLedger:
    """Persistent receipt tracker for focus tests of one target and revision.

    When opened with ``VerifyLedger.open_sqlite(path, ...)``, every mutating
    operation runs inside a SQLite ``BEGIN IMMEDIATE`` transaction so concurrent
    processes cannot double-launch or lose updates.
    """

    def __init__(
        self,
        *,
        model_id: str,
        target: str,
        revision: int,
        selected_phases: list[str] | tuple[str, ...],
        source_revision: int | None = None,
        proposal_only: bool = True,
        items: dict[str, dict[str, Any]] | None = None,
        stale_items: list[dict[str, Any]] | None = None,
        history: list[dict[str, Any]] | None = None,
        used_run_ids: list[str] | set[str] | None = None,
        max_revision_by_target: dict[str, int] | None = None,
        late_results: list[dict[str, Any]] | None = None,
        _sqlite_path: Path | None = None,
    ) -> None:
        if not _valid_text(model_id):
            raise ValueError("model_id must be a non-empty string")
        if not _valid_text(target):
            raise ValueError("target must be a non-empty string")
        if type(revision) is not int or revision <= 0:
            raise ValueError("revision must be a positive integer")
        eff_source_rev = revision if source_revision is None else source_revision
        if type(eff_source_rev) is not int or eff_source_rev <= 0:
            raise ValueError("source_revision must be a positive integer")
        valid_phases = [p for p in VERIFY_PHASES if p in selected_phases]
        self.schema = SCHEMA
        self.model_id = model_id
        self.target = target
        self.revision = revision
        self.source_revision = eff_source_rev
        self.selected_phases = valid_phases
        self.proposal_only = bool(proposal_only)
        self.items: dict[str, dict[str, Any]] = deepcopy(items) if items else {}
        self.stale_items: list[dict[str, Any]] = deepcopy(stale_items) if stale_items else []
        self.history: list[dict[str, Any]] = deepcopy(history) if history else []
        self.used_run_ids: set[str] = set(used_run_ids) if used_run_ids else set()
        self.max_revision_by_target: dict[str, int] = dict(max_revision_by_target) if max_revision_by_target else {}
        if self.max_revision_by_target.get(target, 0) < revision:
            self.max_revision_by_target[target] = revision
        self.late_results: list[dict[str, Any]] = deepcopy(late_results) if late_results else []
        self._sqlite_path: Path | None = Path(_sqlite_path) if _sqlite_path is not None else None

    @classmethod
    def from_focus(
        cls,
        *,
        model_id: str,
        target: str,
        revision: int,
        selected_phases: list[str] | tuple[str, ...],
        focus_items: list[dict[str, Any]],
        source_revision: int | None = None,
        proposal_only: bool = True,
    ) -> "VerifyLedger":
        ledger = cls(
            model_id=model_id,
            target=target,
            revision=revision,
            selected_phases=selected_phases,
            source_revision=source_revision,
            proposal_only=proposal_only,
        )
        for row in focus_items:
            ledger.register_focus(row)
        return ledger

    def _apply_dict(self, data: dict[str, Any]) -> None:
        validated = _validate_ledger_data(data)
        self.model_id = validated["model_id"]
        self.target = validated["target"]
        self.revision = validated["revision"]
        self.source_revision = validated.get("source_revision", validated["revision"])
        self.selected_phases = [p for p in VERIFY_PHASES if p in validated.get("selected_phases", [])]
        self.proposal_only = bool(validated.get("proposal_only", True))
        self.items = deepcopy(validated["items"])
        self.stale_items = deepcopy(validated.get("stale_items", []))
        self.history = deepcopy(validated.get("history", []))
        self.used_run_ids = set(validated.get("used_run_ids", []))
        self.max_revision_by_target = dict(validated.get("max_revision_by_target", {self.target: self.revision}))
        if self.max_revision_by_target.get(self.target, 0) < self.revision:
            self.max_revision_by_target[self.target] = self.revision
        self.late_results = deepcopy(validated.get("late_results", []))

    def _run_mutating(self, fn: Callable[[], Any]) -> Any:
        if self._sqlite_path is None:
            return fn()
        conn = _connect_sqlite(self._sqlite_path)
        try:
            _ensure_sqlite_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT payload, version FROM ledger WHERE id = 1").fetchone()
            if row is not None:
                self._apply_dict(json.loads(row[0]))
                version = int(row[1]) + 1
            else:
                version = 1
            result = fn()
            payload = _canonical_json(self.to_dict())
            now = _now_iso()
            conn.execute(
                """
                INSERT INTO ledger (id, schema_version, payload, version, updated_at)
                VALUES (1, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    schema_version = excluded.schema_version,
                    payload = excluded.payload,
                    version = excluded.version,
                    updated_at = excluded.updated_at
                """,
                (SCHEMA, payload, version, now),
            )
            conn.execute("COMMIT")
            return result
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @classmethod
    def open_sqlite(
        cls,
        path: Path,
        *,
        model_id: str | None = None,
        target: str | None = None,
        revision: int | None = None,
        selected_phases: list[str] | tuple[str, ...] = (),
        focus_items: list[dict[str, Any]] | None = None,
        source_revision: int | None = None,
        proposal_only: bool = True,
    ) -> "VerifyLedger":
        """Open an existing SQLite ledger or initialize one atomically."""
        db_path = Path(path)
        conn = _connect_sqlite(db_path)
        try:
            _ensure_sqlite_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT payload FROM ledger WHERE id = 1").fetchone()
            if row is not None:
                data = _validate_ledger_data(json.loads(row[0]))
                ledger = cls._from_validated_dict(data, sqlite_path=db_path)
                conn.execute("COMMIT")
                return ledger
            if model_id is None or target is None or revision is None:
                conn.execute("ROLLBACK")
                raise ValueError("model_id, target, and revision are required to initialize a new SQLite ledger")
            ledger = cls.from_focus(
                model_id=model_id,
                target=target,
                revision=revision,
                selected_phases=selected_phases,
                focus_items=focus_items or [],
                source_revision=source_revision,
                proposal_only=proposal_only,
            )
            ledger._sqlite_path = db_path
            payload = _canonical_json(ledger.to_dict())
            conn.execute(
                "INSERT INTO ledger (id, schema_version, payload, version, updated_at) VALUES (1, ?, ?, 1, ?)",
                (SCHEMA, payload, _now_iso()),
            )
            conn.execute("COMMIT")
            return ledger
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @classmethod
    def transact(cls, path: Path, fn: Callable[["VerifyLedger"], Any]) -> Any:
        """Run a read-modify-write callback under a SQLite BEGIN IMMEDIATE lock.

        For SQLite ledger paths (``.db``/``.sqlite``/``.sqlite3`` or SQLite files),
        the ledger row itself is read and committed inside the transaction.
        For JSON paths, a sibling ``<name>.lock.db`` provides the cross-process lock
        and the JSON file is replaced atomically before COMMIT.
        """
        target_path = Path(path)
        is_db = _is_sqlite_suffix(target_path) or _is_sqlite_file(target_path)
        lock_path = target_path if is_db else target_path.with_name(target_path.name + ".lock.db")
        conn = _connect_sqlite(lock_path)
        try:
            if is_db:
                _ensure_sqlite_schema(conn)
            else:
                conn.execute("CREATE TABLE IF NOT EXISTS _lock (id INTEGER PRIMARY KEY CHECK (id = 1))")
            conn.execute("BEGIN IMMEDIATE")
            if is_db:
                row = conn.execute("SELECT payload, version FROM ledger WHERE id = 1").fetchone()
                if row is None:
                    raise FileNotFoundError(f"SQLite ledger not initialized: {target_path}")
                ledger = cls._from_validated_dict(json.loads(row[0]), sqlite_path=None)
                version = int(row[1]) + 1
            else:
                ledger = cls.load(target_path)
                version = 0
            result = fn(ledger)
            if is_db:
                conn.execute(
                    "UPDATE ledger SET schema_version=?, payload=?, version=?, updated_at=? WHERE id=1",
                    (SCHEMA, _canonical_json(ledger.to_dict()), version, _now_iso()),
                )
            else:
                _atomic_write_json(target_path, ledger.to_dict())
            conn.execute("COMMIT")
            return result
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def _record_event(self, event: str, **details: Any) -> None:
        entry = {"at": _now_iso(), "event": event, "target": self.target, "revision": self.revision}
        entry.update(details)
        self.history.append(entry)

    def _scope_matches(self, target: str, revision: int) -> bool:
        return target == self.target and type(revision) is int and revision == self.revision

    def _register_focus_unlocked(self, row: dict[str, Any]) -> dict[str, Any]:
        test_id, action, observe, expect = _validate_focus_row(row)
        if test_id in self.items:
            existing = self.items[test_id]
            if existing["action"].strip() != action.strip() or existing["observe"].strip() != observe.strip():
                raise ValueError(f"focus id content mismatch for {test_id}")
            return {"outcome": "duplicate_proposal", "test_id": test_id, "state": existing["state"]}
        state = _initial_state(expect)
        ticket_id = f"obs-{uuid.uuid4().hex[:12]}"
        item: dict[str, Any] = {
            "id": test_id,
            "ticket_id": ticket_id,
            "launch_token": None,
            "target": self.target,
            "revision": self.revision,
            "tag": row.get("tag", ""),
            "status": row.get("status", "open"),
            "action": action,
            "expect": expect,
            "observe": observe,
            "back": row.get("back", "spec" if state == STATE_EXPECTATION_PENDING else "observe"),
            "state": state,
            "state_label": STATE_LABELS[state],
            "run_id": None,
            "held_run_id": None,
            "held_launch_token": None,
            "worker": None,
            "started_at": None,
            "launch_count": 0,
            "hold_reason": None,
            "resume_condition": None,
            "receipt": None,
            "result_hash": None,
            "conflicts": [],
            "late_results": [],
        }
        self.items[test_id] = item
        self._record_event("registered", test_id=test_id, state=state)
        return {"outcome": "registered", "test_id": test_id, "state": state, "ticket_id": ticket_id}

    def register_focus(self, row: dict[str, Any]) -> dict[str, Any]:
        """Register one focus test proposal without overwriting existing state."""
        return self._run_mutating(lambda: self._register_focus_unlocked(row))

    def sync_focus(
        self,
        *,
        model_id: str,
        phases: list[str] | tuple[str, ...],
        focus_items: list[dict[str, Any]],
        proposal_only: bool | None = None,
    ) -> dict[str, Any]:
        """Merge newly derived focus items and union selected phases for the same pack."""
        def _op() -> dict[str, Any]:
            if model_id != self.model_id:
                raise ValueError(f"pack mismatch: ledger is for {self.model_id!r}, got {model_id!r}")
            self.selected_phases = [p for p in VERIFY_PHASES if p in set(self.selected_phases) | set(phases)]
            added: list[str] = []
            for row in focus_items:
                res = self._register_focus_unlocked(row)
                if res["outcome"] == "registered":
                    added.append(res["test_id"])
            if proposal_only is not None:
                self.proposal_only = bool(proposal_only)
            return {
                "outcome": "synced",
                "added": added,
                "selected_phases": list(self.selected_phases),
            }

        return self._run_mutating(_op)

    def set_expectation(
        self,
        test_id: str,
        expect: str,
        *,
        target: str | None = None,
        revision: int | None = None,
    ) -> dict[str, Any]:
        """Resolve an expectation_pending focus test into pending."""
        def _op() -> dict[str, Any]:
            eff_target = self.target if target is None else target
            eff_revision = self.revision if revision is None else revision
            if not self._scope_matches(eff_target, eff_revision):
                self._record_event("expectation_stale", test_id=test_id, got_target=eff_target, got_revision=eff_revision)
                return {"outcome": "stale", "test_id": test_id, "reason": "scope_mismatch"}
            item = self.items.get(test_id)
            if item is None:
                return {"outcome": "unknown_test", "test_id": test_id}
            if item["state"] != STATE_EXPECTATION_PENDING:
                return {"outcome": "invalid_state", "test_id": test_id, "state": item["state"]}
            if not _valid_text(expect):
                raise ValueError("expect must be a non-empty string")
            item["expect"] = expect
            item["state"] = STATE_PENDING
            item["state_label"] = STATE_LABELS[STATE_PENDING]
            item["back"] = "observe"
            self._record_event("expectation_resolved", test_id=test_id)
            return {"outcome": "resolved", "test_id": test_id, "state": STATE_PENDING}

        return self._run_mutating(_op)

    def start(
        self,
        test_id: str,
        *,
        run_id: str | None = None,
        worker: str = "observer",
        target: str | None = None,
        revision: int | None = None,
    ) -> dict[str, Any]:
        """Transition a pending focus test to running while blocking double launches and run_id reuse."""
        def _op() -> dict[str, Any]:
            eff_target = self.target if target is None else target
            eff_revision = self.revision if revision is None else revision
            if not self._scope_matches(eff_target, eff_revision):
                self._record_event("start_stale", test_id=test_id, got_target=eff_target, got_revision=eff_revision)
                return {"outcome": "stale", "test_id": test_id, "reason": "scope_mismatch"}
            if self.proposal_only:
                self._record_event("start_blocked_proposal_only", test_id=test_id)
                return {"outcome": "proposal_only", "test_id": test_id, "reason": "proposal_only_mode"}
            item = self.items.get(test_id)
            if item is None:
                if any(s["id"] == test_id for s in self.stale_items):
                    return {"outcome": "stale", "test_id": test_id, "reason": "old_revision_item"}
                return {"outcome": "unknown_test", "test_id": test_id}
            state = item["state"]
            if state == STATE_RUNNING:
                self._record_event("duplicate_launch_blocked", test_id=test_id, active_run_id=item["run_id"])
                return {
                    "outcome": "duplicate_launch",
                    "test_id": test_id,
                    "state": STATE_RUNNING,
                    "run_id": item["run_id"],
                }
            if state == STATE_RECEIVED:
                return {"outcome": "already_received", "test_id": test_id, "state": STATE_RECEIVED}
            if state == STATE_EXPECTATION_PENDING:
                return {"outcome": "expectation_pending", "test_id": test_id, "state": STATE_EXPECTATION_PENDING}
            if state == STATE_HELD:
                return {
                    "outcome": "held",
                    "test_id": test_id,
                    "state": STATE_HELD,
                    "reason": item["hold_reason"],
                }
            assigned_run = run_id if _valid_text(run_id) else f"run-{uuid.uuid4().hex[:12]}"
            if assigned_run in self.used_run_ids:
                self._record_event("run_id_reused_blocked", test_id=test_id, run_id=assigned_run)
                return {"outcome": "run_id_reused", "test_id": test_id, "run_id": assigned_run}
            launch_token = f"obs-{uuid.uuid4().hex[:12]}"
            # Validate ticket before committing the transition to running.
            candidate = {
                "ticket_id": launch_token,
                "target": item["target"],
                "revision": item["revision"],
                "run_id": assigned_run,
                "action": item["action"],
                "observe": item["observe"],
                "expect": item["expect"],
            }
            _check_no_expect_leak(candidate)

            self.used_run_ids.add(assigned_run)
            item["state"] = STATE_RUNNING
            item["state_label"] = STATE_LABELS[STATE_RUNNING]
            item["run_id"] = assigned_run
            item["launch_token"] = launch_token
            item["ticket_id"] = launch_token
            item["worker"] = worker
            item["started_at"] = _now_iso()
            item["launch_count"] += 1
            item["hold_reason"] = None
            item["resume_condition"] = None
            item["held_run_id"] = None
            item["held_launch_token"] = None
            self._record_event("started", test_id=test_id, run_id=assigned_run, worker=worker)
            return {
                "outcome": "started",
                "test_id": test_id,
                "state": STATE_RUNNING,
                "run_id": assigned_run,
                "launch_token": launch_token,
                "ticket": {key: candidate[key] for key in _BLIND_KEYS},
            }

        return self._run_mutating(_op)

    def hold(
        self,
        test_id: str,
        reason: str,
        *,
        resume_condition: str = "",
        target: str | None = None,
        revision: int | None = None,
    ) -> dict[str, Any]:
        """Hold one focus test without affecting others; preserve active run_id if running."""
        def _op() -> dict[str, Any]:
            eff_target = self.target if target is None else target
            eff_revision = self.revision if revision is None else revision
            if not self._scope_matches(eff_target, eff_revision):
                return {"outcome": "stale", "test_id": test_id, "reason": "scope_mismatch"}
            item = self.items.get(test_id)
            if item is None:
                return {"outcome": "unknown_test", "test_id": test_id}
            if item["state"] == STATE_RECEIVED:
                return {"outcome": "already_received", "test_id": test_id, "state": STATE_RECEIVED}
            if not _valid_text(reason):
                raise ValueError("hold reason must be a non-empty string")
            prev_state = item["state"]
            if prev_state == STATE_RUNNING:
                item["held_run_id"] = item["run_id"]
                item["held_launch_token"] = item.get("launch_token")
                item["run_id"] = None
                item["launch_token"] = None
            item["state"] = STATE_HELD
            item["state_label"] = STATE_LABELS[STATE_HELD]
            item["hold_reason"] = reason
            item["resume_condition"] = resume_condition if _valid_text(resume_condition) else "不足条件を解消して再開"
            self._record_event(
                "held",
                test_id=test_id,
                previous_state=prev_state,
                run_id=item.get("held_run_id"),
                reason=reason,
                resume_condition=item["resume_condition"],
            )
            return {
                "outcome": "held",
                "test_id": test_id,
                "state": STATE_HELD,
                "reason": reason,
                "held_run_id": item.get("held_run_id"),
            }

        return self._run_mutating(_op)

    def reopen(
        self,
        test_id: str,
        *,
        confirmed_stopped: bool = False,
        target: str | None = None,
        revision: int | None = None,
    ) -> dict[str, Any]:
        """Return a held focus test to pending (or expectation_pending).

        If the item was held while running, ``confirmed_stopped=True`` is required
        before reopening so a live run cannot be duplicated.
        """
        def _op() -> dict[str, Any]:
            eff_target = self.target if target is None else target
            eff_revision = self.revision if revision is None else revision
            if not self._scope_matches(eff_target, eff_revision):
                return {"outcome": "stale", "test_id": test_id, "reason": "scope_mismatch"}
            item = self.items.get(test_id)
            if item is None:
                return {"outcome": "unknown_test", "test_id": test_id}
            if item["state"] != STATE_HELD:
                return {"outcome": "invalid_state", "test_id": test_id, "state": item["state"]}
            if item.get("held_run_id") is not None and not confirmed_stopped:
                self._record_event(
                    "reopen_blocked_unconfirmed_stop",
                    test_id=test_id,
                    held_run_id=item["held_run_id"],
                )
                return {
                    "outcome": "stop_confirmation_required",
                    "test_id": test_id,
                    "state": STATE_HELD,
                    "held_run_id": item["held_run_id"],
                }
            next_state = _initial_state(item["expect"])
            item["state"] = next_state
            item["state_label"] = STATE_LABELS[next_state]
            item["run_id"] = None
            item["launch_token"] = None
            item["held_run_id"] = None
            item["held_launch_token"] = None
            item["worker"] = None
            item["started_at"] = None
            item["hold_reason"] = None
            item["resume_condition"] = None
            self._record_event("reopened", test_id=test_id, state=next_state, confirmed_stopped=bool(confirmed_stopped))
            return {"outcome": "reopened", "test_id": test_id, "state": next_state}

        return self._run_mutating(_op)

    def receive_result(
        self,
        test_id: str,
        *,
        target: str,
        revision: int,
        run_id: str,
        observation: dict[str, Any],
        passed: bool | None = None,
        ticket_id: str | None = None,
        launch_token: str | None = None,
    ) -> dict[str, Any]:
        """Record an observation receipt idempotently while rejecting stale/conflicting deliveries."""
        def _op() -> dict[str, Any]:
            if not self._scope_matches(target, revision):
                self._record_event(
                    "receipt_stale_rejected",
                    test_id=test_id,
                    got_target=target,
                    got_revision=revision,
                    run_id=run_id,
                )
                return {"outcome": "stale", "test_id": test_id, "reason": "scope_mismatch"}
            if not isinstance(observation, dict) or not observation:
                raise ValueError("observation must be a non-empty dict")
            if passed is not None and type(passed) is not bool:
                raise ValueError("passed must be bool or None")

            item = self.items.get(test_id)
            if item is None:
                if any(s["id"] == test_id for s in self.stale_items):
                    self._record_event("receipt_old_item_rejected", test_id=test_id, run_id=run_id)
                    return {"outcome": "stale", "test_id": test_id, "reason": "old_revision_item"}
                return {"outcome": "unknown_test", "test_id": test_id}

            token = launch_token if launch_token is not None else ticket_id
            obs_hash = _digest({"run_id": run_id, "observation": observation})
            payload = {"run_id": run_id, "observation": observation, "passed": passed}
            new_hash = _digest(payload)

            if item["state"] == STATE_HELD and item.get("held_run_id") == run_id:
                late_entry = {
                    "at": _now_iso(),
                    "test_id": test_id,
                    "run_id": run_id,
                    "target": target,
                    "revision": revision,
                    "observation": deepcopy(observation),
                    "passed": passed,
                    "hash": new_hash,
                }
                self.late_results.append(late_entry)
                item.setdefault("late_results", []).append(deepcopy(late_entry))
                self._record_event("late_result_recorded", test_id=test_id, run_id=run_id)
                return {"outcome": "late_recorded", "test_id": test_id, "state": STATE_HELD, "run_id": run_id}

            if item["state"] == STATE_RECEIVED:
                if item["result_hash"] == new_hash:
                    self._record_event("receipt_replay", test_id=test_id, run_id=run_id)
                    return {"outcome": "replay", "test_id": test_id, "state": STATE_RECEIVED}
                # Allow grading an ungraded receipt via receive_result only if observation matches.
                if (
                    item["receipt"]["run_id"] == run_id
                    and item["receipt"].get("obs_hash") == obs_hash
                    and item["receipt"]["passed"] is None
                    and passed is not None
                ):
                    item["receipt"]["passed"] = passed
                    item["receipt"]["graded_at"] = _now_iso()
                    item["receipt"]["hash"] = new_hash
                    item["result_hash"] = new_hash
                    self._record_event("graded", test_id=test_id, run_id=run_id, passed=passed)
                    return {"outcome": "graded", "test_id": test_id, "state": STATE_RECEIVED, "passed": passed}
                item["conflicts"].append(
                    {"at": _now_iso(), "run_id": run_id, "hash": new_hash, "payload": deepcopy(payload)}
                )
                self._record_event("receipt_conflict", test_id=test_id, run_id=run_id)
                return {"outcome": "conflict", "test_id": test_id, "state": STATE_RECEIVED}

            if item["state"] != STATE_RUNNING:
                self._record_event("receipt_invalid_state", test_id=test_id, state=item["state"], run_id=run_id)
                return {"outcome": "invalid_state", "test_id": test_id, "state": item["state"]}
            if item["run_id"] != run_id:
                self._record_event(
                    "receipt_run_mismatch",
                    test_id=test_id,
                    expected_run_id=item["run_id"],
                    got_run_id=run_id,
                )
                # Do not expose expected_run_id to callers.
                return {"outcome": "run_mismatch", "test_id": test_id}
            if token is not None and token != item.get("launch_token"):
                self._record_event(
                    "receipt_token_mismatch",
                    test_id=test_id,
                    run_id=run_id,
                )
                return {"outcome": "token_mismatch", "test_id": test_id}

            item["state"] = STATE_RECEIVED
            item["state_label"] = STATE_LABELS[STATE_RECEIVED]
            item["result_hash"] = new_hash
            item["receipt"] = {
                "at": _now_iso(),
                "run_id": run_id,
                "target": target,
                "revision": revision,
                "observation": deepcopy(observation),
                "passed": passed,
                "obs_hash": obs_hash,
                "hash": new_hash,
            }
            self._record_event("received", test_id=test_id, run_id=run_id, passed=passed)
            return {"outcome": "received", "test_id": test_id, "state": STATE_RECEIVED, "hash": new_hash}

        return self._run_mutating(_op)

    def grade_result(
        self,
        test_id: str,
        run_id: str,
        *,
        passed: bool,
        target: str | None = None,
        revision: int | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        """Record a grading decision separately from observation receipt."""
        def _op() -> dict[str, Any]:
            if type(passed) is not bool:
                raise ValueError("passed must be bool")
            eff_target = self.target if target is None else target
            eff_revision = self.revision if revision is None else revision
            if not self._scope_matches(eff_target, eff_revision):
                return {"outcome": "stale", "test_id": test_id, "reason": "scope_mismatch"}
            item = self.items.get(test_id)
            if item is None:
                return {"outcome": "unknown_test", "test_id": test_id}
            if item["state"] != STATE_RECEIVED:
                return {"outcome": "invalid_state", "test_id": test_id, "state": item["state"]}
            receipt = item["receipt"]
            if receipt["run_id"] != run_id:
                self._record_event(
                    "grade_run_mismatch",
                    test_id=test_id,
                    expected_run_id=receipt["run_id"],
                    got_run_id=run_id,
                )
                return {"outcome": "run_mismatch", "test_id": test_id}
            if receipt["passed"] is None:
                receipt["passed"] = passed
                receipt["graded_at"] = _now_iso()
                receipt["grade_reason"] = reason
                new_hash = _digest({"run_id": run_id, "observation": receipt["observation"], "passed": passed})
                receipt["hash"] = new_hash
                item["result_hash"] = new_hash
                self._record_event("graded", test_id=test_id, run_id=run_id, passed=passed, reason=reason)
                return {"outcome": "graded", "test_id": test_id, "run_id": run_id, "passed": passed}
            if receipt["passed"] == passed:
                return {"outcome": "replay", "test_id": test_id, "run_id": run_id, "passed": passed}
            item["conflicts"].append(
                {
                    "at": _now_iso(),
                    "run_id": run_id,
                    "kind": "grade_conflict",
                    "existing_passed": receipt["passed"],
                    "proposed_passed": passed,
                    "reason": reason,
                }
            )
            self._record_event("grade_conflict", test_id=test_id, run_id=run_id, passed=passed)
            return {"outcome": "conflict", "test_id": test_id, "run_id": run_id}

        return self._run_mutating(_op)

    def retarget(
        self,
        *,
        target: str,
        revision: int,
        new_focus: list[dict[str, Any]] | None = None,
        source_revision: int | None = None,
    ) -> dict[str, Any]:
        """Advance target/revision atomically and prevent rolling back any target's revision."""
        def _op() -> dict[str, Any]:
            if not _valid_text(target):
                raise ValueError("target must be a non-empty string")
            if type(revision) is not int or revision <= 0:
                raise ValueError("revision must be a positive integer")
            if source_revision is not None and (type(source_revision) is not int or source_revision <= 0):
                raise ValueError("source_revision must be a positive integer")
            if target == self.target and revision <= self.revision:
                raise ValueError("revision must advance when target is unchanged")
            prev_max = self.max_revision_by_target.get(target)
            if prev_max is not None and revision <= prev_max:
                raise ValueError(f"revision rollback rejected for target {target!r}: {revision} <= {prev_max}")

            # Validate all new focus rows BEFORE mutating any ledger state.
            validated_rows: list[dict[str, Any]] = []
            seen_content: dict[str, tuple[str, str]] = {}
            if new_focus is not None:
                if not isinstance(new_focus, list):
                    raise ValueError("new_focus must be a list")
                for row in new_focus:
                    test_id, action, observe, _ = _validate_focus_row(row)
                    if test_id in seen_content:
                        prev_a, prev_o = seen_content[test_id]
                        if prev_a != action.strip() or prev_o != observe.strip():
                            raise ValueError(f"focus id content mismatch for {test_id}")
                    else:
                        seen_content[test_id] = (action.strip(), observe.strip())
                    validated_rows.append(row)

            prev_target, prev_revision = self.target, self.revision
            archived = 0
            for item in self.items.values():
                record = deepcopy(item)
                record["superseded_by"] = {"target": target, "revision": revision}
                self.stale_items.append(record)
                archived += 1
            self.items = {}
            self.target = target
            self.revision = revision
            if source_revision is not None:
                self.source_revision = source_revision
            self.max_revision_by_target[target] = max(self.max_revision_by_target.get(target, 0), revision)
            self._record_event(
                "retargeted",
                previous_target=prev_target,
                previous_revision=prev_revision,
                archived_count=archived,
            )
            registered = []
            for row in validated_rows:
                registered.append(self._register_focus_unlocked(row)["test_id"])
            return {
                "outcome": "retargeted",
                "target": target,
                "revision": revision,
                "archived_count": archived,
                "registered": registered,
            }

        return self._run_mutating(_op)

    def observation_ticket(self, test_id: str) -> dict[str, Any]:
        """Return a blind observation ticket containing only neutral operation fields."""
        item = self.items.get(test_id)
        if item is None:
            raise KeyError(f"unknown focus test: {test_id}")
        _check_no_expect_leak(item)
        raw = {
            "ticket_id": item["ticket_id"],
            "target": item["target"],
            "revision": item["revision"],
            "run_id": item["run_id"],
            "action": item["action"],
            "observe": item["observe"],
        }
        return {key: raw[key] for key in _BLIND_KEYS}

    def observation_tickets(self, *, only_states: tuple[str, ...] = (STATE_PENDING, STATE_RUNNING)) -> list[dict[str, Any]]:
        """Return blind observation tickets for items in the requested states."""
        return [
            self.observation_ticket(test_id)
            for test_id, item in self.items.items()
            if item["state"] in only_states
        ]

    @staticmethod
    def _is_item_unresolved(item: dict[str, Any]) -> bool:
        if item["state"] != STATE_RECEIVED:
            return True
        if item.get("conflicts"):
            return True
        if item["receipt"]["passed"] is None:
            return True
        return False

    def summary(self) -> dict[str, Any]:
        """Summarize lifecycle counts. Unexecuted, ungraded, and conflicting items are never passed."""
        counts = {state: 0 for state in STATES}
        passed = 0
        failed = 0
        ungraded_received = 0
        conflict_count = 0
        for item in self.items.values():
            state = item["state"]
            counts[state] += 1
            if state == STATE_RECEIVED:
                if item.get("conflicts"):
                    conflict_count += 1
                    continue
                verdict = item["receipt"]["passed"]
                if verdict is True:
                    passed += 1
                elif verdict is False:
                    failed += 1
                else:
                    ungraded_received += 1
        unresolved = sum(1 for item in self.items.values() if self._is_item_unresolved(item))
        return {
            "model_id": self.model_id,
            "target": self.target,
            "revision": self.revision,
            "source_revision": self.source_revision,
            "proposal_only": self.proposal_only,
            "total": len(self.items),
            "counts": counts,
            "passed": passed,
            "failed": failed,
            "ungraded_received": ungraded_received,
            "conflicts": conflict_count,
            "unresolved": unresolved,
            "stale_count": len(self.stale_items),
            "late_result_count": len(self.late_results),
            "approved": False,
            "authorized": False,
        }

    def handoff(self) -> dict[str, Any]:
        """Build a structured handoff payload for downstream phases with unresolved work."""
        to_spec: list[dict[str, Any]] = []
        to_observe: list[dict[str, Any]] = []
        to_diagnose: list[dict[str, Any]] = []
        received: list[dict[str, Any]] = []
        ungraded: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        for item in self.items.values():
            state = item["state"]
            base = {
                "id": item["id"],
                "ticket_id": item["ticket_id"],
                "state": state,
                "state_label": item["state_label"],
                "target": item["target"],
                "revision": item["revision"],
                "action": item["action"],
                "observe": item["observe"],
            }
            if state == STATE_EXPECTATION_PENDING:
                base["next_step"] = "spec"
                to_spec.append(base)
            elif state in (STATE_PENDING, STATE_RUNNING):
                base["next_step"] = "observe"
                base["run_id"] = item["run_id"]
                to_observe.append(base)
            elif state == STATE_HELD:
                base["next_step"] = "diagnose"
                base["reason"] = item["hold_reason"]
                base["resume_condition"] = item["resume_condition"]
                base["run_id"] = item.get("held_run_id")
                to_diagnose.append(base)
            elif state == STATE_RECEIVED:
                base["passed"] = item["receipt"]["passed"]
                base["receipt_hash"] = item["receipt"]["hash"]
                base["run_id"] = item["receipt"]["run_id"]
                base["conflict_count"] = len(item.get("conflicts", []))
                received.append(base)
                if item.get("conflicts"):
                    conflicts.append({**base, "conflicts": deepcopy(item["conflicts"])})
                elif item["receipt"]["passed"] is None:
                    ungraded.append(dict(base))
        superseded_unresolved = [
            {
                "id": s["id"],
                "target": s["target"],
                "revision": s["revision"],
                "state": s["state"],
                "action": s.get("action", ""),
                "observe": s.get("observe", ""),
                "reason": s.get("hold_reason"),
                "resume_condition": s.get("resume_condition"),
                "run_id": s.get("held_run_id") if s.get("held_run_id") is not None else s.get("run_id"),
                "passed": s["receipt"]["passed"] if isinstance(s.get("receipt"), dict) else None,
                "conflicts": len(s.get("conflicts", [])),
                "superseded_by": s["superseded_by"],
            }
            for s in self.stale_items
            if self._is_item_unresolved(s)
        ]
        summary = self.summary()
        return {
            "model_id": self.model_id,
            "target": self.target,
            "revision": self.revision,
            "source_revision": self.source_revision,
            "selected_phases": list(self.selected_phases),
            "summary": summary,
            "to_spec": to_spec,
            "to_observe": to_observe,
            "to_diagnose": to_diagnose,
            "received": received,
            "ungraded": ungraded,
            "conflicts": conflicts,
            "late_results": deepcopy(self.late_results),
            "superseded_unresolved": superseded_unresolved,
            "approved": False,
            "authorized": False,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "model_id": self.model_id,
            "target": self.target,
            "revision": self.revision,
            "source_revision": self.source_revision,
            "selected_phases": list(self.selected_phases),
            "proposal_only": self.proposal_only,
            "items": deepcopy(self.items),
            "stale_items": deepcopy(self.stale_items),
            "history": deepcopy(self.history),
            "used_run_ids": sorted(self.used_run_ids),
            "max_revision_by_target": dict(self.max_revision_by_target),
            "late_results": deepcopy(self.late_results),
        }

    def save(self, path: Path) -> None:
        target_path = Path(path)
        if _is_sqlite_suffix(target_path):
            conn = _connect_sqlite(target_path)
            try:
                _ensure_sqlite_schema(conn)
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT version FROM ledger WHERE id = 1").fetchone()
                version = int(row[0]) + 1 if row is not None else 1
                conn.execute(
                    """
                    INSERT INTO ledger (id, schema_version, payload, version, updated_at)
                    VALUES (1, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        schema_version = excluded.schema_version,
                        payload = excluded.payload,
                        version = excluded.version,
                        updated_at = excluded.updated_at
                    """,
                    (SCHEMA, _canonical_json(self.to_dict()), version, _now_iso()),
                )
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()
            self._sqlite_path = target_path
            return
        _atomic_write_json(target_path, self.to_dict())

    @classmethod
    def _from_validated_dict(cls, data: dict[str, Any], *, sqlite_path: Path | None = None) -> "VerifyLedger":
        return cls(
            model_id=data["model_id"],
            target=data["target"],
            revision=data["revision"],
            source_revision=data.get("source_revision", data["revision"]),
            selected_phases=data.get("selected_phases", []),
            proposal_only=data.get("proposal_only", True),
            items=data["items"],
            stale_items=data.get("stale_items", []),
            history=data.get("history", []),
            used_run_ids=data.get("used_run_ids", []),
            max_revision_by_target=data.get("max_revision_by_target", {data["target"]: data["revision"]}),
            late_results=data.get("late_results", []),
            _sqlite_path=sqlite_path,
        )

    @classmethod
    def load(cls, path: Path) -> "VerifyLedger":
        target_path = Path(path)
        if _is_sqlite_file(target_path):
            conn = _connect_sqlite(target_path)
            try:
                _ensure_sqlite_schema(conn)
                row = conn.execute("SELECT payload FROM ledger WHERE id = 1").fetchone()
                if row is None:
                    raise ValueError("empty SQLite verify ledger")
                data = _validate_ledger_data(json.loads(row[0]))
                return cls._from_validated_dict(data, sqlite_path=target_path)
            finally:
                conn.close()
        data = _validate_ledger_data(json.loads(target_path.read_text(encoding="utf-8")))
        return cls._from_validated_dict(data, sqlite_path=None)


def _load_single_pack(engine: Any, *, pack: str | None, input_path: Path | None) -> dict[str, Any]:
    if bool(pack) == bool(input_path):
        raise ValueError("provide exactly one of pack or input_path")
    if input_path is not None:
        loaded = engine.read(Path(input_path))
        engine.validate(loaded)
        return loaded
    return engine.load_cartridge(pack)


def run_verification(
    *,
    phases: list[str] | tuple[str, ...],
    pack: str | None = None,
    input_path: Path | None = None,
    target: str | None = None,
    revision: int | None = None,
    ledger_path: Path | None = None,
    proposal_only: bool = True,
    risks: tuple[str, ...] = (),
    probes: bool = False,
    precedents: bool = False,
) -> dict[str, Any]:
    """Run selected phases (05-07) for one cartridge and initialize/persist a VerifyLedger."""
    selected = [p for p in VERIFY_PHASES if p in phases]
    if not selected:
        return {
            "status": "skipped",
            "reason": "no_design_verify_phase_selected",
            "selected_phases": [],
            "loaded_design_cycle": False,
            "approved": False,
            "authorized": False,
        }

    with _design_cycle_imports() as (engine, cycle):
        cartridge = deepcopy(_load_single_pack(engine, pack=pack, input_path=input_path))
        if precedents:
            cartridge["plan"] = dict(cartridge["plan"])
            cartridge["plan"]["precedents"] = True

        eff_target = target if target is not None else cartridge["id"]
        eff_revision = revision if revision is not None else cartridge["revision"]
        source_revision = cartridge["revision"]

        # Preserve the cartridge's own plan (profile, groups, omit, design gaps).
        result = cycle.run(cartridge, risks=risks, probes=probes)
        executed = [p for p in VERIFY_PHASES if p in result["executed"]]
        focus_items = normalize_focus_items(cartridge["id"], result["focus"])

    def _merge(ledger: VerifyLedger) -> None:
        if ledger.model_id != cartridge["id"]:
            raise ValueError(f"pack mismatch: ledger is for {ledger.model_id!r}, got {cartridge['id']!r}")
        if ledger.target != eff_target or ledger.revision != eff_revision:
            ledger.retarget(
                target=eff_target,
                revision=eff_revision,
                source_revision=source_revision,
                new_focus=focus_items,
            )
            ledger.selected_phases = [p for p in VERIFY_PHASES if p in set(ledger.selected_phases) | set(executed)]
            ledger.proposal_only = bool(proposal_only)
        else:
            ledger.source_revision = source_revision
            ledger.sync_focus(
                model_id=cartridge["id"],
                phases=executed or selected,
                focus_items=focus_items,
                proposal_only=proposal_only,
            )

    if ledger_path is not None:
        lp = Path(ledger_path)
        if lp.exists():
            def _load_and_merge() -> VerifyLedger:
                VerifyLedger.transact(lp, _merge)
                return VerifyLedger.load(lp)

            ledger = _load_and_merge()
        else:
            if _is_sqlite_suffix(lp):
                ledger = VerifyLedger.open_sqlite(
                    lp,
                    model_id=cartridge["id"],
                    target=eff_target,
                    revision=eff_revision,
                    source_revision=source_revision,
                    selected_phases=executed or selected,
                    focus_items=focus_items,
                    proposal_only=proposal_only,
                )
            else:
                ledger = VerifyLedger.from_focus(
                    model_id=cartridge["id"],
                    target=eff_target,
                    revision=eff_revision,
                    source_revision=source_revision,
                    selected_phases=executed or selected,
                    focus_items=focus_items,
                    proposal_only=proposal_only,
                )
                ledger.save(lp)
    else:
        ledger = VerifyLedger.from_focus(
            model_id=cartridge["id"],
            target=eff_target,
            revision=eff_revision,
            source_revision=source_revision,
            selected_phases=executed or selected,
            focus_items=focus_items,
            proposal_only=proposal_only,
        )

    return {
        "status": "executed",
        "selected_phases": list(result["executed"]),
        "loaded_design_cycle": True,
        "model_id": cartridge["id"],
        "target": eff_target,
        "revision": eff_revision,
        "source_revision": source_revision,
        "proposal_only": bool(proposal_only),
        "state": result["state"],
        "feedback": result["feedback"],
        "summary": ledger.summary(),
        "tickets": ledger.observation_tickets(),
        "handoff": ledger.handoff(),
        "ledger_path": str(ledger_path) if ledger_path is not None else None,
        "approved": False,
        "authorized": False,
    }
