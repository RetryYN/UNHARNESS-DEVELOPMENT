"""Exercise the read-only selector of this checkout and real SQLite writers."""
import copy
import importlib.util
import multiprocessing as mp
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

from reserve import Desk, ROOT, transaction
sys.path.append(str(ROOT / "experiments/pack"))
import source_repo

SHA, TARGET = "1" * 40, "2" * 40
PACK = "experiments/pack/README.md"
SHARED = "docs/design/reuse.md"
WORKERS = ["a", "b", "c"]


def selector(path):
    sys.path.insert(0, str(ROOT / "tools"))
    spec = importlib.util.spec_from_file_location("next_work", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def compete(db, script, gate, results, worker, previous, now):
    desk = Desk(db, selector(script), lambda: now)
    gate.wait(timeout=30)
    outcome = desk.reserve(worker + str(previous), "PR-14", worker, TARGET, now + 50, previous)
    results.put((worker, outcome))


class Reservations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.script = Path(tmp.name) / "next_work.py"
        shutil.copyfile(ROOT / "tools/next_work.py", cls.script)
        cls.module = selector(cls.script)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "leases.db"
        self.now = 10
        self.desk = Desk(self.path, self.module, lambda: self.now)
        paths = {"PR-14":[PACK, SHARED], "PR-19":["experiments/pack"], "PR-13":[SHARED.upper()],
                 "PR-18":["uncode"], "PR-20":["experiments/pack/recover_unit.py"]}
        self.grants = {k:dict(target=TARGET, paths=v, until=200) for k, v in paths.items()}
        self.board = dict(workers=WORKERS, observed={}, tasks=[
            dict(id=k, title=k, owners=WORKERS, state="open", priority=i,
                 registered="2026-12-01T00:00:00Z") for i, k in enumerate(paths)])
        self.version = 0
        self.update(self.board, self.grants, WORKERS, 2)

    def update(self, *args):
        self.version += 1
        self.assertEqual(self.desk.publish(*args, self.version), "published")

    def test_early_returns_observe_expiry(self):
        args = (self.board, self.grants, WORKERS, 2)
        for i, action in enumerate([
            lambda d: d.publish(*args, 2), lambda d: d.publish(*args, 1),
            lambda d: d.publish(self.board, {}, WORKERS, 2, 2),
            lambda d: d.publish(*args, 0), lambda d: d.stop("PR-14", None),
            lambda d: d.reserve("", "PR-14", "a", TARGET, 40),
            lambda d: d.write("PR-14", 2, "a", TARGET, PACK, "late"),
            lambda d: d.reserve("id", "PR-14", "a", TARGET, 40),
        ]):
            with self.subTest(case=i):
                self.now = 10
                d = Desk(self.path.parent / f"early{i}.db", self.module, lambda: self.now)
                d.publish(*args, 2)
                self.assertEqual(d.reserve("id","PR-14","a",TARGET,40), ("reserved_once",1))
                self.now = 50
                action(d)
                self.now = 20
                self.assertEqual(d.write("PR-14",1,"a",TARGET,PACK,"late"), "expired")
                with transaction(d.path) as db:
                    self.assertEqual(tuple(db.execute("SELECT version,capacity FROM board").fetchone()), (2,2))
                    self.assertEqual(db.execute("SELECT tick FROM observed").fetchone()[0], 50)

    def test_integer_bounds(self):
        limit = 2**63
        with self.assertRaises(ValueError):
            self.desk.publish(self.board,self.grants,WORKERS,limit,2)
        with self.assertRaises(ValueError):
            self.desk.publish(self.board,{"PR-14":dict(self.grants["PR-14"],until=limit)},WORKERS,2,2)
        self.assertEqual(self.desk.reserve("id","PR-14","a",TARGET,limit)[0], "invalid")
        self.assertEqual(self.desk.reserve("id","PR-14","a",TARGET,40,limit-1)[0], "invalid")
        self.assertEqual(self.desk.stop("PR-14",limit), 0)
        self.assertEqual(self.desk.write("PR-14",limit,"a",TARGET,PACK,"x"), "stale")

    def test_invalid_clock_preserves_tick_and_stop(self):
        self.desk.reserve("id","PR-14","a",TARGET,40)
        self.now = None
        self.desk.stop("missing",1)
        with transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT tick FROM observed").fetchone()[0], 10)
        for self.now in (None, True, -1, 2**63):
            self.assertEqual(self.desk.write("PR-14",1,"a",TARGET,PACK,"x"), "unavailable")
            self.assertEqual(self.desk.reserve("next","PR-18","b",TARGET,60)[0], "unavailable")
        self.assertEqual(self.desk.stop("PR-14",1), 1)

    def test_late_snapshot(self):
        self.update(self.board, {}, WORKERS, 2)
        desk = Desk(self.path, self.module, lambda: self.now)
        original = (self.board, self.grants, WORKERS, 2)
        self.assertEqual(desk.publish(*original, 1), "rejected")
        self.assertEqual(desk.publish(*original, 2), "rejected")
        self.assertEqual(desk.publish(self.board, {}, WORKERS, 1, 2), "rejected")
        self.assertEqual(desk.publish(self.board, {}, WORKERS, 2, 2), "unchanged")
        for invalid in (True, 0, 3.5, 2**63):
            self.assertEqual(desk.publish(*original, invalid), "rejected")
        args = ("id", "PR-14", "a", TARGET, 100)
        self.assertEqual(self.desk.reserve(*args)[0], "outside_grant")
        self.assertEqual(self.desk.write("PR-14", 1, "a", TARGET, PACK, "late"), "stale")

        self.assertEqual(desk.publish(*original, 3), "published")
        self.assertEqual(desk.reserve(*args), ("reserved_once", 1))
        self.assertEqual(desk.write("PR-14", 1, "a", TARGET, PACK, "new"), "written")

    def test_invalid_snapshot_without_leases(self):
        for board, free in [(dict(self.board, tasks="bad"), WORKERS), (self.board, ["unknown"]),
                            (self.board, ["a", "a"]), (self.board, None)]:
            with self.subTest(free=free), self.assertRaises(ValueError):
                self.update(board, {}, free, 2)
        self.assertEqual(self.desk.reserve("id","PR-14","a",TARGET,100), ("reserved_once",1))

    def race(self, previous):
        ctx = mp.get_context("spawn")
        gate, results = ctx.Barrier(3), ctx.Queue()
        ps = [ctx.Process(target=compete, args=(self.path, self.script, gate, results, w, previous, self.now))
              for w in WORKERS]
        for p in ps:
            p.start()
        for p in ps:
            p.join(timeout=40)
            self.assertEqual(p.exitcode, 0)
        replies = [results.get(timeout=3) for _ in ps]
        self.assertEqual(sorted(outcome for _, outcome in replies),
                         [("reserved_once", previous + 1), ("stale", None), ("stale", None)])
        return next(w for w, outcome in replies if outcome[0] == "reserved_once")

    def test_process_race_and_expiry_handoff(self):
        winner = self.race(0)
        self.assertEqual(self.desk.write("PR-14",1,winner,TARGET,PACK,"one"), "written")
        self.now = 60
        self.assertEqual(self.desk.write("PR-14",1,winner,TARGET,PACK,"late"), "expired")
        new = self.race(1)
        self.assertEqual(self.desk.write("PR-14",1,winner,TARGET,PACK,"late"), "expired")
        self.assertEqual(self.desk.write("PR-14",2,new,TARGET,PACK,"two"), "written")
        with transaction(self.path) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT value FROM writes ORDER BY rowid")], ["one","two"])

    def test_busy_owner_keeps_lease_even_when_capacity_drops(self):
        self.assertEqual(self.desk.reserve("id","PR-14","a",TARGET,100),("reserved_once",1))
        for state,free in [("open",["b"]),("reserved",WORKERS),("reserved",["b"])]:
            self.board["tasks"][0]["state"] = state
            self.update(self.board,self.grants,free,0)
            self.assertEqual(self.desk.write("PR-14",1,"a",TARGET,PACK,"ok"),"written")
            self.assertNotEqual(self.desk.reserve("dup","PR-14","b",TARGET,100,1)[0],"reserved_once")
            self.assertEqual(self.desk.reserve("new","PR-18","b",TARGET,100)[0],"capacity")
        self.update(self.board,self.grants,WORKERS,2)
        self.assertEqual(self.desk.reserve("dup","PR-14","b",TARGET,100,1)[0],"reserved")

    def test_reserved_still_checks_authority_and_dependencies(self):
        for reason in ["worker","owners","depends","upstream","deadline","extend","paths","target","withdrawn","done"]:
            with self.subTest(reason=reason):
                desk = Desk(self.path.parent / (reason+".db"), self.module, lambda: self.now)
                board, grants = copy.deepcopy((self.board,self.grants))
                row = board["tasks"][0]
                row.update(needs=["PR-13"], sources={"source":"v1"})
                board["tasks"][2]["state"] = "done"
                board["observed"]["source"] = {"version":"v1","reviewed":True}
                desk.publish(board,grants,WORKERS,2,1)
                self.assertEqual(desk.reserve("id","PR-14","a",TARGET,100),("reserved_once",1))
                row["state"] = "reserved"
                if reason == "worker":
                    board["workers"] = ["b","c"]
                    for task in board["tasks"]:
                        task["owners"] = ["b","c"]
                if reason == "owners": row["owners"] = ["b"]
                if reason == "depends": board["tasks"][2]["state"] = "open"
                if reason == "upstream": board["observed"]["source"]["reviewed"] = False
                if reason == "deadline": grants["PR-14"]["until"] -= 1
                if reason == "extend": grants["PR-14"]["until"] += 1
                if reason == "paths": grants["PR-14"]["paths"] = [PACK]
                if reason == "target": grants["PR-14"]["target"] = SHA
                if reason == "withdrawn": del grants["PR-14"]
                if reason == "done": row["state"] = "done"
                desk.publish(board,grants,["b"],2,2)
                self.assertEqual(desk.write("PR-14",1,"a",TARGET,PACK,"late"),"stale")

    def test_lost_reply_and_stop(self):
        args = ("id", "PR-14", "a", TARGET, 100)
        self.desk.reserve(*args)  # drop the response and open a new connection
        restarted = Desk(self.path, self.module, lambda: self.now)
        self.assertEqual(restarted.reserve(*args), ("replay",1))
        self.assertEqual(restarted.reserve("id","PR-14","c",TARGET,100)[0], "request_conflict")
        self.assertEqual(restarted.reserve("bad","PR-14","b",TARGET,100,1)[0], "reserved")
        self.assertEqual(restarted.stop("PR-14",1), 1)
        self.assertEqual(restarted.write("PR-14",1,"a",TARGET,PACK,"late"), "stale")
        self.assertEqual(restarted.reserve("new","PR-14","b",TARGET,150,1), ("reserved_once",2))
        self.assertEqual(restarted.stop("PR-14",1), 0)
        self.assertEqual(restarted.reserve(*args), ("replay",1))
        self.assertEqual(restarted.reserve("old","PR-14","c",TARGET,180,1)[0], "stale")
        with transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM leases WHERE state='pending'").fetchone()[0],1)

    def test_worker_slot_and_clock_rollback(self):
        self.assertEqual(self.desk.reserve("old","PR-14","a",TARGET,40),("reserved_once",1))
        self.assertEqual(self.desk.reserve("other","PR-18","a",TARGET,80)[0],"worker_busy")
        self.now = 40
        self.assertEqual(self.desk.reserve("different","PR-19","b",TARGET,80),("reserved_once",1))
        self.now = 30
        self.assertNotEqual(self.desk.write("PR-14",1,"a",TARGET,PACK,"late"), "written")
        self.assertEqual(self.desk.write("PR-19",1,"b",TARGET,PACK,"ok"), "written")

    def test_replay_after_expiry_is_a_receipt_only(self):
        args = ("id","PR-14","a",TARGET,40)
        self.assertEqual(self.desk.reserve(*args),("reserved_once",1))
        self.now = 50
        self.assertEqual(self.desk.reserve(*args),("replay",1))
        self.now = 20
        self.assertEqual(self.desk.write("PR-14",1,"a",TARGET,PACK,"late"),"expired")

    def test_old_grant_does_not_reappear_after_revocation(self):
        self.desk.reserve("old","PR-14","a",TARGET,40)
        self.update(self.board,{},WORKERS,2)
        self.update(self.board,self.grants,WORKERS,2)
        self.assertNotEqual(self.desk.write("PR-14",1,"a",TARGET,PACK,"late"), "written")

    def test_real_diff_overlap(self):
        # Three changes branch from one base and a fourth continues the third, all in a real repository.
        repo = source_repo.create(self.path.parent / "changes")
        def change(name, parent, *paths):
            return source_repo.commit(repo, {p: (name + p).encode() for p in (SHARED, *paths)}, parent)
        def paths(base, head):
            return source_repo.git(repo, "diff", "--name-only", base, head).decode().splitlines()
        base_sha = change("base", None, PACK, "experiments/issuer/issuer.ts", "unrelated.md")
        parent = change("PR-19", base_sha, PACK, "experiments/pack/stale_backup.py")
        issuer = change("PR-13", base_sha, "experiments/issuer/issuer.ts", "experiments/issuer/trial.ts")
        pins = change("PR-14", base_sha, PACK, "experiments/pack/dependencies.py")
        child = change("PR-20", parent, PACK, "experiments/pack/recover_unit.py")
        for name, base, head in [
            ("PR-13",base_sha,issuer),
            ("PR-14",base_sha,pins),
            ("PR-19",base_sha,parent),
            ("PR-20",parent,child),
        ]:
            self.grants[name]["paths"] = paths(base,head)
            self.grants[name]["target"] = head
        def take(task, worker):
            return self.desk.reserve(task,task,worker,self.grants[task]["target"],60)
        self.assertIn(PACK, set(self.grants["PR-14"]["paths"]) & set(self.grants["PR-19"]["paths"]))
        self.assertEqual(self.grants["PR-13"]["paths"],
                         [SHARED, "experiments/issuer/issuer.ts", "experiments/issuer/trial.ts"])
        self.assertEqual(self.grants["PR-20"]["paths"], [SHARED, PACK, "experiments/pack/recover_unit.py"])
        self.update(self.board,self.grants,WORKERS,2)
        for first, second in [("PR-14","PR-19"),("PR-19","PR-20")]:
            self.assertEqual(take(first,"a"),("reserved_once",1))
            for task in ["PR-13",second]:
                self.assertEqual(take(task,"b"),("overlap",first))
            self.desk.stop(first,1)
        self.assertEqual(take("PR-20","b"),("reserved_once",1))

    def test_scope_aliases_and_version_change(self):
        for path in ("../x", "x/../y", "/x", "C:/x", "x.", ".git/config", "NUL"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.desk.write("PR-14",1,"a",TARGET,path,"invalid")
        self.assertEqual(self.desk.reserve("first","PR-14","a",TARGET,80),("reserved_once",1))
        self.assertEqual(self.desk.write("PR-14",1,"a",TARGET,SHARED.upper().replace("/",chr(92)),"ok"),
                         "written")
        self.grants["PR-14"]["target"] = SHA
        self.update(self.board,self.grants,WORKERS,2)
        self.assertEqual(self.desk.write("PR-14",1,"a",TARGET,PACK,"old"),"stale")
        self.assertEqual(self.desk.reserve("second","PR-14","b",SHA,90,1),("reserved_once",2))
        self.assertEqual(self.desk.write("PR-14",2,"b",SHA,PACK,"new"),"written")

    def test_shared_scope_order_and_capacity(self):
        def take(i, worker):
            return self.desk.reserve(str(i), "PR-"+str(i), worker, TARGET, 150)
        self.assertEqual(self.module.select(self.board, ["a"])["assigned"]["a"], "PR-14")
        self.assertEqual(take(14,"a"), ("reserved_once",1))
        self.assertEqual(take(19,"b"), ("overlap","PR-14"))
        self.assertEqual(take(13,"b"), ("overlap","PR-14"))
        self.assertEqual(take(18,"b"), ("reserved_once",1))
        self.assertEqual(take(20,"c")[0], "capacity")
        self.desk.stop("PR-14",1)
        self.assertEqual(take(19,"c"), ("reserved_once",1))
        self.assertEqual(take(20,"a"), ("overlap","PR-19"))
        self.desk.stop("PR-19",1)
        self.assertEqual(take(20,"a"), ("reserved_once",1))

    def test_current_board_rechecked_and_writes_fenced(self):
        args = ("id","PR-14","a",TARGET,100)
        self.board["tasks"][0]["needs"] = ["PR-13"]
        self.update(self.board,self.grants,WORKERS,2)
        self.assertEqual(self.desk.reserve(*args)[0],"dependency")
        self.board["tasks"][2]["state"] = "done"
        self.update(self.board,self.grants,WORKERS,2)
        self.assertEqual(self.desk.reserve("x","PR-14","a","0"*40,100)[0],"outside_grant")
        self.assertEqual(self.desk.reserve("x","PR-14","a",TARGET,201)[0],"deadline")
        self.assertEqual(self.desk.reserve(*args),("reserved_once",1))
        self.assertEqual(self.desk.write("PR-14",1,"b",TARGET,PACK,"wrong"),"stale")
        self.assertEqual(self.desk.write("PR-14",1,"a",TARGET,"uncode/x","wrong"),"outside_scope")
        with self.assertRaises(ValueError):
            self.desk.write("PR-14",1,"a",TARGET,"uncode/../"+PACK,"wrong")
        self.update(self.board,{},WORKERS,2)
        self.assertEqual(self.desk.write("PR-14",1,"a",TARGET,PACK,"revoked"),"stale")


if __name__ == "__main__":
    unittest.main()
