"""Read-only scope check on the host's trusted, stationary Git worktree."""
import re
import subprocess

if __package__:
    from .snapshot import git_options, portable, require
else:
    from snapshot import git_options, portable, require


def inspect_worktree(root, base, head, allowed, *, require_ancestor=False) -> tuple[list[str], bool]:
    """Return sorted out-of-scope paths and whether local changes exist.

    base and head are full commit IDs. A trailing slash grants a subtree,
    otherwise a grant names one exact file. Dirty includes staged, unstaged
    and ordinary untracked files, excluding Git-ignored local data. This is a
    point-in-time observation, not a reservation. Incomplete checks raise ValueError.
    """
    require(isinstance(allowed, list) and allowed, "missing path grants")
    for path in allowed:
        require(isinstance(path, str) and path == path.strip(), "invalid path grant")
        for part in path.removesuffix("/").split("/"):
            portable(part)  # Validate only. Keep the exact case and spelling of every grant.
    files = set(allowed)
    folders = tuple(p for p in allowed if p.endswith("/"))
    require(all(isinstance(s, str) and re.fullmatch("[0-9a-f]{40}", s) for s in (base, head)),
            "expected full commit IDs")
    try:
        git, options = git_options(root)
        options["stderr"] = subprocess.PIPE

        def read(*args):
            result = subprocess.run([*git, *args], **options, stdout=subprocess.PIPE,
                                    stdin=subprocess.DEVNULL, check=True, timeout=30)
            require(not result.stderr, "incomplete Git observation")
            return result.stdout.decode("utf-8")

        def records(*args):
            data = read(*args)
            require(not data or data.endswith("\0"), "truncated Git paths")
            return data.split("\0")[:-1]

        def check_head():
            require(read("rev-parse", "--verify", "HEAD^{commit}") == head + "\n", "HEAD changed")

        kind, current = read("rev-parse", "--is-inside-work-tree", "--is-shallow-repository",
                             "HEAD^{commit}").rsplit("\n", 2)[:2]
        require(kind == "true\nfalse", "expected a complete worktree")
        require(current == head, "HEAD changed")
        require(read("rev-parse", "--verify", base + "^{commit}") == base + "\n", "invalid base")
        ancestor = read("merge-base", "--all", base, head).removesuffix("\n")
        require(re.fullmatch("[0-9a-f]{40}", ancestor), "expected a unique merge base")
        require(not require_ancestor or ancestor == base, "build must descend from its input")

        # A candidate .gitattributes can activate a host-defined clean filter.
        keys = records("config", "--name-only", "--list", "-z")
        require(not any(k.startswith("filter.") and k.endswith((".clean", ".process")) for k in keys),
                "unsupported Git filter")
        index = records("ls-files", "--stage", "-v", "-z")
        require(all(row.startswith("H ") and not row.startswith("H 160000 ") for row in index),
                "hidden, unmerged or nested worktree entries")

        committed = set(records("diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                                "--name-only", "-z", ancestor, head, "--"))
        # Porcelain keeps index and worktree status separate even when edits cancel.
        # Unlike a worktree diff, status honors GIT_OPTIONAL_LOCKS=0 for index refresh.
        local = set()
        for row in records("-c", "core.untrackedCache=false", "status", "--porcelain=v1",
                           "--no-renames", "--untracked-files=all", "--ignore-submodules=none", "-z"):
            require(len(row) > 3 and row[2] == " " and not row.endswith("/"), "incomplete path status")
            local.add(row[3:])
        check_head()
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("cannot verify Git worktree") from error
    outside = sorted(p for p in committed | local if p not in files and not p.startswith(folders))
    return outside, bool(local)


def observe(root, base, head, allowed) -> list[str]:
    """Return only the out-of-scope paths from inspect_worktree."""
    return inspect_worktree(root, base, head, allowed)[0]
