"""Run the CLIs of a trial side by side. One that reaches its time limit ends alone.

    runs = Runs(RECORD.sqlite, OUTPUT_FOLDER, judge)
    runs.run([dict(id="a", family="x", cmd=[...], limit=1200), ...], slots=3)

judge(code, out, err) reads the two output files and returns "answer", "quota" or None. It must not guess.
code is None if the CLI itself had not ended. States in the record:
answered, timeout, quota, unknown (ended without evidence), not_started, and
unsettled (the end of all its processes was not confirmed). No state yet: running, or the recorder died.
An ID in the record is never started again. `trial_run.py RECORD.sqlite` lists what is not settled.
"""
from contextlib import closing, contextmanager, suppress
import ctypes
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time

GRACE = 2  # Seconds for children to end by themselves after an answer.
STOP = 10  # Seconds to confirm that everything has ended.
COLUMNS = ("code", "evidence", "late", "left", "rest", "error", "seconds", "state")


class Lost(Exception):
    """It is no longer known which processes are left."""


class WindowsTree:
    """A Job Object holds the CLI and all its descendants. Windows ends them if the recorder dies."""
    def __init__(self, cmd, **options):
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k.CreateJobObjectW.restype = ctypes.c_void_p
        self.job, self.cli = ctypes.c_void_p(self.k.CreateJobObjectW(None, None)), None
        rule = (ctypes.c_uint64 * 18)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION on 64-bit Windows.
        rule[2] = 0x2000  # KILL_ON_JOB_CLOSE
        try:
            if not self.k.SetInformationJobObject(self.job, 9, rule, ctypes.sizeof(rule)):
                raise ctypes.WinError(ctypes.get_last_error())
            # Suspended, without a window: no child can start before the job holds the CLI.
            self.cli = subprocess.Popen(cmd, creationflags=0x08000004, **options)
            handle = ctypes.c_void_p(int(self.cli._handle))
            if not self.k.AssignProcessToJobObject(self.job, handle) or ctypes.WinDLL("ntdll").NtResumeProcess(handle):
                raise OSError("the CLI could not be placed in its job")
        except OSError:
            if self.cli:  # It never ran.
                self.cli.kill()
                self.cli.wait()
            self.close()
            raise

    def look(self):
        """Exit code of the CLI, or None, and the number of its living descendants."""
        code, data = self.cli.poll(), (ctypes.c_uint32 * 12)()  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
        if not self.k.QueryInformationJobObject(self.job, 1, data, ctypes.sizeof(data), None):
            raise Lost
        return code, max(0, data[10] - (code is None))

    def stop(self):
        """End everything. Returns the number of processes left."""
        until = time.monotonic() + STOP
        while True:
            self.k.TerminateJobObject(self.job, 9)
            code, left = self.look()
            if code is not None and not left or time.monotonic() >= until:
                return left + (code is None)
            time.sleep(0.02)

    def close(self):
        self.k.CloseHandle(self.job)


class LinuxTree:
    """host() is the parent of the CLI and inherits every orphan. It stops them if the recorder dies."""
    def __init__(self, cmd, **options):
        self.host, (self.link, far) = None, socket.socketpair()
        self.link.settimeout(2 * STOP)
        self.lines = self.link.makefile("rb")
        try:
            with far:
                self.host = subprocess.Popen(
                    [sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()), "--host", str(far.fileno()), *cmd],
                    pass_fds=[far.fileno()], start_new_session=True, **options)
            if self._ask(b"?") == [None, None]:
                raise OSError("the CLI did not start")
        except OSError:
            self.close()
            raise

    def _ask(self, letter):
        try:
            self.link.sendall(letter)
            return json.loads(self.lines.readline())
        except (OSError, ValueError):
            raise Lost from None

    def look(self):
        return self._ask(b"?")

    def stop(self):
        code, left = self._ask(b"k")
        return left + (code is None)

    def close(self):
        self.lines.close()
        self.link.close()  # The host stops what is left, then ends.
        if self.host:
            with suppress(subprocess.TimeoutExpired):
                self.host.wait(1)


def host(link, cmd):
    """Linux only. Signals go only to own children that were not waited for: such a PID cannot be reused."""
    if ctypes.CDLL(None).prctl(36, *map(ctypes.c_ulong, (1, 0, 0, 0))):  # PR_SET_CHILD_SUBREAPER
        sys.exit("no subreaper")
    try:
        cli = subprocess.Popen(cmd, start_new_session=True)  # Kept: its disposal would take the exit code.
    except OSError:
        return link.sendall(b"[null, null]\n")
    code = None

    def reap():
        """False once no descendant exists: an orphan always becomes a child of this process."""
        nonlocal code
        try:
            while (found := os.waitpid(-1, os.WNOHANG))[0]:
                if found[0] == cli.pid and code is None:
                    code = os.waitstatus_to_exitcode(found[1])
            return True
        except ChildProcessError:
            return False

    def parents():
        for path in Path("/proc").glob("[0-9]*/stat"):
            try:
                state, parent = path.read_text(errors="replace").rpartition(")")[2].split()[:2]
            except (OSError, ValueError):
                continue  # It has just ended.
            if state not in "ZX":
                yield int(path.parent.name), int(parent)

    def left():
        if not reap():
            return 0
        known, family = list(parents()), {os.getpid()}
        while more := {pid for pid, parent in known if parent in family} - family:
            family |= more
        return max(code is not None, len(family) - 1 - (code is None))

    def stop():
        until = time.monotonic() + STOP
        while reap() and time.monotonic() < until:
            for pid, parent in parents():
                if parent == os.getpid():
                    with suppress(PermissionError):  # Then it stays and is reported as left.
                        os.kill(pid, signal.SIGKILL)
            time.sleep(0.01)

    try:
        while letter := link.recv(1):
            if letter == b"k":
                stop()
            count = left()  # It also updates the code.
            link.sendall(json.dumps([code, int(count)]).encode() + b"\n")
    finally:  # The recorder has closed the link or died.
        stop()


Tree = WindowsTree if sys.platform == "win32" else LinuxTree


@contextmanager
def opened(record):
    with closing(sqlite3.connect(record, timeout=30, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.execute("COMMIT")


def unsettled(record):
    """IDs that were started and whose end is not confirmed."""
    with closing(sqlite3.connect(Path(record).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return [r[0] for r in db.execute("SELECT id FROM runs WHERE state IS NULL OR state='unsettled' ORDER BY n")]


class Runs:
    def __init__(self, record, folder, judge):
        if sys.platform not in ("win32", "linux"):
            raise RuntimeError("Windows or Linux required")
        self.record, self.folder, self.judge = Path(record), Path(folder), judge
        with opened(record) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS runs(n INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, family TEXT
                NOT NULL, started REAL NOT NULL, code, evidence, late, left, rest, error, seconds, state)""")

    def launch(self, id, family, cmd, limit, stdin=os.devnull, **options):
        """Run one CLI to its end and return its record. Only a new ID of a family with quota starts."""
        with opened(self.record) as db:
            if old := db.execute("SELECT * FROM runs WHERE id=?", (id,)).fetchone():
                return dict(old)
            if db.execute("SELECT 1 FROM runs WHERE family=? AND evidence='quota'", (family,)).fetchone():
                return dict(id=id, family=family, state="held")
            n = db.execute("INSERT INTO runs(id, family, started) VALUES(?,?,?)", (id, family, time.time())).lastrowid
        # The start is on disk before the process exists. A crash from here on leaves the ID unsettled.
        begun, seen = time.monotonic(), dict.fromkeys(COLUMNS)
        try:
            out, err = (self.folder / f"{n:04}.{end}" for end in ("out", "err"))
            self._follow(seen, limit, out, err, cmd, stdin, options)
        except Exception as exc:
            seen.update(state="unsettled", error=type(exc).__name__)
        seen["seconds"] = round(time.monotonic() - begun, 3)
        with opened(self.record) as db:
            db.execute(f"UPDATE runs SET {','.join(c + '=?' for c in COLUMNS)} WHERE n=?", (*seen.values(), n))
            return dict(db.execute("SELECT * FROM runs WHERE n=?", (n,)).fetchone())

    def _follow(self, seen, limit, out, err, cmd, stdin, options):
        def evidence():
            try:
                found = self.judge(seen["code"], out, err)
            except Exception:  # A reader that fails has found nothing.
                return None
            return found if found in ("answer", "quota") else None

        begun = time.monotonic()
        try:
            with open(stdin, "rb") as i, out.open("xb") as o, err.open("xb") as e:
                tree = Tree([str(c) for c in cmd], stdin=i, stdout=o, stderr=e, **options)
        except OSError as exc:
            return seen.update(state="not_started", error=type(exc).__name__)
        try:
            try:
                while True:
                    code, seen["left"] = tree.look()
                    if code is not None and seen["code"] is None:
                        seen.update(code=code, evidence=evidence())
                        ended = time.monotonic()
                    if code is not None and not seen["left"]:
                        break
                    if seen["evidence"]:  # Only children are left. They cost the slot no more than GRACE.
                        if time.monotonic() - ended >= GRACE:
                            break
                    elif time.monotonic() - begun >= limit:
                        seen["late"] = True
                        break
                    time.sleep(0.05)
            except Lost:
                seen.update(left=None, error="Lost")
            try:
                seen["rest"] = tree.stop()
            except Lost:
                seen["error"] = "Lost"
        finally:
            tree.close()
        seen["evidence"] = seen["evidence"] or evidence()
        seen["state"] = ("unsettled" if seen["rest"] != 0 else "quota" if seen["evidence"] == "quota" else
                         "timeout" if seen["late"] else "answered" if seen["evidence"] else "unknown")

    def run(self, jobs, slots):
        """Give each free slot the next job. Whatever happens to one job, the others go on."""
        if len({job["id"] for job in jobs}) != len(jobs):
            raise ValueError("duplicate id")
        waiting, results, lock, ended = iter(jobs), {}, threading.Lock(), threading.Event()

        def slot():
            while not ended.is_set():
                with lock:
                    job = next(waiting, None)
                if job is None:
                    return
                try:
                    results[job["id"]] = self.launch(**job)
                except Exception as exc:  # The record itself failed: it still shows what had started.
                    results[job["id"]] = dict(id=job["id"], state=None, error=type(exc).__name__)

        threads = [threading.Thread(target=slot, daemon=True) for _ in range(slots)]
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        finally:
            ended.set()  # After an interruption nothing new starts.
        return results


if __name__ == "__main__":
    if sys.argv[1:2] == ["--host"]:
        host(socket.socket(fileno=int(sys.argv[2])), sys.argv[3:])
    elif len(sys.argv) == 2:
        print(json.dumps(unsettled(sys.argv[1]), ensure_ascii=False))
    else:
        sys.exit(__doc__)
