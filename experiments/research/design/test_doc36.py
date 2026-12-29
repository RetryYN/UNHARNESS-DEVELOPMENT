"""Check synthetic quantities and source changes."""
from hashlib import sha256
import unittest

from doc36 import batch_rule, count, extract
from doc36_roles import read_expected
from doc36_score import marked, source_rows


class DocumentArithmetic(unittest.TestCase):
    def test_ceiling(self):
        for b in range(1, 12):
            for n in range(100):
                self.assertEqual(count(n,b), len(range(0, n, b)))
        for n,b in ((-1,3),(1,0),(3,False),(1.2,1)):
            with self.assertRaises(ValueError):
                count(n,b)

    def test_order_and_units(self):
        self.assertEqual(batch_rule("最大 q 行ずつ。総件数 t の端数も取得。"), ("t","q"))
        self.assertIsNone(batch_rule("N枚をW枚ずつ。最後は切り捨てる。"))
        self.assertIsNone(batch_rule("全N件をB件ずつ処理する。"))
        self.assertIsNone(batch_rule("全N件をN件ずつ送信し端数も含める。"))

    def test_numeric_scopes(self):
        self.assertEqual(extract("最大4回まで再試行"), ["run_bound", 5])
        self.assertEqual(extract("全5 shard の最大"),["max",5])
        self.assertEqual(extract("needs: [abc, def] が全て成功"), ["all",2])
        self.assertIsNone(extract("needs: [abc, def] のどちらか"))
        self.assertIsNone(extract("3 shard 後の見積り"))


    def test_source_change(self):
        lines = ["spec", "3 件", "再実行2回"]
        data = marked(lines)
        self.assertEqual(set(data), {"2","3"})
        docs = {"held-a":{"lines":[[int(i),sha256(s.encode()).hexdigest(),None]
                                 for i,s in data.items()]}}
        self.assertEqual(len(source_rows(docs, {"held-a":data})["held"]),2)
        with self.assertRaises(ValueError):
            source_rows(docs, {"held-a":{"2":"3 件"}})
        data["3"] = "3回"
        with self.assertRaises(ValueError):
            source_rows(docs, {"held-a":data})

    def test_table_scope(self):
        h = ["条件","期待"]
        r = ["4回実行", "各対象あたり1回起動"]
        self.assertEqual(read_expected(h,r),["per_unit",1])
        self.assertIsNone(read_expected(h, r+["extra"]))
        self.assertIsNone(read_expected(["条件","変異"], r))
