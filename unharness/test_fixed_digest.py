"""Exercise the optional supervisor adapter without requiring a Rust installation."""
import hashlib
from pathlib import Path
import stat
from types import SimpleNamespace
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import runtime as rt
from fixed_digest import FixedDigest, ResidentDigest


class Compare(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        root = patch.object(rt, "ROOT", self.root)
        root.start()
        self.addCleanup(root.stop)
        patterns = patch.object(rt, "INPUT_PATTERNS", ("REQUIREMENTS.md", "extras/*.md"))
        patterns.start()
        self.addCleanup(patterns.stop)
        (self.root / "extras").mkdir()
        self.file = self.root / "REQUIREMENTS.md"
        self.file.write_bytes(b"abc")
        self.file.chmod(0o644)
        self.ref = FixedDigest()
        self.key = self.ref()
        self.digest = rt.baseline()
        self.candidate = FixedDigest(self.root / "rust", expected=self.key, workers=2)

    def test_native_executable_bit(self):
        self.file.chmod(0o755)
        self.assertEqual(rt.baseline(), self.digest)
        if sys.platform == "win32" and not self.file.lstat().st_mode & stat.S_IXUSR:
            self.assertEqual(self.ref(), self.key)
            self.skipTest("Windows chmod did not set the executable bit")
        self.assertNotEqual(self.ref(), self.key)
        self.file.chmod(0o644)
        self.assertEqual(self.ref(), self.key)

    def test_manifest_uses_reported_mode_and_rejects_link_metadata(self):
        # Exercise the reader independently of native chmod and symlink privileges.
        original = Path.lstat

        def metadata(path):
            info = original(path)
            if path == self.file:
                return SimpleNamespace(st_mode=mode, st_size=info.st_size)
            return info

        with patch.object(Path, "lstat", metadata):
            for mode, entry in ((stat.S_IFREG | 0o644, b"100644"), (stat.S_IFREG | 0o755, b"100755")):
                listing = hashlib.sha256(entry + b" REQUIREMENTS.md\0").hexdigest()
                self.assertEqual(self.ref(), f"fixed-v1:1:3:{listing}:{self.digest}")
            mode = stat.S_IFLNK | 0o777
            self.assertIsNone(self.ref())
            self.assertEqual(self.ref.failure, "ValueError")

    def test_contents_and_inventory(self):
        self.file.write_bytes(b"xyz")
        self.assertNotEqual(self.ref(), self.key)
        self.file.write_bytes(b"abc")
        self.assertEqual(self.ref(), self.key)
        (self.root / "extras/ACCEPTANCE.md").write_bytes(b"")
        self.assertNotEqual(self.ref(), self.key)

    def test_names_and_order_do_not_depend_on_the_os(self):
        # A terminal on another OS must recognize the same checkout.
        expected = hashlib.sha256()
        names = ("extras/A.md", "extras/C.md", "extras/b.md")
        for name in reversed(names):
            (self.root / name).write_bytes(name.encode())
        for name, data in [("REQUIREMENTS.md", b"abc"), *((n, n.encode()) for n in names)]:
            expected.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
        self.assertEqual(rt.baseline(), expected.hexdigest())

    def test_strict_id_bytes_and_complete_reply(self):
        def reply(cmd, **opts):
            self.assertIn(b"REQUIREMENTS.md\0", opts["input"])
            return subprocess.CompletedProcess(cmd, 0, transform(
                f"v1 {cmd[-2]} {cmd[-1]} 1 3 {self.key.split(':')[3]} {self.digest} complete\n".encode()))
        with patch("fixed_digest.subprocess.run", side_effect=reply):
            transform = lambda v: v
            self.assertEqual(self.candidate(), self.key)
            for transform in (lambda v: v[:-2], lambda v: v + b"extra", lambda v: b"",
                              lambda v: v.replace(b" 1 3 ", b" 1 4 "),
                              lambda v: v.replace(b" 1 3 ", b" 2 3 "),
                              lambda v: v.replace(b"v1 ", b"v2 "),
                              lambda v: v[:3] + b"stale" + v[35:]):
                self.assertIsNone(self.candidate())
        self.assertEqual(self.ref(), self.key)

    def test_missing_worker_and_timeouts(self):
        self.assertIsNone(self.candidate())
        with patch("fixed_digest.subprocess.run", side_effect=subprocess.TimeoutExpired("digest", 1)):
            self.assertIsNone(self.candidate())
        with self.assertRaises(ValueError):
            FixedDigest(self.root / "rust", workers=8)

    def test_nonregular_glob_match(self):
        (self.root / "extras/ACCEPTANCE.md").mkdir()
        self.assertIsNone(self.ref())
        self.assertEqual(self.ref.failure, "ValueError")

    def test_native_symbolic_link(self):
        try:
            (self.root / "extras/ACCEPTANCE.md").symlink_to(self.file)
        except OSError as exc:
            if sys.platform != "win32" or getattr(exc, "winerror", None) != 1314:
                raise
            self.skipTest("Windows denied symbolic link creation (1314)")
        self.assertIsNone(self.ref())
        self.assertEqual(self.ref.failure, "ValueError")
        self.assertIsNone(self.candidate())

    def test_missing_required_inputs_at_pin_time(self):
        (self.root / "extras").rmdir()
        self.assertIsNone(self.ref())
        (self.root / "extras").mkdir()
        (self.root / "extras/ok.md").write_text("still here")
        self.file.unlink()
        self.assertIsNone(self.ref())

    def test_empty_export(self):
        self.file.unlink()
        self.assertIsNone(self.ref())
        self.assertIsNone(self.candidate())


    @unittest.skipUnless(sys.platform == 'linux', 'Linux pipes')
    def test_worker_reuses_process_but_never_a_reply(self):
        from concurrent.futures import ThreadPoolExecutor
        binary = self.root / 'probe'
        binary.write_text(f'''#!{sys.executable}
import sys
stream = sys.stdin.buffer
stream.read(int.from_bytes(stream.read(4), "big"))
last = None
while run := stream.read(32):
    run = run.decode()
    print("v1", run if last is None else last, sys.argv[3], "{self.key.replace(':',' ').split(' ',1)[1]} complete", flush=True)
    last = run
''')
        binary.chmod(0o700)
        with ResidentDigest(binary, expected=self.key) as check:
            with ThreadPoolExecutor(2) as pool:
                replies = list(pool.map(lambda _: check(), range(2)))
            self.assertEqual(replies.count(self.key), 1)
            self.assertEqual(replies.count(None), 1)
            self.assertIsNone(check())
        self.assertIsNone(check())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux pipes')
    def test_replaced_export_cannot_reuse_resident_process(self):
        binary = self.root / "probe"
        fields = self.key.replace(":", " ").split(" ", 1)[1]
        binary.write_text(f"""#!{sys.executable}
import sys
stream = sys.stdin.buffer
stream.read(int.from_bytes(stream.read(4), "big"))
while run := stream.read(32):
    print("v1", run.decode(), sys.argv[3], "{fields} complete", flush=True)
""")
        binary.chmod(0o700)
        with ResidentDigest(binary, expected=self.key) as check:
            self.assertEqual(check(), self.key)
            with patch.object(rt, "ROOT", self.root / "extras"):
                self.assertIsNone(check())
            self.assertIsNone(check())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux pipes')
    def test_worker_times_out_or_exits_without_reusing_partial_reply(self):
        for body in ('pass', 'print("v1 partial", flush=True); time.sleep(10)'):
            binary = self.root / 'probe'
            binary.write_text(f"#!{sys.executable}\nimport time\n{body}\n")
            binary.chmod(0o700)
            with ResidentDigest(binary, expected=self.key, timeout=0.3) as check:
                self.assertIsNone(check())
                self.assertIsNone(check())
                self.assertTrue(check.failure)
        self.assertEqual(self.ref(), self.key)
