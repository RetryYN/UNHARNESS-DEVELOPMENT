"""Read-only proposal for the four source manifests. No files or remotes are changed."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from check_d4 import unique_object
from product_identity import NAME, PROFILE_KEY, SLUG, TARGET, TRIAL_PATTERN, settings

SOURCE = "example-source/DEMO_AGENT-HARNESS"
PROJECT, PRODUCT = "demo-agent.project.json", "demo-agent.product.json"
PACKAGE, LOCK = "package.json", "package-lock.json"
GENERATOR = "src/setup/distribution.ts"
CONSTANTS = "src/setup/distribution-constants.ts"
IDENTITY = "src/kernel/project-identity.ts"
FOLLOWUPS = [
    {"owner": "#5", "check": "align-cli-wrappers-schema-readers-hooks-and-canonical-HEAD", "path": IDENTITY},
    {"owner": "#6", "check": "require-explicit-pack-target", "path": CONSTANTS},
    {"owner": "#6", "check": "remove-hardcoded-repository-and-update-profile-key", "path": GENERATOR},
    {"owner": "#6", "check": "disable-implicit-origin-and-old-cache", "path": "src/setup/update-check.ts"},
    {"owner": "#6", "check": "replace-release-upgrade-inputs", "path": ".github/workflows/release-upgrade.yml"},
    {"owner": "#7", "check": "verify-unpacked-manifest-and-no-old-network-attempts"},
]

# Only forms known to resolve through a registry or remote host. Anything else, such as file:,
# link:, workspace: or a bare path, may lead outside the trial tree, so it is held unopened.
# npm names are at most 214 characters. The text and nesting limits leave room for real lock files.
MAX_NAME, MAX_TEXT, MAX_DEPTH = 214, 4096, 32
NAME_PART = r"(?!node_modules(?![\w.~-]))[a-z0-9~-](?:[\w.~-]*[\w~-])?"
PACKAGE_NAME = r"(?:@" + NAME_PART + "/)?" + NAME_PART
RANGE = r"[\w.+~^<>=|*!'(), -]*"
TARBALL = r"(?!.*\.(?:tgz|tar|tar\.gz)[ .]*$)"
REMOTE = r"(?:(?:git\+)?(?:https?|ssh)|git)://[^\s/\\]+/\S+"
ORDINARY = (
    r"(?! *\.)(?! +$)" + TARBALL + RANGE  # version, range or tag
    + r"|npm:" + PACKAGE_NAME + "(?:@" + RANGE + ")?"  # registry alias
    + r"|(?:github|gitlab|bitbucket|gist):[^\s/\\:.~#][^\s\\:#]*(?:#.*)?"
    r"|git[@](?:github\.com|gitlab\.com|bitbucket\.org):[^\s/\\:.~#][^\s\\:#]*(?:#.*)?"
    r"|" + TARBALL + r"[^\s/\\:@.~#][^\s/\\:@#]*/(?!\.{1,2}(?:#|$))[^\s/\\:@#]+(?:#.*)?"  # owner/repo
    r"|" + REMOTE)


class Hold(ValueError):
    pass


def check(condition, reason):
    if not condition:
        raise Hold(reason)


def key(name):
    return name.casefold().rstrip(" .")


def read(root, path):
    current = root
    for component in path.split("/"):
        check([p.name for p in current.iterdir() if key(p.name) == key(component)] == [component],
              "missing-or-ambiguous:" + path)
        current = current / component
        check(not linked(current), "link:" + path)
    check(current.is_file() and 0 < current.stat().st_size <= 16 * 1024 * 1024, "invalid-input:" + path)
    return current.read_bytes()


def linked(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def matches(pattern, value, limit=MAX_TEXT):
    return (isinstance(value, str) and len(value) <= limit and value.isprintable()
            and re.fullmatch(pattern, value, re.I | re.A) is not None)


def ordinary(dependencies):
    return isinstance(dependencies, dict) and all(
        matches(PACKAGE_NAME, name, MAX_NAME) and matches(ORDINARY, spec) for name, spec in dependencies.items())


def ordinary_entry(path, entry):
    if len(path) > MAX_TEXT:
        return False
    names = path.removeprefix("node_modules/").split("/node_modules/")
    return (len(names) <= MAX_DEPTH and all(matches(PACKAGE_NAME, name, MAX_NAME) for name in names)
            and entry.get("link", False) is False
            and ("resolved" not in entry or matches(REMOTE, entry["resolved"]))
            and ("version" not in entry or matches(r"\d[\w.+-]*", entry["version"]))
            and all(ordinary(entry.get(k, {})) for k in
                    ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")))


def check_installed(root, package, lock):
    """Inspect only the metadata of declared install paths. Never open them or go past a link or a missing parent."""
    reason = "link-or-local-dependency:node_modules"
    tree = {}  # Shared parents appear once, so the size follows the input, not every prefix of every path.
    for path in (*(p for p in lock["packages"] if p),
                 *("node_modules/" + name for k in ("dependencies", "devDependencies") for name in package[k])):
        node = tree
        for part in path.split("/"):
            node = node.setdefault(part, {})
    pending = [(root, tree)]
    while pending:
        parent, children = pending.pop()
        for name, below in children.items():
            path = parent / name
            try:
                status = os.lstat(path)
            except FileNotFoundError:
                # Windows may also report an existing path beyond MAX_PATH as missing.
                check(os.name != "nt" or len(os.path.abspath(path)) < 260, reason)
                continue
            except OSError:
                raise Hold(reason) from None
            check(stat.S_ISDIR(status.st_mode) and not getattr(status, "st_file_attributes", 0)
                  & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400), reason)
            pending.append((path, below))


def invalid_number(_):
    raise Hold("invalid-json-number")


def verify(doc, raw):
    project, product, package, lock = (doc[k] for k in (PROJECT, PRODUCT, PACKAGE, LOCK))
    check(project == {"schema_version": "demo-agent.project/v1", "repository_identity": SOURCE}
          and raw[PROJECT] == (json.dumps(project, indent=2) + "\n").encode()
          and list(project) == ["schema_version", "repository_identity"], "project-identity-or-canonical-bytes")
    check(product == {"schema_version": "demo-agent.product/v1", "home": SOURCE,
                      "product_name": "DEMO-AGENT Agent Harness", "members": [SOURCE],
                      "contracts": {}, "pins": {}}, "unknown-product-members-contracts-or-fields")
    expected = {"name", "version", "description", "repository", "license", "type", "private",
                "packageManager", "demoAgent", "bin", "engines", "scripts", "dependencies", "devDependencies"}
    check(set(package) == expected and package["name"] == "demo-agent" and package["private"] is True
          and package["type"] == "module" and package["license"] == "Apache-2.0"
          and package["repository"] == {"type": "git", "url": "git+https://github.com/" + SOURCE + ".git"}
          and package["bin"] == {"demo-agent": "./src/cli.ts"}
          and isinstance(package["description"], str)
          and package["description"].startswith("DEMO-AGENT Agent Harness - "), "package-identity-or-layout")
    check(package["demoAgent"] == {"artifactProfile": "source", "nodeToolchain": {
        "phase": "node_production", "nodeAuthority": "sealed", "executableReceipt": "required"}},
        "unknown-profile-or-toolchain")
    check(isinstance(package["version"], str) and bool(package["version"])
          and isinstance(package["packageManager"], str) and package["packageManager"].startswith("npm@")
          and all(isinstance(package[k], dict) and package[k] and
                  all(isinstance(v, str) and v for v in package[k].values())
                  for k in ("dependencies", "devDependencies", "scripts", "engines")), "package-shape")
    check(all(ordinary(package[k]) for k in ("dependencies", "devDependencies")),
          "link-or-local-dependency:" + PACKAGE)
    check(set(lock) == {"name", "version", "lockfileVersion", "requires", "packages"}
          and type(lock["lockfileVersion"]) is int and lock["lockfileVersion"] == 3
          and lock["requires"] is True and lock["name"] == package["name"]
          and lock["version"] == package["version"] and isinstance(lock["packages"], dict)
          and all((k == "" or k.startswith("node_modules/")) and isinstance(v, dict)
                  for k, v in lock["packages"].items()), "unsupported-lock-or-workspace")
    check(all(ordinary_entry(k, v) for k, v in lock["packages"].items() if k), "link-or-local-dependency:" + LOCK)
    mirrored = {k: package[k] for k in ("name", "license", "version", "dependencies", "devDependencies", "engines")}
    check(lock["packages"].get("") == {**mirrored, "bin": {"demo-agent": "src/cli.ts"}}, "lock-root-mismatch")
    check(raw[CONSTANTS].count((SOURCE + "-Pack").encode()) == 1 and b"DEFAULT_PACK_REPO" in raw[CONSTANTS]
          and raw[GENERATOR].count((SOURCE + "-Pack.git").encode()) == 1
          and b"PACK_REPOSITORY_URL" in raw[GENERATOR] and b"demoAgent" in raw[GENERATOR]
          and PROJECT.encode() in raw[IDENTITY], "source-contract-changed")


def render_manifests(root):
    """Build both the proposal and its bytes in memory. No caller-supplied edits."""
    root = Path(root)
    check(not any(linked(p) for p in (root, *root.parents)) and root.is_dir(), "invalid-root")
    occupied = {key(p.name) for p in root.iterdir()}
    target = settings()
    check(not occupied.intersection({".git", target["project"], target["product"], target["directory"]})
          and not any(re.fullmatch(TRIAL_PATTERN + r"\.(project|product)\.json", p)
                      or re.fullmatch(r"\." + TRIAL_PATTERN, p) for p in occupied),
          "target-collision-or-live-checkout")
    names = PROJECT, PRODUCT, PACKAGE, LOCK
    raw = {p: read(root, p) for p in (*names, GENERATOR, CONSTANTS, IDENTITY, "src/cli.ts")}
    doc = {p: json.loads(raw[p].decode("utf-8"), object_pairs_hook=unique_object, parse_constant=invalid_number)
           for p in names}
    check(all(isinstance(v, dict) for v in doc.values()), "invalid-manifest")
    verify(doc, raw)
    check_installed(root, doc[PACKAGE], doc[LOCK])
    edits = []

    def change(path, pointer, value=None, move=None):
        # These internal pointers only use ASCII field names and array position 0.
        parts = pointer.split("/")[1:]
        parent = doc[path]
        for part in parts[:-1]:
            parent = parent[part]
        field = int(parts[-1]) if isinstance(parent, list) else parts[-1]
        if move:
            check(move not in parent, "field-collision")
            parent[move] = parent.pop(field)
            edits.append({"path": path, "op": "move", "from": pointer,
                          "pointer": pointer.rsplit("/", 1)[0] + "/" + move})
        else:
            parent[field] = value
            edits.append({"path": path, "op": "replace", "pointer": pointer, "value": value})

    for path, suffix in ((PROJECT, "project"), (PRODUCT, "product")):
        change(path, "/schema_version", SLUG + "." + suffix + "/v1")
    change(PROJECT, "/repository_identity", TARGET)
    change(PRODUCT, "/home", TARGET)
    change(PRODUCT, "/members/0", TARGET)
    change(PRODUCT, "/product_name", NAME)
    change(PACKAGE, "/name", SLUG)
    change(PACKAGE, "/description", NAME)
    change(PACKAGE, "/repository/url", "git+https://github.com/" + TARGET + ".git")
    change(PACKAGE, "/demoAgent", move=PROFILE_KEY)
    change(PACKAGE, "/bin/demo-agent", move=SLUG)
    change(LOCK, "/name", SLUG)
    change(LOCK, "/packages//name", SLUG)
    change(LOCK, "/packages//bin/demo-agent", move=SLUG)
    files, outputs = [], {}
    for path in names:
        output = {PROJECT: target["project"], PRODUCT: target["product"]}.get(path, path)
        rendered = (json.dumps(doc[path], allow_nan=False, ensure_ascii=False, indent=2) + "\n").encode()
        check(not re.search(r"demo[-_]?agent|example-source|" + TRIAL_PATTERN, rendered.decode(), re.I),
              "unhandled-reference:" + path)
        outputs[output] = rendered
        files.append({"path": path, "proposed_path": output,
                      "source_sha256": hashlib.sha256(raw[path]).hexdigest(),
                      "proposed_sha256": hashlib.sha256(rendered).hexdigest()})
        if output != path:
            edits.append({"path": path, "op": "rename", "to": output})
    return files, edits, outputs, {name: hashlib.sha256(data).hexdigest() for name, data in raw.items()}


def propose(root):
    files, edits, _, _ = render_manifests(root)
    return files, edits


def plan(root):
    result = {"schema": "demoapp.identity-plan/v1", "state": "hold", "applied": False,
              "target": TARGET, "slug": SLUG, "settings": settings(), "blockers": [], "followups": FOLLOWUPS,
              "files": [], "edits": [], "pack_target": None}
    try:
        files, edits, _, inputs = render_manifests(root)
        result.update(state="preview", files=files, edits=edits, input_sha256=inputs,
                      generated_package={"name": SLUG, "bin": SLUG,
                                         "profile_pointer": f"/{PROFILE_KEY}/artifactProfile",
                                         "profile": "pack", "repository_policy": "omit-until-configured",
                                         "implicit_origin_allowed": False})
    except Hold as exc:
        result["blockers"].append(str(exc))
    except (OSError, ValueError, RecursionError, OverflowError):
        result["blockers"].append("input-unreadable-or-invalid-json")
    result["counts"] = {"edits": len(result["edits"]), "files": len(result["files"]),
                        "renames": sum(r["op"] == "rename" for r in result["edits"])}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    proposal = plan(parser.parse_args().root)
    print(json.dumps(proposal, sort_keys=True))
    raise SystemExit(int(proposal["state"] != "preview"))
