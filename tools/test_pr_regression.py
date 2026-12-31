"""Exercise collection and failures in disposable suites, without a service or a PR."""
from concurrent.futures import Future
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pr_regression as checks


class Coverage(unittest.TestCase):
    def test_required_workflows_cover_all_prs_and_main_pushes(self):
        # Keep the trigger contract check independent of third-party YAML packages.
        workflows = checks.ROOT / ".github/workflows"
        for filename, job in (("design.yml", "design"), ("pr-regression.yml", "regression")):
            with self.subTest(workflow=filename):
                workflow = (workflows / filename).read_text(encoding="utf8")
                lines = [line.rstrip() for line in workflow.splitlines()
                         if line.strip() and not line.lstrip().startswith("#")]
                self.assertIn("on:", lines)
                trigger = lines.index("on:") + 1
                end = next(i for i in range(trigger, len(lines)) if not lines[i].startswith(" "))
                self.assertEqual(lines[trigger:end], ["  pull_request:", "  push:", "    branches: [main]"])
                self.assertIn(f"  {job}:", lines[lines.index("jobs:") + 1:])

    def test_only_pr_updates_supersede_regression_runs(self):
        workflow = checks.ROOT / ".github/workflows/pr-regression.yml"
        lines = workflow.read_text(encoding="utf8").splitlines()
        self.assertIn("  group: regression-${{ github.event_name }}-"
                      "${{ github.event.pull_request.number || github.run_id }}", lines)
        self.assertIn("  cancel-in-progress: ${{ github.event_name == 'pull_request' }}", lines)
        self.assertIn("python3 -B tools/pr_regression.py", [line.strip() for line in lines])

    def test_shared_ledger_suites_finish_alone_once_even_on_failure(self):
        import os
        from unittest.mock import patch

        alone = [f"experiments/independent/test_{name}.py"
                 for name in ("contention", "pr_process", "soak", "machine_soak")]
        for path in alone:  # A renamed file would silently run beside the others again.
            self.assertTrue((checks.ROOT / path).is_file(), path)
        python = ["modules/test_a.py", *alone, "unharness/test_runtime.py"]
        node = ["uncode/a.test.mjs", "modules/b.test.ts"]
        seen, output = [], StringIO()

        def simulate(path, skips, logs=None):
            self.assertNotIn("UNHARNESS_CI_SUITE_TAG", os.environ)
            if path in alone:
                pool.assert_not_called()
            seen.append(path)
            return int(path in (alone[0], python[0]))

        with patch.dict("os.environ", UNHARNESS_CI_SUITE_TAG="suite-"), \
                patch.object(checks, "ThreadPoolExecutor", wraps=checks.ThreadPoolExecutor) as pool, \
                patch.object(checks.subprocess, "check_output", return_value=b""), \
                patch.object(checks, "suites", return_value=(python, node)), \
                patch.object(checks, "node_suite", seen.extend), patch.object(checks, "run", simulate), \
                redirect_stdout(output):
            self.assertEqual(checks.main(), 1)
        self.assertCountEqual(seen, python + node)
        self.assertCountEqual(seen[:len(alone)], alone)
        self.assertEqual([s for s in output.getvalue().splitlines() if s.startswith("suite-")],
                         ["suite-1", "suite-2"])

    def test_public_log_accepts_only_tagged_failure_numbers_on_error(self):
        from runpy import run_path
        from subprocess import CompletedProcess
        from unittest.mock import patch

        ci = run_path(str(checks.ROOT / ".github/ci.py"))

        def step(cmd, *, stdout, env, **kwargs):
            tag = env["UNHARNESS_CI_SUITE_TAG"]
            stdout.write(b"Ran 3 tests in 0.001s\nFailed Python suite 9\nprivate fixture\n")
            for value in ("17", "0", "01", "12345", "2 private", "private/test_a.py"):
                stdout.write(f"{tag}{value}\n".encode())
            return CompletedProcess(cmd, code)

        for code in (1, 0):
            output = StringIO()
            with patch("subprocess.run", step), redirect_stdout(output):
                self.assertEqual(ci["run"]("script"), code)
            expected = ["Ran 3 tests in 0.001s"]
            if code:
                expected.append("Failed Python suite 17")
            self.assertEqual(output.getvalue().splitlines()[:-1], expected)

    def test_reject_a_renamed_serial_suite_before_any_test(self):
        from unittest.mock import patch

        rows = ["uncode/a.test.mjs", "modules/b.test.ts", "experiments/c.test.ts",
                "modules/test_a.py", "unharness/test_runtime.py", *checks.SERIAL]
        moved = "experiments/independent/test_soak.py"
        for renamed in (False, True):
            listed = [path.replace("test_soak", "test_sustained") if renamed and path == moved else path
                      for path in rows]
            with self.subTest(renamed=renamed), \
                    patch.object(checks.subprocess, "check_output", return_value=("\0".join(listed) + "\0").encode()), \
                    patch.object(checks, "node_suite"), patch.object(checks, "run", return_value=0) as ran, \
                    redirect_stdout(StringIO()):
                if renamed:
                    with self.assertRaisesRegex(ValueError, moved):
                        checks.main()
                    ran.assert_not_called()
                else:
                    self.assertEqual(checks.main(), 0)

    def test_include_new_suites_without_colliding_or_repeating_design(self):
        rows = ["uncode/view.test.mjs", "unharness/test_runtime.py", "modules/a.test.mjs",
                "modules/test_a.py", "experiments/new/test_a.py", "experiments/go/trial.test.ts"]
        extra = ["unharness/review.test.ts", "uncode/demo.mjs", "experiments/reuse/test_queue.py"]
        python, node = checks.suites(rows + extra)
        self.assertCountEqual(python + node, rows)
        with self.assertRaises(ValueError):
            checks.suites(rows[1:])

    def test_longest_suite_starts_first_and_nothing_else_changes(self):
        from unittest.mock import patch

        class Pool:
            """Records what is submitted, in order, and runs it at once."""
            def __init__(self, max_workers):
                self.max_workers = max_workers

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def submit(self, work, *args):
                submitted.append(args[0])
                done = Future()
                done.set_result(work(*args))
                return done

        def simulate(path, skips, logs=None):
            ran.append(path)
            return 0

        alone = sorted(checks.SERIAL)
        others = ["experiments/a/test_a.py", "experiments/z/test_z.py", "modules/test_a.py", "unharness/test_a.py"]
        node = ["uncode/a.test.mjs"]
        for path in checks.LONGEST:  # A renamed file would silently start late again.
            self.assertTrue((checks.ROOT / path).is_file(), path)
        for longest in ([], list(checks.LONGEST)):
            python = sorted(alone + others + longest)
            submitted, ran = [], []
            with self.subTest(longest=longest), patch.object(checks, "ThreadPoolExecutor", Pool), \
                    patch.object(checks.subprocess, "check_output", return_value=b""), \
                    patch.object(checks, "suites", return_value=(python, node)), \
                    patch.object(checks, "node_suite"), patch.object(checks, "run", simulate), \
                    redirect_stdout(StringIO()):
                self.assertEqual(checks.main(), 0)
                self.assertEqual(submitted, [node, *longest, *others])
                self.assertEqual(sorted(ran), python)

    def test_regression_workers_follow_the_cpu_count_within_bounds(self):
        from unittest.mock import patch

        for cpus, workers in ((None, 2), (1, 2), (3, 3), (4, 4), (64, 4)):
            with self.subTest(cpus=cpus), patch.object(checks.os, "cpu_count", return_value=cpus), \
                    patch.object(checks, "ThreadPoolExecutor", wraps=checks.ThreadPoolExecutor) as pool, \
                    patch.object(checks.subprocess, "check_output", return_value=b""), \
                    patch.object(checks, "suites", return_value=([], [])), \
                    patch.object(checks, "SERIAL", set()), patch.object(checks, "node_suite"), \
                    redirect_stdout(StringIO()):
                self.assertEqual(checks.main(), 0)
                pool.assert_called_once_with(max_workers=workers)

    def test_output_follows_collection_order_not_completion_order(self):
        from threading import Event
        from unittest.mock import patch

        first, last = checks.LONGEST[0], "experiments/a/test_a.py"
        python = sorted([first, last])
        later = Event()

        def simulate(path, skips, logs=None):
            if path == python[0]:
                self.assertTrue(later.wait(10))  # Finishes after the other file.
            logs[path] = f"log {path}\n"
            later.set()
            return int(path == last)

        output = StringIO()
        with patch.object(checks.subprocess, "check_output", return_value=b""), \
                patch.object(checks, "suites", return_value=(python, [])), \
                patch.object(checks, "SERIAL", set()), \
                patch.object(checks, "node_suite"), patch.object(checks, "run", simulate), \
                redirect_stdout(output):
            self.assertEqual(checks.main(), 1)
        self.assertEqual([s for s in output.getvalue().splitlines() if s.startswith("log ")],
                         [f"log {path}" for path in python])

    def test_buffered_output_still_rejects_an_early_exit(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "test_case.py"
            path.write_text("import os\nos._exit(0)\n", encoding="utf8")
            logs = {}
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(checks.run(str(path), {}, logs), 1)
            self.assertEqual(output.getvalue(), "")
            self.assertIn("Incomplete test run", logs[str(path)])

    def test_python_failure_empty_and_unexpected_skip(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "test_case.py"
            for body, good in [("pass", True), ("self.fail()", False),
                               ("__import__('os')._exit(0)", False),
                               ("self.skipTest('optional MCP')", False), (None, False)]:
                source = "import unittest\nclass T(unittest.TestCase):\n    def test_x(self): " + body if body else ""
                path.write_text(source, encoding="utf8")
                with self.subTest(body=body), redirect_stdout(StringIO()):
                    self.assertEqual(checks.run(str(path)) == 0, good)

    def test_report_partial_and_full_python_skips(self):
        from unittest.mock import patch

        def simulate(path, skips, logs=None):
            skips[path] = (2 if path == "partial" else 1, 1)
            return 0

        output = StringIO()
        with patch.object(checks.subprocess, "check_output", return_value=b""), \
                patch.object(checks, "suites", return_value=(["partial", "full"], [])), \
                patch.object(checks, "SERIAL", set()), \
                patch.object(checks, "node_suite"), patch.object(checks, "run", simulate), \
                redirect_stdout(output):
            self.assertEqual(checks.main(), 0)
        self.assertIn("Python skipped: 2, all skipped: ['full']", output.getvalue())

    def test_node_requires_a_real_pass_for_each_file(self):
        a = '["a.test.ts","case","pass"]'
        b = '["b.test.ts","case","pass"]'
        paths = ["a.test.ts", "b.test.ts"]
        checks.check_events(paths, [a, b])
        for bad in [a, b.replace("case", "b.test.ts"), b.replace("pass", "skip"),
                    b.replace("pass", "fail")]:
            with self.subTest(event=bad), self.assertRaises(ValueError):
                checks.check_events(paths, [a, bad])

    def test_node_must_finish_in_the_child(self):
        import os
        cases = {
            "exit": "test('b',async()=>{await delay(800);process.exit(0)})",
            "reallyExit": "test('b',async()=>{await delay(800);process.reallyExit(0)})",
            "timer": "setTimeout(()=>process.exit(0),50);test('b',()=>delay(800))",
            "before registration": "await test('b',()=>{});await delay(80);process.exit(0)",
        }
        start = ("import {test,describe} from 'node:test';"
                 "import {setTimeout as delay} from 'node:timers/promises';")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "early.test.mjs"
            files = [os.path.relpath(path, checks.ROOT)]
            for label, stmt in cases.items():
                first = "await test('a',()=>{});" if label == "before registration" else "test('a',()=>{});"
                path.write_text(start + first + stmt + ";test('c',()=>{throw 1})", encoding="utf8")
                with self.subTest(label=label), self.assertRaisesRegex(ValueError, "Incomplete Node"):
                    checks.node_suite(files)
            path.write_text(start + "describe('empty',()=>{})", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "Incomplete Node"):
                checks.node_suite(files)
            path.write_text(start + "describe('group',()=>test('ok',()=>{}))", encoding="utf8")
            checks.node_suite(files)

    def test_design_workflow_uses_parallel_tools_with_extended_timeout(self):
        workflow = checks.ROOT / ".github/workflows/design.yml"
        lines = [line.strip() for line in workflow.read_text(encoding="utf8").splitlines()]
        self.assertIn("timeout-minutes: 10", lines)
        self.assertIn("run: python3 -B tools/pr_regression.py --tools", lines)

    def test_tools_suites_collect_and_filter_support_helper(self):
        import importlib
        import sys
        from unittest.mock import patch

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            tools = root / "tools"
            tools.mkdir()
            (tools / "test_alpha.py").write_text("", encoding="utf8")
            (tools / "helper.py").write_text("", encoding="utf8")
            with patch.object(checks, "ROOT", root):
                self.assertEqual(checks.tools_suites(), ["tools/test_alpha.py"])

            helper = tools / "test_workers.py"
            contract = tools / "test_workers_contract.py"
            helper.write_text("VALUE = 1\n", encoding="utf8")
            with patch.object(checks, "ROOT", root):
                with self.assertRaisesRegex(ValueError, "test_workers_contract.py"):
                    checks.tools_suites()

            contract.write_text("import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n",
                                encoding="utf8")
            sys.modules.pop("test_workers", None)
            importlib.invalidate_caches()
            with patch.object(checks, "ROOT", root), \
                    patch.object(checks.unittest, "defaultTestLoader", unittest.TestLoader()):
                self.assertEqual(checks.tools_suites(),
                                 ["tools/test_alpha.py", "tools/test_workers_contract.py"])

            helper.write_text("import unittest\nclass H(unittest.TestCase):\n    def test_ok(self): pass\n",
                              encoding="utf8")
            sys.modules.pop("test_workers", None)
            importlib.invalidate_caches()
            with patch.object(checks, "ROOT", root), \
                    patch.object(checks.unittest, "defaultTestLoader", unittest.TestLoader()):
                self.assertEqual(checks.tools_suites(),
                                 ["tools/test_alpha.py", "tools/test_workers.py",
                                  "tools/test_workers_contract.py"])
            sys.modules.pop("test_workers", None)

        with TemporaryDirectory() as tmp:
            empty = Path(tmp)
            (empty / "tools").mkdir()
            with patch.object(checks, "ROOT", empty):
                with self.assertRaisesRegex(ValueError, "No tests collected for tools/"):
                    checks.tools_suites()

    def test_tools_main_orders_longest_first_and_tags_failures(self):
        import os
        from unittest.mock import patch

        class Pool:
            def __init__(self, max_workers):
                self.max_workers = max_workers

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def submit(self, work, *args):
                submitted.append(args[0])
                done = Future()
                done.set_result(work(*args))
                return done

        python = sorted(["tools/test_a.py", *checks.TOOLS_LONGEST, "tools/test_z.py"])
        for fail_set, expected_exit, expected_tags in (
            (set(), 0, []),
            ({"tools/test_a.py", checks.TOOLS_LONGEST[1]}, 1,
             [f"suite-{python.index(p) + 1}" for p in sorted(["tools/test_a.py", checks.TOOLS_LONGEST[1]])]),
        ):
            submitted, output = [], StringIO()

            def simulate(path, skips):
                self.assertNotIn("UNHARNESS_CI_SUITE_TAG", os.environ)
                return int(path in fail_set)

            with self.subTest(fail_set=fail_set), \
                    patch.dict("os.environ", UNHARNESS_CI_SUITE_TAG="suite-"), \
                    patch.object(checks, "ThreadPoolExecutor", Pool), \
                    patch.object(checks, "tools_suites", return_value=python), \
                    patch.object(checks, "run", simulate), \
                    redirect_stdout(output):
                self.assertEqual(checks.tools_main(), expected_exit)
            self.assertEqual(submitted, [*checks.TOOLS_LONGEST, "tools/test_a.py", "tools/test_z.py"])
            self.assertEqual([s for s in output.getvalue().splitlines() if s.startswith("suite-")],
                             expected_tags)
