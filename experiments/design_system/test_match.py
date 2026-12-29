"""AT-26,59,60,63. Are real domain definitions replaceable with standard comparisons?"""
import sqlite3
import unittest
from contextlib import closing


class Reuse(unittest.TestCase):
    def test_same_badge_different_intent(self):
        # Same Japanese caption. These differences must not vanish when rendering.
        fields = "version intent target permission effect token".split()
        expected = ["1", "reply", "session", "participant", "resume", "warning"]
        fixtures = [expected]
        for i, replacement in enumerate(["2", "approve", "release", "reviewer", "deploy", "missing"]):
            row = expected.copy()
            row[i] = replacement
            fixtures.append(row)
        fixtures.append(["1", None, *expected[2:]])
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE candidate(caption,version,intent,target,permission,effect,token)")
            db.executemany("INSERT INTO candidate VALUES ('回答待ち',?,?,?,?,?,?)", fixtures)
            self.assertEqual(db.execute(
                "SELECT count(*) FROM candidate WHERE caption='回答待ち'").fetchone()[0], 8)
            same = " AND ".join(f"{f}=?" for f in fields)
            rows = db.execute(f"SELECT {same} FROM candidate ORDER BY rowid", expected).fetchall()
            self.assertEqual(rows, [(1,)] + [(0,)] * 6 + [(None,)])
            # A mislabelled implementation passes a correct declaration check.
            # Compare the observed, ordered operation sequence with the independent plan.
            declared = fixtures[0]
            self.assertEqual(declared, expected)
            observed = ["resume", "resume", "received"]
            planned = ["reply", "resume", "received"]
            self.assertEqual((len(observed), observed[-1]), (len(planned), planned[-1]))
            self.assertNotEqual(observed, planned)


if __name__ == "__main__":
    unittest.main(verbosity=2)
