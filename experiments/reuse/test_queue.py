"""Optional probe against an external LiteQueue source directory, no installation.

Python 3.12+ with LF source files from
https://github.com/litements/litequeue/tree/9e286af166f1c483057e28ab5fb45e1c38943f21/src/litequeue
Run: python3 -I -S -B experiments/reuse/test_queue.py /path/to/src/litequeue
Only the two verified files are copied to a fresh directory. No product DB is used.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event
import unittest


FILES = {
    "__init__.py": "fa69f7b2fc71f7289fdd9f7e68fc2f3722ad456653fee4192a26a8b6895081c4",
    "migrations.py": "caad8b93db71010b36ed3d5148bc0d1d9749763996b3153204f649827f7a4af9",
}


def probe(source, root):
    package = root / "litequeue"
    package.mkdir()
    for name, digest in FILES.items():
        data = (source / name).read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError(f"unexpected source version: {name}")
        (package / name).write_bytes(data)
    sys.path.insert(0, str(root))
    from litequeue import IdempotencyConflict, LiteQueue

    from litequeue.migrations import MIGRATIONS

    class QueueProbe(unittest.TestCase):
        def test_legacy_claim_can_be_popped_after_upgrade(self):
            db = root / "upgrade.db"
            stamp = 1700000000000000001
            with closing(sqlite3.connect(db)) as raw, raw:
                for statement in MIGRATIONS[1]:
                    raw.execute(statement)
                raw.executemany(
                    'INSERT INTO "Queue"(data,message_id,status,in_time,lock_time,done_time) '
                    'VALUES(?,?,?,?,?,?)',
                    [("running", "01", 1, stamp, stamp, None),
                     ("waiting", "02", 0, stamp, None, None),
                     ("finished", "03", 2, stamp, stamp, stamp)])
            with closing(LiteQueue(db)) as q:
                self.assertEqual(q.ready_count(), 2)
                self.assertEqual((q.locked_count(), q.done_count()), (0, 1))
                legacy = q.get("01")
                self.assertEqual((legacy.lock_time, legacy.claim_id, legacy.idempotency_key),
                                 (None, 0, None))
                self.assertEqual(legacy.in_time, stamp - 1)
                again = q.pop()
                self.assertEqual((again.message_id, again.claim_id), ("01", 1))

        def test_empty_queue_can_have_active_work(self):
            with closing(LiteQueue(root / "active.db")) as q:
                q.put("running")
                q.pop()
                self.assertTrue(q.empty())
                self.assertEqual((q.qsize(), q.active_count()), (0, 1))

        def test_replay_conflict_and_pruning(self):
            db = root / "requests.db"
            with closing(LiteQueue(db)) as left, closing(LiteQueue(db)) as right:
                start = Barrier(2, timeout=5)

                def submit(q):
                    start.wait()
                    return q.put("inspect", idempotency_key="account-A/request-1")

                with ThreadPoolExecutor(2) as workers:
                    first, replay = workers.map(submit, (left, right))
                self.assertEqual(first.message_id, replay.message_id)
                self.assertEqual(left.stored_count(), 1)
                with self.assertRaises(IdempotencyConflict):
                    right.put("changed", idempotency_key="account-A/request-1")
                self.assertEqual(left.get(first.message_id).data, "inspect")
                current = left.pop()
                self.assertTrue(left.done(first.message_id, claim_id=current.claim_id))
            with closing(LiteQueue(db)) as reopened:
                same = reopened.put("inspect", idempotency_key="account-A/request-1")
                self.assertEqual(same.message_id, first.message_id)
                reopened.prune()
                late = reopened.put("inspect", idempotency_key="account-A/request-1")
                self.assertNotEqual(late.message_id, first.message_id)
                self.assertEqual(reopened.ready_count(), 1)

        def test_ready_limit_is_not_execution_capacity(self):
            with closing(LiteQueue(root / "capacity.db", maxsize=1)) as q:
                q.put("first")
                self.assertTrue(q.full())
                q.pop()
                self.assertFalse(q.full())
                q.put("second")
                q.pop()
                self.assertEqual(q.locked_count(), 2)

        def test_claim_expiry_is_not_worker_exit(self):
            db = root / "claims.db"
            claimed, finish = Event(), Event()
            with closing(LiteQueue(db)) as q, closing(LiteQueue(db)) as old:
                message = q.put("task")

                def work():
                    task = old.pop()
                    claimed.set()
                    finish.wait(timeout=10)
                    return old.done(task.message_id, claim_id=task.claim_id)

                with ThreadPoolExecutor(1) as pool:
                    prior = pool.submit(work)
                    try:
                        self.assertTrue(claimed.wait(timeout=5))
                        self.assertEqual(q.retry_expired(threshold_seconds=0), 1)
                        next_claim = q.pop()
                        self.assertEqual(next_claim.message_id, message.message_id)
                        self.assertFalse(prior.done())
                    finally:
                        finish.set()
                    self.assertFalse(prior.result())
                self.assertTrue(q.done(message.message_id, claim_id=next_claim.claim_id))
                self.assertFalse(q.done(message.message_id, claim_id=next_claim.claim_id))

    print("Python", sys.version.split()[0], "SQLite", sqlite3.sqlite_version, flush=True)
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(QueueProbe)
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    if not sys.flags.isolated or not sys.flags.no_site or not sys.dont_write_bytecode:
        parser.error("run with python3 -I -S -B")
    with TemporaryDirectory() as folder:
        sys.exit(0 if probe(args.source, Path(folder)) else 1)
