"""Lazy entry point for optional design verification phases (05-07).

When none of simulate (05), incident (06), or derive (07) are selected in a
plan, this module returns immediately without importing ``modules.design_cycle``
or reading any cartridge/pack files.
"""
from __future__ import annotations

import importlib
from pathlib import Path
import sys
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
VERIFY_PHASES = ("simulate", "incident", "derive")


def selected_phases(plan: dict[str, Any] | None) -> list[str]:
    """Return selected design-verification phases in canonical order.

    Rejects uncompiled plan inputs (dicts containing ``profile`` or ``risks``
    without compiled ``steps``/``phases``/``groups``) instead of treating them
    as unselected.
    """
    if not isinstance(plan, dict):
        return []
    has_compiled = any(key in plan for key in ("steps", "phases", "groups"))
    has_uncompiled = any(key in plan for key in ("profile", "risks"))
    if has_uncompiled and not has_compiled:
        raise ValueError("uncompiled plan: pass compiled plan with steps")
    found: set[str] = set()
    for key in ("steps", "add", "phases"):
        values = plan.get(key)
        if isinstance(values, (list, tuple, set)):
            found.update(v for v in values if isinstance(v, str) and v in VERIFY_PHASES)
    groups = plan.get("groups")
    if isinstance(groups, (list, tuple)):
        for group in groups:
            if isinstance(group, (list, tuple)):
                found.update(v for v in group if isinstance(v, str) and v in VERIFY_PHASES)
    return [phase for phase in VERIFY_PHASES if phase in found]


def _import_verify_runner():
    repo_str = str(_REPO_ROOT)
    added = repo_str not in sys.path
    if added:
        sys.path.append(repo_str)
    try:
        return importlib.import_module("modules.design_cycle.verify_runner")
    finally:
        if added and repo_str in sys.path:
            sys.path.remove(repo_str)


def run_selected(
    plan: dict[str, Any] | None,
    *,
    pack: str | None = None,
    input_path: str | Path | None = None,
    target: str | None = None,
    revision: int | None = None,
    ledger_path: str | Path | None = None,
    proposal_only: bool = True,
    risks: tuple[str, ...] | list[str] = (),
    probes: bool = False,
    precedents: bool = False,
) -> dict[str, Any]:
    """Execute design verification only when phases 05-07 are selected.

    Unselected plans never import ``modules.design_cycle`` and never read packs.
    When selected, an explicit ``pack`` or ``input_path`` is required so unrelated
    cartridges are not scanned or loaded.
    """
    phases = selected_phases(plan)
    if not phases:
        return {
            "status": "skipped",
            "reason": "no_design_verify_phase_selected",
            "selected_phases": [],
            "loaded_design_cycle": False,
            "approved": False,
            "authorized": False,
        }
    if bool(pack) == bool(input_path):
        raise ValueError("select exactly one of pack or input_path when phases 05-07 are enabled")
    if target is not None and (not isinstance(target, str) or not target.strip()):
        raise ValueError("target must be a non-empty string")
    if revision is not None and (type(revision) is not int or revision <= 0):
        raise ValueError("revision must be a positive integer")

    runner = _import_verify_runner()
    return runner.run_verification(
        phases=phases,
        pack=pack,
        input_path=Path(input_path) if input_path is not None else None,
        target=target,
        revision=revision,
        ledger_path=Path(ledger_path) if ledger_path is not None else None,
        proposal_only=proposal_only,
        risks=tuple(risks),
        probes=probes,
        precedents=precedents,
    )
