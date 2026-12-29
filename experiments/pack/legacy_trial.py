"""Test fixture: the installer as it was before user edits moved to a separate workspace.

Its records have neither "workspace" nor "shared". The archive, tree and lock helpers did
not change since, so they are taken from trial. Never use this for an installation.
"""
import os

import trial


def install(root, data, expected):
    files = trial._entries(trial._verified(data, expected))
    with trial._switch_lock(root):
        current = trial._current(root)
    observed, changes = {}, {}
    folder = root / expected
    if current:
        live = trial._active(root, current)
        original = trial._baseline(root, current["active"])
        actual = observed[live] = trial._tree(live)
        changes = trial._changes(original, actual)
        conflicts = sorted(changes.keys() & trial._changes(original, files).keys())
        if conflicts:
            return trial._held(current, changes=changes, conflicts=conflicts)
        if current["active"] == expected:
            folder = live
        # Edits were carried straight onto the launch path.
        for name in changes:
            if name in actual:
                files[name] = actual[name]
            else:
                del files[name]
    staging = None
    if os.path.lexists(folder):
        trial._check_tree(folder, files)
    else:
        staging = trial._stage(root, files)
    result = trial._publish(root, current, expected, data, files, observed, staging,
                            folder.name if folder.name != expected else None)
    if changes and result and "active" in result:
        return dict(result, changes=changes)
    return result
