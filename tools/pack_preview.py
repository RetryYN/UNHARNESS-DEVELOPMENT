"""Preview Pack identity and rehearse routing in memory. Never run the exported project."""
import argparse
import hashlib
import json
from pathlib import Path

import identity_plan
from destinations import categories
from product_identity import PROFILE_KEY, SLUG, TARGET


FIXTURE = "memory:local-pack"


def package_identity(proposal):
    """Project only identity fields. Source URLs, commands and credentials are not Pack inputs."""
    policy = proposal.get("generated_package")
    if (proposal.get("state") != "preview" or proposal.get("applied") is not False
            or proposal.get("target") != TARGET or proposal.get("slug") != SLUG
            or proposal.get("pack_target", "") is not None
            or policy != {"name": SLUG, "bin": SLUG, "profile_pointer": f"/{PROFILE_KEY}/artifactProfile",
                          "profile": "pack", "repository_policy": "omit-until-configured",
                          "implicit_origin_allowed": False}
            or policy["implicit_origin_allowed"] is not False):
        raise ValueError("unsupported-identity-or-pack-policy")
    return {"name": policy["name"], "bin": {policy["bin"]: "./src/cli.ts"},
            PROFILE_KEY: {"artifactProfile": policy["profile"]}}


def lookup(target, requests):
    """Only an explicit in-memory feed exists. No manifest, origin, cache or environment resolver."""
    if target is None:
        return None
    if target != FIXTURE:
        raise ValueError("forbidden-destination" if categories(target) else "unsupported-destination")
    requests.append(target)
    return "B"


def simulate(package):
    if "repository" in package or categories(json.dumps(package, sort_keys=True)):
        raise ValueError("unexpected-pack-reference")
    releases = {label: json.dumps({**package, "version": f"0.0.0-test.{label}"},
                                  sort_keys=True, separators=(",", ":")).encode() for label in ("A", "B")}
    requests = []
    if lookup(None, requests) is not None or requests:
        raise ValueError("implicit-request")

    # This exercises a synthetic client only. The negative control is outside its normal request log.
    try:
        lookup("https://example.invalid/example-source/DEMO_AGENT-HARNESS-Pack", [])
    except ValueError as error:
        if str(error) != "forbidden-destination":
            raise
    else:
        raise ValueError("missed-negative-control")

    client = {"settings": {"theme": "dark"}, "records": ["job-1"]}
    steps = []

    def activate(label):
        client["active"] = releases[label]
        # Reload the mock installation from serialized bytes after each transition.
        restored = json.loads(client["active"])
        if (restored.pop("version") != f"0.0.0-test.{label}" or restored != package
                or client["settings"] != {"theme": "dark"} or client["records"] != ["job-1"]):
            raise ValueError("fixture-state-mismatch")
        steps.append({"release": label, "manifest_sha256": hashlib.sha256(client["active"]).hexdigest()})

    activate("A")
    previous = client["active"]
    next_release = lookup(FIXTURE, requests)
    if next_release != "B" or requests != [FIXTURE]:
        raise ValueError("missing-or-unexpected-fixture-request")
    activate(next_release)
    if client["active"] == previous:
        raise ValueError("fixture-update-missing")
    activate("A")
    if client["active"] != previous:
        raise ValueError("fixture-rollback-mismatch")
    return {"steps": steps, "local_requests": len(requests), "legacy_control": "rejected"}


def preview(root):
    return from_plan(identity_plan.plan(root))


def from_plan(proposal):
    report = {"schema": "pack-preview/v1", "scope": "identity-and-in-memory-routing",
              "applied": False, "state": "hold", "blockers": [],
              "not_run": ["pack-build", "live-update", "network-observation", "status", "doctor"]}
    if proposal.get("state") != "preview":
        report["blockers"] = proposal.get("blockers") or ["identity-plan-unavailable"]
        return report
    try:
        package = package_identity(proposal)
        simulation = simulate(package)
    except ValueError as error:
        report["blockers"].append(str(error))
        return report
    return {**report, "state": "preview", "package_identity": package, "simulation": simulation,
            "update": {"state": "hold", "reason": "pack-target-unset"}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="isolated source export")
    result = preview(parser.parse_args().root)
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(int(result["state"] != "preview"))
