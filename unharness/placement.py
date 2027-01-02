"""Offline supervisor: compare verified stage results and reserve quota. Does not grant or dispatch."""
from dataclasses import astuple, dataclass
from fractions import Fraction
import json

from allowance import Window, count, inspect, tag
from benchmarks import Evidence, Suite, score
from continuation import Route
from runtime import transaction


@dataclass(frozen=True)
class Task:
    tenant: str
    contract: str
    project: str
    operation: str   # stable across terminals, parent/child delegation and delivery retries
    target: str
    purpose: str     # work, review, emergency, benchmark
    suite: Suite     # pinned benchmark tasks, NOT the target branch
    min_correct: int # supplied quality floor, not inferred from depletion

    def key(self):
        fields = (self.tenant, self.contract, self.project, self.operation)
        if not all(map(tag, (*fields, self.target))) or self.purpose not in (
                "work", "review", "emergency", "benchmark"):
            raise ValueError("unbound task")
        if not count(self.min_correct) or self.min_correct > len(self.suite.cases):
            raise ValueError("invalid quality floor")
        return json.dumps(fields)


@dataclass(frozen=True)
class Need:
    window: Window
    amount: int      # requested allocation in this window's own unit, not the benchmark usage
    upcoming: int = 0  # additional forecast before reset; affects ranking only


@dataclass(frozen=True)
class Candidate:
    task: Task
    route: Route
    proof: Evidence | None
    needs: tuple[Need, ...]
    approved_until: int  # host-verified for this task, permissions, data, resources and billing
    independent: bool | None = None  # complete lineage and blind review from the host


@dataclass(frozen=True)
class ReviewPlan:
    """Host snapshot for this change. Identities are canonical (actor, model family) pairs."""
    task: Task
    candidates: tuple[Candidate, ...]
    identities: dict[str, tuple[str, str]]  # by observed Route.key(), including implementers
    contributors: tuple[tuple[str, str], ...] | None  # all earlier authors and children, None if unknown
    required_by_route: dict[str, tuple[Need, ...]] | None = None


def _evaluate(db, task, option, now, pinned, pending_work=None):
    key = option.route.key()
    grade = score(task.suite, key, option.route.model, option.proof, now)
    if option.task != task or not count(option.approved_until) or option.approved_until <= now:
        return "permission", None
    review = task.purpose == "review" or (task.suite.stage == "review" and task.purpose != "benchmark")
    if review and option.independent is not True:
        return "reviewer", None
    # A pin permits pre-authorized work without a current score, never a known failed requirement.
    if task.purpose != "benchmark":
        if not grade.eligible and (not pinned or grade.reason in ("required", "invalid-suite")):
            return "benchmark-" + grade.reason, None
        if grade.eligible and grade.correct < task.min_correct:
            return "quality", None
    if not option.needs or len({n.window for n in option.needs}) != len(option.needs):
        return "scope", None
    pressure = Fraction(0)
    warning = False
    unknown = False
    for n in option.needs:
        w = n.window
        if ((w.tenant, w.contract) != (task.tenant, task.contract) or
                not count(n.amount) or not n.amount or not count(n.upcoming)):
            return "scope", None
        try:
            room = inspect(db, w, now, task.purpose)
        except ValueError:
            return "scope", None
        if room.unmatched and not room.refused:
            return "carried-unit", None
        if room.blocked:
            return ("provider" if room.state == "fresh" else room.state), None
        pending = pending_work.get(w, 0) if pending_work else 0
        if room.binding_limit is not None and room.binding_limit < n.amount + pending:
            return "allocation", None
        ratio = room.pace(n.amount + n.upcoming + pending)
        if ratio is None or ratio > 1:
            warning = True
        if ratio is None:
            unknown = True
        else:
            pressure = max(pressure, ratio)
    # Same task set and accounting unit. Never trade a higher verified score for a larger window.
    rank = () if pinned else (-grade.correct, warning, unknown, grade.redos, pressure,
                              grade.elapsed_ms, grade.usage, key)
    return None, (rank, warning)


def scopes_match(needs, required):
    """Compare against a trusted, independent manifest. Forecast is advisory."""
    def amounts(items):
        if not isinstance(items, tuple) or not items:
            return None
        found = {}
        for n in items:
            if not isinstance(n, Need) or not isinstance(n.window, Window) or not count(n.amount) or not n.amount:
                return None
            try:
                key = n.window.key()
            except ValueError:
                return None
            if key in found:
                return None
            found[key] = n.amount
        return found

    expected = amounts(required)
    return expected is not None and amounts(needs) == expected


def _identity(pair):
    if (isinstance(pair, tuple) and len(pair) == 2 and
            all(tag(x) and x.casefold() not in ("unavailable", "n/a", "null", "undefined", "不明")
                for x in pair)):
        return tuple(x.casefold() for x in pair)
    return None


def _review_options(db, worker, plan, now):
    """Look ahead within the reservation transaction. Do not grant, reserve or run the review."""
    task, review = worker.task, plan.task
    if (task.purpose != "work" or task.suite.stage != "implementation" or
            review.purpose != "review" or review.suite.stage != "review" or
            (task.tenant, task.contract, task.project, task.target) !=
            (review.tenant, review.contract, review.project, review.target) or
            task.key() == review.key()):
        raise ValueError("unrelated review plan")
    if db.execute("SELECT 1 FROM placements WHERE op=?", (review.key(),)).fetchone():
        return {"reason": "existing-review"}
    if not isinstance(plan.contributors, tuple):
        return {"reason": "unknown-lineage"}
    writers = [_identity(pair) for pair in (*plan.contributors, plan.identities.get(worker.route.key()))]
    if None in writers:
        return {"reason": "unknown-lineage"}
    pending = {n.window: n.amount for n in worker.needs}
    eligible, rejected = {}, {}
    for reviewer in plan.candidates:
        key = reviewer.route.key()
        if key in eligible or key in rejected:
            raise ValueError("conflicting review route")
        who = _identity(plan.identities.get(key))
        if not who or any(who[0] == actor or who[1] == family for actor, family in writers):
            rejected[key] = "reviewer" if who else "unknown-lineage"
        elif plan.required_by_route is not None and not scopes_match(
                reviewer.needs, plan.required_by_route.get(key)):
            rejected[key] = "scope-mismatch"
        else:
            reason, data = _evaluate(db, review, reviewer, now, False, pending)
            if reason:
                rejected[key] = reason
            else:
                eligible[key] = data[0]
    if not eligible:
        return {"reason": "no-review-route", "rejected": rejected}
    return {"preview": min(eligible, key=eligible.get), "rejected": rejected}


def place(ledger, task, candidates, now, *, reserve=False, pin=None, required_by_route=None,
          review_plan=None):
    """The host provides the approved candidates for this task. Not exposed to models.

    Pass the independently resolved required_by_route for proposals from adapters.
    None retains the original path where the host itself constructed every Need.
    Replays return receipts only. A reservation conveys no right to execute.
    Optional review_plan excludes assignments that would leave no eligible reviewer.
    Pass a zero-argument callable for now (preferred when lock contention is possible) to sample
    a non-negative integer in the ledger's time unit after acquiring the write lock; it must
    return quickly without re-locking this ledger. Expiry during commit wait is not rechecked.
    """
    with transaction(ledger.path) as db:
        at = now() if callable(now) else now
        return place_in(db, task, candidates, at, reserve=reserve, pin=pin,
                        required_by_route=required_by_route, review_plan=review_plan)


def place_in(db, task, candidates, now, *, reserve=False, pin=None, required_by_route=None,
             review_plan=None):
    """Host transaction shared with the durable notification, including on reassignment."""
    if not count(now) or type(reserve) is not bool:
        raise ValueError("invalid placement request")
    op = task.key()
    binding = json.dumps(astuple(task))
    old = db.execute("SELECT * FROM placements WHERE op=?", (op,)).fetchone()
    if old:
        if old["binding"] != binding:
            return dict(state="conflict")
        pending = db.execute("SELECT 1 FROM portions WHERE op=? AND settled IS NULL", (op,)).fetchone()
        return dict(state="existing", route=old["route"],
                    receipt="unconfirmed" if pending else "settled")
    if task.purpose == "benchmark" and pin is None:
        return dict(state="waiting", reason="isolated-target")
    options = {}
    rejected = {}
    reviews = {}
    for item in candidates:
        key = item.route.key()
        if pin is not None and key != pin:
            continue
        if key in options or key in rejected:
            raise ValueError("conflicting route")
        if required_by_route is not None and not scopes_match(item.needs, required_by_route.get(key)):
            rejected[key] = "scope-mismatch"
            continue
        reason, data = _evaluate(db, task, item, now, pin is not None)
        if not reason and review_plan is not None:
            reviews[key] = _review_options(db, item, review_plan, now)
            reason = reviews[key].get("reason")
        if reason:
            rejected[key] = reason
        else:
            options[key] = (item, *data)
    retest = sorted(k for k, why in rejected.items()
                    if why in {"benchmark-route", "benchmark-time", "benchmark-suite",
                               "benchmark-unmeasured", "benchmark-coverage", "benchmark-measurement"})
    extra = {"reviews": reviews} if review_plan is not None else {}
    if not options:
        return dict(state="waiting", reasons=rejected, retest=retest, **extra)
    key = min(options, key=lambda name: options[name][1])
    chosen, _, warning = options[key]
    if reserve:
        db.execute("INSERT INTO placements VALUES(?,?,?,?)", (op, binding, key, now))
        db.executemany("INSERT INTO portions(k,op,purpose,estimate) VALUES(?,?,?,?)",
                       [(n.window.key(), op, task.purpose, n.amount) for n in chosen.needs])
    return dict(state="reserved" if reserve else "preview", route=key, warning=warning,
                reasons=rejected, retest=retest, **extra)
