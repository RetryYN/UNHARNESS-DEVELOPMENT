# Demonstration profile only. All pinned object IDs are synthetic.
"""④-Dと#8の記録をオフラインで照合。リンク先の確認、公開、移植は実行しない。"""
import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

from check_d4 import FROZEN, full_sha, inspect_record, require, unique_object
from snapshot import git_options, portable

SCHEMA = "readiness/v1"
UT = "https://github.com/example-source/DEMO_AGENT-HARNESS"
MIGRATION = "https://github.com/example-owner/DEMOAPP-MIGRATION"
PLACEMENT = "dev/docs/example/placement.md"
HOOKS = {
    "scripts/git-hooks/commit-msg": "afa9288e8d8fb723a44815dd8e0cb4d4125503a3",
    "scripts/git-hooks/pre-push": "9a8a99f7724400b3d0e4b1199725a571ebd0eddc",
}
# These files were retired after the frozen r2 input. A historical entry
# alone is insufficient. Verify the last change and the actual deletion.
RETIRED = {
    "docs/example/legacy-status.md":
        "f1fb1fbe1bfb7baf808f686b77f45f67a15f1923",
    "docs/example/legacy-selection.md":
        "39e5bb79607d26b74a112c9fb9cdb7845f2df178",
}
CHECKS = ("AC-079", *("AC-082" + x for x in "abcd"), *("AC-083" + x for x in "abcdefg"),
          "AT-RMAP-S04-001")
COMMENT = r"(?:#issuecomment-[1-9][0-9]*)?"
LINKS = {
    "upstream_url": re.escape(UT + "/issues/19") + COMMENT,
    "pack_url": re.escape(UT + "-Pack/releases/tag/") + r"[A-Za-z0-9][A-Za-z0-9._+-]*",
    "rehearsal_url": re.escape(MIGRATION + "/issues/8") + COMMENT,
}


def template():
    return {"schema": SCHEMA, "source_sha": "", "main_sha": "", "upstream_url": "",
            "accepted": dict.fromkeys(CHECKS, False),
            "pack_url": "", "pack_published": False, "pack_source_sha": "",
            "rehearsal_url": "", "rehearsal_passed": False, "rehearsal_sha": "",
            "links_and_sources_verified": False}


def missing(record):
    if not isinstance(record, dict) or record.get("schema") != SCHEMA:
        return ["record.schema"]
    errors = [key for key in ("source_sha", "main_sha", "pack_source_sha", "rehearsal_sha")
              if not full_sha(record.get(key))]
    if record.get("pack_source_sha") != record.get("source_sha"):
        errors.append("公開PackのSource-Commitと本体SHAが不一致")
    errors.extend(key for key, pattern in LINKS.items()
                  if not isinstance(record.get(key), str) or not re.fullmatch(pattern, record[key]))
    errors.extend(key for key in ("pack_published", "rehearsal_passed", "links_and_sources_verified")
                  if record.get(key) is not True)
    accepted = record.get("accepted")
    errors.extend(key for key in CHECKS if not isinstance(accepted, dict) or accepted.get(key) is not True)
    return errors


def path_key(path):
    require(isinstance(path, str), "移動パスが文字列ではありません")
    path.encode("utf-8")  # Reject unpaired surrogates from JSON escapes.
    return tuple(portable(part) for part in path.split("/"))


def parse_moves(raw, *, base=None):
    table = json.loads(raw, object_pairs_hook=unique_object)
    require(isinstance(table, dict) and set(table) == {"schema_version", "base_commit", "moves"}
            and type(table["schema_version"]) is int and table["schema_version"] == 1
            and full_sha(table["base_commit"]) and isinstance(table["moves"], list) and table["moves"],
            "本番移動表の形式が不正、または移動が0件です")
    require(base is None or table["base_commit"] == base, "本番移動表の基点が不一致です")
    endpoints = []
    previous = ""
    for move in table["moves"]:
        require(isinstance(move, dict) and set(move) == {"from", "to", "kind"}
                and move["kind"] in ("file", "dir"), "本番移動表の行が不正です")
        for field in ("from", "to"):
            key = path_key(move[field])
            require(key[0] not in (".git", ".demo-agent", ".claude", ".codex", ".github"),
                    "移動パスが保護領域を指しています")
            endpoints.append(key)
        require(previous < move["from"], "移動元に重複または並び順の不整合があります")
        previous = move["from"]
    endpoints.sort()
    for left, right in zip(endpoints, endpoints[1:]):
        require(left != right[:len(left)], "移動パスに衝突・包含関係があります")
    return table["moves"]


def verify_placement(text):
    parts = text.split("**凍結した表の一覧**")
    require(len(parts) == 2, "凍結した移動表の一覧を特定できません")
    lines = parts[1].strip().splitlines()
    require(lines[:2] == ["| 版 (表の file) | digest (git blob の sha256) | `base_commit` | 用途 | 凍結 |",
                          "|---|---|---|---|---|"], "移動表の一覧の形式が不正です")
    active = []
    for line in lines[2:]:
        if not line.strip().startswith("|"):
            break
        if "superseded" in line.lower() or "-move-table-production" not in line:
            continue
        cells = [cell.strip().strip("`") for cell in line.strip().split("|")[1:-1]]
        require(len(cells) == 5, "凍結した移動表の行が不正です")
        active.append(cells[:3])
    require(active == [[FROZEN["path"], FROZEN["sha256"], FROZEN["baseCommit"]]],
            "本体の現行移動表がr5と不一致または複数です")


def verify_hooks(entries):
    old = {path for path in entries if path.split("/")[0].casefold() == "scripts"}
    require(old == {"scripts", "scripts/git-hooks", *HOOKS}, "移動前のscriptsに互換hook以外が残るか欠落しています")
    for path, oid in HOOKS.items():
        require(entries[path] == ("100755", "blob", oid)
                and entries.get("dev/" + path, ())[:2] == ("100755", "blob"),
                "移動前の互換hookの内容・実行属性または転送先に不一致があります")


def verify_moves(read, source):
    entries, keys = {}, set()
    for row in read("ls-tree", "-r", "-t", "-z", "--full-tree", source).split("\0"):
        if not row:
            continue
        header, path = row.split("\t", 1)
        key = path_key(path)
        require(key not in keys, "移植元に正規化後のパス衝突があります")
        keys.add(key)
        entries[path] = tuple(header.split())

    def blob(path):
        entry = entries.get(path)
        require(entry and entry[0] in ("100644", "100755") and entry[1] == "blob",
                "移動表と凍結の記録は追跡済みの通常ファイルに限ります")
        return read("cat-file", "blob", entry[2])

    verify_placement(blob(PLACEMENT))
    raw = blob(FROZEN["path"])
    require(hashlib.sha256(raw.encode("utf-8")).hexdigest() == FROZEN["sha256"],
            "本体コミットの移動表のSHA256が不一致です")
    for move in parse_moves(raw, base=FROZEN["baseCommit"]):
        old, new, kind = move["from"], move["to"], move["kind"]
        if old == "scripts" and path_key(old) in keys:
            verify_hooks(entries)
        else:
            require(path_key(old) not in keys, "本体コミットに移動前のパスが残っています")
        require(new != FROZEN["path"] and not FROZEN["path"].startswith(new + "/"),
                "移動先が移動表と重なります")
        modes = ("040000",) if kind == "dir" else ("100644", "100755")
        if new in entries and entries[new][0] in modes:
            continue
        require(kind == "file" and old in RETIRED and new not in entries,
                "移動先が見つからないか種類が不一致です")
        last = read("log", "-1", "--format=%H", source, "--", old)
        require(last == RETIRED[old] and
                read("diff-tree", "--no-commit-id", "--name-status", "--no-renames", "-r",
                     last, "--", old) == "D\t" + old,
                "移動元の退役履歴を確認できません")


def verify_git(repo, source, expected_main, origins):
    git, options = git_options(repo.resolve(strict=True))

    def read(*args):
        data = subprocess.check_output(git + list(args), **options).decode("utf-8")
        # The pin covers the complete Git blob including its trailing newline.
        return data if args[:2] == ("cat-file", "blob") else data.rstrip("\n")

    refs = read("for-each-ref", "--format=%(refname) %(objectname)", "refs/remotes/origin/main",
                "refs/heads/main")
    heads = dict(row.split(" ") for row in refs.splitlines())
    ref = "refs/remotes/origin/main" if "refs/remotes/origin/main" in heads else "refs/heads/main"
    require(heads.get(ref) == expected_main, "mainの記録とローカル参照が不一致または参照なし")
    require(read("cat-file", "-t", source) == "commit" and read("cat-file", "-t", expected_main) == "commit",
            "本体またはmainのSHAがコミットを指していません")
    require(subprocess.call(git + ["merge-base", "--is-ancestor", source, expected_main], **options) == 0,
            "指定したmainに本体SHAが含まれることを確認できません")
    verify_moves(read, source)
    for row in origins:  # inspect_record has already validated both fixed origin names.
        path = f"dev/tests/fixtures/release-upgrade/{row['origin']}-pin.json"
        pin = json.loads(read("cat-file", "blob", f"{source}:{path}"), object_pairs_hook=unique_object)
        require(pin == row["pin"], "受入記録の起点が本体コミットの固定版と異なります")
    return ref


def assess(repo, evidence, record):
    errors = missing(record)
    if errors:
        return {"status": "hold", "missing_or_invalid": errors}
    try:
        sha = inspect_record(evidence, record["source_sha"])
        ref = verify_git(repo, sha, record["main_sha"], evidence["results"])
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError) as exc:
        reason = str(exc) if type(exc) is ValueError else "Git参照・履歴・移動表を読み取れません"
        return {"status": "hold", "missing_or_invalid": [reason]}
    return {"status": "records_consistent", "main_ref": ref,
            **{key: record[key] for key in ("source_sha", "main_sha", "rehearsal_sha", *LINKS)},
            "note": "公開・受入・リハーサルの根拠は人の確認記録です。リンク先の検証・移植は未実施です。"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", type=Path, help="未確認のひな形を新規作成")
    parser.add_argument("--repo", type=Path, help="最新のmainを含む本体のローカルミラー")
    parser.add_argument("--evidence", type=Path, help="受入試験の詳細JSON")
    parser.add_argument("--record", type=Path, help="根拠URLと照合結果を記入したひな形")
    args = parser.parse_args(argv)
    if args.template:
        if args.repo or args.evidence or args.record:
            parser.error("--template は単独で指定します")
        try:
            with args.template.open("x", encoding="utf-8") as out:
                print(json.dumps(template(), indent=2), file=out)
        except OSError:
            parser.error("ひな形を新規作成できません。既存ファイルは上書きしません")
        return 0
    if not (args.repo and args.evidence and args.record):
        parser.error("--repo、--evidence、--record が必要です")
    docs, errors = {}, []
    for name, path in (("record", args.record), ("evidence", args.evidence)):
        try:
            docs[name] = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
        except (OSError, ValueError, RecursionError):
            errors.append(name + " が未取得またはJSONが不正")
    if errors:
        if "record" in docs:
            errors.extend(missing(docs["record"]))
        result = {"status": "hold", "missing_or_invalid": errors}
    else:
        result = assess(args.repo, **docs)
    print(json.dumps(result, ensure_ascii=False))
    return int(result["status"] == "hold")


if __name__ == "__main__":
    raise SystemExit(main())
