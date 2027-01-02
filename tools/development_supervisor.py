"""Supply GUI jobs from host-approved routes. No worker input or executable configuration."""
from collections import Counter
from dataclasses import dataclass, replace
import hashlib
import json
import re
from typing import TYPE_CHECKING

import development as dev
from supervisor_plan import ci_route, plan

if TYPE_CHECKING:
    from gui_relay import Peer, Transfer

FORBIDDEN_STEPS = frozenset({"release", "monitor", "merge", "deploy"})
MANDATE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,47}$")


@dataclass(frozen=True)
class RouteGrant:
    """Host-approved route entry bound to a Peer and placement evidence."""
    peer: "Peer"
    route: object
    proof: object
    needs: tuple = ()
    approved_until: int = 0
    suite: object = None
    min_correct: int = 1
    independent: bool | None = None


@dataclass(frozen=True)
class Mandate:
    """Human-approved, scope-limited standing delegation for roadmap-to-permit conversion."""
    id: str
    features: frozenset[str]
    targets: frozenset[str]
    steps: frozenset[str]
    workers: frozenset[str]
    routes: tuple[RouteGrant, ...]
    question: str
    expires: int
    max_operations: int
    revoked: bool = False
    is_revoked: object = None
    contributors: tuple | None = None
    evidence: tuple = ()
    review_plan: object = None
    required_by_route: dict | None = None


StandingDelegation = Mandate


def _not_revoked(fn):
    try:
        return fn() is False
    except Exception:
        return False


def _string_whitelist(value):
    return isinstance(value, (frozenset, set, tuple)) and bool(value) and all(dev.text(x) for x in value)


def _mandate_active(m, now):
    if not isinstance(m, Mandate):
        return False
    if not (isinstance(m.id, str) and MANDATE_ID_RE.fullmatch(m.id)):
        return False
    if not all(_string_whitelist(v) for v in (m.features, m.targets, m.steps, m.workers)):
        return False
    if set(m.steps) & FORBIDDEN_STEPS:
        return False
    if not (isinstance(m.routes, tuple) and m.routes):
        return False
    if not dev.text(m.question):
        return False
    if not (dev.whole(m.expires) and now < m.expires):
        return False
    if not (type(m.max_operations) is int and m.max_operations > 0):
        return False
    if not (type(m.revoked) is bool and not m.revoked):
        return False
    if m.is_revoked is not None and not (callable(m.is_revoked) and _not_revoked(m.is_revoked)):
        return False
    return True


def _valid_mandates(mandates, now):
    counts = Counter(
        m.id for m in mandates
        if isinstance(m, Mandate) and isinstance(m.id, str) and MANDATE_ID_RE.fullmatch(m.id)
    )
    return [m for m in mandates if _mandate_active(m, now) and counts.get(m.id) == 1]


def mandate_covers(control, mandates, mandate, request, run, step, operations, now):
    """Whether this mandate still covers its operation. The booking and every later step ask the same.

    operations holds every operation in the ledger, including this one. Other mandates do not count."""
    active = {item.id: item for item in _valid_mandates(mandates, now)}
    if active.get(mandate.id) is not mandate:
        return False
    try:
        live_map = dev.read(control)["live"]
        live = live_map[request]
        # A handwritten grant for the step always takes precedence.
        if (live["snapshot"]["run"] != run or not isinstance(live["grants"], dict) or live["grants"].get(step)):
            return False
    except Exception:
        return False
    written = [grant.get("operation") for item in live_map.values()
               if isinstance(item, dict) and isinstance(item.get("grants"), dict)
               for grant in item["grants"].values() if isinstance(grant, dict)]
    prefix = f"mandate:{mandate.id}:"
    used = {op for op in (*operations, *written) if dev.text(op) and op.startswith(prefix)}
    return len(used) <= mandate.max_operations


def _completed(permit, complete):
    """The host may add evidence and a review plan to a mandated permit, or end it earlier. Nothing else."""
    result = complete(permit)
    dev.require(isinstance(result, Permit) and dev.whole(result.deadline) and result.deadline <= permit.deadline
                and replace(result, deadline=permit.deadline, evidence=permit.evidence,
                            review_plan=permit.review_plan) == permit, "changed mandated permit")
    return result


def _ensure_mandate_tables(db):
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS gui_mandate_grants(
            scope TEXT NOT NULL,
            request TEXT NOT NULL,
            step TEXT NOT NULL,
            run TEXT NOT NULL,
            grant_json TEXT NOT NULL,
            PRIMARY KEY(scope, request, step, run)
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS gui_mandate_done(
            scope TEXT NOT NULL,
            request TEXT NOT NULL,
            run TEXT NOT NULL,
            PRIMARY KEY(scope, request, run)
        )
        """
    )


@dataclass(frozen=True)
class Incident:
    repository: str
    number: int
    base: str
    head: str
    workflow: str
    job: int


@dataclass(frozen=True)
class RunIncident:
    """A failed workflow attempt without a job. Never interpret a run ID as a job ID."""
    repository: str
    number: int
    base: str
    head: str
    workflow: str
    run: int
    attempt: int


@dataclass(frozen=True)
class Handoff:
    """Host approval and attestation of unused work for this exact assignment."""
    operation: str
    former: "Peer"
    successor: "Peer"
    transfer: "Transfer"
    expires: int


@dataclass(frozen=True)
class Permit:
    """Host-only authorization for one operation. Never rebind a Candidate to another task.

    routes pairs a bound gui_relay.Peer with a placement.Candidate for that exact task.
    Keep the catalog outside the worktree. The host still verifies current authority.
    """
    request: str
    run: str
    step: str
    question: str
    deadline: int
    routes: tuple
    remaining: str | None = None
    previous: str | None = None
    evidence: tuple = ()
    contributors: tuple | None = None
    review_plan: object = None
    required_by_route: dict | None = None
    incident: Incident | RunIncident | None = None
    handoff: Handoff | None = None


def _offer(data, key, step, grant, permit, now, *, allow_handoffs):
    from gui_relay import Brief
    live, order = data["live"][key], data["orders"][key]
    snap = live["snapshot"]
    dev.require(dev.whole(snap.get("origin_ms")) and snap["origin_ms"] <= now and not live.get("invalid_reason")
                and live["enabled"] and now < live["expires"] and dev.whole(permit.deadline) and now < permit.deadline,
                "no active receipt clock or authority")
    remaining = permit.remaining if permit.remaining is not None else step
    dev.require((key, snap["run"], step, grant["question"], grant.get("remaining", step), grant.get("previous"))
                == (permit.request, permit.run, permit.step, permit.question, remaining, permit.previous),
                "changed permission")
    dev.require(permit.routes, "no authorized route")
    task = permit.routes[0][1].task
    dev.require(task.operation == grant["operation"] and task.target == dev.target(order, live)
                and task.suite.stage == dev.stage(step) and step not in ("release", "monitor"),
                "wrong operation, stage or target")
    handoff = permit.handoff
    if handoff is not None:
        from gui_relay import Peer, Transfer
        dev.require(allow_handoffs and isinstance(handoff, Handoff) and isinstance(handoff.transfer, Transfer)
                    and isinstance(handoff.former, Peer) and isinstance(handoff.successor, Peer)
                    and all(dev.whole(peer.epoch) and peer.epoch for peer in (handoff.former, handoff.successor))
                    and handoff.operation == task.operation and handoff.former.actor != handoff.successor.actor
                    and dev.whole(handoff.expires) and now < handoff.expires
                    and dev.whole(handoff.transfer.generation) and handoff.transfer.generation > 0
                    and handoff.transfer.remaining == remaining, "wrong handoff")
    if step in dev.INDEPENDENT:
        dev.require(permit.contributors, "unknown contributors")
    incident = permit.incident
    if incident is not None:
        dev.require(step == "scope" and isinstance(incident, (Incident, RunIncident))
                    and task.target == incident.head, "CI can only request investigation of this head")
        signal = ci_route(incident.repository, incident.number, incident.base, incident.head)
        dev.require(signal["action"] == "investigate", "missing or changed failure")
        if isinstance(incident, RunIncident):
            actual = signal.get("runs", {}).get(incident.workflow)
            expected = {"id": incident.run, "attempt": incident.attempt}
            dev.require(isinstance(actual, dict) and actual == expected
                        and all(type(v) is int and v > 0 for v in (*expected.values(), *actual.values()))
                        and incident.workflow not in signal["jobs"], "missing or changed run failure")
        else:
            actual = signal["jobs"].get(incident.workflow)
            dev.require(type(incident.job) is int and incident.job > 0
                        and type(actual) is int and actual == incident.job
                        and incident.workflow not in signal.get("runs", {}), "missing or changed failure")
    candidates = []
    for peer, candidate in permit.routes:
        dev.require(candidate.task == task and dev.whole(peer.epoch), "mixed tasks or invalid connection")
        if handoff is not None and peer != handoff.successor:
            continue
        actual = data["_peers"].get(peer.actor)
        if (actual and peer.actor in grant["workers"] and actual["epoch"] == peer.epoch
                and actual["channel"] == "gui" and actual["expires"] > now
                and candidate.approved_until > now
                and candidate.route.key() == actual["route"]):
            candidates.append(candidate)
    dev.require(candidates, "no current approved route")
    brief = Brief(key, order["reference"], remaining, permit.run, permit.question,
                  min(permit.deadline, live["expires"]), permit.evidence, permit.previous)
    offer = dict(task=task, brief=brief, candidates=candidates, contributors=permit.contributors,
                 review_plan=permit.review_plan, required_by_route=permit.required_by_route)
    if handoff is not None:
        offer["switch"] = handoff.transfer
    return offer


def materialize_permits(host, mandates, *, permits=None):
    """Match roadmap-ready tasks against active human-approved Mandates.

    Projects fully received open tasks to done and stores generated grants in SQLite
    without ever modifying the control JSON file. Returns (generated_permits, mandated_ops).
    Fails closed on any ambiguity, revocation, expiration, forbidden step, cap exhaustion,
    or lineage violation.
    """
    if not mandates:
        return {}, {}
    from placement import Candidate, Task, _identity

    permits = permits or {}
    data = dev.snapshot(host)
    now = host.clock()
    active = _valid_mandates(mandates, now)
    raw = dev.read(host.development_path())
    jobs = data.get("_jobs", ())
    pending_done = []
    pending_candidates = []
    done_keys = set()

    raw_tasks = raw.get("board", {}).get("tasks")
    if isinstance(raw_tasks, list):
        for raw_task in raw_tasks:
            if not isinstance(raw_task, dict) or raw_task.get("state") != "open":
                continue
            key = raw_task.get("id")
            if key not in data["orders"] or key not in data["live"]:
                continue
            live = data["live"][key]
            snap = live.get("snapshot")
            if not isinstance(snap, dict) or not dev.text(snap.get("run")):
                continue
            has_active_job = any(
                j.get("phase") in dev.ACTIVE
                and j.get("brief", {}).get("request") == key
                and j.get("brief", {}).get("scope") == snap["run"]
                for j in jobs
            )
            if has_active_job:
                continue
            try:
                result, dirty = dev.inspect(raw_task, data["orders"][key], live, now)
            except dev.INVALID:
                continue
            steps = result.get("steps", {})
            if (not dirty and not result.get("questions") and steps
                    and all(info.get("state") == "received" for info in steps.values())):
                done_keys.add(key)
                pending_done.append((key, snap["run"]))

    if done_keys and isinstance(data["board"].get("tasks"), list):
        board = dict(
            data["board"],
            tasks=[
                dict(t, state="done")
                if isinstance(t, dict) and t.get("id") in done_keys and t.get("state") == "open"
                else t
                for t in data["board"]["tasks"]
            ],
        )
    else:
        board = data["board"]
    generated = {}
    mandated_ops = {}

    if active:
        # Collect previously used operation IDs per mandate for restart-safe cap enforcement.
        used_ops = {m.id: set() for m in active}
        all_ops = [job.get("operation") for job in jobs]
        all_ops.extend(grant.get("operation") for _, _, grant in dev.granted(data))
        for op in all_ops:
            if not dev.text(op):
                continue
            for m in active:
                if op.startswith(f"mandate:{m.id}:"):
                    used_ops[m.id].add(op)

        clean_board, _ = dev.isolate(board)
        selected = dev.select(clean_board, clean_board["workers"])
        ready_keys = {entry["id"] for entry in selected["ready"]}
        task_map = {
            t["id"]: t for t in clean_board.get("tasks", [])
            if isinstance(t, dict) and t.get("id") in ready_keys
        }
        tenant, contract, project = host.ids

        for key in sorted(task_map, key=lambda k: dev.rank(task_map[k])):
            task = task_map[key]
            feature = task.get("feature")
            if not dev.text(feature) or key not in data["orders"] or key not in data["live"]:
                continue
            order, live = data["orders"][key], data["live"][key]
            try:
                result, dirty = dev.inspect(task, order, live, now)
            except dev.INVALID:
                continue
            target_sha = dev.target(order, live)
            snap = live["snapshot"]
            raw_live = raw.get("live", {}).get(key)
            if not isinstance(raw_live, dict) or not isinstance(raw_live.get("grants"), dict):
                continue

            for step, info in result.get("steps", {}).items():
                if info.get("state") not in ("unstarted", "rework"):
                    continue
                action = info.get("action")
                if not (action == "candidate" or (step in dev.INDEPENDENT and action == "separate_review")):
                    continue
                if step in FORBIDDEN_STEPS:
                    continue
                if dirty and step not in ("red", "build"):
                    continue

                matches = [
                    m for m in active
                    if feature in m.features and target_sha in m.targets and step in m.steps
                ]
                if len(matches) != 1:
                    continue
                m = matches[0]

                round_index = sum(
                    1 for a in snap["attempts"]
                    if (a["plan"], a["run"], a["step"]) == (snap["plan"], snap["run"], step)
                    and a.get("received") is not None
                )
                digest = hashlib.sha256(json.dumps(
                    [m.id, key, snap["run"], step, target_sha, round_index],
                    separators=(",", ":"),
                ).encode("utf-8")).hexdigest()[:16]
                operation = f"mandate:{m.id}:{key}:{step}:{digest}"

                if operation in permits:
                    continue
                # Human-explicit control JSON grant always takes precedence.
                raw_existing = raw_live["grants"].get(step)
                if raw_existing:
                    continue
                existing = live["grants"].get(step)
                has_active_step = any(
                    j.get("phase") in dev.ACTIVE
                    and j.get("brief", {}).get("request") == key
                    and j.get("brief", {}).get("scope") == snap["run"]
                    and j.get("process_step") == step
                    for j in jobs
                )
                if existing and (not isinstance(existing, dict) or existing.get("operation") != operation):
                    if has_active_step:
                        continue

                known_ops = used_ops[m.id]
                if operation not in known_ops:
                    if len(known_ops) >= m.max_operations:
                        continue
                elif len(known_ops) > m.max_operations:
                    continue

                is_indep = step in dev.INDEPENDENT
                authors = None
                if is_indep:
                    if not isinstance(m.contributors, tuple) or not m.contributors:
                        continue
                    if any(_identity(pair) is None for pair in m.contributors):
                        continue
                    try:
                        recorded = dev.contributors(data, key, target_sha)
                    except dev.INVALID:
                        continue
                    authors = set(recorded) | set(m.contributors)

                stage_name = dev.stage(step)
                purpose = "review" if stage_name == "review" else "work"
                owners = set(task.get("owners", ()))
                route_pairs = []
                workers = []
                for rg in m.routes:
                    if not isinstance(rg, RouteGrant):
                        continue
                    actor = rg.peer.actor
                    if actor not in m.workers or actor not in owners:
                        continue
                    if not (dev.whole(rg.approved_until) and rg.approved_until > now):
                        continue
                    if rg.suite is None or rg.suite.stage != stage_name:
                        continue
                    actual = data["_peers"].get(actor)
                    if not (actual and actual["epoch"] == rg.peer.epoch
                            and actual["channel"] == "gui" and actual["expires"] > now
                            and actual["route"] == rg.route.key()):
                        continue
                    if is_indep and not (rg.independent is True
                                         and dev.independent(actor, actual["family"], authors)):
                        continue
                    try:
                        task_obj = Task(tenant, contract, project, operation, target_sha,
                                        purpose, rg.suite, rg.min_correct)
                        cand = Candidate(task_obj, rg.route, rg.proof, rg.needs,
                                         rg.approved_until, rg.independent)
                    except dev.INVALID:
                        continue
                    route_pairs.append((rg.peer, cand))
                    if actor not in workers:
                        workers.append(actor)

                if not route_pairs:
                    continue

                grant = {
                    "operation": operation,
                    "question": m.question,
                    "workers": workers,
                }
                pending_candidates.append((operation, m, key, snap["run"], step, grant))

                used_ops[m.id].add(operation)
                permit = Permit(
                    key, snap["run"], step, m.question,
                    min(m.expires, live["expires"]), tuple(route_pairs),
                    evidence=m.evidence,
                    contributors=tuple(sorted(authors)) if is_indep else m.contributors,
                    review_plan=m.review_plan,
                    required_by_route=m.required_by_route,
                )
                generated[operation] = permit
                mandated_ops[operation] = m

    from runtime import transaction
    with transaction(host.path) as db:
        has_done_table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gui_mandate_done'"
        ).fetchone()
        if pending_done or pending_candidates or has_done_table:
            has_grants_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gui_mandate_grants'"
            ).fetchone()
            live_jobs = [job for _, job in dev.assignments(host, db)]
            damaged = {j["brief"]["request"] for j in live_jobs if not dev.text(j["brief"].get("scope"))}
            live_active_pairs = {
                (j.get("brief", {}).get("request"), j.get("brief", {}).get("scope"))
                for j in live_jobs if j["phase"] in dev.ACTIVE and j["brief"]["request"] not in damaged
            }
            live_active_steps = {
                (j.get("brief", {}).get("request"), j.get("brief", {}).get("scope"), j.get("process_step"))
                for j in live_jobs if j["phase"] in dev.ACTIVE and j["brief"]["request"] not in damaged
            }
            existing_done_rows = (
                db.execute(
                    "SELECT request, run FROM gui_mandate_done WHERE scope=?",
                    (host.scope,),
                ).fetchall()
                if has_done_table else ()
            )
            observed_times = []

            def transaction_clock():
                value = host.clock()
                observed_times.append(value)
                return value

            done_to_delete = []
            if existing_done_rows or pending_done:
                projected = dev.current(host, db, clock=transaction_clock)
                proj_live_map = projected.get("live", {})
                proj_order_map = projected.get("orders", {})
                proj_task_map = {
                    t.get("id"): t for t in projected.get("board", {}).get("tasks", ())
                    if isinstance(t, dict)
                }
                for req, run in existing_done_rows:
                    proj_live = proj_live_map.get(req)
                    proj_snap = proj_live.get("snapshot") if isinstance(proj_live, dict) else None
                    current_run = proj_snap.get("run") if isinstance(proj_snap, dict) else None
                    # Only prune rows for the currently loaded run; preserve historical runs.
                    if current_run != run:
                        continue
                    proj_task = proj_task_map.get(req)
                    proj_order = proj_order_map.get(req)
                    if not dev._is_mandate_done(proj_task, proj_order, proj_live, live_jobs, now):
                        done_to_delete.append((req, run))
                done_to_write = [
                    (k, r) for k, r in pending_done
                    if k not in damaged and (k, r) not in live_active_pairs
                    and isinstance(proj_live_map.get(k), dict)
                    and isinstance(proj_live_map[k].get("snapshot"), dict)
                    and proj_live_map[k]["snapshot"].get("run") == r
                    and dev._is_mandate_done(proj_task_map.get(k), proj_order_map.get(k),
                                             proj_live_map[k], live_jobs, now)
                ]
            else:
                done_to_write = []

            grants_to_write = []
            if pending_candidates:
                live_grant_rows = (
                    db.execute(
                        "SELECT request, step, run, grant_json FROM gui_mandate_grants WHERE scope=?",
                        (host.scope,),
                    ).fetchall()
                    if has_grants_table else ()
                )
                live_grants_map = {}
                live_all_ops = [j.get("operation") for j in live_jobs]
                for req, step, run, grant_json in live_grant_rows:
                    try:
                        parsed_grant = json.loads(grant_json)
                    except ValueError:
                        continue
                    live_grants_map[(req, step, run)] = parsed_grant
                    if isinstance(parsed_grant, dict):
                        live_all_ops.append(parsed_grant.get("operation"))
                raw_live_map = {}
                fresh_raw = dev.read(host.development_path())
                if isinstance(fresh_raw, dict) and isinstance(fresh_raw.get("live"), dict):
                    raw_live_map = fresh_raw["live"]
                for raw_live_item in raw_live_map.values():
                    if isinstance(raw_live_item, dict) and isinstance(raw_live_item.get("grants"), dict):
                        for raw_grant in raw_live_item["grants"].values():
                            if isinstance(raw_grant, dict):
                                live_all_ops.append(raw_grant.get("operation"))

                live_used_ops = {m.id: set() for m in active}
                for op in live_all_ops:
                    if not dev.text(op):
                        continue
                    for m in active:
                        if op.startswith(f"mandate:{m.id}:"):
                            live_used_ops[m.id].add(op)

                # Re-read the authoritative collection after taking the write lock.
                # A selected mandate is valid only if that same object is still present.
                selected_mandates = {m.id: m for m in mandated_ops.values()}
                def selected_entries():
                    return [m for m in mandates if isinstance(m, Mandate)
                            and isinstance(m.id, str) and m.id in selected_mandates]

                candidates = selected_entries()
                rechecked = _valid_mandates(candidates, transaction_clock())
                # A callback may block while another mandate is removed or replaced.
                # Check identity and uniqueness again without repeating callbacks.
                current = selected_entries()
                counts = Counter(m.id for m in current)
                unchanged = {m.id for m in current if selected_mandates[m.id] is m}
                checked_at = transaction_clock()
                # A deadline reached before a callback stays expired if the clock rolls back.
                deadline_at = max(observed_times)
                valid_ids = {
                    m.id for m in rechecked
                    if selected_mandates[m.id] is m
                    and m.id in unchanged and counts[m.id] == 1
                    and m.expires > checked_at
                    and now <= checked_at
                }

                for op, m, key, run, step, grant in pending_candidates:
                    fresh_live = raw_live_map.get(key)
                    fresh_snap = fresh_live.get("snapshot") if isinstance(fresh_live, dict) else None
                    fresh_grants = fresh_live.get("grants") if isinstance(fresh_live, dict) else None
                    fresh_expires = fresh_live.get("expires") if isinstance(fresh_live, dict) else None
                    fresh_deadline = (
                        min(generated[op].deadline, fresh_expires)
                        if dev.whole(fresh_expires) else None
                    )
                    valid_routes = tuple(
                        (peer, cand) for peer, cand in generated[op].routes
                        if dev.whole(cand.approved_until) and deadline_at < cand.approved_until
                    )
                    if (
                        key in damaged or m.id not in valid_ids
                        or fresh_deadline is None
                        or not deadline_at < fresh_deadline
                        or not valid_routes
                        or not isinstance(fresh_live, dict)
                        or fresh_live.get("enabled") is not True
                        or bool(fresh_live.get("invalid_reason"))
                        or not isinstance(fresh_snap, dict)
                        or fresh_snap.get("run") != run
                        or not isinstance(fresh_grants, dict)
                        or fresh_grants.get(step)
                    ):
                        generated.pop(op, None)
                        mandated_ops.pop(op, None)
                        continue
                    if fresh_deadline < generated[op].deadline or len(valid_routes) != len(generated[op].routes):
                        generated[op] = replace(generated[op], deadline=fresh_deadline, routes=valid_routes)
                        grant = {**grant, "workers": list(dict.fromkeys(peer.actor for peer, _ in valid_routes))}
                    existing_live = live_grants_map.get((key, step, run))
                    if (key, run, step) in live_active_steps and existing_live != grant:
                        generated.pop(op, None)
                        mandated_ops.pop(op, None)
                        continue
                    known_live = live_used_ops[m.id]
                    if (op not in known_live and len(known_live) >= m.max_operations) or (
                        op in known_live and len(known_live) > m.max_operations
                    ):
                        generated.pop(op, None)
                        mandated_ops.pop(op, None)
                        continue
                    known_live.add(op)
                    if existing_live != grant:
                        grants_to_write.append(
                            (key, step, run, json.dumps(grant, sort_keys=True, separators=(",", ":")))
                        )
                        live_grants_map[(key, step, run)] = grant

            if done_to_delete:
                db.executemany(
                    "DELETE FROM gui_mandate_done WHERE scope=? AND request=? AND run=?",
                    [(host.scope, req, run) for req, run in done_to_delete],
                )
            if done_to_write or grants_to_write:
                _ensure_mandate_tables(db)
                if done_to_write:
                    db.executemany(
                        "INSERT OR IGNORE INTO gui_mandate_done(scope, request, run) VALUES(?, ?, ?)",
                        [(host.scope, key, run) for key, run in done_to_write],
                    )
                if grants_to_write:
                    db.executemany(
                        "INSERT INTO gui_mandate_grants(scope, request, step, run, grant_json) "
                        "VALUES(?, ?, ?, ?, ?) "
                        "ON CONFLICT(scope, request, step, run) DO UPDATE SET grant_json=excluded.grant_json",
                        [(host.scope, key, step, run, grant_json) for key, step, run, grant_json in grants_to_write],
                    )
    return generated, mandated_ops


def offers(host, permits, *, allow_handoffs=False, mandates=(), _mandated_ops=None):
    """Join grants with the separate host catalog. Leave readiness and placement to dispatch."""
    merged = permits
    mandated_ops = dict(_mandated_ops) if _mandated_ops else {}
    if mandates:
        auto_permits, auto_mandates = materialize_permits(host, mandates, permits=permits)
        merged = {**auto_permits, **permits}
        mandated_ops = {
            **{k: v for k, v in auto_mandates.items() if k not in permits},
            **mandated_ops,
        }
    data, now = dev.snapshot(host), host.clock()
    granted_rows = list(dev.granted(data))
    used_ops_by_mandate = {}
    raw_live_map = {}
    if mandated_ops:
        try:
            raw_control = dev.read(host.development_path())
            if isinstance(raw_control, dict) and isinstance(raw_control.get("live"), dict):
                raw_live_map = raw_control["live"]
        except dev.INVALID:
            raw_live_map = None
        all_ops = [job.get("operation") for job in data.get("_jobs", ())]
        all_ops.extend(grant.get("operation") for _, _, grant in granted_rows)
        for m in mandated_ops.values():
            if m.id not in used_ops_by_mandate:
                prefix = f"mandate:{m.id}:"
                used_ops_by_mandate[m.id] = {
                    op for op in all_ops if dev.text(op) and op.startswith(prefix)
                }
    result = {}
    for key, step, grant in granted_rows:
        operation = grant.get("operation")
        if not dev.text(operation) or operation not in merged:
            continue
        if operation in result:
            result[operation] = "ambiguous operation"
            continue
        if operation in mandated_ops:
            m = mandated_ops[operation]
            if len(used_ops_by_mandate.get(m.id, ())) > m.max_operations:
                result[operation] = "mandate operation limit exceeded"
                continue
            raw_live = raw_live_map.get(key) if isinstance(raw_live_map, dict) else None
            if (raw_live_map is None or not isinstance(raw_live, dict)
                    or not isinstance(raw_live.get("grants"), dict)
                    or raw_live["grants"].get(step)):
                result[operation] = "explicit grant supersedes mandate"
                continue
        try:
            result[operation] = _offer(data, key, step, grant, merged[operation], now,
                                       allow_handoffs=allow_handoffs)
        except dev.INVALID:
            result[operation] = "reconcile host permission"
    return result


def serve(host, source, permits, stop, *, interval, mandates=(), complete=None):
    """Run on the trusted host. The catalog maps operation IDs to immutable Permits.

    Reopen the same ledger with a booking-time check, preserving the host verifier.
    Sessions, confirmation and receipt stay with the original host. A transfer
    needs a host-attested Handoff even if the former route is disconnected.
    complete(permit) returns a mandated permit with what this operation still needs, see _completed.
    """
    from gui_relay import Supervisor
    issued = {}
    mandated_ops = {}
    supply_used_ops = {}

    def supply():
        nonlocal mandated_ops, supply_used_ops
        auto_permits, auto_mandates = materialize_permits(host, mandates, permits=permits)
        if complete is not None:
            auto_permits = {op: _completed(permit, complete) for op, permit in auto_permits.items()}
        issued.clear()
        issued.update(auto_permits)
        issued.update(permits)
        mandated_ops = auto_mandates
        next_used = {}
        if mandated_ops:
            snap_data = dev.snapshot(host)
            all_ops = [j.get("operation") for j in snap_data.get("_jobs", ())]
            all_ops.extend(g.get("operation") for _, _, g in dev.granted(snap_data))
            all_ops.extend(auto_permits)
            for m in mandated_ops.values():
                if m.id not in next_used:
                    prefix = f"mandate:{m.id}:"
                    next_used[m.id] = {
                        item_op for item_op in all_ops
                        if dev.text(item_op) and item_op.startswith(prefix)
                    }
        supply_used_ops = next_used
        return offers(host, issued, allow_handoffs=True, _mandated_ops=mandated_ops)

    def verify(job):
        # A connection or authorization can change between plan selection and booking.
        op = job["operation"]
        permit = issued.get(op)
        if permit is None or job["process_step"] != permit.step or not host.verify(job):
            return False
        if op in permits:
            if permits.get(op) is not permit:
                return False
        else:
            m = mandated_ops.get(op)
            if m is None:
                return False
            if not mandate_covers(host.development_path(), mandates, m, permit.request, permit.run, permit.step,
                                  {*supply_used_ops.get(m.id, ()), op}, host.clock()):
                return False
        handoff = permit.handoff
        actor_epoch = job["actor"], job["epoch"]
        if handoff is None:
            if job["generation"] != 1:
                return False
        else:
            if handoff.operation != op or host.clock() >= handoff.expires:
                return False
            previous = handoff.transfer.generation
            # schedule() already locked and matched the latest unstarted generation.
            # The former assignment may be absent from the current route catalog.
            if job["generation"] == previous:
                return actor_epoch == (handoff.former.actor, handoff.former.epoch) and "run" not in job
            if (job["generation"] != previous + 1 or host.clock() >= job["expires"]
                    or actor_epoch != (handoff.successor.actor, handoff.successor.epoch)):
                return False
        return any((peer.actor, peer.epoch, candidate.route.key()) == (*actor_epoch, job["route"])
                   for peer, candidate in permit.routes)

    scheduler = Supervisor(host.ledger, *host.ids, verify=verify, clock=host.clock)
    dev.require(scheduler.development_path() == host.development_path(), "changed host control")
    for result in dev.serve(scheduler, source, supply, stop, interval=interval):
        # A new projection after bookings. Roadmap proposals can never populate permits.
        try:
            from runtime import transaction
            control = dev.read(host.development_path())
            with transaction(host.path) as db:
                board = dev.mandate_done_overlay(host, db, control)
            free = [actor for actor in control["free"] if actor not in result.get("assigned", {})]
            projection = plan(board, free)
        except dev.INVALID:
            projection = {"outcome": "unavailable"}
        yield dict(result, roadmap=projection)
