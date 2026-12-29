import unittest

from code37 import analyze, batch_rule, visits


class SourceModel(unittest.TestCase):
    def test_symbols_follow_aliases(self):
        code = """
        def process(rows, batch):
            n = len(rows)
            block = batch
            result = []
            for start in range(0, n, block):
                result.append(convert(rows[start:start+block]))
            return result
        """
        self.assertEqual(batch_rule(code), ("rows","batch"))
        record = analyze(code)
        self.assertCountEqual(record["calls"], ["result.append","convert"])
        for n,calls in [(0,0),(1,1),(7,1),(8,2),(15,3)]:
            self.assertEqual(visits(record, {"rows":range(n), "batch":7}), (calls,calls))

    def test_explicit_extent(self):
        code = "def g(rows,n,w):\n for i in range(0,n,w): write(rows[i:i+w])"
        self.assertEqual(batch_rule(code), ("n","w"))
        with self.assertRaises(ValueError):
            visits(analyze(code), {"n":4,"w":0})

    def test_nested_rectangle(self):
        code = """
        def paint(height, width):
            for x in range(height):
                for y in range(width):
                    draw(x,y)
        """
        self.assertEqual(visits(analyze(code), {"height":3,"width":7}), (3,21))
        self.assertIsNone(batch_rule(code))
        self.assertIsNone(analyze(code.replace("range(width)", "range(x)")))

    def test_precedence_changes_count(self):
        template = "def f(n,w):\n step = {}\n for i in range(0,n,step): consume(i)"
        counts = []
        for step in ("w//4*3","w*3//4"):
            src = template.format(step)
            counts.append(visits(analyze(src), {"n":58,"w":79})[1])
            self.assertIsNone(batch_rule(src))
        self.assertEqual(counts, [2,1])

    def test_abstain(self):
        for statement in ("for i in range(0,n,b): break", "for i in range(0,n,b): return i",
                          "for i in range(1,n,b): consume(i)", "while n: consume(n)",
                          "for i in range(0,n,b+1): consume(i)", "for i in rows: yield i"):
            self.assertIsNone(analyze("def f(n,b):\n "+statement))
        self.assertIsNone(batch_rule("not python !!!"))
