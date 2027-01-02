"""Throwaway: does the injected delay also hit other jobs, because the number of an ended thread is used again?"""
import io, sys, types, unittest
sys.path.insert(0, "tools")
source = open("tools/old_trial_tests.py", encoding="utf8").read()
def change(text, old, new):
    assert text.count(old) == 1
    return text.replace(old, new)
KNOWN = {"answered", "timeout", "not_started", "unsettled", "unknown", "held", "quota"}
source = change(source, '''            if name == "start" and threading.get_ident() in threads:
''', '''            if name == "start" and threading.get_ident() in threads:
                NOTES.append("delayed")
''')
source = change(source, '''        self.assertEqual([found[id]["state"] for id in (late, good, next)]''', '''        NOTES.append(slow["id"] + ":" + ",".join(found[i]["state"] + "/" + ("too-late" if found[i]["error"] == "too late" else "-") for i in (late, good, next)))
        self.assertEqual([found[id]["state"] for id in (late, good, next)]''')
control = change(source, '''            with self.subTest(name), mock.patch.multiple(
                    trial_run, put=lambda''', '''            threads.clear()
            with self.subTest(name), mock.patch.multiple(
                    trial_run, put=lambda''')
for kind, text in (("as-it-was", source), ("numbers-forgotten", control)):
    for round_ in range(4):
        module = types.ModuleType("test_trial_run"); module.NOTES = []; module.__file__ = "tools/old_trial_tests.py"
        exec(compile(text, "old", "exec"), module.__dict__)
        suite = unittest.TestSuite([module.TrialRunTest("test_slow_files_and_starts_change_no_other_job")])
        found = unittest.TextTestRunner(stream=io.StringIO()).run(suite)
        print("CAUSE", kind, round_, "bad", len(found.failures) + len(found.errors), "delays", module.NOTES.count("delayed"), *[n for n in module.NOTES if n != "delayed"], flush=True)
