"""Synthetic checks only. No authentication, no checkout and no network."""
import json
import unittest
from check_d4 import inspect_record, unique_object

SHA = "a" * 40
TABLE = "docs/example/changes/issue2-move-table-production-r5.json"
DIGEST = "377468ddec4d41c7858fa336c264c4ab098ded038adf9d4d96ad7116bf32e635"
BASE = "e86af072c8de80e851b47fbf66c15f30e0994146"


def origin_pin(name):
    tag = "v0.2.0-canary." + name.removeprefix("canary")
    commit = "1" * 40 if name == "canary14" else "2" * 40
    return {"repository": "example-source/DEMO_AGENT-HARNESS-Pack", "tag": tag,
            "tag_commit_sha": commit, "assets": [{"name": tag + ".tar.gz", "sha256": "sha256:" + "1" * 64}]}


def records():
    return {step: [[path, "644 " + "c" * 64] for path in (
                "docs/records/acceptance-seed.md", ".demo-agent/records/acceptance-seed.json")]
            for step in ("before", "afterUpgrade", "afterRollback")}


def fixture(digest=DIGEST, base=BASE):
    ids = ("002-origin-works 003-records-kept 003-settings-kept 004-active-is-post "
           "004-post-works 004-origin-bundle-kept 004-in-place 005-active-is-origin "
           "005-settings-cmp 005-records-kept 005-origin-works-again").split()
    target = "sha256:" + "c" * 64

    def detail(step, name):
        if step in ("002-origin-works", "004-post-works", "005-origin-works-again"):
            return "status=0 checked=7 failed=0"
        if step == "004-active-is-post":
            return f"esm={target} expected={target}"
        if step == "005-active-is-origin":
            return "esm=sha256:" + ("d" if name == "canary14" else "e") * 64
        return ""

    return {
        "schema": "demo-agent.at-restructure-upgrade-083/v1",
        "rehearsal": False, "acceptance": True, "exit": 0,
        "precondition": {"ok": True, "present": True, "remainingFrom": [],
                         "tables": [TABLE], "tablePath": TABLE,
                         "tableSha256": digest, "baseCommit": base},
        "frozenMoveTable": {"path": TABLE, "sha256": digest, "baseCommit": base},
        "post": {"sourceSha": SHA, "c1": "b" * 40},
        "results": [
            {"origin": name, "exit": 0, "pin": origin_pin(name), "records": records(),
             "steps": [{"id": s, "ok": True, "detail": detail(s, name)} for s in ids],
             "smoke": {p: {"failed": 0, "checked": 7, "exit": 0} for p in ("origin", "post")}}
            for name in ("canary14", "canary15")
        ],
    }


class CheckD4(unittest.TestCase):
    def test_both_origins(self):
        self.assertEqual(inspect_record(fixture(), SHA), SHA)

    def test_legacy_is_explicit_and_cannot_mix(self):
        data = fixture()
        data["precondition"] = {"ok": True, "present": True, "remainingFrom": [],
                                "tables": ["issue1-move-table-production.json"]}
        with self.assertRaises(ValueError):
            inspect_record(data, SHA, legacy=True)
        del data["frozenMoveTable"]
        for row in data["results"]:
            del row["pin"], row["records"]
        with self.assertRaises(ValueError):
            inspect_record(data, SHA)
        self.assertEqual(inspect_record(data, SHA, legacy=True), SHA)

    def test_pin_must_be_current_and_complete(self):
        for key in ("path", "sha256", "baseCommit"):
            for side in ("precondition", "frozenMoveTable"):
                field = {"path": "tablePath", "sha256": "tableSha256"}.get(key, key) if side == "precondition" else key
                with self.subTest(side=side, field=field), self.assertRaises(ValueError):
                    data = fixture()
                    del data[side][field]
                    inspect_record(data, SHA)
        for data in (fixture("f" * 64), fixture(base="a" * 40)):
            with self.assertRaises(ValueError):
                inspect_record(data, SHA)

    def test_successful_step_cannot_report_abnormal_exit_or_error(self):
        for legacy in (False, True):
            for origin in (0, 1):
                for conflict in ({"exit": 1}, {"exit": -1}, {"exit": False},
                                 {"error": "step failed"}, {"exit": 0, "error": "step failed"}):
                    with self.subTest(legacy=legacy, origin=origin, conflict=conflict):
                        data = fixture()
                        if legacy:
                            data["precondition"] = {"ok": True, "present": True, "remainingFrom": [],
                                                    "tables": ["issue1-move-table-production.json"]}
                            del data["frozenMoveTable"]
                        step = data["results"][origin]["steps"][1]
                        step["exit"] = 0
                        self.assertEqual(inspect_record(data, SHA, legacy=legacy), SHA)
                        step.update(conflict)
                        with self.assertRaisesRegex(ValueError, step["id"]):
                            inspect_record(data, SHA, legacy=legacy)

    def test_origin_and_retention_evidence(self):
        for mutate in (
            lambda r: r.pop("pin"), lambda r: r.update(pin=origin_pin("canary15")),
            lambda r: r.pop("records"), lambda r: r["records"]["afterUpgrade"].pop(),
            lambda r: r["records"]["afterRollback"][0].__setitem__(1, "644 " + "f" * 64),
            lambda r: r["records"]["before"].append(r["records"]["before"][0]),
        ):
            data = fixture()
            mutate(data["results"][0])
            with self.assertRaises(ValueError):
                inspect_record(data, SHA)

    def test_distinct_origin_shas(self):
        data = fixture()
        data["results"][1]["pin"]["tag_commit_sha"] = data["results"][0]["pin"]["tag_commit_sha"]
        with self.assertRaises(ValueError):
            inspect_record(data, SHA)

    def test_distinct_origin_esm_digests(self):
        data = fixture()
        data["results"][1]["steps"][7]["detail"] = data["results"][0]["steps"][7]["detail"]
        with self.assertRaises(ValueError):
            inspect_record(data, SHA)

    def test_origin_sha_cannot_match_post(self):
        for post_key in ("sourceSha", "c1"):
            with self.subTest(post_key=post_key):
                data = fixture()
                data["results"][0]["pin"]["tag_commit_sha"] = data["post"][post_key]
                with self.assertRaises(ValueError):
                    inspect_record(data, SHA)

    def test_non_seed_user_records_must_be_kept(self):
        extra = ["docs/records/user-note.md", "644 " + "9" * 64]
        for phase, mutate in (
            ("afterUpgrade", lambda items: items.pop()),
            ("afterRollback", lambda items: items[-1].__setitem__(1, "644 " + "8" * 64)),
        ):
            with self.subTest(phase=phase):
                data = fixture()
                for p in ("before", "afterUpgrade", "afterRollback"):
                    data["results"][0]["records"][p].append(list(extra))
                mutate(data["results"][0]["records"][phase])
                with self.assertRaises(ValueError):
                    inspect_record(data, SHA)

    def reject(self, mutate, reason):
        data = fixture()
        mutate(data)
        with self.assertRaisesRegex(ValueError, reason):
            inspect_record(data, SHA)

    def test_seed_records_must_be_listed_before_upgrade(self):
        for index in (0, 1):
            with self.subTest(seed=index):
                def mutate(data):
                    for items in data["results"][0]["records"].values():
                        del items[index]
                self.reject(mutate, "利用者記録")

    def test_each_frozen_table_value_is_compared(self):
        for key, value in (("tablePath", "docs/example/changes/other.json"),
                           ("tableSha256", "f" * 64), ("baseCommit", "a" * 40)):
            with self.subTest(key=key):
                self.reject(lambda d: d["precondition"].update({key: value}), "r5と不一致")

    def test_origin_pin_source_tag_commit_and_asset_list(self):
        for key, value in (("repository", "example-source/other"), ("tag", "v0.2.0-canary.99"),
                           ("tag_commit_sha", "1" * 39), ("tag_commit_sha", "0" * 40),
                           ("assets", []), ("assets", 1)):
            with self.subTest(key=key, value=value):
                self.reject(lambda d: d["results"][0]["pin"].update({key: value}), "起点が不一致")

    def test_origin_asset_entries(self):
        good = "sha256:" + "2" * 64
        for case, asset in (
            ("not an object", "extra"),
            ("name type", {"name": 1, "sha256": good}),
            ("empty name", {"name": "", "sha256": good}),
            ("duplicate name", {"name": "v0.2.0-canary.14.tar.gz", "sha256": good}),
            ("digest type", {"name": "extra", "sha256": 1}),
            ("digest prefix", {"name": "extra", "sha256": "2" * 64}),
            ("digest length", {"name": "extra", "sha256": "sha256:" + "2" * 63}),
        ):
            with self.subTest(case=case):
                self.reject(lambda d: d["results"][0]["pin"]["assets"].append(asset), "起点の資産")

    def test_smoke_failure_count(self):
        for phase in ("origin", "post"):
            for failed in (1, False, 0.0):
                with self.subTest(phase=phase, failed=failed):
                    self.reject(lambda d: d["results"][0]["smoke"][phase].update(failed=failed), "動作確認")

    def test_smoke_checked_count_format(self):
        for checked in (7.0, True, 0, -1):
            with self.subTest(checked=checked):
                def mutate(data):
                    row = data["results"][0]
                    for run in row["smoke"].values():
                        run["checked"] = checked
                    for step in row["steps"]:
                        if step["id"] in ("002-origin-works", "004-post-works", "005-origin-works-again"):
                            step["detail"] = f"status=0 checked={checked} failed=0"
                self.reject(mutate, "動作確認")

    def test_smoke_checked_count_cannot_decrease(self):
        def mutate(data):
            row = data["results"][0]
            row["smoke"]["post"]["checked"] = 6
            next(s for s in row["steps"] if s["id"] == "004-post-works")["detail"] = "status=0 checked=6 failed=0"
        self.reject(mutate, "検査数が減っています")

    def test_record_row_format(self):
        value = "644 " + "9" * 64

        def add(row):
            def mutate(data):
                for items in data["results"][0]["records"].values():
                    items.append(row)
            return mutate

        data = fixture()
        add(["docs/records/user-note.md", value])(data)
        self.assertEqual(inspect_record(data, SHA), SHA)
        for case, row in (
            ("not a list", {"path": "extra", "value": value}),
            ("too long", ["extra", value, "more"]),
            ("path type", [1, value]),
            ("empty path", ["", value]),
            ("value type", ["extra", 1]),
            ("mode", ["extra", "888 " + "9" * 64]),
            ("digest length", ["extra", "644 " + "9" * 63]),
        ):
            with self.subTest(case=case):
                self.reject(add(row), "の記録が不正")

    def test_record_list_must_be_a_list(self):
        self.reject(lambda d: d["results"][0]["records"].update(before=1), "記録一覧がありません")

    def test_whole_record_shape_and_version(self):
        self.reject(lambda d: d.update(schema="demo-agent.at-restructure-upgrade-083/v2"), "詳細JSON")
        self.reject(lambda d: d.pop("schema"), "詳細JSON")
        for data in (None, [fixture()]):
            with self.subTest(data=type(data).__name__), self.assertRaisesRegex(ValueError, "詳細JSON"):
                inspect_record(data, SHA)

    def test_distinct_commit(self):
        with self.assertRaises(ValueError):
            inspect_record(fixture(), "b" * 40)

    def test_duplicate_key(self):
        with self.assertRaises(ValueError):
            json.loads('{"exit":1,"exit":0}', object_pairs_hook=unique_object)

    def test_invalid(self):
        cases = [
            ("rehearsal", lambda d: d.update(rehearsal=True)),
            ("no acceptance", lambda d: d.update(acceptance=False)),
            ("bad precondition", lambda d: d["precondition"].update(ok=False)),
            ("input error", lambda d: d["precondition"].update(inputError=True)),
            ("missing pin", lambda d: d.pop("frozenMoveTable")),
            ("legacy name", lambda d: d["precondition"].update(tables=[TABLE.split("/")[-1]])),
            ("mixed", lambda d: d["precondition"]["tables"].append("issue1-move-table-production.json")),
            ("empty move tables", lambda d: d["precondition"].update(tables=[])),
            ("non-production table", lambda d: d["precondition"].update(tables=["draft.json"])),
            ("duplicate move table", lambda d: d["precondition"]["tables"].extend(d["precondition"]["tables"])),
            ("no trial Pack", lambda d: d["post"].pop("c1")),
            ("only one origin", lambda d: d["results"].pop()),
            ("duplicate origin", lambda d: d["results"][1].update(origin="canary14")),
            ("failed", lambda d: d["results"][0].update(exit=1)),
            ("wrong type", lambda d: d.update(exit=False)),
            ("no steps", lambda d: d["results"][1].update(steps=[])),
            ("failed restore", lambda d: d["results"][1]["steps"][-1].update(ok=False)),
            ("mixed updated ESM", lambda d: d["results"][1]["steps"][3].update(
                detail="esm=sha256:" + "f" * 64 + " expected=sha256:" + "f" * 64)),
            ("wrong expected ESM", lambda d: d["results"][1]["steps"][3].update(
                detail="esm=sha256:" + "c" * 64 + " expected=sha256:" + "d" * 64)),
            ("no restore", lambda d: d["results"][0]["steps"][7].update(detail="esm=sha256:" + "c" * 64)),
            ("restore count", lambda d: d["results"][0]["steps"][-1].update(detail="status=0 checked=6 failed=0")),
            ("wrong count", lambda d: d["results"][1]["smoke"]["post"].update(checked=8)),
            ("zero checks", lambda d: d["results"][0]["smoke"]["post"].update(checked=0)),
            ("pack SHA", lambda d: d["post"].update(c1=SHA)),
            ("partial JSON", lambda d: d.pop("post")),
        ]
        for case, change in cases:
            with self.subTest(case=case):
                data = fixture()
                change(data)
                with self.assertRaises(ValueError):
                    inspect_record(data, SHA)


if __name__ == "__main__":
    unittest.main()
