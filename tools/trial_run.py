"""Run the CLIs of a trial side by side. One that reaches its time limit ends alone.

Each CLI has a host: a process that starts it, keeps its time, stops it, judges its output and writes one result.
The recorder books IDs, starts hosts and takes results. However late it is, no limit, stop or result changes.
Example, states and fields: docs/governance/supervisor-trial.md. `trial_run.py RECORD.sqlite` lists unconfirmed IDs.
"""
from contextlib import closing, suppress
import ctypes
import hashlib
import json
import os
from pathlib import Path
import queue
import secrets
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

WINDOWS = sys.platform == "win32"  # 64-bit Python: sizes and places in its structures are fixed below.
TICK = 0.02  # Seconds between two looks.
GRACE = 2  # Seconds for children to end by themselves after the CLI.
STOP = 10  # Seconds to confirm that everything has ended.
MARGIN = 30  # More seconds for a host to start, judge and write before it is given up.
# Not the launcher of a virtual environment: the host must be the process that is started here.
HOST = [getattr(sys, "_base_executable", None) or sys.executable, "-I", "-S", "-B", os.path.abspath(__file__), "--host"]
RESULT = ("code", "evidence", "error", "began", "ended", "memory", "state")
BLANK = dict.fromkeys(("n", "id", "family", "started", *RESULT))


class WindowsTree:
    """The CLI and its descendants in a job. The host is in an outer one: when it ends, the kernel ends them all."""
    def __init__(self):
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k.CreateJobObjectW.restype = ctypes.c_void_p
        self._job(-1)  # The host itself. Only its end closes this handle.

    def _job(self, process):
        job, process = ctypes.c_void_p(self.k.CreateJobObjectW(None, None)), ctypes.c_void_p(process)
        rule = (ctypes.c_uint64 * 18)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        rule[2] = 0x2000  # KILL_ON_JOB_CLOSE
        if not (self.k.SetInformationJobObject(job, 9, rule, ctypes.sizeof(rule))
                and self.k.AssignProcessToJobObject(job, process)):
            raise ctypes.WinError(ctypes.get_last_error())
        return job

    def start(self, cmd, **options):
        """It does not run before it is in its job. After a failure it ends with the host."""
        self.cli = subprocess.Popen(cmd, creationflags=0x08000004, **options)  # CREATE_NO_WINDOW | CREATE_SUSPENDED
        self.job = self._job(int(self.cli._handle))
        if ctypes.WinDLL("ntdll").NtResumeProcess(ctypes.c_void_p(int(self.cli._handle))) < 0:
            raise OSError("not resumed")

    def _ask(self, kind, data):
        if not self.k.QueryInformationJobObject(self.job, kind, data, ctypes.sizeof(data), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return data

    def look(self):
        """Exit code of the CLI, and whether any process is left."""
        code = self.cli.poll()
        return code, code is None or self._ask(1, (ctypes.c_uint32 * 12)())[10] > 0  # ActiveProcesses

    def kill(self):
        self.k.TerminateJobObject(self.job, 9)

    def memory(self):
        return self._ask(9, (ctypes.c_uint64 * 18)())[17]  # PeakJobMemoryUsed


class LinuxTree:
    """Every orphan becomes a child of the host. Signals go only to own children that were not waited for: such a
    PID cannot be reused. If the host dies, the kernel ends the CLI, but not what the CLI has started."""
    def __init__(self):
        self.libc, self.code = ctypes.CDLL(None, use_errno=True), None
        if self.libc.prctl(36, 1):  # PR_SET_CHILD_SUBREAPER
            raise OSError(ctypes.get_errno(), "no subreaper")

    def start(self, cmd, **options):
        host = os.getpid()
        def follow():
            if self.libc.prctl(1, signal.SIGKILL) or os.getppid() != host:  # PR_SET_PDEATHSIG
                raise OSError("the host has gone")
        self.cli = subprocess.Popen(cmd, start_new_session=True, preexec_fn=follow, **options)

    def look(self):
        try:
            while (found := os.waitpid(-1, os.WNOHANG))[0]:
                if found[0] == self.cli.pid and self.code is None:
                    self.code = os.waitstatus_to_exitcode(found[1])
            return self.code, True
        except ChildProcessError:
            return self.code, False

    def kill(self):
        for path in Path("/proc").glob("[0-9]*/stat"):
            with suppress(OSError, IndexError):  # It has just ended, or may not be stopped and is seen again.
                if int(path.read_text(errors="replace").rpartition(")")[2].split()[1]) == os.getpid():
                    os.kill(int(path.parent.name), signal.SIGKILL)


def settle(tree, job, row, files, draft, gone):
    """From the started CLI to its final row. If anything could not be seen once, its output is no evidence."""
    limit, until, stopping, code, alive = row["began"] + job["limit"], None, None, None, True
    while alive and not (stopping and time.monotonic() >= stopping + STOP):
        try:
            if stopping:
                tree.kill()
            code, alive = tree.look()
        except Exception as exc:
            row["error"] = type(exc).__name__
        now = time.monotonic()  # After the look: an end seen in time was in time.
        if until is None and (code is not None or now >= limit or row["error"]):
            row.update(code=code, ended=now, state="timeout" if now >= limit else "unknown")
            with suppress(OSError):
                draft.touch()
            until = min(now + GRACE, limit)
        if not stopping and (row["error"] or gone.is_set() or until is not None and now >= until):
            stopping = now
        elif alive:
            time.sleep(TICK)
    with suppress(Exception):  # It is only a measurement.
        row["memory"] = tree.memory() if WINDOWS else None
    if alive:
        row["state"] = "unsettled"
    elif not row["error"]:
        for evidence, source, text, codes in job["rules"]:
            files[source].seek(0)  # Only now the output is final.
            if (codes is None or row["code"] in codes) and text.encode() in files[source].read():
                row["evidence"] = evidence
                if evidence == "quota" or row["state"] == "unknown":  # A late answer stays a timeout.
                    row["state"] = "quota" if evidence == "quota" else "answered"
                break


def host():
    """Nothing starts before the whole order has come. The end of its input means that the recorder has gone."""
    job = json.loads(sys.stdin.buffer.readline())  # Raises if it is not whole.
    row, gone = dict.fromkeys(RESULT) | dict(state="not_started"), threading.Event()
    threading.Thread(target=lambda: (os.read(0, 1), gone.set()), daemon=True).start()
    draft = Path(job["result"] + ".tmp")  # It exists from the end of the CLI on.
    try:
        if dict(os.environ) != job["ambient"]:  # Otherwise Windows keeps the spelling of the names.
            os.environ.clear()
            os.environ.update(job["ambient"])
        tree = WindowsTree() if WINDOWS else LinuxTree()
        with open(job["stdin"], "rb") as i, open(job["out"], "x+b") as o, open(job["err"], "x+b") as e:
            row["began"] = time.monotonic()
            tree.start(job["cmd"], stdin=i, stdout=o, stderr=e, cwd=job["cwd"], env=job["env"])
            settle(tree, job, row, dict(out=o, err=e), draft, gone)
    except Exception as exc:  # Once the CLI runs, only reading its output can fail here.
        row["error"] = type(exc).__name__
    if gone.is_set():
        return draft.unlink(missing_ok=True)
    body = json.dumps(row).encode()
    for _ in range(500):
        with suppress(PermissionError):  # Windows: a virus scanner may have it open.
            draft.write_bytes(hashlib.sha256(body).hexdigest().encode() + body)
            return os.replace(draft, job["result"])
        time.sleep(TICK)


SCHEMA = """CREATE TABLE runs(n INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, family TEXT NOT NULL,
    started REAL NOT NULL, code, evidence CHECK(evidence IN ('answer', 'quota')), error, began, ended, memory,
    state CHECK(state IN ('answered', 'timeout', 'quota', 'unknown', 'not_started', 'unsettled')))"""


def create(record):
    Path(record).open("xb").close()
    with closing(sqlite3.connect(record)) as db:
        db.execute(SCHEMA)


def opened(record):
    """The only connection to a record that is whole. A damaged one must not look like "nothing started"."""
    db = sqlite3.connect(Path(record).resolve().as_uri() + "?mode=rw", uri=True, timeout=1, isolation_level=None,
                         check_same_thread=False)
    try:
        db.execute("PRAGMA locking_mode=EXCLUSIVE")  # Kept until the connection is closed.
        db.execute("BEGIN EXCLUSIVE")
        tables = [r[0] for r in db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name")]
        # Rows are never deleted, and SQLite keeps the last number apart from them.
        numbers = {*db.execute("SELECT count(*) FROM runs UNION ALL SELECT coalesce(max(n), 0) FROM runs UNION ALL "
                               "SELECT coalesce(max(seq), 0) FROM sqlite_sequence")}
        if (tables != [SCHEMA, "CREATE TABLE sqlite_sequence(name,seq)"] or len(numbers) != 1
                or db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]):
            raise sqlite3.DatabaseError("damaged, or not a record of trial_run")
        db.execute("COMMIT")
        db.row_factory = sqlite3.Row
        return db
    except BaseException:
        db.close()
        raise


def unsettled(record):
    with closing(opened(record)) as db:
        return [r[0] for r in db.execute("SELECT id FROM runs WHERE state IS NULL OR state='unsettled' ORDER BY n")]


def checked_rule(evidence, source, text, codes):
    """A copy. Nothing that could hang or fail later is accepted, such as a function."""
    codes = None if codes is None else [*codes]
    if not (evidence in ("answer", "quota") and source in ("out", "err") and isinstance(text, str) and text.encode()
            and codes != [] and all(code is None or type(code) is int for code in codes or ())):
        raise ValueError("wrong rule")
    return evidence, source, text, codes


def checked_job(rules, id, family, cmd, limit, stdin=os.devnull, cwd=None, env=None):
    """A copy for the host. Nothing of the caller is used later."""
    cmd = [] if isinstance(cmd, (str, bytes)) else [os.fsdecode(part) for part in cmd]
    if not (isinstance(id, str) and id.isprintable() and isinstance(family, str) and family in rules and cmd
            and type(limit) in (int, float) and 0 < limit < float("inf")):
        raise ValueError("wrong job")
    order = dict(rules=rules[family], cmd=cmd, limit=float(limit), stdin=os.path.abspath(os.fsdecode(stdin)),
                 cwd=None if cwd is None else os.fsdecode(cwd), ambient=dict(os.environ),
                 env=None if env is None else {os.fsdecode(name): os.fsdecode(env[name]) for name in env})
    return SimpleNamespace(id=id, family=family, limit=float(limit), order=order, here=os.getcwd())


class Runs:
    """One thread takes the results of all hosts that have ended, records them, then starts the next one. It alone
    uses the record. Other threads hand over jobs and wait. Use it with contextlib.closing()."""
    def __init__(self, record, folder, rules):
        self.rules = {family: [checked_rule(*values) for values in found] for family, found in rules.items()}
        self.record, self.folder = Path(record).resolve(), os.path.abspath(folder)
        os.listdir(self.folder)  # Raises if no result could be written there.
        self.db = opened(record)
        self.place, self.calls = self._place(), queue.SimpleQueue()
        self.broken, self.active, self.batches = None, [], []
        self.rows = {row["id"]: dict(row) | dict(state=row["state"] or "unsettled")
                     for row in self.db.execute("SELECT * FROM runs")}  # What counts from now on.
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def close(self):
        """What still runs is ended and stays without a state."""
        self.calls.put(None)
        self.thread.join()

    def launch(self, **job):
        """Run one CLI to its end and return its record."""
        return self.run([job], 1)[job["id"]]

    def run(self, jobs, slots):
        """Give each free slot the next job that may start. Whatever happens to one job, the others go on.
        An ID that is running already is not started again: its only result is waited for and returned."""
        jobs = [checked_job(self.rules, **job) for job in jobs]
        if not (type(slots) is int and slots > 0 and len({job.id for job in jobs}) == len(jobs)):
            raise ValueError("wrong number of slots or duplicate id")
        batch = SimpleNamespace(waiting=list(jobs), slots=slots, found={}, done=threading.Event())
        self.calls.put(lambda: self.batches.append(batch))
        try:
            while not batch.done.wait(0.5):
                if not self.thread.is_alive():
                    raise RuntimeError("closed")
        finally:
            self.calls.put(batch.waiting.clear)  # After an interruption nothing new starts.
        return {job.id: batch.found[job.id] for job in jobs}

    def _place(self):
        return os.stat(self.record).st_ino, os.stat(self.record).st_size

    def _write(self, sql, *values):
        """After a failure nothing else starts."""
        try:
            if self.broken or self._place() != self.place:
                raise OSError(self.broken or "the record was replaced")
            found = self.db.execute(sql, values)
            self.place = self._place()
            return found.lastrowid
        except Exception as exc:
            self.broken = self.broken or f"record: {exc}"
            raise

    def _loop(self):
        started = False
        try:
            while True:
                with suppress(queue.Empty):
                    if not (call := self.calls.get(not started, TICK if self.active else None)):
                        return
                    call()
                for run in list(self.active):
                    self._receive(run)
                started = any(self._next(batch) for batch in list(self.batches))
        finally:
            for run in self.active:
                run.over.set()
            for run in self.active:
                with suppress(subprocess.TimeoutExpired):
                    run.host.wait(STOP)
                run.host.kill()
            self.db.close()

    def _ending(self, family):
        """True if the end of one of its CLIs was seen and is not recorded yet."""
        return any(os.path.exists(run.result + end) for run in self.active if run.job.family == family
                   for end in (".tmp", ""))

    def _next(self, batch):
        """Start one job at most, and tell if so: what has ended by then is received before the next start."""
        for job in list(batch.waiting):
            row = self.rows.get(job.id)
            if row and row["state"]:
                batch.found[job.id] = dict(row)
            elif row or self._ending(job.family):
                continue  # It is running, or it may have to be held.
            elif self.broken or any((r["family"], r["state"]) == (job.family, "quota") for r in self.rows.values()):
                batch.found[job.id] = BLANK | dict(
                    id=job.id, family=job.family, state="held", error=self.broken or "quota")
            elif sum(run.batch is batch for run in self.active) < batch.slots:
                self._start(batch, job)
                return True
            else:
                continue
            batch.waiting.remove(job)
        if not batch.waiting and not any(run.batch is batch for run in self.active):
            self.batches.remove(batch)
            batch.done.set()
        return False

    def _start(self, batch, job):
        row = BLANK | dict(id=job.id, family=job.family, started=time.time())
        with suppress(Exception):
            self._write("BEGIN IMMEDIATE")
            row["n"] = self._write("INSERT INTO runs(id, family, started) VALUES(?,?,?)",
                                   row["id"], row["family"], row["started"])
            ending = self._ending(job.family)  # Booking may have taken long.
            self._write("ROLLBACK" if ending else "COMMIT")
        if self.broken or ending:
            return  # The job still waits.
        self.rows[job.id] = row  # On disk before the process exists. A crash from here on leaves the ID unsettled.
        batch.waiting.remove(job)
        path = f"{self.folder}/{row['n']:04}."
        run = SimpleNamespace(job=job, row=row, batch=batch, result=f"{path}{secrets.token_hex(8)}.json",
                              until=None, over=threading.Event())
        try:
            run.host = subprocess.Popen(
                HOST, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, bufsize=0,
                cwd=job.here, start_new_session=True, creationflags=8 if WINDOWS else 0)  # DETACHED_PROCESS
        except Exception as exc:
            return self._finish(run, state="not_started", error=type(exc).__name__)
        run.began = time.monotonic()
        self.active.append(run)
        order = json.dumps(job.order | dict(out=path + "out", err=path + "err", result=run.result)).encode() + b"\n"
        def feed(left):
            with suppress(OSError), run.host.stdin as pipe:
                while left:
                    left = left[pipe.write(left):]
                run.over.wait()
        # Apart from the loop: a host that hangs does not read, and a pipe holds little.
        threading.Thread(target=feed, args=(order,), daemon=True).start()

    def _receive(self, run):
        alive, now = run.host.poll() is None, time.monotonic()
        if alive and now >= run.began + run.job.limit:  # Counted from here on: the recorder may have been away.
            run.until = run.until or now + GRACE + STOP + MARGIN
        if alive and (run.until is None or now < run.until):
            return
        found = dict(state="unsettled", error="no result of its host")
        if alive:
            run.host.kill()  # Then the kernel stops the CLI.
        else:
            with suppress(OSError, ValueError):
                text = Path(run.result).read_bytes()
                if hashlib.sha256(text[64:]).hexdigest().encode() == text[:64]:
                    found = json.loads(text[64:])
        run.over.set()
        self.active.remove(run)
        self._finish(run, **found)

    def _finish(self, run, **found):
        row = run.row
        row.update(found)
        try:
            self._write(f"UPDATE runs SET {','.join(c + '=?' for c in RESULT)} WHERE n=?",
                        *(row[c] for c in RESULT), row["n"])
        except Exception:
            row.update(state="unsettled", error=self.broken)
        run.batch.found[row["id"]] = dict(row)


if __name__ == "__main__":
    if sys.argv[1:] == ["--host"]:
        host()
    elif len(sys.argv) == 2:
        print(json.dumps(unsettled(sys.argv[1]), ensure_ascii=False))
    else:
        sys.exit(__doc__)
