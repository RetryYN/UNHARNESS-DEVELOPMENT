"""Compare host-verified benchmark receipts. No launch, grant, quota or provider calls."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Suite:
    """The host pins inputs, tools, retry policy and grading rubric in conditions/version."""
    stage: str
    revision: str
    conditions: str
    version: str
    cases: tuple[str, ...]
    required: tuple[str, ...]
    unit: str


@dataclass(frozen=True)
class Trial:
    """One graded case. Time to receipt and usage include failed attempts and rework."""
    case: str
    correct: bool | None
    elapsed_ms: int | None
    usage: int | None
    redos: int | None = 0

    @classmethod
    def from_attempts(cls, case, correct, elapsed_ms, attempts):
        """One delta per unique attempt in this case, including the initial attempt."""
        values = () if attempts is None else tuple(attempts)
        usage = sum(values) if values and all(map(_count, values)) else None
        return cls(case, correct, elapsed_ms, usage, len(values) - 1 if values else None)


@dataclass(frozen=True)
class Evidence:
    """Current host record. Independence comes from the reviewer lineage check, never the model."""
    suite: Suite
    route_key: str
    actual_model: str
    judged_at: int
    expires_at: int
    independent: bool
    trials: tuple[Trial, ...]


@dataclass(frozen=True)
class Score:
    eligible: bool
    reason: str | None
    total: int
    correct: int | None = None
    elapsed_ms: int | None = None
    usage: int | None = None
    redos: int | None = None

    @property
    def accuracy(self):
        return self.correct / self.total if self.correct is not None else None


def _known(value):
    return isinstance(value, str) and value == value.strip() and value.lower() not in ("", "unknown")


def _count(value):
    return type(value) is int and value >= 0


def _valid_suite(s):
    return (isinstance(s, Suite) and all(map(_known, (s.stage, s.revision, s.conditions, s.version, s.unit)))
            and all(isinstance(ids, tuple) and all(map(_known, ids)) and len(ids) == len(set(ids))
                    for ids in (s.cases, s.required))
            and bool(s.cases) and set(s.required).issubset(s.cases))


def score(suite, route_key, model, proof, now):
    """Assess just this route generation. Duration is summed case latency, not parallel wall time."""
    if not _valid_suite(suite):
        return Score(False, "invalid-suite", 0)
    total = len(suite.cases)
    if not isinstance(proof, Evidence):
        return Score(False, "unmeasured", total)
    if proof.suite != suite:
        return Score(False, "suite", total)
    if not _known(route_key) or not _known(model) or (proof.route_key, proof.actual_model) != (route_key, model):
        return Score(False, "route", total)
    if proof.independent is not True:
        return Score(False, "independence", total)
    if not all(map(_count, (proof.judged_at, now, proof.expires_at))) or not proof.judged_at <= now < proof.expires_at:
        return Score(False, "time", total)
    rows = proof.trials
    if (not isinstance(rows, tuple) or len(rows) != total
            or any(not isinstance(r, Trial) or not _known(r.case) for r in rows)
            or {r.case for r in rows} != set(suite.cases)):
        return Score(False, "coverage", total)
    if any(type(r.correct) is not bool or not all(map(_count, (r.elapsed_ms, r.usage, r.redos))) for r in rows):
        return Score(False, "measurement", total)
    failed = any(r.case in suite.required and not r.correct for r in rows)
    return Score(not failed, "required" if failed else None, total, sum(r.correct for r in rows),
                 sum(r.elapsed_ms for r in rows), sum(r.usage for r in rows), sum(r.redos for r in rows))
