"""Pinned reads of one input. Links, replacement and sharing use the real file system."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import struct
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import mcp_project
import project_manifest as manifest
import runtime as rt
from test_mcp_project import RepositoryCase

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

        def input_pinned(fd, mode):
            denied(self.input.rename, self.project / "moved")
            denied(self.input.unlink)
            denied(os.replace, spare, self.input)
            denied(self.input.write_bytes, b"{}")
            denied(self.project.rename, self.root / "moved")
            self.assertEqual(self.input.read_bytes(), DATA)  # Readers are not disturbed.
            (self.project / "unrelated").write_bytes(b"")  # Nor is other work in the directory.
            return os.fdopen(fd, mode)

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
            for path in (directory, directory[4:]):
                self.assertEqual(manifest.target(path), digest(DATA))
        # Python may opt in to long paths by itself, so look at the name that reached Windows.
        self.assertTrue(len(opened) == 4 and all(path.startswith("\\\\?\\") for path in opened), opened)

    def test_literal_name_never_reaches_its_neighbour(self):
        # Outside the literal form, Windows drops the dot or space at the end of a name.
        literal = "\\\\?\\" + str(self.root) + "\\"
        for name, near in (("project.", "project"), ("project ", "project"), ("parent.\\child", "parent\\child")):
            with self.subTest(name=name):
                os.makedirs(self.root / near, exist_ok=True)
                (self.root / near / "manifest.json").write_bytes(DATA)
                for path in (literal + name, (literal + name).replace("\\", "/")):
                    self.refused(path)
                os.makedirs(literal + name)
                self.addCleanup(shutil.rmtree, literal + name.split("\\")[0])
                Path(literal + name, "manifest.json").write_bytes(b"[]")
                for path in (literal + name, (literal + name).replace("\\", "/"), Path(literal + name)):
                    self.assertEqual(manifest.target(path), digest(b"[]"))
                self.assertEqual(manifest.target(literal + near), digest(DATA))
        for path in ("\\\\.\\" + str(self.project), "//./" + str(self.project), "NUL"):
            with self.assertRaisesRegex(ValueError, "unsupported input"):
                manifest.snapshot(path)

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


@WINDOWS
class WindowsChecks(RepositoryCase):
    def test_redirected_project_is_held_without_claiming(self):
        project, away = self.root / "alpha", self.root / "away"
        receiver = self.connect()
        project.rename(away)
        project.mkdir()
        set_junction(project, away)
        # Checks the location rule too: the junction resolves to another directory.
        self.assertEqual(receiver.call("dispatch", repository="alpha", operation="same-op")["state"], "held")
        project.rmdir()
        away.rename(project)
        (project / "manifest.json").unlink()
        (project / "manifest.json").mkdir()
        set_junction(project / "manifest.json", self.root / "beta")
        self.assertEqual(receiver.call("dispatch", repository="alpha", operation="same-op"),
                         {"state": "held", "reason": "target_changed", "repository": "alpha"})
        self.assertEqual(self.launches("alpha"), [])
        (project / "manifest.json").rmdir()
        self.write("alpha", b"{}")
        self.assertEqual(receiver.call("dispatch", repository="alpha", operation="same-op")["verdict"], "pass")

    def test_child_checks_the_pinned_input_again(self):
        popen = subprocess.Popen

        def replaced(*args, **options):
            self.write("alpha", b"[]")
            return popen(*args, **options)

        with patch.object(rt.subprocess, "Popen", replaced):
            result = self.connect().call("dispatch", repository="alpha", operation="same-op")
        self.assertEqual((result["code"], result["verdict"]), (manifest.UNVERIFIED, "unverified"))

    def test_long_path_outside_ascii_completes(self):
        top = "\\\\?\\" + str(self.root / ("案件-é-" + "長" * 100))
        directory = os.path.join(top, "x" * 100, "y" * 100)
        os.makedirs(directory)
        self.addCleanup(shutil.rmtree, top)
        shutil.copyfile(self.root / "alpha/manifest.json", os.path.join(directory, "manifest.json"))
        with closing(sqlite3.connect(self.entries[0]["db"])) as db, db:
            db.execute("DELETE FROM repository_bindings")
        entry = dict(self.entries[0], directory=directory[4:])
        mcp_project.bind_repository(entry["db"], "client", "harness", "alpha", entry["directory"])
        result = self.connect([entry]).call("dispatch", repository="alpha", operation="same-op")
        self.assertEqual((result["state"], result["verdict"]), ("finished", "pass"), result)


if __name__ == "__main__":
    unittest.main()
