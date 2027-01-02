"""Run the CLIs of a trial side by side. One that reaches its time limit ends alone.

    create(RECORD.sqlite)  # Once. Runs() only opens a record that exists.
    runs = Runs(RECORD.sqlite, OUTPUT_FOLDER, judge)
    runs.run([dict(id="a", family="x", cmd=[...], limit=1200), ...], slots=3)

judge(code, out, err) reads the two output files and returns "answer", "quota" or None. It must not guess.
It is asked once, in its own thread, after all processes of the job have been stopped. code is None if the
CLI itself did not end before that. States in the record:
answered (its end was seen before the limit), timeout (evidence tells if it had answered), quota,
unknown (ended without evidence), not_started, and unsettled (the end of all its processes, or its
record, was not confirmed). No state yet: running, or the recorder died.
held is not recorded: not started, because of error. An ID in the record is never started again.
`trial_run.py RECORD.sqlite` lists what is not settled.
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

GRACE = 2  # Seconds for children to end by themselves after the CLI.
STOP = 10  # Seconds to confirm that everything has ended.
JUDGE = 10  # Seconds for judge().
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
        except (OSError, Lost):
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
                fields = path.read_text(errors="replace").rpartition(")")[2].split()
            except (OSError, ValueError):
                continue  # It has just ended.
            if fields[0] not in "ZX" or int(fields[17]) > 1:  # The main thread may end before the others.
                yield int(path.parent.name), int(fields[1])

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


SCHEMA = """CREATE TABLE runs(n INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, family TEXT NOT NULL,
    started REAL NOT NULL, code, evidence CHECK(evidence IN ('answer', 'quota')), late, left, rest, error, seconds,
    state CHECK(state IN ('answered', 'timeout', 'quota', 'unknown', 'not_started', 'unsettled')))"""


def create(record):
    Path(record).open("xb").close()
    with closing(sqlite3.connect(record)) as db:
        db.execute(SCHEMA)


@contextmanager
def opened(record):
    """One transaction on a record that is whole. A damaged one must not look like "nothing started"."""
    with closing(sqlite3.connect(Path(record).resolve().as_uri() + "?mode=rw", uri=True, timeout=30,
                                 isolation_level=None)) as db:
        db.execute("BEGIN IMMEDIATE")
        if [r[0] for r in db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name")] != [
                SCHEMA, "CREATE TABLE sqlite_sequence(name,seq)"]:
            raise sqlite3.DatabaseError("not a record of trial_run")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise sqlite3.DatabaseError("damaged record")
        # Rows are never deleted, and SQLite keeps the last number apart from them.
        if len({*db.execute("SELECT count(*) FROM runs UNION ALL SELECT coalesce(max(n), 0) FROM runs UNION ALL "
                            "SELECT coalesce(max(seq), 0) FROM sqlite_sequence")}) != 1:
            raise sqlite3.DatabaseError("rows are missing")
        db.row_factory = sqlite3.Row
        yield db
        db.execute("COMMIT")


def unsettled(record):
    """IDs that were started and whose end is not confirmed."""
    with opened(record) as db:
        return [r[0] for r in db.execute("SELECT id FROM runs WHERE state IS NULL OR state='unsettled' ORDER BY n")]


class Runs:
    """Use one object, in one process, for a record at a time: families in `reading` are known only here."""
    def __init__(self, record, folder, judge):
        if sys.platform not in ("win32", "linux"):
            raise RuntimeError("Windows or Linux required")
        self.record, self.folder, self.judge = Path(record), Path(folder), judge
        self.gate, self.reading, self.last, self.broken = threading.Condition(), {}, 0, None

    def _waits(self, family):
        """True from the moment an end or a limit is seen until the result is in the record."""
        return family in list(self.reading.values())

    def _claim(self, id, family):
        """Number of a new start, or 0 and the reply without one. None: ask again later."""
        def held(reason):
            return 0, dict(id=id, family=family, state="held", error=reason)
        if self._waits(family):
            return None
        if self.broken:
            return held(self.broken)
        try:
            with opened(self.record) as db:
                last = db.execute("SELECT coalesce(max(n), 0) FROM runs").fetchone()[0]
                if last < self.last:
                    raise sqlite3.DatabaseError("the record was replaced")
                self.last = last
                if old := db.execute("SELECT * FROM runs WHERE id=?", (id,)).fetchone():
                    return 0, dict(old)
                if db.execute("SELECT 1 FROM runs WHERE family=? AND evidence='quota'", (family,)).fetchone():
                    return held("quota")
                if self._waits(family):  # Seen while this waited for the record.
                    return None
                self.last = db.execute("INSERT INTO runs(id, family, started) VALUES(?,?,?)",
                                       (id, family, time.time())).lastrowid
        except (sqlite3.Error, OSError) as exc:
            self.broken = f"record: {exc}"
            return held(self.broken)
        return self.last, None  # On disk before the process exists. A crash from here on leaves the ID unsettled.

    def launch(self, **job):
        """Run one CLI to its end and return its record. Several threads may call this."""
        return self.run([job], 1)[job["id"]]

    def _finish(self, n, stopped, id, family, cmd, limit, stdin=os.devnull, **options):
        seen, out, err = dict.fromkeys(COLUMNS), *(self.folder / f"{n:04}.{end}" for end in ("out", "err"))
        begun = time.monotonic()
        try:  # Nothing in here waits for the judge or for the record.
            self._follow(seen, lambda: self.reading.update({n: family}), limit, out, err, cmd, stdin, options)
        except Exception as exc:
            seen.update(state="unsettled", error=type(exc).__name__)
        self.reading[n] = family
        seen["seconds"] = round(time.monotonic() - begun, 3)
        stopped()
        if seen["state"] != "not_started":
            self._read(seen, out, err)
            seen["state"] = seen["state"] or (
                "unsettled" if seen["rest"] != 0 else "quota" if seen["evidence"] == "quota" else
                "timeout" if seen["late"] else "answered" if seen["evidence"] else "unknown")
        try:
            with opened(self.record) as db:
                if db.execute(f"UPDATE runs SET {','.join(c + '=?' for c in COLUMNS)} WHERE n=? AND id=?",
                              (*seen.values(), n, id)).rowcount != 1:
                    raise sqlite3.DatabaseError("the record was replaced")
                row = dict(db.execute("SELECT * FROM runs WHERE n=?", (n,)).fetchone())
        except (sqlite3.Error, OSError) as exc:  # What was seen is returned, but nothing else starts.
            self.broken = f"record: {exc}"
            row = dict(seen, n=n, id=id, family=family, state="unsettled", error=self.broken)
        return row

    def _read(self, seen, out, err):
        found = []

        def ask():
            with suppress(Exception):  # A reader that fails has found nothing.
                found.append(self.judge(seen["code"], out, err))

        reader = threading.Thread(target=ask, daemon=True)
        reader.start()
        reader.join(JUDGE)
        if not (found := found[:]):
            seen["error"] = seen["error"] or "judge"
        elif found[0] in ("answer", "quota"):
            seen["evidence"] = found[0]

    def _follow(self, seen, ended, limit, out, err, cmd, stdin, options):
        begun = time.monotonic()
        try:
            with open(stdin, "rb") as i, out.open("xb") as o, err.open("xb") as e:
                tree = Tree([str(c) for c in cmd], stdin=i, stdout=o, stderr=e, **options)
        except OSError as exc:
            return seen.update(state="not_started", error=type(exc).__name__)
        try:
            with suppress(Lost):
                until = None
                while until is None or seen["left"] and now < until:
                    time.sleep(0.05)
                    code, seen["left"] = tree.look()
                    now = time.monotonic() - begun  # After the look: an end seen in time was in time.
                    if until is None and (code is not None or now >= limit):
                        ended()
                        seen.update(code=code, late=now >= limit)
                        until = now if seen["late"] else min(now + GRACE, limit)
            try:
                seen["rest"] = tree.stop()
            except Lost:
                seen["error"] = "Lost"
        finally:
            tree.close()

    def run(self, jobs, slots):
        """Give each free slot the next job that may start. Whatever happens to one job, the others go on."""
        if len({job["id"] for job in jobs}) != len(jobs):
            raise ValueError("duplicate id")
        waiting, busy, results = list(jobs), set(), {}

        def work(n, job):
            def stopped():
                with self.gate:
                    busy.discard(n)
                    self.gate.notify_all()
            try:
                row = self._finish(n, stopped, **job)
            except Exception as exc:  # For example a wrong key in the job. The record shows it as open.
                row = dict(id=job["id"], family=job["family"], state="unsettled", error=type(exc).__name__)
            with self.gate:
                results[job["id"]] = row
                self.reading.pop(n, None)
                busy.discard(n)
                self.gate.notify_all()

        with self.gate:  # An interruption leaves this loop, so nothing new starts.
            while len(results) < len(jobs):
                job = next((j for j in waiting if not self._waits(j["family"])), None) if len(busy) < slots else None
                if not job or not (claim := self._claim(job["id"], job["family"])):
                    self.gate.wait(0.5)
                    continue
                waiting.remove(job)
                if claim[0]:
                    busy.add(claim[0])
                    threading.Thread(target=work, args=(claim[0], job), daemon=True).start()
                else:
                    results[job["id"]] = claim[1]
        return {job["id"]: results[job["id"]] for job in jobs}


if __name__ == "__main__":
    if sys.argv[1:2] == ["--host"]:
        host(socket.socket(fileno=int(sys.argv[2])), sys.argv[3:])
    elif len(sys.argv) == 2:
        print(json.dumps(unsettled(sys.argv[1]), ensure_ascii=False))
    else:
        sys.exit(__doc__)
