"""AT-01 fixture: derive pins from a trusted Pack, never the candidate's own list."""
import ast
import io
import json
from pathlib import PurePosixPath
import re
import sys
import zipfile

import trial

ENTRIES = ("unharness/runtime.py", "tools/process_plan.py", "tools/check_vmodel_docs.py")
PROJECT = "docs/design/examples/self-development.json"
OPTIONAL = "unharness/mcp_stdio.py"  # Not used by the local CLI scenario.
FILE_GROUPS = ("entry", "direct", "indirect", "inputs", "optional")


def _identity(data):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("ambiguous manifest")
        return result

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        manifest = json.loads(archive.read("manifest.json"), object_pairs_hook=unique)
    commit = manifest.get("commit")
    if (not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit)
            or commit == "0" * 40 or "fault" not in manifest or manifest["fault"] is not None):
        raise ValueError("invalid reference manifest")
    return {"commit": commit, "fault": None}


def _resolve(path, name, level, aliases, files, tracked):
    """Return actual modules and package initializers; imported attributes need no file."""
    parent = PurePosixPath(path).parent
    if level:
        if level > len(parent.parts):
            return [], {("." * level + name): "invalid relative import"}
        roots = [PurePosixPath(*parent.parts[:len(parent.parts) - level + 1])]
    else:
        roots = [parent, *map(PurePosixPath, ("tools", "unharness", "experiments/process_review",
                                               "experiments", "."))]
    candidates = []
    for root in roots:
        base = root.joinpath(*name.split("."))
        module, init = f"{base}.py", str(base / "__init__.py")
        candidates.extend((module, init))
        package = init in files or any(p.startswith(f"{base}/") for p in files)
        if not package and module not in files:
            continue
        children = [str(p / "__init__.py") for p in base.parents
                    if root in p.parents and str(p / "__init__.py") in files]
        if not package:
            return children + [module], {}
        if init in files:
            children.append(init)
        missing = {}
        for alias in aliases:
            options = (str(base / (alias + ".py")), str(base / alias / "__init__.py"))
            child = next((p for p in options if p in files), None)
            if child:
                children.append(child)
            elif alias != "*" and (init not in files or any(p in tracked for p in options)):
                missing[f"{base}/{alias}"] = next((p for p in options if p in tracked), options[0])
        return children, missing
    if not level and name.partition(".")[0] in sys.stdlib_module_names:
        return [], {}
    local = next((p for p in candidates if p in tracked), None)
    return [], {"." * level + name: local or "unresolved import"}


def inventory(pack, expected, tracked=()):
    files = trial._verified(pack, expected)
    groups = {key: {} for key in (*FILE_GROUPS, "external", "excluded", "missing")}
    groups["manifest"] = _identity(pack)
    # Follow packaged Python imports, including conditional imports, only under
    # the search roots of the selected entry points and their local adapters.
    depths = dict.fromkeys(ENTRIES, 0)
    queue = list(ENTRIES)
    for path in queue:
        for node in ast.walk(ast.parse(files[path])):
            if isinstance(node, ast.ImportFrom):
                imports = [(node.module or "", node.level, [alias.name for alias in node.names])]
            elif isinstance(node, ast.Import):
                imports = [(alias.name, 0, []) for alias in node.names]
            else:
                continue
            for module, level, aliases in imports:
                children, missing = _resolve(path, module, level, aliases, files, tracked)
                for child in children:
                    if child not in depths:
                        depths[child] = depths[path] + 1
                        queue.append(child)
                for name, reason in missing.items():
                    key = f"{path}:{name}"
                    if key == "unharness/runtime.py:mcp.server.fastmcp" and reason == "unresolved import":
                        groups["external"][key] = "external MCP server (CLI only)"
                    elif key == "experiments/process_review/route.py:research_quality.retrieval":
                        groups["excluded"][key] = "missing experiments/research_quality/retrieval.py (--search disabled)"
                    else:
                        groups["missing"][key] = reason
    if OPTIONAL in depths or OPTIONAL not in files:
        raise ValueError("recheck the optional candidate")
    for path, data in files.items():
        if path in depths:
            group = ("entry", "direct", "indirect")[min(2, depths[path])]
        else:
            group = "optional" if path == OPTIONAL else "inputs"
        groups[group][path] = trial._digest(data)
    return groups


def compare(pins, candidate):
    """Check the rebuilt archive too: a new self-consistent manifest cannot replace the pins."""
    try:
        files = trial._verified(candidate, trial._digest(candidate))
    except (zipfile.BadZipFile, ValueError, KeyError, TypeError, EOFError, AttributeError):
        return {"manifest.json": ("archive", "invalid")}
    gaps = {name: ("missing", reason) for name, reason in pins["missing"].items()}
    try:
        if _identity(candidate) != pins["manifest"]:
            gaps["manifest.json"] = ("manifest", "commit changed")
    except ValueError:
        gaps["manifest.json"] = ("manifest", "invalid commit or fault")
    for group in FILE_GROUPS:
        for path, digest in pins[group].items():
            if path not in files:
                if group != "optional":
                    gaps[path] = (group, "missing")
            elif trial._digest(files[path]) != digest:
                gaps[path] = (group, "changed")
    for path in files.keys() - set().union(*(pins[g] for g in FILE_GROUPS)):
        gaps[path] = ("unlisted", "added")
    return gaps


def try_install(root, pins, candidate):
    gaps = compare(pins, candidate)
    if gaps:
        return {"state": "held", "gaps": gaps}
    return trial.install(root, candidate, trial._digest(candidate))
