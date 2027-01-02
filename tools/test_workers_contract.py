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


class Silent(unittest.TestCase):
    def run(self, result=None):
        if result is None:
            result = self.defaultTestResult()
        result.startTest(self)
        result.stopTest(self)
        return result

    def case(self):
        pass


class NoRun(unittest.TestCase):
    def run(self, result=None):
        return result or self.defaultTestResult()

    def case(self):
        pass


class ExpectedFail(unittest.TestCase):
    @unittest.expectedFailure
    def case(self):
        self.fail("expected")


class Boom(unittest.TestCase):
    def case(self):
        raise RuntimeError("boom")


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
        pid = Plain("case").id()
        mp_id = pid.replace("__main__.", "__mp_main__.", 1)
        self.assertTrue(any(f"ran {[name]}" in result.errors[0][1] for name in (pid, mp_id)))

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

    def test_main_case_accepts_mp_main_in_spawned_child_only(self):
        from unittest import mock

        class MainStub(unittest.TestCase):
            def __init__(self, method="case", case_id="__main__.MainStub.case"):
                super().__init__(method)
                self._case_id = case_id

            def id(self):
                return self._case_id

            def case(self):
                pass

        for case_id, ran, ok in (
            ("__main__.MainStub.case", ["__mp_main__.MainStub.case"], True),
            ("__main__.MainStub.case", ["__mp_main__.Other.case"], False),
            ("pkg.__main__.MainStub.case", ["pkg.__mp_main__.MainStub.case"], False),
            ("other.MainStub.case", ["__mp_main__.MainStub.case"], False),
        ):
            with self.subTest(case_id=case_id, ran=ran):
                fake = (0.01, [], [], [], [], 0, True, ran)
                with mock.patch("test_workers.ProcessPoolExecutor") as pool:
                    pool.return_value.__enter__.return_value.map.return_value = [fake]
                    result = run(WorkerSuite([MainStub("case", case_id)]))
                self.assertEqual(result.wasSuccessful(), ok)

    def test_silent_empty_expected_failure_and_error_outcomes(self):
        silent = run(WorkerSuite([Silent("case")]))
        self.assertFalse(silent.wasSuccessful())
        self.assertEqual(len(silent.errors), 1)
        self.assertIn("No test outcome reported", silent.errors[0][1])

        empty_ran = run(WorkerSuite([NoRun("case")]))
        self.assertFalse(empty_ran.wasSuccessful())
        self.assertEqual(len(empty_ran.errors), 1)
        self.assertIn("ran []", empty_ran.errors[0][1])

        xfail = run(WorkerSuite([ExpectedFail("case")]))
        self.assertTrue(xfail.wasSuccessful())
        self.assertEqual(len(xfail.expectedFailures), 1)

        boom = run(WorkerSuite([Boom("case"), Plain("case")]))
        self.assertFalse(boom.wasSuccessful())
        self.assertEqual(boom.testsRun, 2)
        self.assertEqual([t.id() for t, _ in boom.errors], [Boom("case").id()])
        self.assertIn("boom", boom.errors[0][1])


if __name__ == "__main__":
    unittest.main()
