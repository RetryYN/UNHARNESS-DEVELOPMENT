"""Lazy entry point for design verification phases 05-07. Stdlib only."""
import importlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
PHASES = ("simulate", "incident", "derive")
_PHASE_SET = frozenset(PHASES)


def _step_name(item):
    if isinstance(item, str):
        if item.strip():
            return item.strip()
        raise ValueError("uncompiled or invalid plan")
    if isinstance(item, dict):
        for key in ("id", "phase", "name"):
            if key in item:
                value = item[key]
                if isinstance(value, str) and value.strip():
                    return value.strip()
                raise ValueError("uncompiled or invalid plan")
    raise ValueError("uncompiled or invalid plan")


def selected_phases(plan):
    """Extract ordered, unique 05-07 phases from a compiled plan dict."""
    if not isinstance(plan, dict) or "steps" not in plan:
        raise ValueError("uncompiled or invalid plan")
    steps = plan["steps"]
    if not isinstance(steps, list):
        raise ValueError("uncompiled or invalid plan")
    chosen = []
    seen = set()
    for item in steps:
        name = _step_name(item)
        if name in _PHASE_SET and name not in seen:
            seen.add(name)
            chosen.append(name)
    return chosen


def run_selected(plan, *, pack=None, input_path=None, target=None, revision=None):
    """Run only selected 05-07 phases; skip without loading design_cycle if empty."""
    phases = selected_phases(plan)
    if not phases:
        return {
            "status": "skipped",
            "reason": "no_design_verify_phase_selected",
            "selected_phases": [],
            "loaded_design_cycle": False,
            "tickets": [],
            "grading": [],
        }
    if (pack is None) == (input_path is None):
        raise ValueError("specify exactly one of pack or input_path")
    root = str(ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    module = importlib.import_module("modules.design_cycle.verify_focus")
    return module.run_focus(
        phases,
        pack=pack,
        input_path=input_path,
        target=target,
        revision=revision,
    )
