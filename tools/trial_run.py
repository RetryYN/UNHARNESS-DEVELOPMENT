"""Run the CLIs of a trial side by side. One that reaches its time limit is stopped alone.

One process, one thread for each job, one new folder for each trial. While a CLI runs or is stopped, its thread waits
for no lock and no file. `trial_run.py FOLDER` reads what is confirmed: docs/governance/supervisor-trial.md
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
import ctypes
import glob
import json
import math
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import threading
from time import monotonic, sleep, time
from types import SimpleNamespace

WINDOWS = sys.platform == "win32"  # 64-bit Python: sizes and places in its structures are fixed below.
if WINDOWS:
    import msvcrt
    KERNEL = ctypes.WinDLL("kernel32", use_last_error=True)
    KERNEL.CreateJobObjectW.restype = HANDLE = ctypes.c_void_p
STOP = 10  # Seconds to confirm that everything has ended.
SLACK = 0.035  # Two clocks of Windows that may each stand still for 16 ms.


def shift():
    return -time() + monotonic()  # In this order a pause in between makes an end later, never earlier.


def need(done):
    if not done:
        raise ctypes.WinError(ctypes.get_last_error())


class WindowsTree:
    """The CLI is created inside a job object. The kernel ends the whole job when this process ends."""
    def __init__(self, mark):
        self.process, self.job = None, HANDLE(KERNEL.CreateJobObjectW(None, None))
        rule = (ctypes.c_uint64 * 18)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION with KILL_ON_JOB_CLOSE
        rule[2] = 0x2000
        need(self.job and KERNEL.SetInformationJobObject(self.job, 9, rule, ctypes.sizeof(rule)))

    def start(self, cmd, files, cwd, env, start_by):
        """What subprocess.Popen does, which cannot name a job."""
        line = ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd))
        if env is not None:
            env = ctypes.create_unicode_buffer("".join(f"{key}={env[key]}\0" for key in env) or "\0")
        handles = (HANDLE * 3)(*[msvcrt.get_osfhandle(file.fileno()) for file in files])
        size, info, made = ctypes.c_size_t(), (ctypes.c_uint64 * 14)(), (ctypes.c_uint64 * 3)()
        KERNEL.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
        more = ctypes.create_string_buffer(size.value)
        need(KERNEL.InitializeProcThreadAttributeList(more, 2, 0, ctypes.byref(size)))
        try:
            for kind, value in (0x20002, handles), (0x2000D, (HANDLE * 1)(self.job.value)):  # HANDLE_LIST, JOB_LIST
                size = HANDLE(ctypes.sizeof(value))
                need(KERNEL.UpdateProcThreadAttribute(more, 0, HANDLE(kind), value, size, None, None))
            info[0], info[7], info[10:13], info[13] = 112, 0x100 << 32, handles, ctypes.addressof(more)
            for handle in handles:
                os.set_handle_inheritable(handle, True)
            self.shift, self.asked = shift(), monotonic()
            if self.asked >= start_by:
                raise TimeoutError
            # CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
            need(KERNEL.CreateProcessW(None, line, None, None, True, 0x08080400, env, cwd, info, made))
            self.returned, self.process = monotonic(), HANDLE(made[0])
            KERNEL.CloseHandle(HANDLE(made[1]))
        finally:
            KERNEL.DeleteProcThreadAttributeList(more)

    def _stamp(self, which, pick):
        """When the kernel created (0) or ended (1) the CLI. Of two ways to convert it, pick the safe one."""
        found = (ctypes.c_uint64 * 4)()
        need(KERNEL.GetProcessTimes(self.process, *[ctypes.byref(found, 8 * i) for i in range(4)]))
        return found[which] / 1e7 - 11644473600 + pick(self.shift, shift())

    def began(self):
        """Not before, and not after. Also right if this thread was held up around the start."""
        return max(self.asked, self._stamp(0, min) - SLACK), min(self.returned, self._stamp(0, max) + SLACK)

    def over(self, seconds=0):
        now, found = shift(), KERNEL.WaitForSingleObject(self.process, math.ceil(seconds * 1000))
        need(found in (0, 258))  # WAIT_TIMEOUT
        if found:
            self.shift = now  # From before the end, should the clock be set.
        return not found

    def end(self, seen):
        """Exit code, and a time that the end was not after."""
        code = ctypes.c_uint32()
        need(KERNEL.GetExitCodeProcess(self.process, ctypes.byref(code)))
        return code.value, min(seen, self._stamp(1, max) + SLACK)

    def _ask(self, kind, data):
        need(KERNEL.QueryInformationJobObject(self.job, kind, data, ctypes.sizeof(data), None))
        return data

    def left(self):
        return self._ask(1, (ctypes.c_uint32 * 12)())[10] > 0  # ActiveProcesses

    def kill(self):
        KERNEL.TerminateJobObject(self.job, 9)

    def memory(self):
        return self._ask(9, (ctypes.c_uint64 * 18)())[17]  # PeakJobMemoryUsed

    def close(self):
        for handle in filter(None, (self.process, self.job)):
            KERNEL.CloseHandle(handle)


class LinuxTree:
    """Descendants are known by a variable in their environment, or by the session of the CLI."""
    def __init__(self, mark):
        self.process, self.mark = None, mark

    def start(self, cmd, files, cwd, env, start_by):
        env = {**(os.environ if env is None else env), "TRIAL_RUN_JOB": self.mark}
        self.asked = monotonic()
        if self.asked >= start_by:
            raise TimeoutError
        self.process = subprocess.Popen(cmd, stdin=files[0], stdout=files[1], stderr=files[2], cwd=cwd, env=env,
                                        start_new_session=True)
        self.returned, self.fd = monotonic(), os.pidfd_open(self.process.pid)

    def began(self):
        return self.asked, self.returned

    def over(self, seconds=0):
        poll = select.poll()
        poll.register(self.fd, select.POLLIN)
        return bool(poll.poll(math.ceil(seconds * 1000)))

    def end(self, seen):
        return self.process.wait(), seen

    def _live(self, pid="[0-9]*"):
        """By threads: the first one of a process may have ended alone."""
        found, mark = set(), f"TRIAL_RUN_JOB={self.mark}\0".encode()
        for task in glob.glob(f"/proc/{pid}/task/[0-9]*"):
            with suppress(OSError):  # It has just ended, or belongs to somebody else.
                state, _, _, session = Path(task, "stat").read_bytes().rpartition(b")")[2].split()[:4]
                if state not in (b"Z", b"X") and (
                        int(session) == self.process.pid or mark in Path(task, "environ").read_bytes()):
                    found.add(int(task.split("/")[2]))
        return found

    def left(self):
        return bool(self._live() or self._live())  # Twice: one may start another while they are read.

    def kill(self):
        for pid in self._live():
            with suppress(OSError):
                fd = os.pidfd_open(pid)
                if self._live(pid):  # Still the same after it was opened: its number was not given away.
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
                os.close(fd)

    def memory(self):
        return None

    def close(self):
        if self.process:
            self.process.poll()
            os.close(self.fd)


def checked_rule(evidence, stream, text, codes):
    if not (evidence in ("answer", "quota") and stream in ("out", "err") and isinstance(text, str) and text):
        raise ValueError("wrong rule")
    return evidence, stream, text.encode(), None if codes is None else {*codes}


def judge(rules, code, files):
    """The first rule that fits. In pieces: a long search would hold up the other threads."""
    found = set()
    for stream, path in files.items():
        texts, rest = {rule[2] for rule in rules if rule[1] == stream}, b""
        with open(path, "rb") as file:
            while texts and (piece := file.read(1 << 20)):
                piece = rest + piece
                found |= {(stream, text) for text in texts if text in piece}
                rest = piece[max(0, len(piece) - max(map(len, texts)) + 1):]
    return next((evidence for evidence, stream, text, codes in rules
                 if (stream, text) in found and (codes is None or code in codes)), None)


class Trial:
    """rules: {family: [(evidence, stream, text, codes), ...]}. Use it in `with`: its end waits for all jobs."""
    def __init__(self, folder, rules, slots):
        self.rules = {family: [checked_rule(*rule) for rule in found] for family, found in rules.items()}
        if type(slots) is not int or slots < 1:
            raise ValueError("wrong number of slots")
        self.folder, self.trial, self.slots = Path(os.path.abspath(folder)), os.urandom(8).hex(), slots
        self.ids, self.waiting, self.busy, self.held = set(), [], [], set()
        self.cond, self.lines, self.closed, self.stop = threading.Condition(), 0, False, False
        self.folder.mkdir()  # FileExistsError: a trial is never continued.
        self.file, self.pool = open(self.folder / "log.jsonl", "xb"), ThreadPoolExecutor(1000)
        self._log(event="trial")

    def _log(self, **row):
        """With self.cond. After a line that is not whole there are no others."""
        n, self.lines = self.lines + 0, None  # TypeError if it was None.
        self.file.write(json.dumps(dict(trial=self.trial, n=n) | row).encode() + b"\n")
        self.file.flush()
        os.fsync(self.file.fileno())
        self.lines = n + 1
        return n

    def submit(self, id, family, cmd, limit, start_by=math.inf, stdin=os.devnull, cwd=None, env=None):
        """A Future of the result. Jobs start in this order, but while a family is judged the others go first."""
        cmd = [] if isinstance(cmd, (str, bytes)) else [os.fsdecode(part) for part in cmd]
        env = None if env is None else {os.fsdecode(key): os.fsdecode(env[key]) for key in env}
        if not (isinstance(id, str) and id and family in self.rules and cmd and "\0" not in "".join(cmd)
                and {type(limit), type(start_by)} <= {int, float} and 0 < limit < math.inf and start_by == start_by
                and not any("\0" in key + env[key] or "=" in key[1:] or not key for key in env or ())):
            raise ValueError("wrong job")
        row = dict.fromkeys("id family state evidence error code began ended stopped memory out err start".split())
        run = SimpleNamespace(
            row=row | dict(id=id, family=family), limit=float(limit), start_by=start_by, tree=None, closing=False,
            cmd=cmd, stdin=os.fsdecode(stdin), cwd=None if cwd is None else os.fsdecode(cwd), env=env)
        with self.cond:
            if self.closed or id in self.ids:
                raise ValueError("closed, or this id was used")
            self.ids.add(id)
            self.waiting.append(run)
            return self.pool.submit(self._work, run)

    def __enter__(self):
        return self

    def __exit__(self, kind, *_):
        """After an exception nothing new starts, and what runs is stopped."""
        with self.cond:
            self.closed, self.stop = True, kind is not None
        try:
            self.pool.shutdown()
        except BaseException:
            self.stop = True
            raise
        with self.file, suppress(Exception):
            self._log(event="close")

    def _work(self, run):
        with self.cond:
            while not self._start(run):
                self.cond.wait(0.05)
        if run.tree:
            self._watch(run)
            self._judge(run)
        with self.cond:
            if run.row["state"] == "quota":
                self.held.add(run.row["family"])
            try:
                self._log(event="end", **run.row)
            except Exception as exc:
                run.row.update(error=f"log: {type(exc).__name__}", state="unsettled" if run.tree else run.row["state"])
            if run.tree:
                self.busy.remove(run)
                with suppress(Exception):
                    run.tree.close()
        return run.row | {name: str(self.folder / run.row[name]) for name in ("out", "err") if run.row["out"]}

    def _free(self, family):
        """No CLI of the family has ended, or is being stopped, without being judged."""
        with suppress(Exception):  # One that cannot be looked at holds up its own family, until its thread is done.
            return not any(run.row["family"] == family and (run.closing or run.tree.over()) for run in self.busy)

    def _start(self, run):
        """With self.cond. False if it has to wait."""
        row, family, tree = run.row, run.row["family"], None
        try:
            if family in self.held:
                row["state"] = "held"
            elif self.stop or monotonic() >= run.start_by:
                raise TimeoutError
            elif len(self.busy) >= self.slots or run is not next(
                    (other for other in self.waiting if self._free(other.row["family"])), None):
                return False
            else:
                if row["start"] is None:
                    row["start"] = n = self._log(event="start", id=row["id"], family=family)
                    row.update(out=f"{self.trial}-{n}.out", err=f"{self.trial}-{n}.err")
                with open(run.stdin, "rb") as stdin, open(self.folder / row["out"], "wb") as out, \
                        open(self.folder / row["err"], "wb") as err:
                    tree = (WindowsTree if WINDOWS else LinuxTree)(f"{self.trial}-{row['start']}")
                    if not self._free(family):  # It took time to write.
                        tree.close()
                        return False
                    tree.start(run.cmd, (stdin, out, err), run.cwd, run.env, run.start_by)
        except Exception as exc:
            late = "stopped" if self.stop else "too late"
            row.update(state="not_started", error=late if isinstance(exc, TimeoutError) else type(exc).__name__)
        if tree and tree.process:
            run.tree = tree
            self.busy.append(run)
        elif tree:
            tree.close()
        self.waiting.remove(run)
        return True

    def _watch(self, run):
        """Waits for nothing that another job could hold: no lock and no file."""
        tree, row = run.tree, run.row
        row["state"] = "unknown"
        try:
            row["began"], latest = tree.began()
            deadline, now = row["began"] + run.limit, -math.inf
            while not (over := tree.over()) and latest < run.start_by and now < deadline and not self.stop:
                tree.over(min(max(deadline - monotonic(), 0), 0.5))
                now = monotonic()  # Before the next look: alive at the deadline is late.
            if over:
                row["code"], row["ended"] = tree.end(monotonic())
            if latest >= run.start_by or (row["ended"] or now) >= deadline:
                row.update(state="timeout", error="started too late" if latest >= run.start_by else None)
            elif over:
                row["state"] = "answered"  # If there is an answer.
            else:
                row["error"] = "stopped"
        except Exception as exc:
            row["error"] = type(exc).__name__
        run.closing, until, row["stopped"] = True, monotonic() + STOP, False
        while not row["stopped"] and monotonic() < until:
            with suppress(Exception):
                tree.kill()
            with suppress(Exception):
                row["stopped"] = not tree.left()
            sleep(0 if row["stopped"] else 0.02)
        row["ended"] = row["ended"] or (monotonic() if row["stopped"] else None)

    def _judge(self, run):
        """Once everything has ended. Only its family waits for it."""
        row = run.row
        with suppress(Exception):
            row["memory"] = run.tree.memory()
        try:
            files = {name: self.folder / row[name] for name in ("out", "err")}
            row["evidence"] = judge(self.rules[row["family"]], row["code"], files) if row["stopped"] else None
        except Exception as exc:
            row["error"] = type(exc).__name__
        if not row["stopped"]:
            row["state"] = "unsettled"
        elif row["evidence"] == "quota":
            row["state"] = "quota"
        elif row["evidence"] != "answer" and row["state"] == "answered":
            row["state"] = "unknown"


def read(folder):
    """Confirmed results by id, the ids (or output files) of the others, and whether nothing at all is missing."""
    names = {name for name in os.listdir(folder) if re.fullmatch(r"[0-9a-f]{16}-[0-9]+\.(out|err)", name)}
    log, rows, whole = Path(folder, "log.jsonl"), [], True
    for line in (log.read_bytes() if log.exists() else b"").splitlines(keepends=True):
        try:
            row = json.loads(line)
            rows += [(row["trial"], row["n"], row["event"], row.get("id"), row)]
            whole = whole and line.endswith(b"\n")
        except (ValueError, KeyError, TypeError, AttributeError):
            whole = False
    trials = {name[:16] for name in names} or {row[0] for row in rows}  # Which trial this folder is of.
    if rows and rows[0][2] == "trial" and rows[0][0] in trials:
        trials = {rows[0][0]}
    own = [row for row in rows if {row[0]} == trials]
    whole = whole and len(own) == len(rows) and [row[1] for row in own] == [*range(len(own))]
    received, unsettled = {}, set()
    for id in {row[3] for row in own if row[3] is not None}:
        mine = [row for row in own if row[3] == id]
        end = mine[-1][4]
        if end.get("start") == (mine[0][1] if len(mine) == 2 else None) and (  # One start and one end, or no start.
                end.get("state") not in (None, "unsettled")) and (
                end.get("began") is None or {end.get("out"), end.get("err")} <= names):
            received[id] = end
        else:
            unsettled.add(id)
        names -= {f"{row[0]}-{row[1] if row[2] == 'start' else row[4].get('start')}.{kind}"
                  for row in mine for kind in ("out", "err")}
    return dict(received=received, unsettled=sorted(unsettled | names),
                complete=bool(whole and own and own[-1][2] == "close"))


if __name__ == "__main__":
    print(json.dumps(read(sys.argv[1]), ensure_ascii=False))
