"""Read-only path feasibility experiment. No credential, assignment or replay authority."""
from itertools import combinations


def select_entry(entries, unavailable=(), *, universe=None):
    """Evaluate alternatives in one declared scope, without global registration."""
    known = frozenset().union(*entries.values()) if universe is None else universe
    missing = set(unavailable)
    if missing - known:
        raise ValueError(f"unknown conditions: {sorted(missing - known)}")
    for name, required in entries.items():
        if required.isdisjoint(missing):
            return name
    return None


def blockers(entries):
    """Minimal sets of unavailable conditions that block every entry."""
    result = []
    known = frozenset().union(*entries.values())
    # A minimal cut cannot need more than one blocker per alternative.
    for n in range(len(entries) + 1):
        for missing in combinations(sorted(known), n):
            if not any(set(cut) <= set(missing) for cut in result) and (
                    select_entry(entries, missing, universe=known) is None):
                result.append(missing)
    return result
