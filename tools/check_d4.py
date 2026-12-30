"""④-D の受入 JSON をローカルで検査する。通信・書き込み・移植は行わない。"""
import argparse
import json
import re
import sys
from pathlib import Path

SCHEMA = "demo-agent.at-restructure-upgrade-083/v1"
# Synthetic pins. Never derive trust from the record under test.
FROZEN = {
    "path": "docs/example/changes/issue2-move-table-production-r5.json",
    "sha256": "377468ddec4d41c7858fa336c264c4ab098ded038adf9d4d96ad7116bf32e635",
    "baseCommit": "e86af072c8de80e851b47fbf66c15f30e0994146",
}
ORIGINS = {"canary14", "canary15"}
STEPS = {
    "002-origin-works",
    "003-records-kept", "003-settings-kept",
    "004-active-is-post", "004-post-works", "004-origin-bundle-kept", "004-in-place",
    "005-active-is-origin", "005-settings-cmp", "005-records-kept", "005-origin-works-again",
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "JSONのキーが重複しています")
        result[key] = value
    return result


def successful(row, *, exit_required=True):
    code = row.get("exit", None if exit_required else 0)
    return type(code) is int and code == 0 and "error" not in row


def full_sha(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{40}", value)) and value != "0" * 40


def by_name(rows, key, expected):
    require(isinstance(rows, list) and len(rows) == len(expected), key + " の件数が不一致です")
    require(all(isinstance(r, dict) and isinstance(r.get(key), str) for r in rows),
            key + " の形式が不正です")
    result = {r[key]: r for r in rows}
    require(set(result) == expected, key + " が欠落、重複または未知の形式です")
    return result


def verify_origin(name, row):
    """Check the actual origin and consumer-owned record files across both transitions."""
    pin = row.get("pin")
    tag = "v0.2.0-canary." + name.removeprefix("canary")
    require(isinstance(pin, dict) and pin.get("repository") == "example-source/DEMO_AGENT-HARNESS-Pack"
            and pin.get("tag") == tag and full_sha(pin.get("tag_commit_sha"))
            and isinstance(pin.get("assets"), list) and pin["assets"], name + " の起点が不一致です")
    seen = set()
    for asset in pin["assets"]:
        require(isinstance(asset, dict) and isinstance(asset.get("name"), str) and asset["name"]
                and asset["name"] not in seen and isinstance(asset.get("sha256"), str)
                and re.fullmatch(r"sha256:[a-f0-9]{64}", asset["sha256"]), "起点の資産が不正です")
        seen.add(asset["name"])
    records = row.get("records")
    require(isinstance(records, dict), name + " の保持記録がありません")
    seeds = ("docs/records/acceptance-seed.md", ".demo-agent/records/acceptance-seed.json")
    before = None
    for phase in ("before", "afterUpgrade", "afterRollback"):
        items = records.get(phase)
        require(isinstance(items, list), name + " の記録一覧がありません")
        files = {}
        for item in items:
            require(isinstance(item, list) and len(item) == 2 and isinstance(item[0], str)
                    and item[0] and item[0] not in files and isinstance(item[1], str)
                    and re.fullmatch(r"[0-7]{1,3} [a-f0-9]{64}", item[1]), name + " の記録が不正です")
            files[item[0]] = item[1]
        if before is None:
            before = files
        require(all(key in before for key in seeds)
                and all(files.get(key) == value for key, value in before.items()),
                name + " の利用者記録が欠落または変更されています")


def inspect_record(data, expected_sha, *, legacy=False):
    require(isinstance(data, dict) and data.get("schema") == SCHEMA, "本番の詳細JSONが必要です")
    require(data.get("rehearsal") is False and data.get("acceptance") is True and successful(data),
            "試行、未判定、または受入に失敗した記録です")
    pre = data.get("precondition")
    require(isinstance(pre, dict) and pre.get("ok") is True and pre.get("present") is True
            and pre.get("remainingFrom") == [], "再編前のパスが残るか、前提条件が未確認です")
    tables = pre.get("tables")
    common = {"present", "ok", "remainingFrom", "tables"}
    if legacy:
        require(set(pre) == common and "frozenMoveTable" not in data
                and isinstance(tables, list) and tables and all(
                    isinstance(name, str) and re.fullmatch(r"issue[0-9]+-move-table-production[^/\\]*\.json", name)
                    for name in tables) and len(set(tables)) == len(tables), "旧形式の移動表一覧が不正です")
    else:
        require(set(pre) == common | {"tablePath", "tableSha256", "baseCommit"}
                and tables == [FROZEN["path"]] and pre["tablePath"] == FROZEN["path"]
                and pre["tableSha256"] == FROZEN["sha256"] and pre["baseCommit"] == FROZEN["baseCommit"]
                and data.get("frozenMoveTable") == FROZEN, "本番移動表のパス・SHA256・基点がr5と不一致です")
    post = data.get("post")
    require(isinstance(post, dict), "post がありません")
    sha = post.get("sourceSha")
    require(full_sha(post.get("c1")), "受入試験用の一時PackのSHAが不正です")
    require(full_sha(sha) and sha != post["c1"], "本体SHAが不正です")
    require(sha == expected_sha, "別途確認した本体SHAと一致しません")
    post_digests = set()
    origin_digests = set()
    origin_shas = set()
    for name, row in by_name(data.get("results"), "origin", ORIGINS).items():
        require(successful(row), name + " の実行結果が不正です")
        if not legacy:
            verify_origin(name, row)
            origin_sha = row["pin"]["tag_commit_sha"]
            require(origin_sha not in (sha, post["c1"]), name + " の開始版SHAが更新先と重複しています")
            origin_shas.add(origin_sha)
        steps = by_name(row.get("steps"), "id", STEPS)
        for step, result in steps.items():
            require(result.get("ok") is True and successful(result, exit_required=False),
                    name + " の " + step + " が未達または実行結果が不正です")
        smoke = row.get("smoke")
        require(isinstance(smoke, dict), name + " の動作確認がありません")
        for phase in ("origin", "post"):
            run = smoke.get(phase)
            require(isinstance(run, dict) and successful(run) and type(run.get("failed")) is int
                    and run["failed"] == 0 and type(run.get("checked")) is int
                    and run["checked"] > 0, name + " の動作確認に失敗または検査ゼロです")
        require(smoke["post"]["checked"] >= smoke["origin"]["checked"], name + " の検査数が減っています")
        for step, phase in (("002-origin-works", "origin"), ("004-post-works", "post"),
                            ("005-origin-works-again", "origin")):
            detail = f"status=0 checked={smoke[phase]['checked']} failed=0"
            require(steps[step].get("detail") == detail, name + " の " + step + " の詳細と検査件数が不一致")
        post_detail = steps["004-active-is-post"].get("detail")
        origin_detail = steps["005-active-is-origin"].get("detail")
        post_match = isinstance(post_detail, str) and re.fullmatch(
            r"esm=(sha256:[a-f0-9]{64}) expected=\1", post_detail)
        origin_match = isinstance(origin_detail, str) and re.fullmatch(r"esm=(sha256:[a-f0-9]{64})", origin_detail)
        require(post_match and origin_match and post_match[1] != origin_match[1],
                name + " の更新先または復旧先の識別値が不正です")
        post_digests.add(post_match[1])
        origin_digests.add(origin_match[1])
    require(len(post_digests) == 1, "両起点が別の更新先を検査しています")
    if not legacy:
        require(len(origin_shas) == len(ORIGINS), "両起点の開始版SHAが重複しています")
    require(len(origin_digests) == len(ORIGINS), "両起点の復旧先の識別値が重複しています")
    return sha


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path, help="--evidence で保存した詳細JSON")
    parser.add_argument("--source-sha", required=True, help="入力元の受入記録から別途確認した完全なSHA")
    parser.add_argument("--legacy", action="store_true", help="旧形式の記録だけを比較。本番判定には使えません")
    args = parser.parse_args()
    try:
        data = json.loads(args.evidence.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
        sha = inspect_record(data, args.source_sha, legacy=args.legacy)
    except (OSError, ValueError) as error:
        print("保留:", error, file=sys.stderr)
        return 1
    print("旧形式の比較のみ（本番判定の対象外）:" if args.legacy else "両起点のJSON照合済み:", sha)
    print("移植の可否は未判定です。出所・全受入・main包含・Pack公開と復旧の予行を確認してください。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
