"""Lifecycle tracker for design verification focus tests (phases 05-07).

Distinguishes five explicit states for every derived focus test:
  - expectation_pending (期待値未定)
  - pending             (未実施)
  - running             (実行中)
  - received            (結果受領)
  - held                (保留)

Design expectations and grading metadata are kept separate from blind
observation tickets. Unexecuted items are never counted as passed.
This module does not grant approval, merge, or deployment authority.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from typing import Any
import uuid

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
if str(_REPO_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "tools"))

import cycle  # noqa: E402
import engine  # noqa: E402

SCHEMA = "design-verify-ledger/1"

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


class VerifyLedger:
    """Persistent receipt tracker for focus tests of one target and revision."""

    def __init__(
        self,
        *,
        model_id: str,
        target: str,
        revision: int,
        selected_phases: list[str] | tuple[str, ...],
        proposal_only: bool = True,
        items: dict[str, dict[str, Any]] | None = None,
        stale_items: list[dict[str, Any]] | None = None,
        history: list[dict[str, Any]] | None = None,
    ) -> None:
        if not _valid_text(model_id):
            raise ValueError("model_id must be a non-empty string")
        if not _valid_text(target):
            raise ValueError("target must be a non-empty string")
        if type(revision) is not int or revision <= 0:
            raise ValueError("revision must be a positive integer")
        valid_phases = [p for p in cycle.PHASES if p in selected_phases]
        self.schema = SCHEMA
        self.model_id = model_id
        self.target = target
        self.revision = revision
        self.selected_phases = valid_phases
        self.proposal_only = bool(proposal_only)
        self.items: dict[str, dict[str, Any]] = deepcopy(items) if items else {}
        self.stale_items: list[dict[str, Any]] = deepcopy(stale_items) if stale_items else []
        self.history: list[dict[str, Any]] = deepcopy(history) if history else []

    @classmethod
    def from_focus(
        cls,
        *,
        model_id: str,
        target: str,
        revision: int,
        selected_phases: list[str] | tuple[str, ...],
        focus_items: list[dict[str, Any]],
        proposal_only: bool = True,
    ) -> "VerifyLedger":
        ledger = cls(
            model_id=model_id,
            target=target,
            revision=revision,
            selected_phases=selected_phases,
            proposal_only=proposal_only,
        )
        for row in focus_items:
            ledger.register_focus(row)
        return ledger

    def _record_event(self, event: str, **details: Any) -> None:
        entry = {"at": _now_iso(), "event": event, "target": self.target, "revision": self.revision}
        entry.update(details)
        self.history.append(entry)

    def _scope_matches(self, target: str, revision: int) -> bool:
        return target == self.target and type(revision) is int and revision == self.revision

    def register_focus(self, row: dict[str, Any]) -> dict[str, Any]:
        """Register one focus test proposal without overwriting existing state."""
        test_id = row.get("id")
        if not _valid_text(test_id):
            raise ValueError("focus test requires a non-empty id")
        if test_id in self.items:
            return {"outcome": "duplicate_proposal", "test_id": test_id, "state": self.items[test_id]["state"]}
        action = row.get("action", "")
        observe = row.get("observe", "")
        expect = row.get("expect", "")
        if not _valid_text(action) or not _valid_text(observe):
            raise ValueError(f"focus test {test_id} requires non-empty action and observe")
        state = _initial_state(expect)
        ticket_id = f"obs-{uuid.uuid4().hex[:12]}"
        item: dict[str, Any] = {
            "id": test_id,
            "ticket_id": ticket_id,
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
            "worker": None,
            "started_at": None,
            "launch_count": 0,
            "hold_reason": None,
            "resume_condition": None,
            "receipt": None,
            "result_hash": None,
            "conflicts": [],
        }
        self.items[test_id] = item
        self._record_event("registered", test_id=test_id, state=state)
        return {"outcome": "registered", "test_id": test_id, "state": state, "ticket_id": ticket_id}

    def set_expectation(
        self,
        test_id: str,
        expect: str,
        *,
        target: str | None = None,
        revision: int | None = None,
    ) -> dict[str, Any]:
        """Resolve an expectation_pending focus test into pending."""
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

    def start(
        self,
        test_id: str,
        *,
        run_id: str | None = None,
        worker: str = "observer",
        target: str | None = None,
        revision: int | None = None,
    ) -> dict[str, Any]:
        """Transition a pending focus test to running while blocking double launches."""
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
        item["state"] = STATE_RUNNING
        item["state_label"] = STATE_LABELS[STATE_RUNNING]
        item["run_id"] = assigned_run
        item["worker"] = worker
        item["started_at"] = _now_iso()
        item["launch_count"] += 1
        item["hold_reason"] = None
        item["resume_condition"] = None
        self._record_event("started", test_id=test_id, run_id=assigned_run, worker=worker)
        return {
            "outcome": "started",
            "test_id": test_id,
            "state": STATE_RUNNING,
            "run_id": assigned_run,
            "ticket": self.observation_ticket(test_id),
        }

    def hold(
        self,
        test_id: str,
        reason: str,
        *,
        resume_condition: str = "",
        target: str | None = None,
        revision: int | None = None,
    ) -> dict[str, Any]:
        """Hold one focus test (e.g. partial failure or missing prerequisite) without affecting others."""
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
        item["state"] = STATE_HELD
        item["state_label"] = STATE_LABELS[STATE_HELD]
        item["hold_reason"] = reason
        item["resume_condition"] = resume_condition if _valid_text(resume_condition) else "不足条件を解消して再開"
        self._record_event(
            "held",
            test_id=test_id,
            previous_state=prev_state,
            reason=reason,
            resume_condition=item["resume_condition"],
        )
        return {"outcome": "held", "test_id": test_id, "state": STATE_HELD, "reason": reason}

    def reopen(
        self,
        test_id: str,
        *,
        target: str | None = None,
        revision: int | None = None,
    ) -> dict[str, Any]:
        """Return a held focus test to pending (or expectation_pending if expectation is still unset)."""
        eff_target = self.target if target is None else target
        eff_revision = self.revision if revision is None else revision
        if not self._scope_matches(eff_target, eff_revision):
            return {"outcome": "stale", "test_id": test_id, "reason": "scope_mismatch"}
        item = self.items.get(test_id)
        if item is None:
            return {"outcome": "unknown_test", "test_id": test_id}
        if item["state"] != STATE_HELD:
            return {"outcome": "invalid_state", "test_id": test_id, "state": item["state"]}
        next_state = _initial_state(item["expect"])
        item["state"] = next_state
        item["state_label"] = STATE_LABELS[next_state]
        item["run_id"] = None
        item["worker"] = None
        item["started_at"] = None
        item["hold_reason"] = None
        item["resume_condition"] = None
        self._record_event("reopened", test_id=test_id, state=next_state)
        return {"outcome": "reopened", "test_id": test_id, "state": next_state}

    def receive_result(
        self,
        test_id: str,
        *,
        target: str,
        revision: int,
        run_id: str,
        observation: dict[str, Any],
        passed: bool | None = None,
    ) -> dict[str, Any]:
        """Record an observation receipt idempotently while rejecting stale/conflicting deliveries."""
        if not self._scope_matches(target, revision):
            self._record_event(
                "receipt_stale_rejected",
                test_id=test_id,
                got_target=target,
                got_revision=revision,
                run_id=run_id,
            )
            return {"outcome": "stale", "test_id": test_id, "reason": "scope_mismatch"}
        if not isinstance(observation, dict):
            raise ValueError("observation must be a dict")
        if passed is not None and type(passed) is not bool:
            raise ValueError("passed must be bool or None")

        item = self.items.get(test_id)
        if item is None:
            if any(s["id"] == test_id for s in self.stale_items):
                self._record_event("receipt_old_item_rejected", test_id=test_id, run_id=run_id)
                return {"outcome": "stale", "test_id": test_id, "reason": "old_revision_item"}
            return {"outcome": "unknown_test", "test_id": test_id}

        payload = {"run_id": run_id, "observation": observation, "passed": passed}
        new_hash = _digest(payload)

        if item["state"] == STATE_RECEIVED:
            if item["result_hash"] == new_hash:
                self._record_event("receipt_replay", test_id=test_id, run_id=run_id)
                return {"outcome": "replay", "test_id": test_id, "state": STATE_RECEIVED}
            item["conflicts"].append({"at": _now_iso(), "run_id": run_id, "hash": new_hash, "payload": deepcopy(payload)})
            self._record_event("receipt_conflict", test_id=test_id, run_id=run_id)
            return {"outcome": "conflict", "test_id": test_id, "state": STATE_RECEIVED}

        if item["state"] != STATE_RUNNING:
            return {"outcome": "invalid_state", "test_id": test_id, "state": item["state"]}
        if item["run_id"] != run_id:
            self._record_event(
                "receipt_run_mismatch",
                test_id=test_id,
                expected_run_id=item["run_id"],
                got_run_id=run_id,
            )
            return {"outcome": "run_mismatch", "test_id": test_id, "expected_run_id": item["run_id"]}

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
            "hash": new_hash,
        }
        self._record_event("received", test_id=test_id, run_id=run_id, passed=passed)
        return {"outcome": "received", "test_id": test_id, "state": STATE_RECEIVED, "hash": new_hash}

    def retarget(
        self,
        *,
        target: str,
        revision: int,
        new_focus: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Advance target/revision and archive prior items as stale to block late receipts."""
        if not _valid_text(target):
            raise ValueError("target must be a non-empty string")
        if type(revision) is not int or revision <= 0:
            raise ValueError("revision must be a positive integer")
        if target == self.target and revision <= self.revision:
            raise ValueError("revision must advance when target is unchanged")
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
        self._record_event(
            "retargeted",
            previous_target=prev_target,
            previous_revision=prev_revision,
            archived_count=archived,
        )
        registered = []
        if new_focus:
            for row in new_focus:
                registered.append(self.register_focus(row)["test_id"])
        return {
            "outcome": "retargeted",
            "target": target,
            "revision": revision,
            "archived_count": archived,
            "registered": registered,
        }

    def observation_ticket(self, test_id: str) -> dict[str, Any]:
        """Return a blind observation ticket containing only neutral operation fields."""
        item = self.items.get(test_id)
        if item is None:
            raise KeyError(f"unknown focus test: {test_id}")
        raw = {
            "ticket_id": item["ticket_id"],
            "target": item["target"],
            "revision": item["revision"],
            "run_id": item["run_id"],
            "action": item["action"],
            "observe": item["observe"],
        }
        # Strict allowlist construction ensures expectations/grading never leak.
        return {key: raw[key] for key in _BLIND_KEYS}

    def observation_tickets(self, *, only_states: tuple[str, ...] = (STATE_PENDING, STATE_RUNNING)) -> list[dict[str, Any]]:
        """Return blind observation tickets for items in the requested states."""
        return [
            self.observation_ticket(test_id)
            for test_id, item in self.items.items()
            if item["state"] in only_states
        ]

    def summary(self) -> dict[str, Any]:
        """Summarize lifecycle counts. Unexecuted items are never counted as passed."""
        counts = {state: 0 for state in STATES}
        passed = 0
        failed = 0
        ungraded_received = 0
        for item in self.items.values():
            state = item["state"]
            counts[state] += 1
            if state == STATE_RECEIVED:
                verdict = item["receipt"]["passed"]
                if verdict is True:
                    passed += 1
                elif verdict is False:
                    failed += 1
                else:
                    ungraded_received += 1
        return {
            "model_id": self.model_id,
            "target": self.target,
            "revision": self.revision,
            "proposal_only": self.proposal_only,
            "total": len(self.items),
            "counts": counts,
            "passed": passed,
            "failed": failed,
            "ungraded_received": ungraded_received,
            "unresolved": sum(counts[s] for s in STATES if s != STATE_RECEIVED),
            "stale_count": len(self.stale_items),
            "approved": False,
            "authorized": False,
        }

    def handoff(self) -> dict[str, Any]:
        """Build a structured handoff payload for downstream phases with unresolved work."""
        to_spec: list[dict[str, Any]] = []
        to_observe: list[dict[str, Any]] = []
        to_diagnose: list[dict[str, Any]] = []
        received: list[dict[str, Any]] = []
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
                to_diagnose.append(base)
            elif state == STATE_RECEIVED:
                base["passed"] = item["receipt"]["passed"]
                base["receipt_hash"] = item["receipt"]["hash"]
                received.append(base)
        superseded_unresolved = [
            {
                "id": s["id"],
                "target": s["target"],
                "revision": s["revision"],
                "state": s["state"],
                "superseded_by": s["superseded_by"],
            }
            for s in self.stale_items
            if s["state"] != STATE_RECEIVED
        ]
        summary = self.summary()
        return {
            "model_id": self.model_id,
            "target": self.target,
            "revision": self.revision,
            "selected_phases": list(self.selected_phases),
            "summary": summary,
            "to_spec": to_spec,
            "to_observe": to_observe,
            "to_diagnose": to_diagnose,
            "received": received,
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
            "selected_phases": list(self.selected_phases),
            "proposal_only": self.proposal_only,
            "items": deepcopy(self.items),
            "stale_items": deepcopy(self.stale_items),
            "history": deepcopy(self.history),
        }

    def save(self, path: Path) -> None:
        _atomic_write_json(Path(path), self.to_dict())

    @classmethod
    def load(cls, path: Path) -> "VerifyLedger":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            raise ValueError("unknown verify ledger schema")
        items = data.get("items")
        if not isinstance(items, dict):
            raise ValueError("ledger items must be a dict")
        for test_id, item in items.items():
            if not isinstance(item, dict) or item.get("state") not in STATES:
                raise ValueError(f"invalid state for ledger item {test_id}")
        return cls(
            model_id=data["model_id"],
            target=data["target"],
            revision=data["revision"],
            selected_phases=data.get("selected_phases", []),
            proposal_only=data.get("proposal_only", True),
            items=items,
            stale_items=data.get("stale_items", []),
            history=data.get("history", []),
        )


def _load_single_pack(*, pack: str | None, input_path: Path | None) -> dict[str, Any]:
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
    selected = [p for p in cycle.PHASES if p in phases]
    if not selected:
        return {
            "status": "skipped",
            "reason": "no_design_verify_phase_selected",
            "selected_phases": [],
            "loaded_design_cycle": False,
            "approved": False,
            "authorized": False,
        }

    cartridge = _load_single_pack(pack=pack, input_path=input_path)
    # Scope execution strictly to the caller-selected 05-07 phases.
    cartridge = deepcopy(cartridge)
    cartridge["plan"] = dict(cartridge["plan"])
    cartridge["plan"]["profile"] = "Micro"
    cartridge["plan"]["risks"] = list(risks)
    cartridge["plan"]["add"] = list(selected)
    if precedents:
        cartridge["plan"]["precedents"] = True

    eff_target = target if target is not None else cartridge["id"]
    eff_revision = revision if revision is not None else cartridge["revision"]

    result = cycle.run(cartridge, risks=risks, probes=probes)
    focus_items = result["focus"]

    if ledger_path is not None and Path(ledger_path).exists():
        ledger = VerifyLedger.load(Path(ledger_path))
        if ledger.target != eff_target or ledger.revision != eff_revision:
            ledger.retarget(target=eff_target, revision=eff_revision, new_focus=focus_items)
        else:
            for row in focus_items:
                ledger.register_focus(row)
        ledger.proposal_only = bool(proposal_only)
    else:
        ledger = VerifyLedger.from_focus(
            model_id=cartridge["id"],
            target=eff_target,
            revision=eff_revision,
            selected_phases=selected,
            focus_items=focus_items,
            proposal_only=proposal_only,
        )

    if ledger_path is not None:
        ledger.save(Path(ledger_path))

    return {
        "status": "executed",
        "selected_phases": list(result["executed"]),
        "loaded_design_cycle": True,
        "model_id": cartridge["id"],
        "target": eff_target,
        "revision": eff_revision,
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
