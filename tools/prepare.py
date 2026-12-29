"""Offline preflight. Only derived reports survive. Never run the inspected project."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from check_d4 import full_sha, require, unique_object
import destinations
import identity_plan
import inventory
from readiness import HOOKS, parse_moves, verify_hooks
from snapshot import OutputOverlap, git_options, portable, snapshot


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)


def normalized(path):
    require(isinstance(path, str) and path, "missing path")
    return "/".join(portable(p) for p in path.split("/"))


def tracked(repo, sha):
    git, options = git_options(repo)
    raw = subprocess.check_output(git + ["ls-tree", "-rz", "--full-tree", sha], **options)
    rows = {}
    for entry in raw.rstrip(b"\0").split(b"\0"):
        meta, path = entry.decode("utf-8").split("\t", 1)
        mode, kind, oid = meta.split()
        require(kind == "blob" and mode in ("100644", "100755") and full_sha(oid), "invalid entry")
        require(path not in rows, "duplicate Git path")
        rows[path] = {"blob": oid, "mode": mode}
    return rows


def projection(paths, table):
    """Calculate path changes in memory. Never carry out upstream moves."""
    moves = parse_moves(json.dumps(table, ensure_ascii=False))
    mapping = {row["from"]: (row["to"], row["kind"]) for row in moves}
    used, forecast, occupied, directories = set(), {}, {}, set()
    for path in sorted(paths):
        parts = path.split("/")
        candidates = ["/".join(parts[:n]) for n in range(1, len(parts)+1)]
        matches = [s for s in candidates if s in mapping]
        require(len(matches) <= 1, "overlapping move rules")
        new = path
        if matches:
            src = matches[0]
            dst, kind = mapping[src]
            require((kind == "file") == (src == path), "source type mismatch")
            new = dst + path[len(src):]
            forecast[path] = new
            used.add(src)
        key = normalized(new)
        require(key not in occupied and key not in directories, "projected collision")
        occupied[key] = path
        names = key.split("/")
        for i in range(1, len(names)):
            parent = "/".join(names[:i])
            require(parent not in occupied, "projected directory collision")
            directories.add(parent)
    return forecast, {"base_commit": table["base_commit"], "rules": len(mapping),
                      "matched_rules": len(used), "projected_files": len(forecast),
                      "unmatched_sources": sorted(mapping.keys() - used)}


def compatibility_hooks(before, current):
    """Only the paired scripts → dev/scripts move may leave replacement wrappers."""
    projected = {p for p in HOOKS if isinstance(before.get(p), dict)
                 and before[p].get("projected") == "dev/" + p}
    if not projected or not any("dev/" + p in current or current.get(p, {}).get("blob") == oid
                                for p, oid in HOOKS.items()):
        return set()
    old = {p for p in current if p.split("/", 1)[0].casefold() == "scripts"}
    if not old:
        return set()
    require(projected == HOOKS.keys() and old == HOOKS.keys(), "incomplete or unexpected old hook paths")
    # tracked() lists only leaves. Restore the two implicit directories for the Git tree check.
    entries = dict.fromkeys(("scripts", "scripts/git-hooks"), ("040000", "tree", ""))
    for p in old | {"dev/" + p for p in old}:
        if p in current:
            entries[p] = (current[p]["mode"], "blob", current[p]["blob"])
    verify_hooks(entries)
    return old


def delta(previous, current):
    """Only attribute moves using an explicit projection, never by identical bytes alone."""
    require(isinstance(previous, dict) and previous.get("schema") == "demoapp.plan/v1"
            and full_sha(previous.get("source_sha")), "bad baseline")
    before = previous.get("files")
    require(isinstance(before, dict) and before, "baseline has no files")
    wrappers = compatibility_hooks(before, current)
    rows, seen, reserved = [], set(), set()
    for path, row in sorted(before.items()):
        normalized(path)
        require(isinstance(row, dict) and full_sha(row.get("blob")) and
                row.get("mode") in ("100644", "100755"), "bad baseline entry")
        target = row.get("projected", path)
        key = normalized(target)
        require(key not in reserved, "ambiguous target in baseline")
        reserved.add(key)
        if target != path and target in current and path in current and path not in wrappers:
            raise ValueError("old and projected paths both exist")
        dest = path if path in current and path not in wrappers else target
        require(dest not in wrappers, "compatibility hook claimed by another projection")
        require(dest not in seen, "ambiguous match")
        if dest not in current:
            rows.append({"kind": "removed", "path": path})
            continue
        seen.add(dest)
        changed = any(row[k] != current[dest][k] for k in ("blob", "mode"))
        if dest != path:
            rows.append({"kind": "moved-changed" if changed else "moved", "path": path, "to": dest})
        elif changed:
            rows.append({"kind": "changed", "path": path})
    rows += [{"kind": "added", "path": p} for p in sorted(current.keys() - seen)]
    return {"baseline_sha": previous["source_sha"], "changes": rows,
            "counts": dict(Counter(r["kind"] for r in rows))}


def allocate(files, result, endpoints, preview):
    """One edit owner per file. The inventory reviews remain independent of the assignment."""
    flags = defaultdict(Counter)
    owners = defaultdict(set)
    for row in result["findings"]:
        flags[row["path"]][row["action"]] += 1
        owners[row["path"]].add(row["owner"])
    for item in endpoints["findings"]:
        owners[item["path"]].add("#6")
    manifest_edits = {r["path"] for r in preview["edits"]}
    for row in preview["edits"]:
        owners[row["path"]].add("#5")
    require(owners.keys() <= files.keys(), "reported file outside input")
    for path, row in files.items():
        actions = flags[path]
        if actions:
            row["actions"] = dict(actions)
        owner = owners[path]
        if actions["exclude"] or inventory.role_for(path.lower()) == "attribution":
            row["owner"] = "#4"
        elif path in manifest_edits:
            row["owner"] = "#5"
        else:
            row["owner"] = next((n for n in ("#6", "#5", "#4") if n in owner), "none")
    return dict(Counter(row["owner"] for row in files.values()))


def reference_queue(findings):
    """Rank repeated references without treating a number as a validated issue."""
    groups = defaultdict(list)
    for item in findings:
        if item["category"] == "issue-reference":
            groups[item["number"]].append(item)
    queue = []
    for number, rows in groups.items():
        roles = Counter(row["role"] for row in rows)
        queue.append({"number": number, "mentions": len(rows), "roles": dict(roles),
                      "paths": sorted({row["path"] for row in rows}),
                      "priority": 1 if roles["instructions"] or roles["generator"] else 2})
    queue.sort(key=lambda x: (x["priority"], -x["mentions"], x["number"]))
    return queue


def compare_layout(root, files, result, endpoints, preview):
    """Repeat detectors in an isolated copy using the projected paths only."""
    with tempfile.TemporaryDirectory(prefix="layout-", dir=root.parent) as tmp:
        future = Path(tmp)
        for path, row in files.items():
            name = row.get("projected", path)
            normalized(name)
            dst = future / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            # No links, no checkout, no execution. Only the scanner reads this tree.
            with (root / path).open("rb") as src, dst.open("xb") as out:
                shutil.copyfileobj(src, out)
        updated = inventory.scan(future)
        rechecked = destinations.scan(future)
        edited = identity_plan.plan(future)
    require(updated["files"] == len(files), "projected copy incomplete")

    def locations(report, project=False):
        def destination(name):
            return files[name].get("projected", name) if project else name
        return Counter((destination(r["path"]), r["line"], r.get("column", 0), r["category"])
                       for r in report["findings"] if r["line"] > 0)

    def difference(before, after):
        expected, actual = locations(before, True), locations(after)
        return {"before": sum(expected.values()), "after": sum(actual.values()),
                "missing": sorted((expected - actual).elements()), "added": sorted((actual - expected).elements())}

    return {"scope": "path-only-simulation", "files": updated["files"],
            "moved": sum("projected" in row for row in files.values()),
            "identity_plan_unchanged": preview == edited, "identity_state": edited["state"],
            "inventory_lines": difference(result, updated), "destination_lines": difference(endpoints, rechecked),
            "unsupported": updated["unsupported"] + rechecked["unsupported"], "collisions": updated["collisions"]}


def prepare(repo, sha, out, table=None, baseline=None):
    require(full_sha(sha), "full commit SHA required")
    require(out.name not in ("", ".", ".."), "new output directory required")
    portable(out.name)
    out = out.parent.resolve(strict=True) / out.name
    require(not out.is_symlink() and not out.exists(), "output already exists")
    git_options(repo, out)
    reports = {}
    with tempfile.TemporaryDirectory(prefix="preflight-", dir=out.parent) as tmp:
        root = Path(tmp) / "input"
        info = snapshot(repo, sha, root)
        files = tracked(repo, sha)
        require(len(files) == info["tracked_files"], "Git tree count mismatch")
        plan = {"schema": "demoapp.plan/v1", "source_sha": sha, "files": files}
        summary = {"schema": "demoapp.preflight/v1", "snapshot": info,
                   "scope": "static-preparation-only", "state": "review"}
        if table is not None:
            normalized(table)
            require(table in files, "move table not found in input")
            forecast, details = projection(files, read_json(root / table))
            summary["projection"] = dict(details, table=table, table_blob=files[table]["blob"])
            for old, new in forecast.items():
                files[old]["projected"] = new
        if baseline is not None:
            changes = delta(read_json(baseline), files)
            reports["delta"] = changes
            summary["delta"] = {k:v for k,v in changes.items() if k != "changes"}
        result = inventory.scan(root)
        require(result["files"] == len(files), "incomplete scan")
        groups = reference_queue(result["findings"])
        reports["references"] = groups
        summary["reference_groups"] = {"total": len(groups),
                                       "instructions_or_generators": sum(r["priority"] == 1 for r in groups)}
        endpoints, preview = destinations.scan(root), identity_plan.plan(root)
        if table is not None:
            simulation = compare_layout(root, files, result, endpoints, preview)
            reports["layout"] = simulation
            summary["layout"] = {key: len(simulation[key]["missing"]) for key in
                                 ("inventory_lines", "destination_lines")}
            summary["layout"] = {"missing": summary["layout"], "moved": simulation["moved"],
                                 "identity_plan_unchanged": simulation["identity_plan_unchanged"],
                                 "unsupported": len(simulation["unsupported"]),
                                 "collisions": len(simulation["collisions"])}
        summary["owners_by_file"] = allocate(files, result, endpoints, preview)
        summary["inventory"] = dict(result["summary"], state=result["state"],
                                    unsupported=len(result["unsupported"]), collisions=len(result["collisions"]))
        summary["destinations"] = dict(endpoints["summary"], state=endpoints["state"])
        summary["identity"] = dict(preview["counts"], state=preview["state"])
        reports.update(plan=plan, inventory=result, destinations=endpoints, identity=preview)
    out.mkdir(mode=0o700)
    # Write summary last. A directory without summary.json is incomplete.
    summary["sha256"] = {}
    for name, report in [*reports.items(), ("summary", summary)]:
        encoded = (json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
        with (out / (name + ".json")).open("xb") as f:
            f.write(encoded)
        if name != "summary":
            summary["sha256"][name] = hashlib.sha256(encoded).hexdigest()
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--table", help="move table path inside the input for a forecast")
    parser.add_argument("--baseline", type=Path, help="prior plan.json for a change list")
    args = parser.parse_args()
    try:
        summary = prepare(**vars(args))
    except (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.SubprocessError) as exc:
        print(json.dumps({"state": "error", "reason": str(exc) if type(exc) in (ValueError, OutputOverlap) else type(exc).__name__}))
        return 2
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0  # The report is complete. It never authorizes migration.


if __name__ == "__main__":
    raise SystemExit(main())
