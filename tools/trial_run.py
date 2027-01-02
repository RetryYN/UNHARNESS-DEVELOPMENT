"""Run the CLIs of a trial side by side. One that reaches its time limit ends alone.

    create(RECORD.sqlite)  # Once. Runs() only opens a record that exists.
    runs = Runs(RECORD.sqlite, OUTPUT_FOLDER,
                {"x": [("quota", "err", "limit reached", {1}), ("answer", "out", "DONE", {0})]})
    runs.run([dict(id="a", family="x", cmd=[...], limit=1200), ...], slots=3)

The rules of a family tell what its output means: evidence, file, text in it, and exit codes (None: any). The
first that fits counts. The code is None if the CLI itself did not end before its limit.
States in the record: answered (its end was seen before the limit), timeout (evidence tells if it had answered),
quota, unknown (ended without evidence), not_started, and unsettled (the end of all its processes, or its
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
COLUMNS = ("code", "evidence", "late", "left", "rest", "error", "seconds", "state")
BLANK = dict.fromkeys(("n", "id", "family", "started", *COLUMNS))


class Lost(Exception):
    """It is no longer known which processes are left."""


class WindowsTree:
    """A Job Object holds the CLI from its creation and all its descendants. Windows ends them if the recorder dies."""
    def __init__(self, cmd, stdin, stdout, stderr, cwd=None, env=None):
        import msvcrt
        self.k, size = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.c_size_t()
        self.k.CreateJobObjectW.restype = ctypes.c_void_p
        self.job, self.cli = ctypes.c_void_p(self.k.CreateJobObjectW(None, None)), None
        rule = (ctypes.c_uint64 * 18)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION on 64-bit Windows.
        rule[2] = 0x2000  # KILL_ON_JOB_CLOSE
        files = (ctypes.c_uint64 * 3)(*(msvcrt.get_osfhandle(f.fileno()) for f in (stdin, stdout, stderr)))
        for file in files:
            os.set_handle_inheritable(file, True)
        self.k.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))  # It tells the size.
        attributes, made = ctypes.create_string_buffer(size.value), (ctypes.c_void_p * 3)()
        start = (ctypes.c_uint64 * 14)(112)  # STARTUPINFOEXW: its size, STARTF_USESTDHANDLES, files and attributes.
        start[7], start[10:] = 0x100 << 32, [*files, ctypes.addressof(attributes)]
        add = lambda kind, value: self.k.UpdateProcThreadAttribute(
            attributes, 0, ctypes.c_size_t(kind), ctypes.byref(value), ctypes.c_size_t(ctypes.sizeof(value)), None, None)
        if not (self.k.SetInformationJobObject(self.job, 9, rule, ctypes.sizeof(rule))
                and self.k.InitializeProcThreadAttributeList(attributes, 2, 0, ctypes.byref(size))
                and add(0x20002, files) and add(0x2000D, self.job)  # HANDLE_LIST, JOB_LIST
                and self.k.CreateProcessW(  # No window, Unicode environment, extended startup information.
                    None, ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd)), None, None, True, 0x08080400,
                    None if env is None else ctypes.create_unicode_buffer(
                        "".join(f"{k}={v}\0" for k, v in env.items()) + "\0"),
                    cwd and str(cwd), ctypes.byref(start), made)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error
        self.cli = ctypes.c_void_p(made[0])
        self.k.CloseHandle(ctypes.c_void_p(made[1]))

    def look(self):
        """Exit code of the CLI, or None, and the number of its living descendants."""
        code, data = ctypes.c_uint32(), (ctypes.c_uint32 * 12)()  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
        ended = self.k.WaitForSingleObject(self.cli, 0) == 0 and self.k.GetExitCodeProcess(self.cli, ctypes.byref(code))
        if not self.k.QueryInformationJobObject(self.job, 1, data, ctypes.sizeof(data), None):
            raise Lost
        return code.value if ended else None, max(0, data[10] - (not ended))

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
        if self.cli:
            self.k.CloseHandle(self.cli)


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


Tree = {"win32": WindowsTree, "linux": LinuxTree}[sys.platform]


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
        if db.in_transaction:
            db.execute("COMMIT")


def unsettled(record):
    """IDs that were started and whose end is not confirmed."""
    with opened(record) as db:
        return [r[0] for r in db.execute("SELECT id FROM runs WHERE state IS NULL OR state='unsettled' ORDER BY n")]


class Runs:
    """Use one object, in one process, for a record at a time: closed families are known only here."""
    def __init__(self, record, folder, rules):
        for evidence, source, text, codes in (rule for family in rules.values() for rule in family):
            if evidence not in ("answer", "quota") or source not in ("out", "err") or not text.encode():
                raise ValueError("wrong rule")
        self.record, self.folder, self.rules = Path(record), Path(folder), rules
        # A family is closed before one of its CLIs is looked at, and opened again only if that one is running or
        # recorded. A start is booked only while its family is open. So no start follows an end that was seen.
        self.gate, self.closed, self.last, self.broken = threading.Condition(), {}, 0, None

    def _open(self, n):
        with self.gate:
            self.closed.pop(n, None)
            self.gate.notify_all()

    def _book(self, id, family):
        """Number of a new start, or the reply without one. None: ask again later."""
        held = BLANK | dict(id=id, family=family, state="held", error=self.broken)
        if self.broken:
            return held
        try:
            with opened(self.record) as db:
                last = db.execute("SELECT coalesce(max(n), 0) FROM runs").fetchone()[0]
                if last < self.last:
                    raise sqlite3.DatabaseError("the record was replaced")
                if old := db.execute("SELECT * FROM runs WHERE id=?", (id,)).fetchone():
                    return dict(old)
                if db.execute("SELECT 1 FROM runs WHERE family=? AND state='quota'", (family,)).fetchone():
                    return held | dict(error="quota")
                n = db.execute("INSERT INTO runs(id, family, started) VALUES(?,?,?)", (id, family, time.time())).lastrowid
                with self.gate:
                    if family in self.closed.values():
                        db.execute("ROLLBACK")
                        return None
                    db.execute("COMMIT")
                    self.last = n
        except (sqlite3.Error, OSError) as exc:
            self.broken = f"record: {exc}"
            return held | dict(error=self.broken)
        return n  # On disk before the process exists. A crash from here on leaves the ID unsettled.

    def launch(self, **job):
        """Run one CLI to its end and return its record. Several threads may call this."""
        return self.run([job], 1)[job["id"]]

    def _finish(self, n, id, family, cmd, limit, stdin=os.devnull, **options):
        seen = dict.fromkeys(COLUMNS) | dict(state="unsettled")
        files = {end: self.folder / f"{n:04}.{end}" for end in ("out", "err")}
        begun = time.monotonic()
        try:
            self._follow(seen, n, family, begun, limit, files, cmd, stdin, options)
        except Exception as exc:
            seen["error"] = type(exc).__name__
        seen["seconds"] = round(time.monotonic() - begun, 3)
        if seen["rest"] == 0:  # Only now the output is final.
            with suppress(OSError, MemoryError):
                seen["evidence"] = next((evidence for evidence, source, text, codes in self.rules[family] if (
                    codes is None or seen["code"] in codes) and text.encode() in files[source].read_bytes()), None)
            seen["state"] = ("quota" if seen["evidence"] == "quota" else "timeout" if seen["late"] else
                             "answered" if seen["evidence"] else "unknown")
        try:
            with opened(self.record) as db:
                if db.execute(f"UPDATE runs SET {','.join(c + '=?' for c in COLUMNS)} WHERE n=? AND id=?",
                              (*seen.values(), n, id)).rowcount != 1:
                    raise sqlite3.DatabaseError("the record was replaced")
                return dict(db.execute("SELECT * FROM runs WHERE n=?", (n,)).fetchone())
        except (sqlite3.Error, OSError) as exc:  # What was seen is returned, but nothing else starts.
            self.broken = f"record: {exc}"
            return BLANK | seen | dict(n=n, id=id, family=family, state="unsettled", error=self.broken)

    def _follow(self, seen, n, family, begun, limit, files, cmd, stdin, options):
        try:
            with open(stdin, "rb") as i, files["out"].open("xb") as o, files["err"].open("xb") as e:
                tree = Tree([str(c) for c in cmd], stdin=i, stdout=o, stderr=e, **options)
        except OSError as exc:
            return seen.update(state="not_started", error=type(exc).__name__)
        try:
            with suppress(Lost):
                until = None
                while True:
                    with self.gate:
                        self.closed[n] = family
                    code, seen["left"] = tree.look()
                    now = time.monotonic() - begun  # After the look: an end seen in time was in time.
                    if until is None and (code is not None or now >= limit):
                        seen.update(code=code, late=now >= limit)
                        until = now if seen["late"] else min(now + GRACE, limit)
                    if until is None:
                        self._open(n)
                    elif not seen["left"] or now >= until:
                        break
                    time.sleep(0.05)
            try:
                seen["rest"] = tree.stop()
            except Lost:
                seen["error"] = "Lost"
        finally:
            tree.close()

    def run(self, jobs, slots):
        """Give each free slot the next job that may start. Whatever happens to one job, the others go on."""
        needed, waiting, results = {"id", "family", "cmd", "limit"}, list(jobs), {}
        if len({job["id"] for job in jobs}) != len(jobs) or not all(
                needed <= job.keys() <= needed | {"stdin", "cwd", "env"} and job["family"] in self.rules for job in jobs):
            raise ValueError("duplicate id, wrong field or family without rules")

        def slot():
            while True:
                with self.gate:
                    while not (job := next((j for j in waiting if j["family"] not in self.closed.values()), None)):
                        if not waiting:
                            return
                        self.gate.wait(0.5)
                    waiting.remove(job)
                if (n := self._book(job["id"], job["family"])) is None:
                    waiting.insert(0, job)
                elif isinstance(n, dict):
                    results[job["id"]] = n
                else:
                    results[job["id"]] = self._finish(n, **job)
                    self._open(n)

        threads = [threading.Thread(target=slot, daemon=True) for _ in range(slots)]
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                while thread.is_alive():
                    thread.join(0.5)
        finally:
            waiting.clear()  # After an interruption nothing new starts.
        return {job["id"]: results[job["id"]] for job in jobs}


if __name__ == "__main__":
    if sys.argv[1:2] == ["--host"]:
        host(socket.socket(fileno=int(sys.argv[2])), sys.argv[3:])
    elif len(sys.argv) == 2:
        print(json.dumps(unsettled(sys.argv[1]), ensure_ascii=False))
    else:
        sys.exit(__doc__)
