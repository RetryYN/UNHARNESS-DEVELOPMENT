"""Pinned reads of one input. Links, replacement and sharing use the real file system."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import struct
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import mcp_project
from process_plan import compile_plan
import project_manifest as manifest
import runtime as rt

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = unittest.skipUnless(os.name == "nt", "Windows handles")
DATA = b'{"name": 1}'


def digest(data):
    return manifest.CHECK + ":" + hashlib.sha256(data).hexdigest()


def set_reparse(path, tag, data):
    """Turn an existing empty directory or file into a reparse point. Needs no privilege, unlike a symlink."""
    import ctypes
    from ctypes import wintypes
    handle = wintypes.HANDLE(manifest.kernel.CreateFileW(str(path), 0x40000000, 7, None, 3, 0x02200000, None))
    control = ctypes.WinDLL("kernel32", use_last_error=True).DeviceIoControl
    control.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID,
                        wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID)
    control.restype = wintypes.BOOL
    data = struct.pack("<LHH", tag, len(data), 0) + data
    try:
        if not control(handle, 0x000900A4, data, len(data), None, 0, ctypes.byref(wintypes.DWORD()), None):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        manifest.kernel.CloseHandle(handle)


def set_junction(path, target):
    name = ("\\??\\" + str(target)).encode("utf-16-le")
    set_reparse(path, 0xA0000003, struct.pack("<4H", 0, len(name), len(name) + 2, 0) + name + bytes(4))


class Case(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project, self.other = self.make("project", DATA), self.make("other", b"{}")
        self.input = self.project / "manifest.json"

    def make(self, name, data):
        directory = self.root / name
        directory.mkdir()
        (directory / "manifest.json").write_bytes(data)
        return directory

    def refused(self, directory):
        # The recorded input would match. Only the way to reach it is wrong.
        for data in (DATA, b"{}"):
            self.assertEqual(manifest.check(directory, digest(data)), manifest.UNVERIFIED)
        self.assertIsNone(manifest.target(directory))


class Reading(Case):
    def test_regular_input_is_read_once_as_exact_bytes(self):
        for data, code in ((DATA, 0), (b'{"a":\r\n"\x1a"}', manifest.INVALID), (b"{}\r\n", 0), (b"[]", manifest.INVALID),
                           (b"", manifest.INVALID), (b"{}".ljust(manifest.LIMIT), 0)):
            with self.subTest(size=len(data)):
                self.input.write_bytes(data)
                self.assertEqual(manifest.snapshot(self.project), (digest(data), data))
                self.assertEqual(manifest.check(self.project, digest(data)), code)
        self.assertEqual(manifest.check(self.project, digest(DATA)), manifest.UNVERIFIED)

    def test_names_outside_ascii(self):
        directory = self.make("案件 é 🧪", DATA)
        self.assertEqual(manifest.target(directory), digest(DATA))

    def test_other_kinds_of_input_are_refused(self):
        self.refused(self.root / "missing")
        self.refused(self.input)
        self.refused(str(self.project) + "\0x")
        current = os.getcwd()
        try:
            os.chdir(self.project)
            self.refused("")
        finally:
            os.chdir(current)
        self.input.write_bytes(b" " * (manifest.LIMIT + 1))
        self.assertIsNone(manifest.target(self.project))
        self.input.unlink()
        self.refused(self.project)
        os.link(self.other / "manifest.json", self.input)
        self.refused(self.project)
        self.input.unlink()
        self.input.mkdir()
        self.refused(self.project)

    def test_symbolic_links_are_refused(self):
        link = self.root / "link"
        try:
            link.symlink_to(self.project, target_is_directory=True)
        except OSError as error:
            if getattr(error, "winerror", None) != 1314:
                raise
            self.skipTest("Windows withholds the symbolic link privilege")
        self.refused(link)
        self.input.unlink()
        self.input.symlink_to(self.other / "manifest.json")
        self.refused(self.project)


class Checks(Case):
    """The host's checks of one project, from the permission to the receipt."""
    def setUp(self):
        super().setUp()
        self.ledger = self.root / "ledger.db"
        control = rt.Control(self.ledger)
        catalog = json.loads((ROOT / "docs/design/process.json").read_text(encoding="utf-8"))
        plan = compile_plan(dict(project="app", reason="manifest", profile="Micro", risks=[]), catalog=catalog)
        t = rt.Ticket("client", "harness", "app", "worker", "op", "run", rt.revision(plan), digest(DATA), "test",
                      "v1", "lease", "pool")
        control.register(t)
        control.publish(t, plan, dict(run=t.run, plan=t.plan, target="test", as_of=20, covered=list(plan["steps"]),
                        attempts=[dict(id="first", run=t.run, plan=t.plan, step=step, start=3*i, delivered=3*i+1,
                                       received=3*i+2) for i, step in enumerate(("scope", "spec", "red", "build"))]))
        control.limit(t, 1)
        control.grant(t, enabled=True, expires=rt.now_ms() + 120000)

    def dispatch(self, directory=None):
        return mcp_project.ProjectReceiver(self.ledger, "client", "harness", "app", "worker",
                                           directory=directory or self.project).dispatch("op")

    def held(self, directory=None):
        self.assertEqual(self.dispatch(directory), {"state": "held", "reason": "target_changed"})
        with closing(sqlite3.connect(self.ledger)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone(), (0,))

    def test_input_that_cannot_be_pinned_claims_nothing_and_can_be_sent_again(self):
        self.held(self.root / "missing")
        self.input.unlink()
        self.input.mkdir()
        self.held()
        self.input.rmdir()
        self.input.write_bytes(DATA)
        other = SimpleNamespace(**{k: v for k, v in vars(os).items() if k != "O_DIRECTORY"} | {"name": "other"})
        with patch.object(manifest, "os", other):
            self.held()
        result = self.dispatch()
        self.assertEqual((result["state"], result["verdict"], result["usage"]["quantity"]), ("finished", "pass", 1))

    def test_child_checks_the_pinned_input_again(self):
        popen = subprocess.Popen

        def replaced(*args, **options):
            self.input.write_bytes(b"[]")
            return popen(*args, **options)

        with patch.object(rt.subprocess, "Popen", replaced):
            result = self.dispatch()
        self.assertEqual((result["code"], result["verdict"]), (manifest.UNVERIFIED, "unverified"))

    @WINDOWS
    def test_junctions_claim_nothing_and_a_long_path_completes(self):
        link = self.root / "link"
        link.mkdir()
        set_junction(link, self.project)
        self.held(link)
        self.held("\\\\?\\" + str(self.project))
        top = "\\\\?\\" + str(self.root / ("案件-é-" + "長" * 100))
        directory = os.path.join(top, "x" * 100, "y" * 100)
        os.makedirs(directory)
        self.addCleanup(shutil.rmtree, top)
        Path(directory, "manifest.json").write_bytes(DATA)
        self.assertEqual(self.dispatch(directory[4:])["verdict"], "pass")


@WINDOWS
class WindowsReading(Case):
    def test_junctions_and_other_reparse_points_are_refused(self):
        link = self.root / "link"
        link.mkdir()
        set_junction(link, self.project)
        self.assertEqual((link / "manifest.json").read_bytes(), DATA)
        for path in (link, str(link) + "\\", "\\\\?\\" + str(link), "\\\\?\\" + str(link) + "\\"):
            self.refused(path)
        # As on POSIX, the host owns the parents and may reach the project through one.
        nested = self.project / "nested"
        nested.mkdir()
        (nested / "manifest.json").write_bytes(DATA)
        self.assertEqual(manifest.target(link / "nested"), digest(DATA))
        # A file link as WSL creates it. Windows opens it only as the reparse point itself.
        set_reparse(self.input, 0xA000001D, struct.pack("<L", 2) + b"../other/manifest.json")
        self.refused(self.project)
        self.input.unlink()
        self.input.mkdir()
        set_junction(self.input, self.other)
        self.refused(self.project)

    def test_nothing_can_be_replaced_while_pinned(self):
        attempts = []

        def denied(action, *args):
            with self.assertRaises(PermissionError):
                action(*args)
            attempts.append(action)

        spare = self.root / "spare"
        spare.write_bytes(b"{}")
        original = manifest._open_windows_input

        def directory_pinned(final):
            denied(self.project.rename, self.root / "moved")
            denied(self.root.rename, self.root.with_name(self.root.name + "-moved"))
            return original(final)

        def input_pinned(fd, mode, **options):
            denied(self.input.rename, self.project / "moved")
            denied(self.input.unlink)
            denied(os.replace, spare, self.input)
            denied(self.input.write_bytes, b"{}")
            denied(self.project.rename, self.root / "moved")
            self.assertEqual(self.input.read_bytes(), DATA)  # Readers are not disturbed.
            (self.project / "unrelated").write_bytes(b"")  # Nor is other work in the directory.
            return os.fdopen(fd, mode, **options)

        limited = type("Os", (), {"__getattr__": lambda _, name: getattr(os, name)})()
        limited.fdopen = input_pinned
        with patch.object(manifest, "_open_windows_input", directory_pinned), patch.object(manifest, "os", limited):
            self.assertEqual(manifest.snapshot(self.project), (digest(DATA), DATA))
        self.assertEqual(len(attempts), 7)
        os.replace(spare, self.input)
        self.assertEqual(manifest.target(self.project), digest(b"{}"))
        self.project.rename(self.root / "moved")

    def test_replacement_before_the_input_is_open_is_noticed(self):
        original = manifest._open_windows_input

        def redirect(final):
            # The pinned directory itself becomes a junction. It was neither renamed nor deleted.
            self.input.unlink()
            set_junction(self.project, self.other)
            self.assertEqual(self.input.read_bytes(), b"{}")
            return original(final)

        with patch.object(manifest, "_open_windows_input", redirect), self.assertRaisesRegex(ValueError, "unstable"):
            manifest.snapshot(self.project)

        def rewrite(final):
            (self.other / "manifest.json").write_bytes(b"[]")
            return original(final)

        # Another ordinary file is read as it is, and no longer matches the recorded input.
        with patch.object(manifest, "_open_windows_input", rewrite):
            self.assertEqual(manifest.check(self.other, digest(b"{}")), manifest.UNVERIFIED)

    def test_input_in_use_is_refused_until_released(self):
        with open(self.input, "ab"):
            self.refused(self.project)
        self.assertEqual(manifest.target(self.project), digest(DATA))

    def test_name_in_another_case_is_refused(self):
        self.input.rename(self.project / "Manifest.json")
        self.assertEqual(self.input.read_bytes(), DATA)
        self.refused(self.project)

    def test_volume_without_a_final_path_is_refused(self):
        for size in (0, 32768):
            with patch.object(manifest.kernel, "GetFinalPathNameByHandleW", return_value=size):
                with self.assertRaisesRegex(OSError, "cannot pin"):
                    manifest.snapshot(self.project)
                self.assertIsNone(manifest.target(self.project))

    def test_path_beyond_the_classic_limit(self):
        top = "\\\\?\\" + str(self.root / ("長" * 100))
        self.addCleanup(shutil.rmtree, top)
        directory = os.path.join(top, "x" * 100, "y" * 100)
        os.makedirs(directory)
        Path(directory, "manifest.json").write_bytes(DATA)
        opened = []
        original = manifest._open_windows

        def record(path, *args):
            opened.append(path)
            return original(path, *args)

        with patch.object(manifest, "_open_windows", record):
            self.assertEqual(manifest.target(directory[4:]), digest(DATA))
        # Python may opt in to long paths by itself, so look at the name that reached Windows.
        self.assertTrue(len(opened) == 2 and all(path.startswith("\\\\?\\") for path in opened), opened)

    def test_only_a_plain_drive_path_reaches_windows(self):
        plain = str(self.project)
        for path in ("\\\\?\\" + plain, "//?/" + plain.replace("\\", "/"), "\\\\.\\" + plain, "//./" + plain,
                     "\\\\?\\pipe\\x", "//?/pipe/x", "\\\\.\\pipe\\x", "\\\\localhost\\pipe\\x", "\\\\?\\NUL",
                     "\\\\?\\GLOBALROOT\\Device\\Null", "\\\\?\\UNC\\localhost\\share\\x", "\\\\localhost\\share\\x",
                     plain + "::$INDEX_ALLOCATION", plain + ":stream"):
            for form in (path, Path(path)):
                with self.subTest(path=path), patch.object(manifest.kernel, "CreateFileW") as opened:
                    with self.assertRaisesRegex(ValueError, "unsupported input"):
                        manifest.snapshot(form)
                    opened.assert_not_called()
        for name in ("NUL", "CON", "COM1"):
            self.refused(name)
            self.refused(self.project / name)

    def test_other_spellings_of_a_drive_path_open_the_same_directory(self):
        plain = str(self.project)
        for path in (plain.upper(), plain.replace("\\", "/"), plain + "\\", plain + "\\.", plain + "\\..\\project",
                     plain + ".", plain + " "):  # Windows drops a dot or space at the end of a name.
            with self.subTest(path=path):
                self.assertEqual(manifest.target(path), digest(DATA))
                self.assertEqual(os.path.normcase(os.path.realpath(path)), os.path.normcase(plain))

    def test_failed_open_never_reaches_the_descriptor(self):
        with patch.object(manifest.msvcrt, "open_osfhandle") as convert, self.assertRaises(FileNotFoundError):
            manifest.snapshot(self.root / "missing")
        convert.assert_not_called()

    def test_a_file_is_not_opened_as_the_directory(self):
        with self.assertRaisesRegex(ValueError, "unsupported input"):
            manifest._open_windows_directory(self.input)

    def test_every_outcome_closes_its_handles(self):
        import ctypes
        from ctypes import wintypes
        link, folder, held = self.root / "link", self.make("folder", b""), self.make("held", DATA)
        link.mkdir()
        set_junction(link, self.project)
        (folder / "manifest.json").unlink()
        (folder / "manifest.json").mkdir()
        linked, cased = self.make("linked", DATA), self.make("cased", DATA)
        set_reparse(linked / "manifest.json", 0xA000001D, struct.pack("<L", 2) + b"x")
        (cased / "manifest.json").rename(cased / "Manifest.json")
        cases = [self.project, link, folder, held, linked, cased, self.input, self.root / "missing"]

        def handles():
            count = wintypes.DWORD()
            counter = manifest.kernel.GetProcessHandleCount
            counter.argtypes, counter.restype = (wintypes.HANDLE, wintypes.LPVOID), wintypes.BOOL
            self.assertTrue(counter(wintypes.HANDLE(-1), ctypes.byref(count)))
            return count.value

        def grown(action):
            action()
            before = handles()
            for _ in range(30):
                action()
            return handles() - before

        with open(held / "manifest.json", "ab"):
            for directory in cases:
                with self.subTest(directory=directory.name):
                    self.assertLess(grown(lambda: manifest.target(directory)), 15)
        with patch.object(manifest.msvcrt, "open_osfhandle", side_effect=OSError):
            self.assertLess(grown(lambda: self.assertIsNone(manifest.target(self.project))), 15)

        def interrupted():
            with self.assertRaises(KeyboardInterrupt):
                manifest.target(self.project)

        with patch.object(manifest.msvcrt, "open_osfhandle", side_effect=KeyboardInterrupt):
            self.assertLess(grown(interrupted), 15)

        # An interrupt at every later step: the first or second file, its attributes or its reading.
        for name, step in (("fstat", 1), ("fstat", 2), ("fstat", 3), ("fstat", 4), ("fdopen", 1)):
            calls = []

            def interrupt(*args, **options):
                calls.append(args)
                if len(calls) % step == 0:
                    raise KeyboardInterrupt
                return getattr(os, name)(*args, **options)

            limited = type("Os", (), {"__getattr__": lambda _, key: getattr(os, key)})()
            setattr(limited, name, interrupt)
            with self.subTest(name=name, step=step), patch.object(manifest, "os", limited):
                self.assertLess(grown(interrupted), 15)


if __name__ == "__main__":
    unittest.main()
