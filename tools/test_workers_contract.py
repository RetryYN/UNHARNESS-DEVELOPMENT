"""The worker runner must not report success for tests that were not loaded or not run."""
from types import ModuleType
import unittest

from test_workers import WorkerSuite, in_workers


class Plain(unittest.TestCase):
    def case(self):  # Not named test_*, so discovery does not collect these helpers.
        pass


class Elsewhere(unittest.TestCase):
    def run(self, result=None):
        return Plain("case").run(result)  # A success, but not of the test that was handed over.

    def case(self):
        pass


def run(suite):
    result = unittest.TestResult()
    suite.run(result)
    return result


def module(*cases):
    found = ModuleType("probe")
    found.load_tests = in_workers(vars(found))
    for case in cases:
        setattr(found, case.__name__, case)
    return found


class Contract(unittest.TestCase):
    def test_a_module_without_tests_fails_beside_passing_tests(self):
        empty = unittest.TestLoader().loadTestsFromModule(module())
        result = run(unittest.TestSuite([empty, Plain("case")]))
        self.assertFalse(result.wasSuccessful())
        self.assertIn("no tests were loaded", result.errors[0][1])

    def test_a_child_that_runs_something_else_fails(self):
        result = run(WorkerSuite([Plain("case"), Elsewhere("case")]))
        self.assertEqual(result.testsRun, 2)
        self.assertEqual([test.id() for test, _ in result.errors], [Elsewhere("case").id()])
        self.assertIn("ran " + str([Plain("case").id()]), result.errors[0][1])

    def test_a_name_filter_may_leave_a_module_empty(self):
        class Chosen(unittest.TestCase):
            def test_one(self):
                pass

        loader = unittest.TestLoader()
        loader.testNamePatterns = ["*no such name*"]
        result = run(loader.loadTestsFromModule(module(Chosen)))
        self.assertEqual((result.wasSuccessful(), result.testsRun), (True, 0))

    def test_a_name_filter_does_not_excuse_a_module_without_tests(self):
        loader = unittest.TestLoader()
        loader.testNamePatterns = ["*no such name*"]
        result = run(loader.loadTestsFromModule(module(Plain)))
        self.assertFalse(result.wasSuccessful())
        self.assertIn("no tests were loaded", result.errors[0][1])


if __name__ == "__main__":
    unittest.main()
