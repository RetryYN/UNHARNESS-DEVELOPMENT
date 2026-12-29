"""Sort branches and worktrees into in use, keep, or cleanup candidate. Reads only, deletes nothing.

    gh pr list --state all --limit 1000 --json number,state,headRefName,headRefOid,baseRefName > pulls.json
    python -B tools/worktree_triage.py --base origin/main --pulls pulls.json

A candidate is only something to look at. It is not permission to delete.
"""
import argparse
import json
from pathlib import Path
import subprocess

LIMIT = 1000  # The number asked for above. A full list may have been cut off.
UNFINISHED = ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "sequencer")
UNCHECKED = ["稼働中の処理とスレッド", "ほかの端末の作業木と未送信分", "別コミットで取り込んだ同じ差分", "削除の権限"]


def git(repo, *args):
    # --no-optional-locks keeps "status" from rewriting the index of somebody else's worktree.
    return subprocess.run(["git", "--no-optional-locks", "-C", str(repo), *args], check=True,
                          capture_output=True, encoding="utf-8", errors="replace").stdout


def worktrees(repo):
    rows, row = [], {}
    for field in git(repo, "worktree", "list", "--porcelain", "-z").split("\0"):
        key, _, value = field.partition(" ")
        if key:
            row[key] = value
        elif row:
            rows.append(row)
            row = {}
    return rows


def unfinished(path):
    """What this worktree is in the middle of, and the branches that it will go back to."""
    folder = Path(git(path, "rev-parse", "--absolute-git-dir").strip())
    names = [name for name in UNFINISHED if (folder / name).exists()]
    held = [folder / "BISECT_START", folder / "rebase-merge" / "head-name", folder / "rebase-apply" / "head-name"]
    return names, [f.read_text(encoding="utf-8").strip().removeprefix("refs/heads/") for f in held if f.is_file()]


def history(repo, base, sha):
    """What would be lost or is not in the integration branch yet."""
    return {"unique_commits": int(git(repo, "rev-list", "--count", f"{base}..{sha}")),
            "unpublished_commits": int(git(repo, "rev-list", "--count", sha, "--not", "--remotes")),
            "unique_files": git(repo, "diff", "--name-only", f"{base}...{sha}").splitlines()}


def judge(used, kept):
    return {"class": "in_use" if used else "keep" if kept else "candidate", "reasons": used + kept}


def merged_or_not(facts):
    kept = [f"統合先に無いコミット {facts['unique_commits']}件"] if facts["unique_commits"] else []
    if facts["unpublished_commits"]:
        kept.append(f"どのリモート枝にも無いコミット {facts['unpublished_commits']}件")
    return kept


def inspect(repo, base, pulls=None):
    base_sha = git(repo, "rev-parse", "--verify", base + "^{commit}").strip()
    here = Path(git(repo, "rev-parse", "--show-toplevel").strip())
    # The local branch of the integration branch, whichever remote "base" is on.
    full = git(repo, "rev-parse", "--symbolic-full-name", base).strip()
    local_base = (full.removeprefix("refs/remotes/").partition("/")[2] if full.startswith("refs/remotes/")
                  else full.removeprefix("refs/heads/"))
    protected = {"main", base, local_base}
    stashed = [line.split(":")[0].split(" on ")[-1].removeprefix("On ")
               for line in git(repo, "stash", "list", "--format=%gs").splitlines()]
    loose = stashed.count("(no branch)")  # Made while detached, so no branch or worktree can be kept for it.
    related = lambda name, sha: [{"number": p["number"], "state": p["state"], "base": p["baseRefName"],
                                  "same_head": p["headRefOid"] == sha} for p in pulls or () if p["headRefName"] == name]
    # A state that is not known to be over counts as open.
    opened = lambda name: [f"Open PR #{p['number']}" for p in pulls or ()
                           if str(p["state"]).upper() not in ("CLOSED", "MERGED")
                           and name in (p["headRefName"], p["baseRefName"])]

    trees, checked_out = [], {}
    for number, tree in enumerate(worktrees(repo)):
        path = Path(tree["worktree"])
        branch = tree.get("branch", "").removeprefix("refs/heads/")
        if branch:
            checked_out.setdefault(branch, []).append(str(path))
        used = [reason for reason, true in (("主作業木", number == 0), ("この実行の作業木", path.exists() and path.samefile(here)),
                                            ("ロック中", "locked" in tree)) if true] + opened(branch)
        kept, facts = [], {}
        if not branch:
            kept.append("detached HEAD")
        try:
            states, held = unfinished(path)
            if states:
                kept.append(f"途中の操作: {'、'.join(states)}")
            for name in held:
                checked_out.setdefault(name, []).append(str(path))
            status = git(path, "status", "--porcelain", "--ignored", "--untracked-files=normal").splitlines()
            ignored = sum(line.startswith("!!") for line in status)
            if len(status) > ignored:
                kept.append(f"未コミット・未追跡 {len(status) - ignored}件")
            if ignored:
                kept.append(f"無視対象のファイル・フォルダー {ignored}件")
            facts = history(repo, base_sha, tree["HEAD"])
            kept += merged_or_not(facts)
        except (subprocess.CalledProcessError, OSError, KeyError):
            kept.append("状態を読めない")
        trees.append({"path": str(path), "head": tree.get("HEAD"), "branch": branch or None,
                      **judge(used, kept), **facts})

    branches = []
    refs = git(repo, "for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)", "refs/heads", "refs/remotes")
    for line in refs.splitlines():
        ref, sha, symbolic = line.split("\0")
        if symbolic:
            continue
        local = ref.startswith("refs/heads/")
        name = ref.removeprefix("refs/heads/") if local else ref.removeprefix("refs/remotes/")
        short = name if local else name.partition("/")[2]
        used = opened(short) + ([f"作業木で使用中 {len(checked_out[name])}件"] if local and name in checked_out else [])
        kept, facts = (["統合先・既定の枝"] if name in protected or short in protected else []), {}
        if local and name in stashed:
            kept.append("この枝で作った退避がある")
        try:
            facts = history(repo, base_sha, sha)
            kept += merged_or_not(facts)
        except subprocess.CalledProcessError:
            kept.append("状態を読めない")
        branches.append({"kind": "local" if local else "remote", "name": name, "head": sha,
                         "worktrees": checked_out.get(name, []) if local else [], "pulls": related(short, sha),
                         **judge(used, kept), **facts})

    return {"base": base, "base_sha": base_sha, "worktrees": trees, "branches": branches,
            "unchecked": UNCHECKED + ([f"detached で作った退避 {loose}件（どの作業のものかは分からない）"] if loose else [])
            + ([] if pulls and len(pulls) < LIMIT else ["関連PR"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=".")
    parser.add_argument("--base", required=True, help="integration branch, such as origin/main")
    parser.add_argument("--pulls", type=Path, help="output of the gh command in this file")
    args = parser.parse_args()
    pulls = json.loads(args.pulls.read_text(encoding="utf-8-sig")) if args.pulls else None
    keys = {"number", "state", "headRefName", "headRefOid", "baseRefName"}
    if pulls is not None and not (isinstance(pulls, list) and all(isinstance(p, dict) and keys <= p.keys() for p in pulls)):
        parser.error("--pulls must be a list with " + ", ".join(sorted(keys)))
    print(json.dumps(inspect(args.repo, args.base, pulls), indent=1))


if __name__ == "__main__":
    main()
