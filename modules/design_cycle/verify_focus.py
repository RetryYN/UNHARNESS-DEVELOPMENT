"""Pure-function runner for selected design verification phases 05-07."""
import hashlib
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import cycle
import engine

_PHASE_SET = frozenset(cycle.PHASES)


def _canonical_id(pack_id, target, revision, phase, action, observe):
    payload = [pack_id, target, revision, phase, action, observe]
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return "focus-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def split_focus_items(items, *, pack_id, target, revision):
    """Separate observer tickets from grading records with deterministic IDs."""
    tickets, grading = [], []
    seen = {}
    for item in items:
        phase = item["tag"]
        action = item["action"]
        observe = item["observe"]
        expect = item["expect"]
        fid = _canonical_id(pack_id, target, revision, phase, action, observe)
        pending = not bool(expect)
        ticket = {"focus_id": fid, "pack": pack_id, "target": target, "revision": revision,
                  "phase": phase, "action": action, "observe": observe, "expectation_pending": pending}
        grade = {"focus_id": fid, "pack": pack_id, "target": target, "revision": revision,
                 "phase": phase, "expect": expect, "expectation_pending": pending}
        pair = (ticket, grade)
        if fid in seen:
            if seen[fid] != pair:
                raise ValueError("duplicate focus id with differing content")
            continue
        seen[fid] = pair
        tickets.append(ticket)
        grading.append(grade)
    return tickets, grading


def _load_pack(*, pack=None, input_path=None):
    if (pack is None) == (input_path is None):
        raise ValueError("specify exactly one of pack or input_path")
    data = engine.read(Path(input_path)) if input_path is not None else engine.load_cartridge(pack)
    engine.validate(data)
    return data


def _planned_phases(data):
    plan = engine.planning(data)
    steps = [k for group in plan["groups"] for k in group if k in _PHASE_SET]
    return plan, list(dict.fromkeys(steps))


def run_focus(selected, *, pack=None, input_path=None, target=None, revision=None):
    """Execute only selected phases against a matching cartridge plan."""
    if not isinstance(selected, (list, tuple)) or not selected or not all(
            isinstance(p, str) and p in _PHASE_SET for p in selected):
        raise ValueError("invalid selected phases")
    phases = list(dict.fromkeys(selected))
    data = _load_pack(pack=pack, input_path=input_path)
    resolved_target = data["id"] if target is None else target
    resolved_rev = data["revision"] if revision is None else revision
    if not engine.text(resolved_target) or type(resolved_rev) is not int or resolved_rev <= 0:
        raise ValueError("invalid target or revision")
    plan, allowed = _planned_phases(data)
    if not set(phases).issubset(allowed):
        raise ValueError("selected phases mismatch cartridge plan")

    cfg = cycle.contract(data)
    trial, _trace = cycle.with_requirements(data, plan)
    state = {"id": data["id"], "revision": resolved_rev, "simulation": None,
             "incident": None, "derived": None, "focus": []}
    executed = []
    for step in phases:
        if step == "simulate":
            state["simulation"] = cycle.simulate(trial, cfg)
        elif step == "incident":
            from incident_lookup import lookup

            sim = state["simulation"]
            signals = sim["signals"] if sim else cycle.prior_signals(trial, cfg)
            state["incident"] = lookup(list(signals), cfg["scope"])
            if "precedents" in plan:
                state["incident"]["precedents"] = plan["precedents"]
            if not sim:
                state["incident"]["prior"] = cfg["prior"]
        elif step == "derive":
            from derived_tests import derive

            state["focus"] = cycle.focus_tests(state, cfg)
            state["derived"] = derive(trial)
        executed.append(step)

    tickets, grading = split_focus_items(
        state["focus"], pack_id=data["id"], target=resolved_target, revision=resolved_rev)
    return {"status": "ok", "pack": data["id"], "target": resolved_target,
            "revision": resolved_rev, "selected_phases": phases, "executed": executed,
            "loaded_design_cycle": True, "approved": False, "authorized": False,
            "tickets": tickets, "grading": grading}
