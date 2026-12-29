"""Resolve one saved file in a trusted, local Pack site."""
import argparse
from dataclasses import dataclass
from pathlib import Path

import trial


@dataclass(frozen=True)
class Selection:
    root: Path
    record: dict
    folder: str
    name: str
    choice: str
    work: dict
    source: dict


def select(root, folder, name, choice):
    """Capture the exact work and source trees shown when choosing a file."""
    if choice not in ("carry", "baseline", "hold"):
        raise ValueError("unknown choice")
    with trial._switch_lock(root):
        record = trial._current(root) or {}
        kind = record.get("unapplied", {}).get(folder, {}).get(name)
        path = name.removesuffix("/")
        if (kind not in ("added", "edited", "deleted") or "workspace" not in record
                or Path(folder).name != folder or folder in ("", ".", "..")
                or not path or path == "." or Path(path).anchor or ".." in Path(path).parts
                or ":" in name or "\\" in name or Path(path).as_posix() != path):
            raise ValueError("expected a pending entry in a recovered workspace")
        work = trial._tree(trial.workspace(root, record))
        source = trial._tree(root / folder)
        if (name in source) != (kind != "deleted"):
            raise ValueError("source no longer matches notice")
        return Selection(root, record, folder, name, choice, work, source)


def apply(selection):
    """Publish a new work copy and the remaining notices in one pointer switch."""
    root, record = selection.root, selection.record
    name, folder = selection.name, selection.folder
    with trial._switch_lock(root):
        current = trial._current(root)
        if current != record or selection.choice == "hold":
            return trial._held(current or {})
    files = trial._baseline(root, record["active"])
    chosen = selection.source if selection.choice == "carry" else files
    updated = dict(selection.work)
    parent = Path(name).parent
    alternate = name[:-1] if name.endswith("/") else name + "/"
    if (name in chosen and (alternate in updated or
            (parent != Path(".") and parent.as_posix() + "/" not in updated))):
        return trial._held(record)
    if name.endswith("/") and name not in chosen and any(
            item != name and item.startswith(name) for item in updated):
        return trial._held(record)
    if name in chosen:
        updated[name] = chosen[name]
    else:
        updated.pop(name, None)
    staging = trial._stage(root, updated)
    with trial._switch_lock(root):
        current = trial._current(root)
        if current != record:
            return trial._held(current or {})
        trial._check_tree(staging, updated)
        trial._check_tree(trial._active(root, record), files)
        pending = {key: dict(items) for key, items in record["unapplied"].items()}
        del pending[folder][name]
        if not pending[folder]:
            del pending[folder]
        work = staging.rename(root / ("work-" + staging.name))
        result = dict(record, generation=record["generation"] + 1, workspace=work.name)
        # The next restore still sees this source on disk. The chosen work
        # copy supersedes only the exact entry the user just reviewed.
        resolved = dict(record.get("resolved_previous", {}))
        if folder == record.get("previous_workspace", record["previous"]):
            resolved[name] = trial._fingerprint(selection.source, name)
        elif name in record.get("shared", {}):
            # A restore between two choices may have copied the first
            # choice into both workspaces. The second choice supersedes it.
            resolved.setdefault(name, record["shared"][name])
        if resolved:
            result["resolved_previous"] = resolved
        if pending:
            result["unapplied"] = pending
        else:
            del result["unapplied"]
        try:
            if (trial._tree(root / folder) != selection.source or
                    trial._tree(trial.workspace(root, record)) != selection.work):
                return trial._held(record)
        except (OSError, ValueError):
            return trial._held(record)
        return trial._write_current(root, result)


def check_legacy(root):
    """Run offline, before replacing the workspace-aware trial.py."""
    record = trial._current(root)
    if (not isinstance(record, dict) or not {"active", "generation", "previous"} <= record.keys()
            or "workspace" in record or "previous_workspace" in record):
        return "held"
    return "compatible"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check a stopped site before reverting trial.py")
    parser.add_argument("site", type=Path)
    status = check_legacy(parser.parse_args().site)
    print(status)
    raise SystemExit(0 if status == "compatible" else 1)
