"""Private rehearsal. Only use trusted builds in a fresh temporary root."""
import ast
from contextlib import closing, contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import zipfile


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _archive(sha, files, fault=None):
    manifest = dict(commit=sha, fault=fault,
                    files={name: _digest(data) for name, data in files.items()})
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as pack:
        for name, data in sorted(files.items()):
            pack.writestr(zipfile.ZipInfo(name), data)
        pack.writestr(zipfile.ZipInfo("manifest.json"),
                      json.dumps(manifest, sort_keys=True).encode())
    return stream.getvalue()


def build(repo, sha, root):
    """The builder alone needs tools/snapshot.py on its import path."""
    from snapshot import snapshot

    with tempfile.TemporaryDirectory(dir=root) as folder:
        source = Path(folder) / "source"
        snapshot(repo, sha, source)
        tree = ast.parse((source / "unharness/runtime.py").read_bytes())
        patterns, = [ast.literal_eval(node.value) for node in tree.body
                     if isinstance(node, ast.Assign) and
                     any(isinstance(t, ast.Name) and t.id == "INPUT_PATTERNS" for t in node.targets)]
        files = {p.relative_to(source).as_posix(): p.read_bytes()
                 for pattern in patterns for p in source.glob(pattern) if p.is_file()}
        return _archive(sha, files)


def _verified(data, expected):
    # The caller pins the entire local artifact independently of its internal manifest.
    if _digest(data) != expected:
        raise ValueError("wrong pack")
    with zipfile.ZipFile(io.BytesIO(data)) as pack:
        manifest = json.loads(pack.read("manifest.json"))
        hashes = manifest["files"]
        if pack.namelist() != sorted(hashes) + ["manifest.json"] or "unharness/runtime.py" not in hashes:
            raise ValueError("wrong inventory")
        files = {}
        for name, digest in hashes.items():
            if (Path(name).as_posix() != name or Path(name).anchor or ":" in name
                    or "\\" in name or ".." in Path(name).parts):
                raise ValueError("unsafe path")
            files[name] = pack.read(name)
            if _digest(files[name]) != digest:
                raise ValueError("wrong content")
        return files


def _entries(files):
    # A trailing slash distinguishes a directory from a zero-byte file.
    return {**files, **{parent.as_posix() + "/": b"" for name in files
                        for parent in Path(name).parents if parent != Path(".")}}


def _tree(folder):
    pending = [folder]
    entries = {}
    while pending:
        path = pending.pop()
        name = path.relative_to(folder).as_posix()
        if path.is_symlink() or path.is_junction():
            raise ValueError("linked entry")
        if path.is_dir():
            if path != folder:
                entries[name + "/"] = b""
            pending.extend(path.iterdir())
        elif path.is_file():
            entries[name] = path.read_bytes()
        else:
            raise ValueError("unsupported entry: " + name)
    return entries


def _changes(base, actual):
    return {name: "added" if name not in base else "deleted" if name not in actual else "edited"
            for name in sorted(base.keys() | actual.keys()) if base.get(name) != actual.get(name)}


def _check_tree(folder, files):
    changes = _changes(_entries(files), _tree(folder))
    if changes:
        raise ValueError("installed files differ", changes)


def _stage(root, files):
    staging = Path(tempfile.mkdtemp(prefix=".unpack-", dir=root))
    for name, body in files.items():
        path = staging / name
        if name.endswith("/"):
            path.mkdir(parents=True, exist_ok=True)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    _check_tree(staging, files)
    return staging


def _baseline(root, key):
    return _entries(_verified((root / (key + ".zip")).read_bytes(), key))


def _active(root, record):
    return root / record.get("directory", record["active"])


def workspace(root, record):
    """User files may differ from the verified recovery entry point."""
    return root / record["workspace"] if "workspace" in record else _active(root, record)


@contextmanager
def _switch_lock(root):
    # Dedicated SQLite writer lock only. The OS releases it on process exit.
    # Readers also participate so Windows never has the pointer open during replace.
    with closing(sqlite3.connect(root / "switch.sqlite", timeout=10)) as lock:
        # No application data here. A killed holder must not leave a rollback
        # journal for the next (possibly read-only) check to remove.
        lock.execute("PRAGMA journal_mode=MEMORY").fetchone()
        lock.execute("BEGIN IMMEDIATE")
        yield


def _current(root):
    try:
        return json.loads((root / "current.json").read_bytes())
    except FileNotFoundError:
        return None


def _held(current, **details):
    if current.get("unapplied"):
        details["unapplied"] = current["unapplied"]
    return dict(state="held", **details)


def _publish(root, current, target, data, files, observed, staging=None, directory=None,
             unapplied=None, edits=None, shared=None):
    work = _stage(root, edits) if edits is not None else None
    with _switch_lock(root):
        if _current(root) != current:
            return None
        for folder, before in observed.items():
            changes = _changes(before, _tree(folder))
            if changes:
                return _held(current, folder=folder.name, changes=changes)
        folder = root / (directory or target)
        _check_tree(staging or folder, files)
        # Preserve the original independently of user-writable installed files.
        source = root / (target + ".zip")
        if not source.exists():
            with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
                stream.write(data)
            Path(stream.name).rename(source)
        if _digest(source.read_bytes()) != target:
            raise ValueError("wrong baseline")
        if staging is not None:
            if os.path.lexists(folder):
                # A publisher may have died between rename and pointer replacement.
                # Retry through the full existing-tree check.
                return None
            staging.rename(folder)
        if current and current["active"] == target:
            return current
        if work:
            _check_tree(work, edits)
            work = work.rename(root / ("work-" + work.name))
        return _replace(root, current, target, directory, unapplied, work, shared)


def _replace(root, current, target, directory, unapplied, work, shared):
    generation = current["generation"] + 1 if current else 1
    record = dict(active=target, generation=generation,
                  previous=current["active"] if current else None)
    if directory:
        record["directory"] = directory
    if shared:
        record["shared"] = shared
    if work:
        record["workspace"] = work.name
    if current and "workspace" in current:
        record["previous_workspace"] = current["workspace"]
    # Commit the notice with the pointer. A later recovery can revisit a folder
    # with only some of the earlier changes, so merge by path, not just folder.
    pending = dict(current.get("unapplied", {})) if current else {}
    for folder, changes in (unapplied or {}).items():
        if changes:
            pending[folder] = {**pending.get(folder, {}), **changes}
    if pending:
        record["unapplied"] = pending
    return _write_current(root, record)


def _write_current(root, record):
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
        stream.write(json.dumps(record).encode())
    os.replace(stream.name, root / "current.json")
    return record


def _fingerprint(entries, name):
    return _digest(entries[name]) if name in entries else None


def install(root, data, expected):
    """Return the record with any carried changes, a held report, or None on contention."""
    files = _entries(_verified(data, expected))
    with _switch_lock(root):
        current = _current(root)
    observed, changes, shared = {}, {}, {}
    edits = None
    folder = root / expected
    if current:
        live = workspace(root, current)
        original = _baseline(root, current["active"])
        actual = observed[live] = _tree(live)
        changes = _changes(original, actual)
        shared = {name: _fingerprint(actual, name) for name in changes}
        incoming = _changes(original, files)
        # The slash is a type marker, not a separate filesystem location.
        conflicts = sorted({n.rstrip("/") for n in changes} &
                           {n.rstrip("/") for n in incoming})
        if conflicts:
            return _held(current, changes=changes, conflicts=conflicts)
        if current["active"] == expected:
            folder = _active(root, current)
        # Once separated, never put work files back on the launch path.
        if "workspace" not in current or current["active"] != expected:
            destination = files
            if "workspace" in current:
                destination = edits = dict(files)
            for name in changes:
                if name in actual:
                    destination[name] = actual[name]
                else:
                    del destination[name]
            missing = _entries(destination).keys() - destination.keys()
            if missing:
                return _held(current, changes=changes, conflicts=sorted(missing))
    staging = None
    if os.path.lexists(folder):
        try:
            _check_tree(folder, files)
        except ValueError as error:
            if current and "unapplied" in current:
                error.add_note(json.dumps({"unapplied": current["unapplied"]}))
            raise
    else:
        staging = _stage(root, files)
    result = _publish(root, current, expected, data, files, observed, staging,
                      folder.name if folder.name != expected else None, None, edits, shared)
    if changes and result and "active" in result:
        return dict(result, changes=changes)
    return result


def _merge_work(files, old, left, live, right, base, shared):
    """Compare edits against each pack's own baseline, never against its peer."""
    a, b = _changes(files, left), _changes(base, right)
    merged = dict(left)
    pending = {old.name: {}, live.name: {}}
    # A return to the ZIP contents (including absence) is invisible to
    # _changes. Compare against what both sides actually shared at the switch.
    for name, before in shared.items():
        if left.get(name) == right.get(name) or (name in a and name in b):
            continue
        if name not in a and _fingerprint(right, name) == before:
            b.pop(name, None)
        elif name not in b and _fingerprint(left, name) == before:
            a.pop(name, None)
            b[name] = "edited" if name in right else "deleted"
        else:
            a.setdefault(name, "edited" if name in left else "deleted")
            b.setdefault(name, "edited" if name in right else "deleted")
    # A file and a subtree cannot coexist. Keep both sources available.
    roots = {name for side, other in ((a, b), (b, a)) for name in side
             if name + "/" in other and ((name in left and name + "/" in right)
                                         or (name in right and name + "/" in left))}
    # Restoring deferred ZIP entries can collide with a fresh replacement
    # on the very same side. Never stage either shape over the other.
    roots.update(name for name in left if name + "/" in left)
    for root in roots:
        for name in a.keys() | b.keys() | merged.keys():
            if name == root or name.startswith(root + "/"):
                merged.pop(name, None)
                if name in a:
                    pending[old.name][name] = a[name]
                if name in b:
                    pending[live.name][name] = b.pop(name)
    for name, kind in b.items():
        if left.get(name) == right.get(name):
            continue
        alternate = name[:-1] if name.endswith("/") else name + "/"
        parent = Path(name).parent
        blocked = (name in right and (alternate in merged or
                   (parent != Path(".") and parent.as_posix() + "/" not in merged)))
        if blocked or name in a or files.get(name) != base.get(name):
            pending[live.name][name] = kind
            if name in a:
                pending[old.name][name] = a[name]
            # An edit/edit conflict must not become a deletion on the next
            # install. Preserve real deletions and keep both originals intact.
            if name in left and name in files and (name in right or name not in a):
                merged[name] = files[name]
            elif not name.endswith("/"):
                merged.pop(name, None)
        elif name in right:
            merged[name] = right[name]
        else:
            merged.pop(name, None)
    # A directory removed on one side can still contain additions on the other.
    complete = _entries(merged)
    for name in complete.keys() - merged.keys():
        if b.get(name) == "deleted":
            pending[live.name][name] = "deleted"
    return complete, pending


def restore(root, active, generation, previous, backup):
    """No checkout, builder, installed interpreter code or candidate files needed."""
    with _switch_lock(root):
        current = _current(root)
    if not current or (current["active"], current["generation"], current["previous"]) != (
            active, generation, previous):
        return None
    files = _entries(_verified(backup, previous))
    live = workspace(root, current)
    old = root / current.get("previous_workspace", previous)
    observed = {old: _tree(old)}
    staging = directory = None
    if observed[old] != files or old.name != previous:
        # Keep edited files in place. Never execute unverified edits during recovery.
        staging = _stage(root, files)
        directory = "recovered-" + staging.name
    else:
        _check_tree(old, files)
    # The previous folder is also a source of notices. Neither a pending
    # choice nor an already consumed entry is a fresh edit to import.
    # Keep observed intact for the final concurrent-change check.
    left = dict(observed[old])
    deferred = set(current.get("unapplied", {}).get(old.name, {}))
    deferred.update(name for name, digest in current.get("resolved_previous", {}).items()
                    if _fingerprint(left, name) == digest)
    for name in deferred:
        if name in files:
            left[name] = files[name]
        else:
            left.pop(name, None)
    # A consumed directory may still contain a new or changed descendant.
    # Keep its ancestors visible to the file/subtree conflict check.
    left = _entries(left)
    # An unreadable candidate must not block the verified recovery tree.
    shared = {}
    try:
        base = _baseline(root, active)
        observed[live] = _tree(live)
    except (OSError, ValueError):
        merged, saved = _merge_work(files, old, left, live, {}, {}, {})
        saved[live.name] = {".": "unverified"}
    else:
        common = {k: v for k, v in current.get("shared", {}).items() if k not in deferred}
        merged, saved = _merge_work(files, old, left, live, observed[live], base, common)
        shared = {name: _fingerprint(merged, name) for name in _changes(files, merged)
                  if merged.get(name) == observed[live].get(name) and files.get(name) == base.get(name)}
    # A deferred child can recreate its deleted parent via _entries.
    # Compare notices with the original source, not the synthesized tree.
    for name, kind in _changes(files, observed[old]).items():
        if (name not in deferred and observed[old].get(name) != left.get(name)
                and merged.get(name) != observed[old].get(name)):
            saved[old.name][name] = kind
    # A pending entry may have changed type since the previous switch.
    # Keep it selectable against the source that was actually observed.
    # Once separated, an earlier source is never the previous folder again.
    for folder, entries in current.get("unapplied", {}).items():
        try:
            source = observed[old] if folder == old.name else _tree(root / folder)
        except (OSError, ValueError):
            continue  # Keep its notices. An unreadable source must not block recovery.
        for name, kind in entries.items():
            if kind == "unverified":
                continue  # The whole source is flagged, not a file named ".".
            if (name in source) == (kind != "deleted"):
                continue
            notes = saved.setdefault(folder, {})
            notes[name] = ("deleted" if name not in source else
                           "edited" if name in files else "added")
            if name not in source and folder != old.name:
                # Replaced by the other type, not just deleted. Only the
                # previous folder is merged, so list the replacement here.
                path = name.rstrip("/")
                for item in source:
                    if item.rstrip("/") == path or item.startswith(path + "/"):
                        notes.setdefault(item, "edited" if item in files else "added")
    # Removing a conflicted subtree also removes ZIP entries that were
    # already reset. They still need a choice, or a later install would
    # silently carry their absence as a user deletion.
    notices = {key for groups in (current.get("unapplied", {}), saved)
               for entries in groups.values() for key in entries}
    # Only revisit earlier choices. During the initial merge, a user may
    # deliberately delete a file but keep its parent for another new child.
    paths = {key.rstrip("/") for key in notices} if "workspace" in current else set()
    for name in files.keys() - notices:
        if files[name] == merged.get(name):
            continue
        path = name.rstrip("/")
        if not any(p == path or p.startswith(path + "/") or path.startswith(p + "/") for p in paths):
            continue
        source = live if live in observed and observed[old].get(name) == files[name] else old
        saved[source.name][name] = "edited" if name in observed[source] else "deleted"
    separate = merged != files or any(saved.values()) or "workspace" in current
    return _publish(root, current, previous, backup, files, observed, staging, directory,
                    unapplied=saved, edits=merged if separate else None, shared=shared)
