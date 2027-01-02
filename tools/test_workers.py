"""Run the cases of one test module in worker processes and report every outcome to the parent."""
from concurrent.futures import ProcessPoolExecutor
import multiprocessing
import os
from time import perf_counter
import unittest


class CaseResult(unittest.TestResult):
    succeeded = False

    def __init__(self):
        super().__init__()
        self.ran = []

    def startTest(self, test):
        super().startTest(test)
        self.ran.append(test.id())

    def addSuccess(self, test):
        super().addSuccess(test)
        self.succeeded = True


def run_case(case):
    # Keep setup, subtests and cleanup in the same process. Subtest objects can
    # refer to open databases, so send only their names and formatted tracebacks.
    start = perf_counter()
    result = case.run(CaseResult())
    failures = [(str(test), trace) for test, trace in result.failures]
    errors = [(str(test), trace) for test, trace in result.errors]
    return (perf_counter() - start, failures, errors, [reason for _, reason in result.skipped],
            [trace for _, trace in result.expectedFailures], len(result.unexpectedSuccesses),
            result.succeeded, result.ran)


def cases(suite):
    for test in suite:
        yield from cases(test) if isinstance(test, unittest.TestSuite) else (test,)


def shares_class_setup(case):
    return type(case).setUpClass.__func__ is not unittest.TestCase.setUpClass.__func__


class WorkerSuite(unittest.TestSuite):
    def __init__(self, tests=(), *, filtered=False):
        super().__init__(tests)
        # Only a name filter may leave a module with nothing to run. unittest reports the error by module.
        if not filtered and not any(cases(self)):
            raise ValueError("no tests were loaded")

    def run(self, result, debug=False):
        if debug or result.failfast or result.shouldStop:
            return super().run(result, debug)
        # Separate processes isolate environment overrides and module patches.
        # A class with its own setUpClass stays here, where unittest calls it.
        here = [case for case in cases(self) if shares_class_setup(case)]
        apart = [case for case in cases(self) if not shares_class_setup(case)]
        workers = os.cpu_count() or 1
        with ProcessPoolExecutor(max_workers=min(4, workers), mp_context=multiprocessing.get_context("spawn")) as pool:
            for case, outcome in zip(apart, pool.map(run_case, apart), strict=True):
                duration, failures, errors, skipped, expected, unexpected, succeeded, ran = outcome
                result.startTest(case)
                try:
                    for name, trace in failures:
                        result.addFailure(case, (AssertionError, AssertionError(f"{name}\n{trace}"), None))
                    for name, trace in errors:
                        result.addError(case, (RuntimeError, RuntimeError(f"{name}\n{trace}"), None))
                    for reason in skipped:
                        result.addSkip(case, reason)
                    for trace in expected:
                        result.addExpectedFailure(case, (AssertionError, AssertionError(trace), None))
                    for _ in range(unexpected):
                        result.addUnexpectedSuccess(case)
                    expected = case.id().replace("__main__.", "__mp_main__.", 1) if case.id().startswith("__main__.") else case.id()
                    if ran not in ([case.id()], [expected]):  # What the child ran is not what was handed to it.
                        result.addError(case, (RuntimeError, RuntimeError(f"ran {ran}"), None))
                    elif succeeded:
                        result.addSuccess(case)
                    elif not (failures or errors or skipped or expected or unexpected):
                        result.addError(case, (RuntimeError, RuntimeError("No test outcome reported"), None))
                    if hasattr(result, "addDuration"):
                        result.addDuration(case, duration)
                finally:
                    result.stopTest(case)
        return unittest.TestSuite(here).run(result) if here else result


def in_workers(namespace):
    """Make the load_tests of a module from its globals()."""
    def load_tests(loader, tests, pattern):
        # A filter excuses an empty run only when the module defines a test it could have removed.
        defined = any(unittest.TestLoader().getTestCaseNames(value) for value in namespace.values()
                      if isinstance(value, type) and issubclass(value, unittest.TestCase))
        return WorkerSuite(cases(tests), filtered=loader.testNamePatterns is not None and defined)

    return load_tests
