"""Host-only development dispatch. Agents can suggest operation IDs, never supply the board."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time

from design_views import ROOT, read, require
from next_work import isolate, rank, select, start_blockers, validate
from process_plan import compile_plan, identifiers, text
from work_scope import inspect_worktree
from snapshot import OutputOverlap, git_options

from process_review import reconcile, receipt_matches, scope
from process_route import revision, route

INDEPENDENT = {"judge", "audit", "observe"}
BUILD_RECOVERY = ("commit the implementation, register operation and head in build_output, "
                  "then retry confirmation")
ACTIVE = {"prepared", "offered", "acknowledged", "started", "submitted", "confirmed"}
UNAVAILABLE = "cannot verify worktree or rule out overlap with control file"
INVALID = (KeyError, TypeError, ValueError, OSError, AttributeError, RecursionError)


def whole(value):
    return type(value) is int and value >= 0


def words(value):
    return value is None or isinstance(value, str)


# Types from the connection steps. "?" may be missing, "*" is any key, a tuple may also be empty.
ATTEMPT = {**dict.fromkeys(("plan", "run", "step", "id"), text), "start": whole,
           **dict.fromkeys(("delivered?", "received?"), lambda v: v is None or whole(v)),
           **dict.fromkeys(("target?", "delivered_version?", "received_version?"), words), "cause?": text,
           "input_attempts?": {"*": text}, "recipients?": [text], "receipts?": [{"recipient": text, "received": whole}]}
LIVE = {"enabled": lambda v: type(v) is bool, "expires": whole, "returns?": {"*": words},
        "snapshot": {"plan": text, "run": text, "target": text, "as_of": whole, "attempts": [ATTEMPT],
                     "covered": [text], "proposed?": [text], "holds?": {"*": text}, "inquiries?": {"*": {}},
                     "suggestions?": {"*": text}},
        "grants": {"*": ({"operation": text, "question": text, "workers": [text], "remaining?": words,
                          "previous?": words},)},
        "build_output?": ({"operation": text, "head": text},),
        "reserved?": {"operation": text, "worker": text, "generation": whole}}


def check_types(value, kind, name):
    """Name the first item of a wrong type. Whether its content fits is decided later."""
    if isinstance(kind, tuple):
        if value is None or value == {}:
            return
        kind, = kind
    if callable(kind):
        return require(kind(value), "invalid " + name)
    require(isinstance(value, type(kind)), "invalid " + name)
    if isinstance(kind, list):
        kind, value = {"*": kind[0]}, dict(enumerate(value))
    for key, inner in kind.items():
        field = key.removesuffix("?")
        for k in value if key == "*" else (field,):
            if k in value or field == key:
                check_types(value.get(k), inner, f"{name}.{k}")


def stage(step):
    if step in INDEPENDENT:
        return "review"
    if step == "build":
        return "implementation"
    if step in ("scope", "spec"):
        return "research"
    return step


def _ext_kwargs(*, policy_path=None, catalog=None, design_dir=None):
    kw = {}
    if policy_path is not None:
        kw["policy_path"] = policy_path
    if catalog is not None:
        kw["catalog"] = catalog
    if design_dir is not None:
        kw["design_dir"] = design_dir
    return kw


def _compile(config, catalog=None, design_dir=None):
    if catalog is None and design_dir is None:
        return compile_plan(config)
    if catalog is None:
        return compile_plan(config, design_dir=design_dir)
    if isinstance(catalog, dict):
        return (compile_plan(config, catalog=catalog) if design_dir is None
                else compile_plan(config, catalog=catalog, design_dir=design_dir))
    catalog_path = Path(catalog)
    resolved_dir = catalog_path.parent if design_dir is None else design_dir
    loaded = read(catalog_path)
    return compile_plan(config, catalog=loaded, design_dir=resolved_dir)


def _route(plan, snap, *, strict_reset=False, catalog=None):
    if catalog is None:
        return route(plan, snap, strict_reset=strict_reset)
    return route(plan, snap, strict_reset=strict_reset, catalog=catalog)


def binding(task, order, plan, *, policy_path=None):
    """A version change invalidates the receipts even if the visible task name is unchanged."""
    fixed = {k: v for k, v in task.items() if k not in ("state", "priority")}
    fixed["owners"] = sorted(task["owners"])  # Their order decides nothing.
    selected = order.get("policy_path") if policy_path is None else policy_path
    path = ROOT / "HARNESS-POLICY.md" if selected is None else Path(selected)
    policy = sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    return "process:" + revision([fixed, order, revision(plan), policy])


def identity(task, order, *, policy_path=None, catalog=None, design_dir=None):
    plan = _compile(order["config"], catalog, design_dir)
    return dict(plan=revision(plan), run=binding(task, order, plan, **_ext_kwargs(policy_path=policy_path)),
                steps=list(plan["steps"]))


def target(order, live):
    return live.get("accepted_head", order["head"])


def inspect(task, order, live, now, *, finishing=None, policy_path=None, catalog=None, design_dir=None):
    if live.get("invalid_reason"):
        raise LineageHold(live["invalid_reason"])
    plan = _compile(order["config"], catalog, design_dir)
    snap = live["snapshot"]
    require("origin_ms" not in snap or whole(snap["origin_ms"]), "invalid run clock")
    require(live["enabled"] is True and type(live["expires"]) is int and now < live["expires"],
            "stopped or expired")
    require(text(order["run"]) and order["reference"] in task["sources"]
            and snap["run"] == binding(task, order, plan, **_ext_kwargs(policy_path=policy_path))
            and snap["target"] == order["target"],
            "reconcile original instruction, target, policy or run")
    for row in snap["attempts"]:
        require((row["plan"], row["run"]) == (snap["plan"], snap["run"]), "old attempt")
        if ("accepted_at" in live and row["step"] != "build" and row["start"] >= live["accepted_at"]
                and "build" in scope(plan, row["step"])):
            # A checkpoint moves the build target, but only a received build moves the version to check.
            require(row.get("target") == live["received_head"], "stale downstream receipt")
        if row.get("delivered") is not None:
            require(text(row.get("delivered_version")), "unverified delivery")
    head = target(order, live)
    output = live.get("build_output", {})
    require(isinstance(output, dict), "invalid build output")
    if finishing is not None and output and output["operation"] == finishing:
        require("origin_ms" in snap, "GUI receipt clock required for build output")
        head = output["head"]
    outside, dirty = inspect_worktree(order["root"], order["base"], head, order["paths"])
    require(not outside, "build: preserve and separate out-of-scope edits " + repr(outside))
    if "resume_from" in live:
        resume = live["resume_from"]
        grant = live["grants"]["build"]
        require(grant.get("previous") == resume["operation"]
                and grant.get("remaining") == resume["stop"]["remaining"]
                and grant["operation"] == resume.get("successor", grant["operation"]), "missing build handoff")
        changed, _ = inspect_worktree(order["root"], resume["target"], head, order["paths"],
                                      require_ancestor=True)
        require(not changed and not dirty, "unverified build checkpoint")
    if head != target(order, live):
        changed, _ = inspect_worktree(order["root"], target(order, live), head, order["paths"],
                                      require_ancestor=True)
        require(not changed and not dirty, "unverified build output")
    result = _route(plan, snap, strict_reset=True, catalog=catalog)
    # A received return invalidates *completed* descendants, not pending deliveries.
    # Keep their history, but reopen them once all fresh inputs have arrived.
    for step, state in result["steps"].items():
        if state["state"] != "stale_or_early" or state["questions"] or step in snap.get("holds", {}):
            continue
        resets = [r["at_s"] for r in result["returns"] if r["to"] in scope(plan, step)]
        old = [reconcile(r, snap["as_of"]) for r in snap["attempts"] if r["step"] == step]
        if resets and old and all(receipt_matches(r) and r.get("received") is not None
                                  and r["start"] <= max(resets) for r in old):
            state.update(state="rework", action="candidate")
    return result, dirty


def options(task, order, live, now, *, reserved_step=None, blocked=(), policy_path=None, catalog=None, design_dir=None):
    result, dirty = inspect(task, order, live, now,
                            **_ext_kwargs(policy_path=policy_path, catalog=catalog, design_dir=design_dir))
    available = {}
    for step, state in result["steps"].items():
        if reserved_step is not None and step != reserved_step:
            continue
        if state["state"] not in ("unstarted", "rework"):
            continue
        if state["action"] != "candidate" and not (
                step in INDEPENDENT and state["action"] == "separate_review"):
            continue
        # Neither a deploy nor a live monitoring operation can be inferred from a plan.
        if step in ("release", "monitor"):
            state["action"] = "separate_authority"
            continue
        if dirty and step not in ("red", "build"):
            state["action"] = "reconcile_worktree"
            continue
        grant = live["grants"].get(step)
        if not grant:
            state["action"] = "missing_grant"
            continue
        identifiers(grant["workers"], "granted workers")
        require(text(grant["operation"]) and text(grant["question"]), "incomplete grant")
        if grant["operation"] in blocked:
            state["action"] = blocked[grant["operation"]]
            continue
        for worker in task["owners"]:
            if worker in grant["workers"] and worker not in available:
                available[worker] = dict(task=task["id"], step=step, target=target(order, live),
                    operation=grant["operation"], stage=stage(step), question=grant["question"],
                    reference=order["reference"],
                    scope=result["run"], remaining=grant.get("remaining", step),
                    previous=grant.get("previous"), expires=live["expires"])
    return available, result


def available_routes(data, key, available, now, offers, source):
    busy = [job for job in data.get("_jobs", ()) if job["phase"] in ACTIVE]
    allowed = {}
    history = repo = None
    held = {}
    if "_jobs" in data and any(item["step"] not in INDEPENDENT for item in available.values()):
        try:
            repo = check_clone(data, key)
        except LineageHold as exc:
            held["work"] = str(exc)
    for actor, item in available.items():
        op = item["operation"]
        if item["step"] not in INDEPENDENT and "work" in held:
            continue
        if any(job["actor"] == actor and job["operation"] != op for job in busy):
            continue
        peer = data.get("_peers", {}).get(actor)
        if peer and peer["channel"] != "gui" and (not offers or op not in offers):
            # Later start checks see the sealed handoff, not the original offers.
            if not any(job["operation"] == op and job["actor"] == actor and job["auxiliary"] for job in busy):
                continue
        offer = (offers or {}).get(op)
        if offer is not None:
            switch = offer.get("switch")
            auxiliary = offer.get("auxiliary")
            holder = next((job for job in busy if job["operation"] == op), None)
            if holder and switch is None and holder["actor"] != actor:
                continue
            if holder and switch and peer and (holder["actor"], holder["epoch"]) == (actor, peer["epoch"]):
                continue
            if (not peer or peer["expires"] <= now or actor == source
                    or not any(c.route.key() == peer["route"] for c in offer["candidates"])):
                continue
            if auxiliary is None:
                if peer["channel"] != "gui":
                    continue
            elif (not switch or peer["channel"] != "cli" or auxiliary.actor != actor
                  or auxiliary.operation != op or auxiliary.target != item["target"]
                  or auxiliary.authority != item["scope"] or auxiliary.expires <= now):
                continue
        if item["step"] in INDEPENDENT:
            if history is None:
                if "review" in held:
                    continue
                try:
                    history = contributors(data, key, item["target"])
                except LineageHold as exc:
                    held["review"] = str(exc)
                    continue
            authors = history.copy()
            if offer is not None:
                authors.update(offer["contributors"])
            if not independent(actor, peer["family"] if peer else "", authors):
                held["review"] = "no independent reviewer available"
                continue
        allowed[actor] = item
    if held and not allowed:
        raise LineageHold(", ".join(held.values()))
    return allowed, repo


def correct(data, assigned):
    chosen = {worker: item["operation"] for worker, item in assigned.items()}
    return {worker: chosen.get(worker) for worker, proposed in data.get("proposals", {}).items()
            if proposed != chosen.get(worker)}


def choose(data, now, *, offers=None, source=None, policy_path=None, catalog=None, design_dir=None):
    """Filter only affected assignments, then reuse the normal priority/ownership matcher.

    A string in place of an offer is the reason why dispatch cannot send that operation.
    """
    board, free = data["board"], data["free"]
    blocked = {op: offer for op, offer in (offers or {}).items() if isinstance(offer, str)}
    initial = select(board, free)
    tasks = validate(board)
    choices, held, returns, clones = {}, dict(data.get("_faults", {})), {}, {}
    for item in initial["ready"]:
        key = item["id"]
        try:
            require(key not in data.get("_unavailable", ()), UNAVAILABLE)
            require(key in data["live"], "missing live")
            available, result = options(tasks[key], data["orders"][key], data["live"][key], now,
                                        blocked=blocked,
                                        **_ext_kwargs(policy_path=policy_path, catalog=catalog,
                                                      design_dir=design_dir))
            available, repo = available_routes(data, key, available, now, offers, source)
            if repo and any(a in free and item["step"] not in INDEPENDENT for a, item in available.items()):
                clones.setdefault(repo, []).append(key)
            choices[key] = available
            if result["returns"]:
                returns[key] = result["returns"]
            if not available:
                held[key] = {s: r["action"] for s, r in result["steps"].items() if r["state"] != "received"}
        except INVALID as exc:
            held[key] = str(exc)
    for keys in clones.values():
        winner = min(keys, key=lambda k: (tasks[k]["priority"], k))
        for key in keys:
            if key != winner:
                choices[key] = {a: item for a, item in choices[key].items() if item["step"] in INDEPENDENT}
                if not choices[key]:
                    held[key] = "dedicated clone reserved for " + winner
    eligible = [dict(t, owners=list(choices.get(k, {}))) for k, t in tasks.items()]
    ranked = select(dict(board, tasks=eligible), free)
    assigned = {worker: choices[key][worker] for worker, key in ranked["assigned"].items()}
    return dict(assigned=assigned, corrected=correct(data, assigned), held=held, returns=returns,
                excluded=initial["excluded"], outcome=initial["outcome"] if not tasks else ranked["outcome"])


def control_path(path):
    require(path.is_absolute() and path.is_file() and not path.is_symlink(), "private host file required")
    path = path.resolve(strict=True)
    require(ROOT not in path.parents, "control must be outside the checkout")
    return path


def check_roots(data, path):
    unavailable = []
    for key, order in data["orders"].items():
        try:
            root = Path(order["root"]).resolve()
            if root == path or root in path.parents:
                raise OutputOverlap("control inside worktree")
            git_options(root, path)
        except OutputOverlap:
            raise
        except (*INVALID, subprocess.SubprocessError):
            unavailable.append(key)
    return unavailable


def check_location(path):
    path = control_path(path)
    check_roots(read(path), path)
    return path


def elapsed(job, stamp, origin):
    """Order by cause. The ledger keeps the host clock even where it was set back during the run."""
    at = job.get("process_floor", 0)
    for name in ("started", "submitted", "received"):
        at = max(at, (job[name] - origin) // 1000, job.get("received_floor", 0) if name == "received" else 0)
        if name == stamp:
            return at
    raise ValueError("unknown stamp")


def receipt_floor(data, job):
    """A receipt is causally no earlier than anything this run has already started, submitted or received."""
    brief, snap = job["brief"], data["live"][job["brief"]["request"]]["snapshot"]
    known = [elapsed(j, k, snap["origin_ms"]) for j in data["_jobs"] for k in ("started", "submitted") if k in j
             and (j["brief"]["request"], j["brief"].get("scope")) == (brief["request"], brief["scope"])]
    return max(known + [r[k] for r in snap["attempts"] for k in ("start", "delivered", "received")
                        if r.get(k) is not None])


def _is_mandate_done(task, order, live, jobs, now, *, policy_path=None, catalog=None, design_dir=None):
    """Return True only when task is currently complete and unreturned per inspect() and jobs."""
    if not isinstance(task, dict) or not isinstance(order, dict) or not isinstance(live, dict):
        return False
    if live.get("invalid_reason"):
        return False
    snap = live.get("snapshot")
    if not isinstance(snap, dict) or not text(snap.get("run")):
        return False
    key = task.get("id")
    run = snap["run"]
    if any(
        isinstance(j, dict)
        and j.get("phase") in ACTIVE
        and isinstance(j.get("brief"), dict)
        and j["brief"].get("request") == key
        and j["brief"].get("scope") == run
        for j in jobs
    ):
        return False
    try:
        info, dirty = inspect(task, order, live, now,
                              **_ext_kwargs(policy_path=policy_path, catalog=catalog, design_dir=design_dir))
    except INVALID:
        return False
    steps = info.get("steps")
    return (
        not dirty
        and not info.get("questions")
        and isinstance(steps, dict)
        and bool(steps)
        and all(isinstance(step_info, dict) and step_info.get("state") == "received"
                for step_info in steps.values())
    )


def mandate_done_overlay(host, db, control, *, policy_path=None, catalog=None, design_dir=None):
    """Return a copy of control['board'] with SQLite-confirmed mandate done states overlaid."""
    board = control.get("board")
    if not isinstance(board, dict):
        return board
    has_table = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gui_mandate_done'"
    ).fetchone()
    if not has_table:
        return board
    rows = db.execute(
        "SELECT request, run FROM gui_mandate_done WHERE scope=?", (host.scope,)
    ).fetchall()
    done_pairs = {(req, run) for req, run in rows}
    tasks = board.get("tasks")
    if not done_pairs or not isinstance(tasks, list):
        return board
    projected = current(host, db, **_ext_kwargs(policy_path=policy_path, catalog=catalog, design_dir=design_dir))
    control_live = control.get("live", {})
    projected_live = projected.get("live", {})
    projected_tasks = {
        t.get("id"): t for t in projected.get("board", {}).get("tasks", ())
        if isinstance(t, dict)
    }
    new_tasks = []
    changed = False
    for task in tasks:
        if isinstance(task, dict) and task.get("state") == "open":
            key = task.get("id")
            ctrl_live = control_live.get(key) if isinstance(control_live, dict) else None
            ctrl_snap = ctrl_live.get("snapshot") if isinstance(ctrl_live, dict) else None
            ctrl_run = ctrl_snap.get("run") if isinstance(ctrl_snap, dict) else None
            proj_task = projected_tasks.get(key)
            proj_live = projected_live.get(key)
            if (text(ctrl_run)
                    and isinstance(proj_task, dict) and proj_task.get("state") == "done"
                    and isinstance(proj_live, dict)
                    and not proj_live.get("invalid_reason")
                    and isinstance(proj_live.get("snapshot"), dict)
                    and proj_live["snapshot"].get("run") == ctrl_run
                    and (key, ctrl_run) in done_pairs):
                task = dict(task, state="done")
                changed = True
        new_tasks.append(task)
    return dict(board, tasks=new_tasks) if changed else board


def assignments(host, db):
    rows = db.execute("SELECT operation,generation,data FROM gui_jobs WHERE scope=? ORDER BY rowid", (host.scope,))
    for operation, generation, raw in rows:
        # A missing phase can hide an occupied worker. Identify the row without trusting its payload.
        label = f"assignment {operation} generation {generation}"
        try:
            job = json.loads(raw)
        except (ValueError, TypeError, RecursionError) as exc:
            raise ValueError(f"{label}: invalid JSON") from exc
        require(isinstance(job, dict), f"{label}: invalid assignment")
        brief = job.get("brief")
        require(isinstance(brief, dict), f"{label}: invalid brief")
        require(text(brief.get("request")), f"{label}: invalid brief.request")
        phase = job.get("phase")
        require(text(phase) and phase in ACTIVE | {"received", "stopped", "expired", "transferred"},
                f"{label}: invalid phase")
        yield label, job


def current(host, db, *, policy_path=None, catalog=None, design_dir=None, clock=None, project_done=True):
    """Project host-confirmed GUI receipts without letting workers advance their own steps."""
    path = host.development_path()
    require(control_path(path) == path, "changed control path")
    data = read(path)
    existing = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('gui_mandate_grants', 'gui_mandate_done')"
    )}
    mandate_grants = (
        db.execute("SELECT request, step, run, grant_json FROM gui_mandate_grants WHERE scope=?",
                   (host.scope,)).fetchall()
        if "gui_mandate_grants" in existing else ()
    )
    data["_peers"] = {row["actor"]: dict(row) for row in db.execute(
        "SELECT actor,family,route,expires,channel,epoch FROM gui_peers WHERE scope=?", (host.scope,))}
    require(isinstance(data["live"], dict) and isinstance(data["orders"], dict), "invalid live or orders")
    data["board"], data["_faults"] = isolate(data["board"])
    malformed = set()
    for key, step, run, grant_json in mandate_grants:
        live = data["live"].get(key)
        if (isinstance(live, dict) and isinstance(live.get("grants"), dict)
                and isinstance(live.get("snapshot"), dict) and live["snapshot"].get("run") == run
                and not live["grants"].get(step)):
            try:
                live["grants"][step] = json.loads(grant_json)
            except ValueError as exc:
                malformed.add(key)
                data["live"][key] = dict(live, invalid_reason=str(exc))
    for key, live in data["live"].items():
        if isinstance(live, dict):
            live.pop("accepted_head", None)  # Derived only from host-received GUI builds.
            live.pop("received_head", None)
            live.pop("accepted_at", None)
            live.pop("resume_from", None)
            live.pop("output_base", None)
            if key not in malformed:
                live.pop("invalid_reason", None)
        if key in malformed:
            continue
        try:
            check_types(live, LIVE, "live")
        except ValueError as exc:  # Hold this request only, before anything below reads it.
            malformed.add(key)
            data["live"][key] = dict(live if isinstance(live, dict) else {}, invalid_reason=str(exc))
    for key in data["_faults"].keys() & data["live"].keys():
        data["live"][key].setdefault("invalid_reason", data["_faults"][key])
    data["_origins"] = [(sha, json.loads(writers)) for sha, writers in db.execute(
        "SELECT sha,writers FROM gui_origins WHERE scope=? ORDER BY rowid", (host.scope,))]
    # A returned build can be received again under a different operation with the same Git head.
    data["_accepted_builds"] = {}
    data["_jobs"] = []
    for label, job in assignments(host, db):
        brief = job["brief"]
        data["_jobs"].append(job)
        live = data["live"].get(brief["request"])
        if not text(brief.get("scope")):
            # Keep the seat occupied, but never attach this record to a guessed run.
            if live is not None:
                live.setdefault("invalid_reason", f"{label}: invalid brief.scope")
                malformed.add(brief["request"])
            continue
        if live is None or brief["request"] in malformed:
            continue
        snap = live["snapshot"]
        if snap.get("run") != brief["scope"]:
            continue
        origin = snap.get("origin_ms")
        if "process_origin" in job and (type(origin) is not int or origin != job["process_origin"]):
            # Every start fixes the origin of its run, whatever became of that operation.
            live.setdefault("invalid_reason", f'{job["operation"]}: invalid run clock, restore origin_ms '
                                              f'{job["process_origin"]}')
        stopped = (job["phase"] == "stopped" and job.get("process_step") == "build"
                   and "withdrawn" not in job)  # A released build leaves no remainder.
        if ("origin_ms" not in snap
                or not stopped and (job["phase"] != "received" or "process_step" not in job)):
            continue
        try:
            require(type(origin) is int and 0 <= origin <= job["started"], "invalid run clock")
            if stopped:
                require(job["target"] == target(data["orders"][brief["request"]], live),
                        "disconnected build checkpoint")
                data["_accepted_builds"].pop(brief["request"], None)
                live["resume_from"] = job
                live["output_base"] = job.get("output_base", job["target"])
                live["accepted_head"] = job["stop"]["checkpoint"]
                continue  # A stopped build never supplies a completion receipt.
            attempt = dict(step=job["process_step"], plan=snap["plan"], run=snap["run"],
                           id=job["operation"], target=job["target"], delivered_version=job["submission"],
                           received_version=job["submission"])
            for name, stamp in (("start", "started"), ("delivered", "submitted"), ("received", "received")):
                attempt[name] = elapsed(job, stamp, origin)
            cause = live.get("returns", {}).get(job["operation"])
            if job["decision"] == "fail" or cause is not None:
                require(text(cause), "unclassified return")
                attempt["cause"] = cause
            snap["attempts"].append(attempt)
            if cause is not None and live.get("resume_from", {}).get("successor") == job["operation"]:
                # The remainder was used up. Keep the origin of the saved commits for the next build.
                del live["resume_from"]
            if job["process_step"] == "build" and "output_head" in job and cause is None:
                require(job["target"] == target(data["orders"][brief["request"]], live),
                        "disconnected build history")
                live.pop("resume_from", None)
                live.pop("output_base", None)
                if live.get("received_head", data["orders"][brief["request"]]["head"]) != job["output_head"]:
                    live["accepted_at"] = attempt["received"]
                data["_accepted_builds"][brief["request"]] = (job["operation"], job["generation"])
                live["accepted_head"] = live["received_head"] = job["output_head"]
            snap["as_of"] = max(snap["as_of"], attempt["received"])
        except INVALID as exc:
            # Never credit an incomplete or unclassified receipt.
            live.setdefault("invalid_reason", f'{job["operation"]}: {exc}')
    for job in data["_jobs"]:
        live = data["live"].get(job["brief"]["request"])
        if live is None or live.get("invalid_reason") or live["snapshot"]["run"] != job["brief"]["scope"]:
            continue
        try:
            for operation, cause in job.get("process_returns", {}).items():
                # A later cause would date the return before work that has already started from that receipt.
                require(live.get("returns", {}).get(operation) == cause, f"return of {operation} changed after "
                        "this start, restore it and return a later step")
        except INVALID as exc:
            live["invalid_reason"] = f'{job["operation"]}: {exc}'
    if project_done and "gui_mandate_done" in existing:
        done_pairs = {(req, run) for req, run in db.execute(
            "SELECT request, run FROM gui_mandate_done WHERE scope=?", (host.scope,)
        )}
        tasks = data["board"].get("tasks")
        if done_pairs and isinstance(tasks, list):
            now = host.clock() if clock is None else clock()
            for task in tasks:
                if not isinstance(task, dict) or task.get("state") != "open":
                    continue
                key = task.get("id")
                live = data["live"].get(key)
                order = data["orders"].get(key)
                if (key not in malformed and isinstance(live, dict)
                        and not live.get("invalid_reason") and isinstance(live.get("snapshot"), dict)
                        and (key, live["snapshot"].get("run")) in done_pairs
                        and _is_mandate_done(task, order, live, data["_jobs"], now,
                                             **_ext_kwargs(policy_path=policy_path, catalog=catalog,
                                                           design_dir=design_dir))):
                    task["state"] = "done"
    return data


def snapshot(host, *, policy_path=None, catalog=None, design_dir=None, save=True):
    """A display must not write: it gets the new observations beside the revision of what is saved."""
    from runtime import transaction
    with transaction(host.path) as db:
        data = current(host, db, **_ext_kwargs(policy_path=policy_path, catalog=catalog, design_dir=design_dir))
    saved_revision = None if save else revision(data)
    # Recheck newly linked worktrees and new orders outside the SQLite write lock.
    path = control_path(host.development_path())
    data["_unavailable"] = check_roots(data, path)
    # A stopped run is sealed. Watch the gap only until another writer starts in its clone.
    latest = {j["repository"]: j for j in data["_jobs"] if writing(j) and "repository" in j}
    now = host.clock()
    for job in data["_jobs"]:
        key = job["brief"]["request"]
        live = data["live"].get(key)
        enabled = (live is not None and not live.get("invalid_reason") and live["enabled"]
                   and now < live["expires"] and live["snapshot"]["run"] == job["brief"]["scope"])
        if not writing(job) or "baseline" not in job:
            continue
        stopped = job["phase"] == "stopped" and latest.get(job["repository"]) is job
        if not stopped and (enabled or job["phase"] not in ACTIVE):
            continue
        found = discover(job)
        if found is None:
            continue
        field = "after_stop" if stopped else "discovered"
        if stopped:
            extra = set(found).difference(job.get("discovered", ()))
            found = sorted(extra.union(job.get(field, ())))
        if found != job.get(field, [] if stopped else None):
            if not save:
                job[field] = found
                if not stopped or "discovered_authors" not in job:
                    job["discovered_authors"] = sorted(lineage(data["_jobs"], key))
                continue
            with transaction(host.path) as db:
                from gui_relay import _load, _save
                saved = _load(db, host.scope, job["operation"], job["generation"])
                require(saved == job, "changed execution")
                job[field] = found
                if not stopped or "discovered_authors" not in job:
                    job["discovered_authors"] = sorted(lineage(data["_jobs"], key))
                _save(db, host.scope, job)
    if not save:
        data["_saved"] = saved_revision
    return data


def request_problem(data, job, now):
    """Request-wide verdict, also valid before a worker has started."""
    key = job["brief"]["request"]
    live, tasks = data["live"].get(key), data["board"]["tasks"]
    found = [tasks is None or any(t["id"] == key for t in tasks), key in data["orders"], key in data["live"]]
    if not any(found):
        return "dead", "request removed"
    # A newer version closes the old one, whatever else is wrong. No other input may come before this.
    snap = live.get("snapshot") if live else None
    if (isinstance(snap, dict) and text(snap.get("run")) and text(job["brief"].get("scope"))
            and snap["run"] != job["brief"]["scope"]):
        return "dead", "superseded by a newer order"
    if not all(found):
        return "held", "restore the request in board, orders and live, or remove it from all of them"
    if live.get("invalid_reason"):
        return "held", f'restore the request: {live["invalid_reason"]}'
    if not live["enabled"]:
        return "dead", "request disabled"
    if now >= live["expires"]:
        return "dead", "request expired"
    return None


def verdict(data, job, now, *, policy_path=None, catalog=None, design_dir=None):
    """What may happen to a started operation. Progress and release both rely on this alone.

    usable  it can go on, so its worker cannot be released
    held    the input is wrong or unknown: neither until it is put right, then it goes on
    dead    the result provably cannot count: record_stop releases the worker
    """
    problem = request_problem(data, job, now)
    if problem:
        return problem
    key, step, operation = job["brief"]["request"], job.get("process_step"), job["operation"]
    live = data["live"][key]
    snap = live.get("snapshot")
    try:
        order = data["orders"][key]
        plan = _compile(order["config"], catalog, design_dir)
        require(step is None or step in plan["steps"], f"unknown step {step} in the ledger")
        known = dict(identity(validate(data["board"])[key], order,
                              **_ext_kwargs(policy_path=policy_path, catalog=catalog, design_dir=design_dir)),
                     target=order["target"])
        for name in ("plan", "run", "target"):
            require(snap[name] == known[name], f"snapshot.{name} is not {known[name]}")
        places = [(k, s) for k, r in data["live"].items() if isinstance(r.get("grants"), dict)
                  for s, g in r["grants"].items() if isinstance(g, dict) and g.get("operation") == operation]
        if not any(k == key and step in (None, s) for k, s in places):
            return "dead", "grant removed or replaced"
        if target(order, live) != job["target"]:
            return "dead", "superseded by a newer build"
        returns = _route(plan, snap, strict_reset=True, catalog=catalog)["returns"]
        if step and "origin_ms" in snap:
            start, inputs = elapsed(job, "started", snap["origin_ms"]), scope(plan, step)
            if any(r["to"] in inputs and start <= r["at_s"] for r in returns):
                return "dead", "superseded by a return"
        # An origin is never withdrawn, so a reviewer declared after the start stays an author.
        if job["purpose"] == "review" and not independent(job["actor"], job["family"],
                                                          contributors(data, key, job["target"])):
            return "dead", "reviewer not independent"
    except LineageHold as exc:
        return "held", str(exc)
    except (*INVALID, subprocess.SubprocessError) as exc:
        return "held", f"restore the order, or finish switching its snapshot: {exc}"
    grant, brief = live["grants"][next(s for k, s in places if k == key and step in (None, s))], job["brief"]
    if len(places) > 1 or job["actor"] not in grant["workers"] or any(
            grant.get(k, v) != brief.get(k) for k, v in (("question", None), ("remaining", step), ("previous", None))):
        return "held", ("restore its only grant with the same worker, question, remaining and previous, "
                        "or remove the grant to release the worker")
    return "usable", "its result still counts"


def judge(host, *, policy_path=None, catalog=None, design_dir=None):
    """Judge the started operations outside the GUI transaction, since the authors of a review need Git."""
    from runtime import transaction
    ext = _ext_kwargs(policy_path=policy_path, catalog=catalog, design_dir=design_dir)
    with transaction(host.path) as db:
        projection_at = None

        def projection_clock():
            nonlocal projection_at
            projection_at = host.clock()
            return projection_at

        data = current(host, db, clock=projection_clock, **ext)
    # Reproduce the same completion display when comparing the underlying records.
    if projection_at is not None:
        data["_projection_at"] = projection_at
    now = host.clock()
    return data, {j["operation"]: verdict(data, j, now, **ext)
                  for j in data["_jobs"] if j["phase"] in ACTIVE and "started" in j}


def stopped_commits(host, operation, generation):
    """A stop must remain possible after revocation."""
    try:
        data = snapshot(host)
        for job in data["_jobs"]:
            if (job["operation"], job["generation"]) == (operation, generation) and "baseline" in job:
                found = discover(job)
                if found is not None:
                    return dict(discovered=found,
                                discovered_authors=sorted(lineage(data["_jobs"], job["brief"]["request"])))
    except (*INVALID, subprocess.SubprocessError, sqlite3.Error, EOFError):
        pass
    return {}


def commits(root, base, head, *, first_parent=False):
    require(all(re.fullmatch("[0-9a-f]{40}", sha) for sha in (base, head)), "invalid commit range")
    git, opts = git_options(root)
    try:
        flags = ["--first-parent"] if first_parent else []
        return set(subprocess.check_output([*git, "rev-list", *flags, head, "^" + base, "--"], **opts,
                                           timeout=30).decode("ascii").splitlines())
    except subprocess.SubprocessError as exc:
        raise ValueError("cannot verify ancestry") from exc


class LineageHold(ValueError):
    """Host decisions safe to return through the GUI boundary."""


def repository_id(root):
    git, opts = git_options(root)
    common = subprocess.check_output([*git, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                     **opts, timeout=30)
    directory = Path(os.fsdecode(common.removesuffix(b"\n"))).resolve(strict=True)
    local = Path(root).resolve(strict=True) / ".git"
    if not local.is_dir() or local != directory or local.resolve(strict=True) != directory:
        raise LineageHold("dedicated clone required: linked Git directory")
    objects = directory / "objects"
    keys = subprocess.check_output([*git, "config", "--name-only", "--list", "-z"], **opts, timeout=30)
    if (objects.resolve(strict=True) != objects
            or any(os.path.lexists(objects / "info" / name) for name in ("alternates", "http-alternates"))
            or any(k.upper() in ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR")
                   for k in os.environ)
            or any(key.startswith(b"core.alternate") for key in keys.lower().split(b"\0"))):
        raise LineageHold("dedicated clone required: alternate object store or configuration")
    return worktree_id(directory)


def worktree_id(root):
    info = Path(root).stat()
    require(info.st_ino, "worktree identity unavailable")
    return f"{info.st_dev}:{info.st_ino}"


def writing(job):
    return job["purpose"] == "work" and "started" in job


def check_clone(data, key, *, start=False):
    prior = [j for j in data.get("_jobs", ()) if "repository" in j
             and (writing(j) or j["phase"] in ACTIVE)]
    root = data["orders"][key]["root"]
    try:
        repo = repository_id(root)
        # Discovery must still see commits when a linked tree was added mid-job.
        git, opts = git_options(root)
        trees = subprocess.check_output([*git, "worktree", "list", "--porcelain", "-z"], **opts, timeout=30)
        if sum(field.startswith(b"worktree ") for field in trees.split(b"\0")) != 1:
            raise LineageHold("dedicated clone required: linked worktree registered")
        for job in prior:
            same = job["brief"]["request"] == key
            clone = Path(job["clone_root"])
            if (job["repository"] == repo) != same or (same and not (clone.exists() and clone.samefile(root))):
                raise LineageHold("dedicated clone required for this lineage")
        if not start:
            return repo
        refs = subprocess.check_output([*git, "rev-list", "--no-walk", "--all", "--reflog", "HEAD"],
                                       **opts, timeout=30)
        return dict(repository=repo, clone_root=str(Path(root).resolve()),
                    baseline=sorted(set(refs.decode("ascii").splitlines())))
    except subprocess.SubprocessError as exc:
        raise LineageHold("cannot verify dedicated clone") from exc


def discover(job):
    """Include detached commits, all branches, stash entries and superseded reflog tips."""
    try:
        root = job["clone_root"]
        if repository_id(root) != job["repository"]:
            return None
        git, opts = git_options(root)
        exclusions = "".join("^" + sha + "\n" for sha in job["baseline"])
        raw = subprocess.check_output([*git, "rev-list", "--all", "--reflog", "HEAD", "--stdin"],
                                      input=exclusions.encode("ascii"), timeout=30, **opts)
        return sorted(set(raw.decode().splitlines()).union(job.get("discovered", ())))
    except (*INVALID, subprocess.SubprocessError):
        return None


def participants(job):
    authors = {*map(tuple, job["writers"]), *map(tuple, job.get("declared", ())),
               *map(tuple, job.get("stop", {}).get("contributors", ()))}
    if writing(job):
        authors.add((job["actor"], job["family"]))
    return authors


def independent(actor, family, authors):
    """Compare both sides in one form. The board, offers and ledger may spell the same name differently."""
    actor, family = actor.casefold(), family.casefold()
    return all(a.casefold() != actor and f.casefold() != family for a, f in authors)


def lineage(jobs, key):
    return {author for j in jobs if j["brief"]["request"] == key and "started" in j
            for author in participants(j)}


def contributors(data, key, head):
    """Only accepted outputs or supervisor declarations explain a reviewed change."""
    order = data["orders"][key]
    required = commits(order["root"], order["base"], head)
    history = required | {head}
    explained, declared, legacy = set(), set(), set()
    jobs = data.get("_jobs", ())
    authors = lineage(jobs, key)
    imported = {}
    for job in jobs:
        if job.get("phase") == "received" and job.get("merged_commits"):
            imported.setdefault(job["brief"]["request"], set()).update(job["merged_commits"])
    for sha, writers in data.get("_origins", ()):
        if sha in history:
            declared.add(sha)
            authors.update(map(tuple, writers))
    for job in jobs:
        if job["purpose"] == "review" and job["target"] in history:
            authors.update(participants(job))
        if not writing(job):
            continue
        if job.get("phase") == "received" and "output_authors" in job:
            produced = job["output_commits"]
            explained.update(produced)
            if not history.isdisjoint(produced):
                authors.update(map(tuple, job["output_authors"]))
        if "repository" not in job:
            output = job.get("stop", {}).get("checkpoint", job.get("output_head"))
            if output and output != job["target"]:
                try:
                    overlap = history.intersection(commits(order["root"], job["target"], output))
                except ValueError:
                    overlap = history.intersection({output})
                if overlap:
                    legacy.update(overlap)
                    authors.update(lineage(jobs, job["brief"]["request"]))
        overlap = history.intersection(job.get("discovered", ()))
        overlap.difference_update(imported.get(job["brief"]["request"], ()))
        # Late observations exclude possible authors but never certify an output.
        overlap.update(history.intersection(job.get("after_stop", ())))
        if overlap:
            authors.update(map(tuple, job["discovered_authors"]))
            authors.update(participants(job))
    missing = ((required - explained) | (legacy & required)) - declared
    if missing:
        raise LineageHold("unexplained commits in review range, ask supervisor to declare origin for "
                          + ", ".join(sorted(missing)))
    return authors


def granted(data):
    return [(key, step, grant) for key, live in data["live"].items()
            if isinstance(live, dict) and isinstance(live.get("grants"), dict)
            for step, grant in live["grants"].items() if isinstance(grant, dict)]


def prepare(host, operation, now, *, starting, offers=None, source=None, policy_path=None, catalog=None,
            design_dir=None, save=True):
    """Perform slow Git observations before the GUI transaction. Verify the input again inside."""
    ext = _ext_kwargs(policy_path=policy_path, catalog=catalog, design_dir=design_dir)
    data = snapshot(host, **ext, **({} if save else {"save": False}))
    saved_revision = data.pop("_saved", None)
    active = next((j for j in data["_jobs"] if j["operation"] == operation and j["phase"] in ACTIVE), None)
    if not starting and active and "started" in active:
        state, why = verdict(data, active, now, **ext)
        if state == "dead":
            why += ": confirm that the worker ended, then close it with record_stop"
        if state != "usable":
            raise LineageHold(why)
    board = data["board"]
    matches = [(key, step) for key, step, grant in granted(data) if grant.get("operation") == operation]
    require(len(matches) == 1, "missing or ambiguous operation")
    key, step = matches[0]
    require(key not in data["_unavailable"], UNAVAILABLE)
    observed = {}
    task = validate(board)[key]
    order, live = data["orders"][key], data["live"][key]
    if live.get("invalid_reason"):
        raise LineageHold(live["invalid_reason"])
    grant = live["grants"][step]
    identifiers(grant["workers"], "granted workers")
    authors = contributors(data, key, target(order, live)) if step in INDEPENDENT else set()
    if step not in INDEPENDENT:
        repository = check_clone(data, key)
    reserved = starting and task["state"] == "reserved"
    if starting and not reserved:
        # A booked step is already chosen among those of its request, which may not have been sendable.
        others = {g["operation"]: "another step was sent" for k, s, g in granted(data)
                  if active and k == key and s != step and text(g.get("operation"))}
        selected = choose(data, now, offers=(offers or {}) | others or None, source=source, **ext)["assigned"]
        actors = {actor for actor, job in selected.items()
                  if (job["task"], job["step"]) == (key, step)}
        require(actors, "redirect to current assignment")
        if offers is None:
            actors.update(a for a in task["owners"] if not start_blockers(board, key, a, data["free"]))
    else:
        # A priority change alone must not strand work already running.
        rows = [dict(row, state="open") if row["id"] == key and row["state"] == "reserved"
                else row for row in board["tasks"]]
        if reserved:
            ready, _ = options(task, order, live, now, reserved_step=step, **ext)
            worker = live["reserved"]["worker"]
            require(worker in ready and ready[worker]["step"] == step, "reservation no longer ready")
        else:
            try:
                result, dirty = inspect(task, order, live, now,
                                        finishing=operation if step == "build" else None, **ext)
            except ValueError as exc:
                if step == "build" and str(exc) in ("HEAD changed", "unverified build output",
                                                    "unverified build checkpoint"):
                    raise LineageHold(f"{exc}: {BUILD_RECOVERY}") from exc
                if step == "red" and str(exc) == "HEAD changed":
                    raise LineageHold("preserve red commit on a branch, restore input HEAD and apply "
                                      "the test changes without committing, then retry") from exc
                raise
            status = result["steps"][step]
            require(status["state"] in ("running", "awaiting_receipt", "unstarted", "rework")
                    and not status["questions"] and (not dirty or step in ("red", "build")),
                    "return to current checkpoint")
        actors = {a for a in task["owners"] if not start_blockers(dict(board, tasks=rows), key, a)}

    if step not in INDEPENDENT:
        if starting and active and active["phase"] == "acknowledged":
            clone = check_clone(data, key, start=True)
            outside, dirty = inspect_worktree(order["root"], order["base"], target(order, live), order["paths"])
            require(not outside, "changed worktree")
            if dirty and not any(writing(j) and j.get("repository") == clone["repository"]
                                 for j in data["_jobs"]):
                raise LineageHold("unattributed worktree edits")
        if (not starting and step == "build" and active and active["phase"] in ("submitted", "confirmed")
                and dirty):
            raise LineageHold(BUILD_RECOVERY)
        if not starting and active and active["phase"] == "confirmed" and "baseline" in active:
            found = discover(active)
            if found is None or not Path(active["clone_root"]).samefile(order["root"]):
                raise LineageHold("cannot verify dedicated clone")
            observed = dict(discovered=found, discovered_authors=sorted(lineage(data["_jobs"], key)))
            if step == "build":
                base = live.get("output_base", active["target"])
                output = commits(order["root"], base, active["output_head"])
                mainline = commits(order["root"], base, active["output_head"], first_parent=True)
                seen = set(found)
                for prior in data["_jobs"]:
                    if writing(prior) and prior["brief"]["request"] == key:
                        seen.update(set(prior.get("discovered", ())) - set(prior.get("merged_commits", ())))
                observed.update(output_commits=sorted(output & mainline & seen),
                                merged_commits=sorted(output - mainline),
                                output_authors=observed["discovered_authors"])
    data.pop("_unavailable")  # Derived outside the lock; compare all original inputs below.

    def verify(db, job, clock):
        brief = job["brief"]
        require(revision(current(host, db, **ext)) == (saved_revision or revision(data))
                and now <= clock() < live["expires"],
                "changed or expired assignment")
        try:
            current_id = identity(task, order, **ext)
        except OSError as exc:
            raise ValueError("changed or missing policy/catalog") from exc
        require(current_id["plan"] == live["snapshot"]["plan"]
                and current_id["run"] == live["snapshot"]["run"],
                "changed or expired assignment")
        if starting:
            require(data["_peers"][job["actor"]]["channel"] == job["channel"], "changed channel")
            require(not any(row["actor"] == job["actor"] and row["operation"] != operation
                            and row["phase"] in ACTIVE for row in data["_jobs"]),
                    "worker already assigned")
            # The remainder is the supervisor's wording: renaming it must not send the same check out twice.
            running = [row["operation"] for row in data["_jobs"] if step in INDEPENDENT
                       and row["operation"] != operation and row.get("process_step") == step
                       and row["phase"] in ACTIVE and "started" in row and row["target"] == job["target"]
                       and (row["brief"]["request"], row["brief"].get("scope")) == (key, brief["scope"])]
            require(not running, f"check already started by {', '.join(running)}")
        if task["state"] == "reserved" or "reserved" in live:
            claim = live["reserved"]
            require(type(claim["generation"]) is int and claim["generation"] == job["generation"]
                    and claim["operation"] == operation and claim["worker"] == job["actor"],
                    "mismatched reservation")
        require(brief["request"] == key and brief["remaining"] == grant.get("remaining", step)
                and brief.get("previous") == grant.get("previous")
                and job["target"] == target(order, live) and brief["scope"] == live["snapshot"]["run"]
                and brief["reference"] == order["reference"] and grant["question"] == brief["question"]
                and job["operation"] == operation and job["actor"] in actors.intersection(grant["workers"])
                and (job["purpose"] == "review") == (step in INDEPENDENT)
                and job["stage"] == stage(step), "job outside original instruction")
        if "process_step" in job:
            require(job["process_step"] == step, "changed step")
        if starting and step not in INDEPENDENT:
            require(job.setdefault("repository", repository) == repository, "changed dedicated clone")
            job.setdefault("clone_root", str(order["root"]))
        if starting and job["phase"] == "acknowledged":
            if step not in INDEPENDENT:
                # A status reader may hold an acknowledgement from before another caller started.
                require(active and active["phase"] == "acknowledged" and active["generation"] == job["generation"],
                        "changed assignment during start preparation")
                job.update(clone)
                if step == "build" and "output_base" in live:
                    job["output_base"] = live["output_base"]
            if "origin_ms" in live["snapshot"]:
                origin = job["process_origin"] = live["snapshot"]["origin_ms"]
                require(type(origin) is int and origin >= 0, "invalid run clock")
            # A start after a receipt is causally later even within one clock tick.
            job["process_floor"] = max((r["received"] + 1 for r in live["snapshot"]["attempts"]
                                        if r.get("received") is not None), default=0)
            job["process_returns"] = {j["operation"]: live.get("returns", {}).get(j["operation"])
                                      for j in data["_jobs"] if j["phase"] == "received"
                                      and (j["brief"]["request"], j["brief"].get("scope")) == (key, brief["scope"])}
        if not starting and job["phase"] == "confirmed":
            job.update(observed)
            if "origin_ms" in live["snapshot"]:
                job["received_floor"] = receipt_floor(data, job)
        if step == "build" and not starting and job["phase"] in ("submitted", "confirmed"):
            output = live.get("build_output", {})
            head = output["head"] if output.get("operation") == operation else job["target"]
            require(job.setdefault("output_head", head) == head, "changed build output")
        require(independent(job["actor"], job["family"], authors), "reviewer not independent")
        job["process_step"] = step
    return verify


def dispatch(host, source, offers):
    """Host tick. Enqueue only prebuilt, authorized offers. Replaying never creates a second run."""
    offers, result = dict(offers), None
    assigned, scheduled, refused = {}, {}, {}
    while True:
        # Send the highest request, then choose again. Each round uses up a request or a candidate.
        try:
            data = snapshot(host)
            taken = {item["task"] for item in assigned.values()}
            for key, _, grant in granted(data):
                if text(grant.get("operation")):
                    offers.setdefault(grant["operation"], "missing authorized offer")
                    if key in taken:
                        offers[grant["operation"]] = "request already assigned"
            chosen = choose(data, host.clock(), offers=offers, source=source.actor)
        except INVALID as exc:
            if result is None:
                raise
            result["reason"] = str(exc)  # Keep the record of what was sent.
            break
        result = result or chosen
        if not chosen["assigned"]:
            break
        rows = {row["id"]: row for row in data["board"]["tasks"]}
        actor, assignment = min(chosen["assigned"].items(), key=lambda item: rank(rows[item[1]["task"]]))
        operation, others = assignment["operation"], []
        try:
            offer = offers[operation]
            require(offer["task"].operation == operation, "wrong offer")
            route = data["_peers"][actor]["route"]
            candidates = [c for c in offer["candidates"] if c.route.key() == route]
            others = [c for c in offer["candidates"] if c.route.key() != route]
            outcome = host.schedule(source, **dict(offer, candidates=candidates, development_offers=offers))
            if outcome["state"] == "reserved" or outcome.get("phase") in ACTIVE:
                assigned[actor], scheduled[actor] = assignment, outcome
                continue
            if outcome["state"] == "existing":
                others, reason = [], "operation already " + outcome["phase"]
            else:
                reason = str(outcome.get("reasons") or outcome["reason"])
        except INVALID as exc:
            reason = str(exc) or type(exc).__name__
        refused.setdefault(assignment["task"], {}).setdefault(assignment["step"], reason)
        offers[operation] = dict(offer, candidates=others) if others else reason
    result["held"].update(refused)
    for item in assigned.values():
        result["held"].pop(item["task"], None)
    result.update(assigned=assigned, scheduled=scheduled, corrected=correct(data, assigned),
                  outcome="selected" if assigned else "unavailable" if "reason" in result else chosen["outcome"])
    return result


def serve(host, source, offers, stop, *, interval):
    """Run on the host. Never consume a proposal as an offer or extend its deadline."""
    require(type(interval) is int and interval > 0, "positive poll interval required")
    while not stop.is_set():
        try:
            outcome = dispatch(host, source, offers())
        except (*INVALID, sqlite3.Error) as exc:  # Bookings made before the failure stay in the ledger.
            outcome = dict(assigned={}, outcome="unavailable", reason=str(exc))
        yield outcome
        stop.wait(interval)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", type=Path)
    parser.add_argument("--identity", action="store_true", help="print plan and run IDs, never issue grants")
    parser.add_argument("--watch", type=int, help="refresh on this interval in seconds, printing changes only")
    args = parser.parse_args()
    if args.watch is not None and (args.watch < 1 or args.identity):
        parser.error("use a positive interval without --identity")
    previous = None
    while True:
        try:
            data = read(args.host)
            if args.identity:
                tasks = validate(data["board"])
                result = {k: identity(tasks[k], order) for k, order in data["orders"].items()}
            else:
                data["board"], data["_faults"] = isolate(data["board"])
                result = dict(mode="preview", **choose(data, time.time_ns() // 1_000_000))
        except INVALID as exc:
            if not args.watch:
                parser.error(str(exc))
            result = dict(assigned={}, outcome="unavailable", reason=str(exc))
        if result != previous:
            print(json.dumps(result, ensure_ascii=False), flush=True)
            previous = result
        if not args.watch:
            return
        time.sleep(args.watch)


if __name__ == "__main__":
    main()
