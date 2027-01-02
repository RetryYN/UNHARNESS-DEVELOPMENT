"""Throwaway: names of failed tests, exception types and line numbers only."""
import io, os, subprocess, sys, time, traceback, unittest
sys.path.insert(0, "tools")
import test_trial_run as t
mode, rounds = sys.argv[1], int(sys.argv[2])
burn = [subprocess.Popen([sys.executable, "-c", "while 1: pass"]) for _ in range(6 if mode == "loaded" else 0)]
class Result(unittest.TextTestResult):
    def startTest(self, test):
        super().startTest(test); self.began = time.monotonic()
    def stopTest(self, test):
        super().stopTest(test); took[test._testMethodName] = time.monotonic() - self.began
    def note(self, test, err, sub=""):
        lines = [f"{os.path.basename(f.filename)}:{f.lineno}" for f in traceback.extract_tb(err[2]) if f.filename.endswith("trial_run.py")]
        print("FAILED", round_, getattr(test, "_testMethodName", "?"), sub, err[0].__name__, *lines, flush=True)
    def addFailure(self, test, err): super().addFailure(test, err); self.note(test, err)
    def addError(self, test, err): super().addError(test, err); self.note(test, err)
    def addSubTest(self, test, sub, err):
        super().addSubTest(test, sub, err)
        if err: self.note(test, err, "subtest%d" % len(self.failures + self.errors))
took = {}
start = time.monotonic()
for round_ in range(1, rounds + 1):
    if time.monotonic() - start > 300: break
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(t.TrialRunTest)
    begun = time.monotonic()
    found = unittest.TextTestRunner(stream=io.StringIO(), resultclass=Result).run(suite)
    print("ROUND", mode, round_, "ran", found.testsRun, "bad", len(found.failures) + len(found.errors), "skipped", len(found.skipped), round(time.monotonic() - begun), "s", flush=True)
for name, seconds in sorted(took.items(), key=lambda x: -x[1])[:12]: print("TIME", name, round(seconds, 1))
for p in burn: p.kill()
