"""Run the CLIs of a trial side by side. One that reaches its time limit ends alone.

    create(RECORD.sqlite)  # Once. Runs() only opens a record that exists.
    with closing(Runs(RECORD.sqlite, OUTPUT_FOLDER,
                      {"x": [("quota", "err", "limit reached", {1}), ("answer", "out", "DONE", {0})]})) as runs:
        runs.run([dict(id="a", family="x", cmd=[...], limit=1200), ...], slots=3)

The rules of a family tell what its output means: evidence, file, text in it, and exit codes (None: any). The
first that fits counts. The code is None if the CLI itself did not end before its limit.
States in the record: answered (its end was seen before the limit), timeout (evidence tells if it had answered),
quota, unknown (no evidence, or error tells what could not be observed), not_started, and unsettled (the end of
all its processes, or its record, was not confirmed). No state yet: running, or the recorder died.
held is not recorded: not started, because of error. An ID in the record is never started again.
began and ended are seconds of time.monotonic(). memory is the peak of committed bytes of its processes (Windows).
`trial_run.py RECORD.sqlite` lists what is not settled. It is refused while a Runs has the record.
"""
from contextlib import closing, suppress
import ctypes
import json
import os
from pathlib import Path
import queue
import select
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

WINDOWS = sys.platform == "win32"  # 64-bit Python: sizes and places in its structures are fixed below.
TICK = 0.02  # Seconds between two looks at everything.
GRACE = 2  # Seconds for children to end by themselves after the CLI.
STOP = 10  # Seconds to confirm that everything has ended.
COLUMNS = ("code", "evidence", "late", "left", "rest", "error", "began", "ended", "memory", "state")
BLANK = dict.fromkeys(("n", "id", "family", "started", *COLUMNS, "released"))


class Lost(Exception):
    """It is no longer known which processes are left."""


class Tree:
    """host() in its own process, the CLI that it starts and all descendants. Nothing here waits for them.

    The host starts the CLI only when told to: on Windows after it was put into a Job Object. If the recorder dies
    before, nothing starts. If it dies later, the closed job ends everything, or on Linux the host does.
    """
    def __init__(self, cmd, files, cwd=None, env=None):
        self.said, self.text, self.stopping, self.job = [None, None, None], b"", False, None
        # Not the launcher of a virtual environment: it would start the host outside of the job.
        python = getattr(sys, "_base_executable", None) or sys.executable
        self.host = subprocess.Popen(
            [python, "-I", "-S", "-B", os.path.abspath(__file__), "--host", str(os.getpid()), *files, *cmd],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0, cwd=cwd, env=env,
            creationflags=8 if WINDOWS else 0, start_new_session=True)  # 8: DETACHED_PROCESS
        try:
            os.set_blocking(self.host.stdout.fileno(), False)
            if WINDOWS:
                self.k = ctypes.WinDLL("kernel32", use_last_error=True)
                self.k.CreateJobObjectW.restype = ctypes.c_void_p
                self.job = ctypes.c_void_p(self.k.CreateJobObjectW(None, None))
                rule = (ctypes.c_uint64 * 18)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
                rule[2] = 0x2000  # KILL_ON_JOB_CLOSE
                if not (self.k.SetInformationJobObject(self.job, 9, rule, ctypes.sizeof(rule)) and
                        self.k.AssignProcessToJobObject(self.job, ctypes.c_void_p(int(self.host._handle)))):
                    raise ctypes.WinError(ctypes.get_last_error())
            self.host.stdin.write(b"g")
        except BaseException:
            self.close()
            raise

    def _ask(self, kind, data):
        if not self.k.QueryInformationJobObject(self.job, kind, data, ctypes.sizeof(data), None):
            raise Lost
        return data

    def look(self, stop):
        """Exit code of the CLI or why it did not start, its living descendants before a stop, and all that lives now.
        None: not known."""
        if stop and not self.stopping:
            self.stopping = True
            with suppress(OSError):
                self.host.stdin.write(b"k")
        if WINDOWS:
            if stop:
                self.k.TerminateJobObject(self.job, 9)
            active = self._ask(1, (ctypes.c_uint32 * 12)())[10]  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
        ended = self.host.poll() is not None  # Asked before its last words are read.
        with suppress(BlockingIOError):
            while part := os.read(self.host.stdout.fileno(), 4096):
                self.text += part
        *lines, self.text = self.text.split(b"\n")
        for line in lines:
            self.said = json.loads(line)
        code, left, rest = self.said
        if ended and (code is None and not stop if WINDOWS else rest != 0):
            raise Lost
        if WINDOWS:
            rest = active - (not ended and not stop)
            self.said = [code, left if stop else max(0, rest - (code is None)), rest]
        return self.said

    def memory(self):
        return self._ask(9, (ctypes.c_uint64 * 18)())[17] if WINDOWS else None  # PeakJobMemoryUsed

    def close(self):
        if self.job:
            self.k.CloseHandle(self.job)
        self.host.stdin.close()
        self.host.stdout.close()


def host(parent, stdin, out, err, *cmd):
    """Signals go only to own children that were not waited for: such a PID cannot be reused."""
    def say(words):
        with suppress(OSError):  # The recorder has gone.
            os.write(1, json.dumps(words).encode() + b"\n")
    if os.read(0, 1) != b"g":
        return
    try:
        if os.getppid() != int(parent):
            raise OSError("not started by the recorder itself")
        if not WINDOWS and ctypes.CDLL(None).prctl(36, *map(ctypes.c_ulong, (1, 0, 0, 0))):  # PR_SET_CHILD_SUBREAPER
            raise OSError("no subreaper")
        with open(stdin, "rb") as i, open(out, "xb") as o, open(err, "xb") as e:
            cli = subprocess.Popen(cmd, stdin=i, stdout=o, stderr=e, start_new_session=True,
                                   creationflags=0x08000000 if WINDOWS else 0)  # CREATE_NO_WINDOW
    except Exception as exc:
        return say([type(exc).__name__, 0, 0])
    if WINDOWS:  # The recorder counts and stops.
        return say([cli.wait(), None, None])
    code = left = said = until = None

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

    while True:
        if until is None and select.select([0], [], [], TICK)[0]:  # "k", or the recorder has gone.
            os.read(0, 1)
            until = time.monotonic() + STOP
        alive = reap()
        if code is not None or until:
            known, family = list(parents()), {os.getpid()}
            while more := {pid for pid, parent in known if parent in family} - family:
                family |= more
            rest = max(1, len(family) - 1) if alive else 0
            left = max(0, rest - (code is None)) if until is None or left is None else left
            if said != (said := [code, left, rest]):
                say(said)
        if not alive or until and time.monotonic() >= until:
            return
        if until:
            for pid, parent in parents():
                if parent == os.getpid():
                    with suppress(PermissionError):  # Then it stays and is reported.
                        os.kill(pid, signal.SIGKILL)
            time.sleep(0.01)


SCHEMA = """CREATE TABLE runs(n INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, family TEXT NOT NULL,
    started REAL NOT NULL, code, evidence CHECK(evidence IN ('answer', 'quota')), late, left, rest, error, began, ended,
    memory, state CHECK(state IN ('answered', 'timeout', 'quota', 'unknown', 'not_started', 'unsettled')), released)"""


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
        if [r[0] for r in db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name")] != [
                SCHEMA, "CREATE TABLE sqlite_sequence(name,seq)"]:
            raise sqlite3.DatabaseError("not a record of trial_run")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise sqlite3.DatabaseError("damaged record")
        # Rows are never deleted, and SQLite keeps the last number apart from them.
        if len({*db.execute("SELECT count(*) FROM runs UNION ALL SELECT coalesce(max(n), 0) FROM runs UNION ALL "
                            "SELECT coalesce(max(seq), 0) FROM sqlite_sequence")}) != 1:
            raise sqlite3.DatabaseError("rows are missing")
        db.execute("COMMIT")
        db.row_factory = sqlite3.Row
        return db
    except BaseException:
        db.close()
        raise


def unsettled(record):
    """IDs that were started and whose end is not confirmed."""
    with closing(opened(record)) as db:
        return [r[0] for r in db.execute("SELECT id FROM runs WHERE state IS NULL OR state='unsettled' ORDER BY n")]


def rule(evidence, source, text, codes):
    if not (evidence in ("answer", "quota") and source in ("out", "err") and isinstance(text, str) and text and (
            codes is None or isinstance(codes, (set, frozenset, list, tuple)) and codes
            and all(code is None or type(code) is int for code in codes))):
        raise ValueError("wrong rule")
    return evidence, source, text.encode(), codes


class Runs:
    """One thread looks at all CLIs, then records what has ended, then starts what may start. It alone uses the
    record and the processes. Other threads hand over jobs and wait. Use it with contextlib.closing().
    release: families whose quota the caller knows to be back. The record keeps when this was said."""
    def __init__(self, record, folder, rules, release=()):
        try:
            self.rules = {family: [rule(*values) for values in found] for family, found in rules.items()}
        except (TypeError, AttributeError) as exc:
            raise ValueError("wrong rules") from exc
        self.record, self.folder = Path(record).resolve(), os.path.abspath(folder)
        self.db = opened(record)
        self.place, self.broken, self.calls, self.active, self.batches = self._place(), None, queue.SimpleQueue(), [], []
        for family in release:
            self._write("UPDATE runs SET released=? WHERE family=? AND state='quota' AND released IS NULL",
                        time.time(), family)
        self.rows = {row["id"]: dict(row) for row in self.db.execute("SELECT * FROM runs")}  # What counts from now on.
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
        """Give each free slot the next job that may start. Whatever happens to one job, the others go on."""
        needed = {"id", "family", "cmd", "limit"}
        if not (type(slots) is int and slots > 0 and len({job["id"] for job in jobs}) == len(jobs) and all(
                needed <= job.keys() <= needed | {"stdin", "cwd", "env"} and job["family"] in self.rules
                and isinstance(job["id"], str) and job["id"].isprintable() and job["cmd"]
                and 0 <= job["limit"] < float("inf") for job in jobs)):
            raise ValueError("wrong number of slots, duplicate id, wrong field or family without rules")
        batch = SimpleNamespace(waiting=list(jobs), slots=slots, found={}, done=threading.Event())
        self.calls.put(lambda: self.batches.append(batch))
        try:
            while not batch.done.wait(0.5):
                if not self.thread.is_alive():
                    raise RuntimeError("closed")
        finally:
            self.calls.put(batch.waiting.clear)  # After an interruption nothing new starts.
        return {job["id"]: batch.found[job["id"]] for job in jobs}

    def _place(self):
        found = os.stat(self.record)
        return found.st_ino, found.st_size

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
        try:
            while True:
                with suppress(queue.Empty):
                    if not (call := self.calls.get(timeout=TICK if self.active else None)):
                        return
                    call()
                for run in list(self.active):
                    self._look(run)
                for batch in list(self.batches):
                    self._fill(batch)
        finally:
            for run in self.active:
                run.tree.close()
            self.db.close()

    def _look(self, run):
        row, code, left, rest = run.row, None, None, None
        try:
            code, left, rest = run.tree.look(run.stop is not None)
            if isinstance(code, str):
                row.update(error=code, state="not_started")
        except Exception as exc:  # What could not be seen once is never counted as an answer.
            row.update(error=row["error"] or type(exc).__name__, state=row["state"] or "unknown")
        now = time.monotonic()  # After the look: an end seen in time was in time.
        if run.stop is None:
            late = now - row["began"] >= run.limit
            if row["ended"] is None and (code is not None or late or row["error"]):
                row.update(code=None if row["error"] else code, ended=now,
                           late=None if row["error"] and not late else int(late))
                run.until = now if late else min(now + GRACE, row["began"] + run.limit)
            if row["ended"] is not None and (left == 0 or now >= run.until or row["error"]):
                row["left"], run.stop = left, now + STOP
        elif rest == 0 or now >= run.stop:
            row.update(rest=rest, left=left if row["left"] is None else row["left"])
            self._settle(run)

    def _settle(self, run):
        row, evidence = run.row, None
        self.active.remove(run)
        try:
            row["memory"] = run.tree.memory()
            run.tree.close()
            if row["rest"] == 0 and not row["state"]:  # Only now the output is final.
                evidence = next((evidence for evidence, source, text, codes in self.rules[row["family"]] if (
                    codes is None or row["code"] in codes) and text in Path(
                        f"{self.folder}/{row['n']:04}.{source}").read_bytes()), None)
        except Exception as exc:
            row.update(error=row["error"] or type(exc).__name__, state=row["state"] or "unknown")
        row.update(evidence=evidence, state="unsettled" if row["rest"] != 0 else row["state"] or (
            "quota" if evidence == "quota" else "timeout" if row["late"] else "answered" if evidence else "unknown"))
        self._finish(run.batch, row)

    def _finish(self, batch, row):
        try:
            self._write(f"UPDATE runs SET {','.join(c + '=?' for c in COLUMNS)} WHERE n=?",
                        *(row[c] for c in COLUMNS), row["n"])
        except Exception:
            row.update(state="unsettled", error=self.broken)
        batch.found[row["id"]] = dict(row)

    def _fill(self, batch):
        for job in list(batch.waiting):
            id, family = job["id"], job["family"]
            if sum(run.batch is batch for run in self.active) >= batch.slots:
                break
            if id in self.rows:
                batch.found[id] = dict(self.rows[id])
            elif any(run.row["family"] == family and run.row["ended"] is not None for run in self.active):
                continue  # It waits until the end that was seen is in the record.
            elif self.broken or any(r["family"] == family and r["state"] == "quota" and not r["released"]
                                    for r in self.rows.values()):
                batch.found[id] = BLANK | dict(id=id, family=family, state="held", error=self.broken or "quota")
            else:
                self._start(batch, **job)
            batch.waiting.remove(job)
        if not batch.waiting and not any(run.batch is batch for run in self.active):
            self.batches.remove(batch)
            batch.done.set()

    def _start(self, batch, id, family, cmd, limit, stdin=os.devnull, **options):
        row = BLANK | dict(id=id, family=family, started=time.time())
        try:
            row["n"] = self._write("INSERT INTO runs(id, family, started) VALUES(?,?,?)", id, family, row["started"])
        except Exception:
            batch.found[id] = row | dict(state="held", error=self.broken)
            return
        self.rows[id] = row  # On disk before the process exists. A crash from here on leaves the ID unsettled.
        row["began"] = time.monotonic()
        try:
            files = [os.path.abspath(stdin), *(f"{self.folder}/{row['n']:04}.{end}" for end in ("out", "err"))]
            tree = Tree([str(c) for c in cmd], files, **options)
        except Exception as exc:  # The last step tells the host to go on. So nothing has started.
            row.update(state="not_started", error=type(exc).__name__)
            return self._finish(batch, row)
        self.active.append(SimpleNamespace(row=row, batch=batch, tree=tree, limit=limit, until=None, stop=None))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--host"]:
        host(*sys.argv[2:])
    elif len(sys.argv) == 2:
        print(json.dumps(unsettled(sys.argv[1]), ensure_ascii=False))
    else:
        sys.exit(__doc__)
