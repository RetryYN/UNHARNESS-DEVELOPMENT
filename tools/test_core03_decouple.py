"""Standalone bundle tests for Layer C decoupling (#10 / #100 / #96 Phase 1.5)."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import development as dev
from process_plan import compile_plan
from process_route import revision, route
import supervisor_plan as sp
import test_development as cases

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "unharness"), *sys.path]):
    import test_gui_relay as gui

ROOT = Path(__file__).resolve().parents[1]

STANDALONE_SCRIPT = r"""
import json
from pathlib import Path
import sys

bundle = Path(sys.argv[1]).resolve()
fixtures = Path(sys.argv[2]).resolve()
sys.path[:0] = [str(bundle / "unharness"), str(bundle / "tools")]
repo_root = Path(sys.argv[3]).resolve()
assert all(repo_root not in Path(p).resolve().parents and Path(p).resolve() != repo_root for p in sys.path if p)

import runtime
import development
import supervisor_plan
from process_plan import compile_plan
from process_route import revision

# Ensure repo files are absent from the standalone bundle.
for absent in ("experiments", "docs", "HARNESS-POLICY.md", "ROADMAP.md"):
    assert not (bundle / absent).exists(), f"unexpected {absent}"

catalog = json.loads((fixtures / "process.json").read_text(encoding="utf-8"))
policy_path = fixtures / "HARNESS-POLICY.md"
roadmap_path = fixtures / "ROADMAP.md"
design_dir = fixtures / "design"

# 1. unharness/runtime.py standalone execution
work = fixtures / "work"
work.mkdir()
(work / "a.txt").write_text("hello", encoding="utf-8")
paths = [p.relative_to(work).as_posix() for p in runtime.input_paths(root=work, patterns=("*.txt",))]
assert paths == ["a.txt"], paths
base = runtime.baseline(root=work, patterns=("*.txt",))
assert len(base) == 64

plan = compile_plan(dict(project="standalone", reason="check", profile="Micro", risks=[]), catalog=catalog)
db_path = fixtures / "ledger.db"
ctrl = runtime.Control(db_path)
ticket = runtime.Ticket(
    "tenant", "contract", "standalone", "worker", "op-1", "run-1",
    revision(plan), base, "test", "v1", "res-1", "pool-1",
)
rows = [
    dict(id="1", run=ticket.run, plan=ticket.plan, step=s, start=3 * i, delivered=3 * i + 1, received=3 * i + 2)
    for i, s in enumerate(("scope", "spec", "red", "build"))
]
snap = dict(run=ticket.run, plan=ticket.plan, target="test", as_of=20, covered=list(plan["steps"]), attempts=rows)
ctrl.register(ticket)
ctrl.publish(ticket, plan, snap)
ctrl.limit(ticket, 1)
ctrl.grant(ticket, enabled=True, expires=runtime.now_ms() + 60_000)

marker = fixtures / "ran.txt"
cmd = ("-c", f"from pathlib import Path; Path({str(marker)!r}).write_text('ok', encoding='utf-8')")
recv = runtime.Receiver(
    db_path, "tenant", "contract", "standalone", "worker",
    verify=lambda: runtime.baseline(root=work, patterns=("*.txt",)),
    commands={"test": cmd},
    cwd=work,
    catalog=catalog,
)
out = recv.dispatch("op-1")
assert out["state"] == "finished" and out["code"] == 0, out
assert marker.read_text(encoding="utf-8") == "ok"

# 2. tools/development.py standalone binding / identity / inspect
task = dict(
    id="T-1", title="Check", state="open", priority=1,
    registered="2026-01-01T00:00:00+00:00", owners=["alice"],
    sources={"REQ": "v1"},
)
order = dict(
    run="r1", reference="REQ", root=str(work), base="0" * 40, head="0" * 40,
    paths=["a.txt"], target="test",
    config=dict(project="standalone", reason="check", profile="Micro", risks=[]),
)
# Inspect needs a real git repo for inspect_worktree; initialize a minimal one in fixtures/repo.
import subprocess
repo = fixtures / "repo"
repo.mkdir()
(repo / "a.txt").write_bytes(b"v1\n")
subprocess.check_call(["git", "init", "-q"], cwd=repo)
subprocess.check_call(["git", "config", "core.autocrlf", "false"], cwd=repo)
subprocess.check_call(["git", "config", "user.name", "UNHARNESS"], cwd=repo)
subprocess.check_call(["git", "config", "user.email", ""], cwd=repo)
subprocess.check_call(["git", "add", "a.txt"], cwd=repo)
subprocess.check_call(["git", "commit", "-q", "-m", "init"], cwd=repo)
head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
order.update(root=str(repo), base=head, head=head)

ident = development.identity(task, order, policy_path=policy_path, catalog=catalog)
expected_bind = development.binding(task, order, plan, policy_path=policy_path)
assert ident["run"] == expected_bind
assert ident["plan"] == revision(plan)
live = dict(
    enabled=True,
    expires=10**13,
    snapshot=dict(
        plan=ident["plan"], run=ident["run"], target="test", as_of=0,
        attempts=[], covered=ident["steps"],
    ),
    grants={},
)
result, dirty = development.inspect(task, order, live, 1, policy_path=policy_path, catalog=catalog)
assert not dirty and result["steps"]["scope"]["state"] == "unstarted", (dirty, result["steps"]["scope"])

# 3. tools/supervisor_plan.py standalone plan with feature depends_on resolution
board = dict(
    workers=["alice", "bob"],
    observed={},
    tasks=[
        dict(id="T-F1", title="Base", state="open", priority=1,
             registered="2026-01-01T00:00:00+00:00", owners=["alice"], feature="F-001"),
        dict(id="T-F2", title="Dependent", state="open", priority=0,
             registered="2026-01-01T00:00:00+00:00", owners=["bob"], feature="F-002"),
    ],
)
planned = supervisor_plan.plan(board, ["alice", "bob"], phase=1, roadmap_path=roadmap_path, design_dir=design_dir)
assert planned["assigned"] == {"alice": "T-F1"}, planned
assert any(r["reason"] == "dependency" and r["detail"] == "T-F1" for r in planned["excluded"]["T-F2"]), planned
assert planned["unplanned"] == [], planned

print("STANDALONE_OK")
"""


def _write_minimal_design(dest: Path) -> tuple[Path, Path]:
    design = dest / "design"
    features = design / "features"
    features.mkdir(parents=True)
    # Copy schema template and acceptance-stages from repo so minimal fixtures match exact schema.
    shutil.copyfile(ROOT / "docs/design/change.template.json", design / "change.template.json")
    shutil.copyfile(ROOT / "docs/design/acceptance-stages.json", design / "acceptance-stages.json")
    stages = json.loads((design / "acceptance-stages.json").read_text(encoding="utf-8"))
    area = next(iter(stages))
    stage = stages[area]["stage"]

    def make_feature(fid, num, deps):
        return {
            "id": fid,
            "source": f"UH-{num:02d}",
            "area": area,
            "title": f"Feature {num}",
            "need": f"R-{num:03d}",
            "actor": "利用者",
            "requirement": "要件",
            "challenge": "確認",
            "design": "設計",
            "check": "試験",
            "signal": "停止",
            "respond": "復旧",
            "depends_on": deps,
            "links": {
                "findings": [f"FND-{num:03d}"],
                "interfaces": [f"IF-{num:03d}"],
                "screens": [],
                "verification": {"method": "試験", "level": "受入", "technique": "同値"},
                "crud": {"C": [], "R": [], "U": [], "D": []},
            },
            "cases": [{
                "id": f"AT-{num:02d}",
                "title": f"Case {num}",
                "stage": stage,
                "action": "実行する",
                "expect": "完了",
                "observe": "観測",
                "diagnose": "診断",
                "system": [f"ST-{num:03d}"],
                "operations": [f"OT-{num:03d}"],
                "quality": ["NF-001"] if num == 1 else [],
            }],
        }

    (features / "F-001.json").write_text(json.dumps(make_feature("F-001", 1, []), ensure_ascii=False), encoding="utf-8")
    (features / "F-002.json").write_text(json.dumps(make_feature("F-002", 2, ["F-001"]), ensure_ascii=False), encoding="utf-8")
    (design / "quality.json").write_text(json.dumps([{
        "id": "NF-001", "title": "Q1", "intent": "意図", "criterion": "基準",
        "origin": "NR-001・P1", "design": "設計",
        "verification": {"method": "試験", "level": "受入", "technique": "同値"},
    }], ensure_ascii=False), encoding="utf-8")
    roadmap = dest / "ROADMAP.md"
    roadmap.write_text(
        "\n".join([
            "# Roadmap",
            "",
            "<!-- requirement-order:start -->",
            "| 機能 | 定義 | 実装 | 判断期限 | 実装・確認先 | 決めること | 遅らせた場合の損失 | 判断に使う証拠 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
            "| F-001 | P1 | P1 | 期限 | 先 | 問 | 損 | 証 |",
            "| F-002 | P1 | P1 | 期限 | 先 | 問 | 損 | 証 |",
            "<!-- requirement-order:end -->",
            "",
            "## 再編した機能を試す順序",
            "",
            "| 段階 | 確かめること | 機能 |",
            "| --- | --- | --- |",
            "| 1 | 基礎 | F-001・F-002 |",
            "| 2 | 確認2 | - |",
            "| 3 | 確認3 | - |",
            "| 4 | 確認4 | - |",
            "",
        ]),
        encoding="utf-8",
    )
    # Note: phase_members splits cells[2] on "・" and requires valid feature IDs, so place F-001..F-002 properly
    # and include F-003/F-004 across phases 1..4 to satisfy all 4 phases cleanly.
    (features / "F-003.json").write_text(json.dumps(make_feature("F-003", 3, []), ensure_ascii=False), encoding="utf-8")
    (features / "F-004.json").write_text(json.dumps(make_feature("F-004", 4, []), ensure_ascii=False), encoding="utf-8")
    (features / "F-005.json").write_text(json.dumps(make_feature("F-005", 5, []), ensure_ascii=False), encoding="utf-8")
    roadmap.write_text(
        "\n".join([
            "# Roadmap",
            "",
            "<!-- requirement-order:start -->",
            "| 機能 | 定義 | 実装 | 判断期限 | 実装・確認先 | 決めること | 遅らせた場合の損失 | 判断に使う証拠 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
            "| F-001 | P1 | P1 | 期限 | 先 | 問 | 損 | 証 |",
            "| F-002 | P1 | P1 | 期限 | 先 | 問 | 損 | 証 |",
            "| F-003 | P2 | P2 | 期限 | 先 | 問 | 損 | 証 |",
            "| F-004 | P3 | P3 | 期限 | 先 | 問 | 損 | 証 |",
            "| F-005 | P4 | P4 | 期限 | 先 | 問 | 損 | 証 |",
            "<!-- requirement-order:end -->",
            "",
            "## 再編した機能を試す順序",
            "",
            "| 段階 | 確かめること | 機能 |",
            "| --- | --- | --- |",
            "| 1 | 基礎 | F-001・F-002 |",
            "| 2 | 確認2 | F-003 |",
            "| 3 | 確認3 | F-004 |",
            "| 4 | 確認4 | F-005 |",
            "",
        ]),
        encoding="utf-8",
    )
    return roadmap, design


MANDATE_STANDALONE_SCRIPT = r"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from unittest.mock import patch

bundle = Path(sys.argv[1]).resolve()
fixtures = Path(sys.argv[2]).resolve()
repo_root = Path(sys.argv[3]).resolve()
sys.path[:0] = [str(bundle / "unharness"), str(bundle / "tools")]
assert all(repo_root not in Path(p).resolve().parents and Path(p).resolve() != repo_root for p in sys.path if p)
assert not (bundle / "docs").exists()

import development as dev
import runtime

catalog_path = fixtures / "process.json"
catalog_dict = json.loads(catalog_path.read_text(encoding="utf-8"))
policy_path = fixtures / "HARNESS-POLICY.md"

repo = fixtures / "mandate_repo"
repo.mkdir()
(repo / "a.txt").write_bytes(b"v1\n")
subprocess.check_call(["git", "init", "-q"], cwd=repo)
subprocess.check_call(["git", "config", "core.autocrlf", "false"], cwd=repo)
subprocess.check_call(["git", "config", "user.name", "UNHARNESS"], cwd=repo)
subprocess.check_call(["git", "config", "user.email", ""], cwd=repo)
subprocess.check_call(["git", "add", "a.txt"], cwd=repo)
subprocess.check_call(["git", "commit", "-q", "-m", "init"], cwd=repo)
head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

task_a = dict(
    id="A", title="Task A", state="open", priority=0,
    registered="2026-01-01T00:00:00+00:00", owners=["w0"],
    sources={"REQ": "v1"},
)
task_d = dict(
    id="D", title="Task D", state="open", priority=1,
    registered="2026-01-01T00:00:01+00:00", owners=["w0"],
    needs=["A"], sources={"REQ": "v1"},
)
base_cfg = dict(project="mandate", reason="check", profile="Micro", risks=[])
order_a = dict(run="rA", reference="REQ", root=str(repo), base=head, head=head,
               paths=["a.txt"], target="feedback", config=base_cfg)
order_d = dict(run="rD", reference="REQ", root=str(repo), base=head, head=head,
               paths=["a.txt"], target="scope", config=base_cfg)
id_a = dev.identity(task_a, order_a, policy_path=policy_path, catalog=catalog_dict)
id_d = dev.identity(task_d, order_d, policy_path=policy_path, catalog=catalog_dict)

attempts_a = [
    dict(
        plan=id_a["plan"], run=id_a["run"], step=s, id=f"a-{s}",
        start=3 * i, delivered=3 * i + 1, received=3 * i + 2,
        delivered_version="v1", received_version="v1",
    )
    for i, s in enumerate(id_a["steps"])
]
control_path = (fixtures / "control.json").resolve()
control = dict(
    board=dict(workers=["w0"], observed={"REQ": {"version": "v1", "reviewed": True}}, tasks=[task_a, task_d]),
    free=["w0"],
    orders={"A": order_a, "D": order_d},
    live={
        "A": dict(
            enabled=True, expires=10**13,
            snapshot=dict(plan=id_a["plan"], run=id_a["run"], target="feedback",
                          as_of=3 * len(id_a["steps"]), attempts=attempts_a, covered=id_a["steps"],
                          origin_ms=0),
            grants={},
        ),
        "D": dict(
            enabled=True, expires=10**13,
            snapshot=dict(plan=id_d["plan"], run=id_d["run"], target="scope",
                          as_of=0, attempts=[], covered=id_d["steps"], origin_ms=0),
            grants={"scope": dict(operation="d.scope.1", workers=["w0"], question="q1", remaining="scope")},
        ),
    },
)
control_path.write_text(json.dumps(control), encoding="utf-8")

db_path = fixtures / "gui.db"
with closing(sqlite3.connect(db_path)) as db:
    db.executescript('''
        CREATE TABLE gui_peers (scope TEXT, actor TEXT, family TEXT, route TEXT, expires INTEGER, channel TEXT, epoch INTEGER);
        CREATE TABLE gui_jobs (scope TEXT, operation TEXT, generation INTEGER, data TEXT);
        CREATE TABLE gui_origins (scope TEXT, sha TEXT, writers TEXT);
        CREATE TABLE gui_mandate_done (scope TEXT, request TEXT, run TEXT);
    ''')
    db.execute("INSERT INTO gui_peers VALUES (?,?,?,?,?,?,?)",
               ("s1", "w0", "family-w0", "r0", 10**13, "gui", 1))
    db.execute("INSERT INTO gui_mandate_done VALUES (?,?,?)", ("s1", "A", id_a["run"]))
    db.commit()

class Host:
    path = db_path
    scope = "s1"
    def development_path(self):
        return control_path
    def clock(self):
        return 1000

host = Host()

for cat in (catalog_dict, catalog_path):
    with runtime.transaction(db_path) as db:
        cur = dev.current(host, db, policy_path=policy_path, catalog=cat)
        states = {t["id"]: t["state"] for t in cur["board"]["tasks"]}
        assert states == {"A": "done", "D": "open"}, (cat, states)

        overlaid = dev.mandate_done_overlay(host, db, control, policy_path=policy_path, catalog=cat)
        ostates = {t["id"]: t["state"] for t in overlaid["tasks"]}
        assert ostates == {"A": "done", "D": "open"}, (cat, ostates)

    snap = dev.snapshot(host, policy_path=policy_path, catalog=cat)
    sstates = {t["id"]: t["state"] for t in snap["board"]["tasks"]}
    assert sstates == {"A": "done", "D": "open"}, (cat, sstates)

# Control: without explicit catalog, default docs/design/process.json is absent so A falls back to open.
with runtime.transaction(db_path) as db:
    cur_no_cat = dev.current(host, db, policy_path=policy_path)
    assert {t["id"]: t["state"] for t in cur_no_cat["board"]["tasks"]}["A"] == "open"
    ov_no_cat = dev.mandate_done_overlay(host, db, control, policy_path=policy_path)
    assert {t["id"]: t["state"] for t in ov_no_cat["tasks"]}["A"] == "open"

# prepare(..., starting=True, policy_path=..., catalog=...) and its returned verify(db, job, clock) pass for D.
with patch.object(dev, "check_clone", return_value="repo-d"):
    verify = dev.prepare(host, "d.scope.1", 1000, starting=True,
                         policy_path=policy_path, catalog=catalog_dict)
job = dict(
    operation="d.scope.1", generation=1, actor="w0", family="family-w0",
    channel="gui", purpose="work", stage="research", target=head, phase="offered",
    brief=dict(request="D", reference="REQ", scope=id_d["run"], remaining="scope",
               previous=None, question="q1"),
)
with runtime.transaction(db_path) as db:
    verify(db, job, host.clock)
assert job["process_step"] == "scope"

print("MANDATE_STANDALONE_OK")
"""


FEATURES_STANDALONE_SCRIPT = r"""
import json
from pathlib import Path
import subprocess
import sys

bundle = Path(sys.argv[1]).resolve()
fixtures = Path(sys.argv[2]).resolve()
repo_root = Path(sys.argv[3]).resolve()
sys.path[:0] = [str(bundle / "unharness"), str(bundle / "tools")]
assert all(repo_root not in Path(p).resolve().parents and Path(p).resolve() != repo_root for p in sys.path if p)
assert not (bundle / "docs").exists()
assert not (bundle / "experiments").exists()

import development as dev
from process_plan import compile_plan

ext_design = fixtures / "docs" / "design"
catalog_path = ext_design / "process.json"
catalog_dict = json.loads(catalog_path.read_text(encoding="utf-8"))
policy_path = fixtures / "HARNESS-POLICY.md"

repo = fixtures / "feat_repo"
repo.mkdir()
(repo / "a.txt").write_bytes(b"v1\n")
subprocess.check_call(["git", "init", "-q"], cwd=repo)
subprocess.check_call(["git", "config", "core.autocrlf", "false"], cwd=repo)
subprocess.check_call(["git", "config", "user.name", "UNHARNESS"], cwd=repo)
subprocess.check_call(["git", "config", "user.email", ""], cwd=repo)
subprocess.check_call(["git", "add", "a.txt"], cwd=repo)
subprocess.check_call(["git", "commit", "-q", "-m", "init"], cwd=repo)
head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

task = dict(
    id="T-F", title="Feature Task", state="open", priority=0,
    registered="2026-01-01T00:00:00+00:00", owners=["w0"],
    sources={"REQ": "v1"},
)
order = dict(
    run="rF", reference="REQ", root=str(repo), base=head, head=head,
    paths=["a.txt"], target="test",
    config=dict(project="feat-proj", reason="check", profile="Micro", risks=[], features=["F-001"]),
)

# 1. catalog=Path("ext_design/process.json") auto-derives design_dir = ext_design
plan_from_path = compile_plan(order["config"], catalog=catalog_path)
assert "F-001" in plan_from_path["features"] and "F-003" in plan_from_path["features"], plan_from_path["features"]
ident_path = dev.identity(task, order, policy_path=policy_path, catalog=catalog_path)
live_path = dict(
    enabled=True, expires=10**13,
    snapshot=dict(plan=ident_path["plan"], run=ident_path["run"], target="test",
                  as_of=0, attempts=[], covered=ident_path["steps"]),
    grants={},
)
res_path, dirty_path = dev.inspect(task, order, live_path, 1, policy_path=policy_path, catalog=catalog_path)
assert not dirty_path and res_path["steps"]["scope"]["state"] == "unstarted"

# 2. catalog=dict + explicit design_dir=ext_design produces identical plan and passes inspect
plan_from_dict = compile_plan(order["config"], catalog=catalog_dict, design_dir=ext_design)
assert plan_from_dict["features"] == plan_from_path["features"]
ident_dict = dev.identity(task, order, policy_path=policy_path, catalog=catalog_dict, design_dir=ext_design)
assert ident_dict == ident_path
res_dict, dirty_dict = dev.inspect(task, order, live_path, 1, policy_path=policy_path,
                                   catalog=catalog_dict, design_dir=ext_design)
assert not dirty_dict and res_dict["steps"]["scope"]["state"] == "unstarted"

print("FEATURES_STANDALONE_OK")
"""


class Core03DecoupleTests(unittest.TestCase):
    def test_standalone_bundle_without_repo_files(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "bundle"
            fixtures = root / "fixtures"
            fixtures.mkdir()
            for name in ("tools", "unharness"):
                shutil.copytree(ROOT / name, bundle / name, ignore=shutil.ignore_patterns("__pycache__", "test_*.py"))
            shutil.copyfile(ROOT / "docs/design/process.json", fixtures / "process.json")
            shutil.copyfile(ROOT / "HARNESS-POLICY.md", fixtures / "HARNESS-POLICY.md")
            _write_minimal_design(fixtures)
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", "-c", STANDALONE_SCRIPT, str(bundle), str(fixtures), str(ROOT)],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("STANDALONE_OK", proc.stdout)

    def test_default_binding_hash_unchanged(self):
        task = dict(
            id="T-1", title="Compat", state="open", priority=1,
            registered="2026-01-01T00:00:00+00:00", owners=["b", "a"],
            sources={"REQ": "v1"},
        )
        order = dict(
            run="r1", reference="REQ", root=str(ROOT), base="0" * 40, head="0" * 40,
            paths=["tools/development.py"], target="tgt",
            config=dict(project="compat", reason="check", profile="Micro", risks=[]),
        )
        plan = compile_plan(order["config"])
        fixed = {k: v for k, v in task.items() if k not in ("state", "priority")}
        fixed["owners"] = sorted(task["owners"])
        policy = hashlib.sha256((ROOT / "HARNESS-POLICY.md").read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        expected = "process:" + revision([fixed, order, revision(plan), policy])
        self.assertEqual(dev.binding(task, order, plan), expected)
        self.assertEqual(dev.binding(task, order, plan, policy_path=None), expected)
        self.assertEqual(dev.identity(task, order)["run"], expected)
        with TemporaryDirectory() as tmp:
            alt = Path(tmp) / "POLICY.md"
            alt.write_bytes(b"different policy\n")
            order_with_policy = dict(order, policy_path=str(alt))
            self.assertNotEqual(dev.binding(task, order_with_policy, plan), expected)
            self.assertEqual(
                dev.binding(task, order_with_policy, plan),
                dev.binding(task, order_with_policy, plan, policy_path=alt),
            )

    def test_route_missing_catalog_raises_without_fallback(self):
        plan = compile_plan(dict(project="x", reason="y", profile="Micro", risks=[]))
        snap = dict(plan=revision(plan), run="r", target="test", as_of=0, covered=list(plan["steps"]), attempts=[])
        with TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            with self.assertRaises(FileNotFoundError):
                route(plan, snap, catalog=missing)

    def _run_policy_toctou_case(self, mutate):
        sha = "a" * 40
        fixed = dict(
            inspect_worktree=lambda *a, **kw: ((), ()),
            check_roots=lambda *a: [],
            discover=lambda job: [],
            commits=lambda *a, **kw: set(),
            contributors=lambda data, *a: set(),
            check_clone=lambda data, key, start=False: dict(repository=key, clone_root=".", baseline=[])
            if start else key,
        )
        with TemporaryDirectory() as tmp:
            policy_path = Path(tmp) / "EXTERNAL-POLICY.md"
            policy_path.write_bytes(b"policy v1\n")
            patches = [patch.object(dev, name, value) for name, value in fixed.items()]
            patches.append(patch.dict(gui.ACTORS, {"w0": ("gemini", "family-w0")}))
            for p in patches:
                p.start()
            try:
                relay = gui.Relay()
                relay.setUp()
                try:
                    control_path = relay.path.with_name("supervisor.json").resolve()
                    data = cases.batch("A", ".", sha)
                    order, task = data["orders"]["A"], data["board"]["tasks"][0]
                    order["policy_path"] = str(policy_path)
                    data["board"]["workers"] = task["owners"] = data["free"] = ["w0"]
                    plan = dev.identity(task, order)
                    live = data["live"]["A"]
                    live["snapshot"].update(plan=plan["plan"], run=plan["run"], covered=plan["steps"],
                                            origin_ms=300, as_of=0)
                    live["grants"] = {s: dict(operation="none-" + s, workers=["nobody"], question="q1")
                                      for s in plan["steps"]}
                    live["grants"]["scope"].update(operation="scope.1", workers=["w0"], remaining="scope.1",
                                                   previous=None)
                    live["returns"] = {}
                    relay.now = max(relay.now, 300)
                    control_path.write_text(json.dumps(data), encoding="utf-8")
                    relay.host.use_development(control_path)

                    gui_task = gui.task_for("scope.1", dev.stage("scope"), sha)
                    brief = replace(gui.BRIEF, request="A", reference="issue-1", remaining="scope.1",
                                    previous=None, scope=live["snapshot"]["run"])
                    self.assertEqual(relay.offer(gui_task, "w0", brief)["state"], "reserved")
                    worker = relay.ui["w0"]
                    notice, = [n for n in worker.listen() if n["operation"] == "scope.1" and n["kind"] == "request"]
                    worker.ack(notice["seq"])

                    real_process = relay.host._process
                    mutated = {"done": False}
                    action = (lambda _p: None) if mutate is None else mutate

                    def hook(operation, *, starting, offers=None, source=None):
                        verify = real_process(operation, starting=starting, offers=offers, source=source)

                        def wrapped(db, job):
                            if starting and not mutated["done"]:
                                mutated["done"] = True
                                action(policy_path)
                            return verify(db, job)

                        return wrapped

                    with patch.object(relay.host, "_process", side_effect=hook):
                        if mutate is not None:
                            with self.assertRaisesRegex(ValueError, "changed development assignment"):
                                worker.start("scope.1", 1, sha, "q1")
                            self.assertTrue(mutated["done"])
                            self.assertNotIn("started", relay.host.status("scope.1"))
                        else:
                            started = worker.start("scope.1", 1, sha, "q1")
                            self.assertTrue(mutated["done"])
                            self.assertIn("run", started)
                            self.assertIn("started", relay.host.status("scope.1"))
                finally:
                    relay.doCleanups()
            finally:
                for p in reversed(patches):
                    p.stop()

    def test_external_policy_toctou_rejected_on_modify_and_delete(self):
        # 1. Modified after prepare() returns verify, before SQLite transaction starts.
        self._run_policy_toctou_case(lambda p: p.write_bytes(b"policy v2\n"))
        # 2. Deleted after prepare() returns verify, before SQLite transaction starts.
        self._run_policy_toctou_case(lambda p: p.unlink())
        # 3. Control: unchanged external policy succeeds and reaches started.
        self._run_policy_toctou_case(None)

    def test_standalone_mandate_done_propagates_policy_and_catalog(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "bundle"
            fixtures = root / "fixtures"
            fixtures.mkdir()
            for name in ("tools", "unharness"):
                shutil.copytree(ROOT / name, bundle / name, ignore=shutil.ignore_patterns("__pycache__", "test_*.py"))
            shutil.copyfile(ROOT / "docs/design/process.json", fixtures / "process.json")
            shutil.copyfile(ROOT / "HARNESS-POLICY.md", fixtures / "HARNESS-POLICY.md")
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", "-c", MANDATE_STANDALONE_SCRIPT,
                 str(bundle), str(fixtures), str(ROOT)],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("MANDATE_STANDALONE_OK", proc.stdout)

    def test_standalone_features_compile_and_inspect(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "bundle"
            fixtures = root / "fixtures"
            fixtures.mkdir()
            for name in ("tools", "unharness"):
                shutil.copytree(ROOT / name, bundle / name, ignore=shutil.ignore_patterns("__pycache__", "test_*.py"))
            shutil.copytree(ROOT / "docs/design", fixtures / "docs/design")
            shutil.copytree(ROOT / "docs/vmodel", fixtures / "docs/vmodel")
            shutil.copyfile(ROOT / "HARNESS-POLICY.md", fixtures / "HARNESS-POLICY.md")
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", "-c", FEATURES_STANDALONE_SCRIPT,
                 str(bundle), str(fixtures), str(ROOT)],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("FEATURES_STANDALONE_OK", proc.stdout)

    def test_external_catalog_path_missing_features_dir_never_falls_back_to_repo(self):
        # Even when the repo's own docs/design exists, passing an external catalog Path
        # must stay pinned to that catalog's parent directory and fail closed if features/ is removed.
        with TemporaryDirectory() as tmp:
            ext_docs = Path(tmp) / "docs"
            shutil.copytree(ROOT / "docs/design", ext_docs / "design")
            shutil.copytree(ROOT / "docs/vmodel", ext_docs / "vmodel")
            ext_catalog = ext_docs / "design" / "process.json"
            task = dict(id="A", state="open", priority=1, owners=["alice"], sources=["issue-1"])
            order = dict(
                run="r1",
                reference="issue-1",
                target="a" * 40,
                base="a" * 40,
                head="a" * 40,
                root=".",
                paths=["tools/"],
                config=dict(project="x", reason="y", profile="Micro", risks=[], features=["F-001"]),
            )
            # Succeeds while external features/ exists.
            ok_id = dev.identity(task, order, catalog=ext_catalog)
            self.assertIn("run", ok_id)
            # 1. Removing a single external feature file must fail closed.
            (ext_docs / "design" / "features" / "F-001.json").unlink()
            with self.assertRaises(ValueError):
                dev.identity(task, order, catalog=ext_catalog)
            with self.assertRaises(ValueError):
                compile_plan(order["config"], catalog=ext_catalog)
            # 2. Removing the entire external features/ directory must also fail closed,
            # never falling back to repo docs/design.
            shutil.rmtree(ext_docs / "design" / "features")
            with self.assertRaises(ValueError):
                dev.identity(task, order, catalog=ext_catalog)
            with self.assertRaises(ValueError):
                compile_plan(order["config"], catalog=ext_catalog)

    def test_tools_cli_and_imports_without_experiments(self):
        import os

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "bundle"
            for name in ("tools", "unharness"):
                shutil.copytree(ROOT / name, bundle / name, ignore=shutil.ignore_patterns("__pycache__", "test_*.py"))
            self.assertFalse((bundle / "experiments").exists())

            env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            env["PYTHONPATH"] = ""
            for script in ("pr_flow.py", "instruction_watch.py", "progress_sync.py", "worker_dispatch.py"):
                with self.subTest(script=script):
                    proc = subprocess.run(
                        [sys.executable, "-B", "-X", "utf8", str(bundle / "tools" / script), "--help"],
                        cwd=bundle,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

            check_imports = r"""
from pathlib import Path
import sys

bundle = Path(sys.argv[1]).resolve()
repo_root = Path(sys.argv[2]).resolve()
sys.path[:0] = [str(bundle / "unharness"), str(bundle / "tools")]
assert all(repo_root not in Path(p).resolve().parents and Path(p).resolve() != repo_root for p in sys.path if p)
assert not (bundle / "experiments").exists()

import instruction_watch
legacy_dir = bundle / "experiments" / "independent"
assert all(Path(p).resolve() != legacy_dir for p in sys.path if p), sys.path
import progress_sync
import pr_flow
import worker_dispatch
import issue_feed

assert "experiments" not in sys.modules
assert "gui_issue_feed" not in sys.modules
assert instruction_watch.pickup is issue_feed.pickup
for mod in (instruction_watch, progress_sync, pr_flow, worker_dispatch, issue_feed):
    mod_file = Path(mod.__file__).resolve()
    assert bundle in mod_file.parents, (mod.__name__, mod_file)
print("IMPORTS_OK")
"""
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", "-c", check_imports, str(bundle), str(ROOT)],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("IMPORTS_OK", proc.stdout)

    def test_issue_feed_shim_reexports_unharness(self):
        unharness_dir = str(ROOT / "unharness")
        shim_dir = str(ROOT / "experiments" / "independent")
        check_shim = r"""
import sys
unharness_dir, shim_dir = sys.argv[1], sys.argv[2]
sys.path.insert(0, shim_dir)
import gui_issue_feed
assert unharness_dir not in sys.path
sys.path.insert(0, unharness_dir)
import issue_feed
assert gui_issue_feed.pickup is issue_feed.pickup
assert gui_issue_feed._declaration is issue_feed._declaration
assert gui_issue_feed._item is issue_feed._item
assert gui_issue_feed.main is issue_feed.main
print("SHIM_OK")
"""
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", "-c", check_shim, unharness_dir, shim_dir],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("SHIM_OK", proc.stdout)

    def test_issue_feed_shim_keeps_preset_search_path(self):
        unharness_dir = str(ROOT / "unharness")
        shim_dir = str(ROOT / "experiments" / "independent")
        check_shim = r"""
import sys
unharness_dir, shim_dir = sys.argv[1], sys.argv[2]
sys.path[:0] = [unharness_dir, shim_dir]
before = list(sys.path)
import gui_issue_feed
assert sys.path == before, (before, sys.path)
print("SHIM_PATH_OK")
"""
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", "-c", check_shim, unharness_dir, shim_dir],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("SHIM_PATH_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
