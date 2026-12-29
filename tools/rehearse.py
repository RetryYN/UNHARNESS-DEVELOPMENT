"""Repeat static checks on one immutable commit. Never apply a change or approve a release."""
import argparse
import hashlib
import json
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from check_d4 import require
from pack_preview import from_plan
from prepare import prepare, read_json
from snapshot import OutputOverlap, git_options

PARTS = {"identity", "destinations", "plan", "inventory", "layout", "references"}


def verify_run(out, sha):
    paths = list(out.iterdir())
    require({p.name for p in paths} == {p + ".json" for p in PARTS | {"summary"}}
            and all(p.is_file() and not p.is_symlink() for p in paths), "incomplete-run")
    summary = read_json(out / "summary.json")
    require(summary["snapshot"]["source_sha"] == sha and summary["snapshot"]["tracked_files"] > 0,
            "wrong-source")
    hashes = {}
    for p in paths:
        with p.open("rb") as stream:
            hashes[p.stem] = hashlib.file_digest(stream, "sha256").hexdigest()
    require({k: hashes[k] for k in PARTS} == summary["sha256"], "part-changed")
    layout = read_json(out / "layout.json")
    require(layout["moved"] > 0 and layout["files"] == summary["snapshot"]["tracked_files"]
            and layout["identity_plan_unchanged"] is True and not layout["unsupported"]
            and not layout["collisions"], "layout-incomplete")
    for key in ("inventory_lines", "destination_lines"):
        group = layout[key]
        require(group["before"] == group["after"] and not group["added"] and not group["missing"],
                "layout-drift")
    require(layout["inventory_lines"]["before"] > 0, "no-inventory")
    require(layout["destination_lines"]["before"] > 0, "no-destinations-in-source")
    simulated = from_plan(read_json(out / "identity.json"))
    require(simulated["state"] == "preview", "identity-not-ready")
    summary["layout_checks"] = {k: layout[k] for k in ("inventory_lines", "destination_lines")}
    return hashes, simulated, summary


def repeat(repo, sha, table):
    # Check the temporary parent before creating any output beneath it.
    git_options(repo, Path(tempfile.gettempdir()).resolve() / "preflight-probe")
    timings = []
    baseline = None
    for _ in range(2):
        start = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="unharness-trial-") as tmp:
            out = Path(tmp) / "report"
            prepare(repo, sha, out, table)
            hashes, preview, summary = verify_run(out, sha)
            if baseline is not None:
                require(baseline == (hashes, preview), "runs-differ")
            baseline = hashes, preview
        timings.append(round(time.perf_counter() - start, 3))
    return {"scope": "two-static-runs-and-in-memory-pack-only", "state": "review",
            "source": summary["snapshot"], "projection": summary["projection"],
            "platform": platform.system(), "python": sys.version.split()[0],
            "seconds": timings, "matching_reports": len(hashes), "hashes": hashes,
            "inventory": summary["inventory"], "destinations": summary["destinations"],
            "layout_checks": summary["layout_checks"],
            "identity": summary["identity"], "references": summary["reference_groups"],
            "pack_preview": preview, "ready_for_migration": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--table", required=True)
    try:
        report = repeat(**vars(parser.parse_args()))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, RecursionError) as exc:
        reason = str(exc) if type(exc) in (ValueError, OutputOverlap) else type(exc).__name__
        print(json.dumps({"state": "error", "reason": reason, "ready_for_migration": False}))
        raise SystemExit(2)
    print(json.dumps(report, sort_keys=True, indent=2))
