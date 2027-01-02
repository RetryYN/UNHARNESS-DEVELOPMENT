"""Run the CLIs of a trial side by side, on Windows. One that reaches its time limit is stopped alone.

Each job has a thread and a folder. What they share is only in memory, and nobody waits there for a file or the system.
`trial_run.py FOLDER` reads what is confirmed. See docs/governance/supervisor-trial.md"""
from concurrent.futures import Future, wait
from contextlib import suppress
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
from time import monotonic, sleep, time
from types import SimpleNamespace

WINDOWS = sys.platform == "win32"  # 64-bit Python: sizes and places in its structures are fixed below.
if WINDOWS:
    import _winapi  # As subprocess does.
    import msvcrt
    KERNEL = ctypes.WinDLL("kernel32", use_last_error=True)
    KERNEL.CreateJobObjectW.restype = KERNEL.CreateWaitableTimerW.restype = HANDLE = ctypes.c_void_p
CONFIRMED = "answered", "quota", "timeout", "unknown", "stopped", "not_started", "held"  # The other is "unsettled".
EARLY = 0.05  # A timer of the system may be late by a tick of 16 ms. It must not be, where it proves something.
STOP, GRACE = 10, 0.2  # Seconds to confirm that all has ended or a file is free, and to wait for an earlier job.


def need(done):
    if not done:
        raise ctypes.WinError(ctypes.get_last_error())


class WindowsTree:
    """The CLI is created inside a job object. The kernel ends the whole job when this process ends."""
    process = thread = job = timer = None
    sure, proof, fired = True, False, False  # proof: the system has said that the CLI ended before its limit.

    def __init__(self, limit):
        rule = (ctypes.c_uint64 * 18)(0, 0, 0x2000)  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, KILL_ON_JOB_CLOSE
        self.due = ctypes.c_int64(-int(max(min(limit, 1e9) - EARLY, 0) * 1e7))  # Negative: no clock can change it.
        try:
            self.job = HANDLE(KERNEL.CreateJobObjectW(None, None))
            need(self.job and KERNEL.SetInformationJobObject(self.job, 9, rule, ctypes.sizeof(rule)))
            self.timer = HANDLE(KERNEL.CreateWaitableTimerW(None, True, None))
            need(self.timer)
        except BaseException:
            self.close()
            raise

    def start(self, cmd, files, cwd, env, gate):
        """What subprocess.Popen does, which cannot name a job. Only if gate(), its last step before, lets it."""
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
            if not gate():
                return
            need(KERNEL.SetWaitableTimer(self.timer, ctypes.byref(self.due), 0, None, None, False))
            self.wall, self.asked = clocks()
            # CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
            need(KERNEL.CreateProcessW(None, line, None, None, True, 0x08080400, env, cwd, info, made))
            self.up = clocks()
        finally:  # Whatever happened: if there is a CLI, it is ours.
            self.process, self.thread = [HANDLE(handle) if handle else None for handle in made[:2]]
            KERNEL.DeleteProcThreadAttributeList(more)

    def stamps(self):
        """When the kernel created and ended the CLI, as time() counts."""
        found = (ctypes.c_uint64 * 4)()
        need(KERNEL.GetProcessTimes(self.process, *[ctypes.byref(found, 8 * i) for i in range(4)]))
        return [stamp / 1e7 - 11644473600 for stamp in found[:2]]

    def over(self, seconds=0):
        """Of both the system names the timer first. So if it names the CLI, the time was not over when that ended."""
        if not self.fired:
            both = (HANDLE * 2)(self.timer.value, self.process.value)
            found = KERNEL.WaitForMultipleObjects(2, both, False, math.ceil(seconds * 1000))
            if found in (1, _winapi.WAIT_TIMEOUT):
                self.proof = self.proof or found == 1
                return found == 1
            self.fired, seconds = True, 0  # Or it failed. Then the clocks have to tell.
        return _winapi.WaitForSingleObject(self.process.value, math.ceil(seconds * 1000)) == _winapi.WAIT_OBJECT_0

    def code(self):
        return _winapi.GetExitCodeProcess(self.process.value)

    def _ask(self, kind, data):
        need(KERNEL.QueryInformationJobObject(self.job, kind, data, ctypes.sizeof(data), None))
        return data

    def left(self):
        return self._ask(1, (ctypes.c_uint32 * 12)())[10] > 0  # ActiveProcesses

    def kill(self):
        KERNEL.TerminateJobObject(self.job, 9)

    def memory(self):
        return self._ask(9, (ctypes.c_uint64 * 18)())[17]  # PeakJobMemoryUsed

    def close(self, *names):
        """To close the job ends what is left in it. False if nobody knows that all is closed. Never raises."""
        for name in (names or ("job", "timer", "thread", "process")) * 2:
            handle = getattr(self, name)
            setattr(self, name, None)  # First: to close it twice could close what somebody else got meanwhile.
            try:
                if handle and not KERNEL.CloseHandle(handle):
                    setattr(self, name, handle)
            except BaseException:
                self.sure = False
        return self.sure and not (self.job or self.timer or self.thread or self.process)


Tree = WindowsTree if WINDOWS else None


def clocks():
    """time() and monotonic() of one moment: the closest of three, as this thread may be held up in between."""
    return min(((monotonic(), time(), monotonic()) for _ in range(3)), key=lambda found: found[2] - found[0])[1:]


def span(tree, seconds, seen):
    """The least and the most seconds if the system's stamps say so many, and seen is what clocks() said afterwards.

    Somebody may set the clock of the stamps. How far it went apart from monotonic() is how wrong they may be."""
    sure = seen[1] - tree.asked  # Never too short, but too long if this thread was held up.
    off = abs(seen[0] - tree.wall - sure)
    return max(0, seconds - off), max(0, min(sure, seconds + off))


def reached(span, bound):
    """None if nobody knows."""
    return True if span[0] >= bound else False if span[1] < bound else None


def patiently(step):
    """Something else, such as a virus scanner, may have the file open."""
    until = monotonic() + STOP
    while monotonic() < until:
        with suppress(PermissionError):
            return step()
        sleep(0.02)
    return step()


def dump(data):
    return json.dumps(data | dict(check=hashlib.sha256(json.dumps(data).encode()).hexdigest())).encode()


def put(path, data):
    """The whole file or none."""
    path.with_suffix(".tmp").write_bytes(dump(data))
    patiently(lambda: os.replace(path.with_suffix(".tmp"), path))


def load(path):
    """Only what put() would write again byte by byte."""
    with suppress(OSError, ValueError, RecursionError, LookupError, TypeError, AttributeError):
        text = path.read_bytes()
        found = json.loads(text)
        found.pop("check")
        if dump(found) == text:
            return found
    return {}


def checked_rule(evidence, stream, text, codes):
    if not (evidence in ("answer", "quota") and stream in ("out", "err") and isinstance(text, str) and text):
        raise ValueError("wrong rule")
    return evidence, stream, text.encode(), None if codes is None else {*codes}


def scan(path, texts=()):
    """Size and hash of a file, and which texts are in it. In pieces: a long search would hold up the other threads."""
    size, total, found, rest, keep = 0, hashlib.sha256(), set(), b"", max(map(len, texts), default=1) - 1
    with open(path, "rb") as file:
        while piece := file.read(1 << 20):
            size += len(piece)
            total.update(piece)
            piece = rest + piece
            found |= {text for text in texts if text in piece}
            rest = piece[len(piece) - min(keep, len(piece)):]
    return [size, total.hexdigest()], found


def judge(rules, code, folder):
    """The evidence of the first rule that fits, and what the outputs were."""
    found = {name: patiently(lambda: scan(folder / name, {rule[2] for rule in rules if rule[1] == name}))
             for name in ("out", "err")}
    return next((evidence for evidence, stream, text, codes in rules
                 if text in found[stream][1] and (codes is None or code in codes)), None), {
        name: found[name][0] for name in found}


class Trial:
    """rules: {family: [(evidence, stream, text, codes), ...]}. Use it in `with`: its end waits for all jobs."""
    def __init__(self, folder, rules, slots):
        if Tree is None:
            raise NotImplementedError("only Windows is supported")
        self.rules = {family: [checked_rule(*rule) for rule in found] for family, found in rules.items()}
        if type(slots) is not int or slots < 1:
            raise ValueError("wrong number of slots")
        self.folder, self.trial, self.slots = Path(os.path.abspath(folder)), os.urandom(8).hex(), slots
        self.runs, self.held, self.closed, self.stop = [], set(), False, False
        self.old, self.signalled = None, False
        self.lost = 0  # Slots of CLIs that may still run although all was tried. They never come back.
        self.lock = threading.RLock()  # Only for changes in memory: nobody waits while he holds it.
        self.family = {family: threading.Lock() for family in rules}  # Held from the last check to the started CLI.
        self.folder.mkdir()  # FileExistsError: a trial is never continued.
        put(self.folder / "trial.json", dict(trial=self.trial))

    def submit(self, id, family, cmd, limit, start_by=math.inf, stdin=os.devnull, cwd=None, env=None):
        """A Future of the result, which cannot be cancelled. Jobs start in this order, if their family may."""
        cmd = [] if isinstance(cmd, (str, bytes)) else [os.fsdecode(part) for part in cmd]
        env = None if env is None else {os.fsdecode(key): os.fsdecode(env[key]) for key in env}
        if not (isinstance(id, str) and id and family in self.rules and cmd and "\0" not in "".join(cmd)
                and {type(limit), type(start_by)} <= {int, float} and 0 < limit < math.inf and start_by == start_by
                and not any("\0" in key + env[key] or "=" in key[1:] or not key for key in env or ())):
            raise ValueError("wrong job")
        start_by = float(max(-1e300, min(start_by, 1e300)))  # An int may be too large for a float.
        names = "id family state evidence error code began ended stopped released memory outputs".split()
        run = SimpleNamespace(
            row=dict.fromkeys(names) | dict(id=id, family=family), family=family, limit=float(limit), start_by=start_by,
            cmd=cmd, stdin=os.fsdecode(stdin), cwd=None if cwd is None else os.fsdecode(cwd), env=env, tree=None,
            folder=None, stop=False, shut=False, waits=False, slot=False, pending=False,  # Last: its family waits.
            known=threading.Event(), ready=threading.Event(), turn=threading.Event(), future=Future())
        run.future.set_running_or_notify_cancel()
        try:
            threading.Thread(target=self._work, args=(run,)).start()  # It may take long. Nobody else waits for it.
            run.known.wait()
        except BaseException:  # Nobody knows whether the thread has started. If so, it does the rest.
            run.stop = True
            raise
        if not run.folder:
            raise ValueError("closed, or this id was used")
        return run.future

    def __enter__(self):
        if threading.current_thread() is threading.main_thread() and callable(signal.getsignal(signal.SIGINT)):
            self.old = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, self._signal)
        return self

    def _signal(self, number, frame):
        """Ctrl+C. Wherever it comes, the threads of the jobs stop them. It does not cut __exit__() short."""
        self.stop, caller = True, frame
        while caller and caller.f_code is not Trial.__exit__.__code__:
            caller = caller.f_back
        if caller:
            self.signalled = True
        else:
            self.old(number, frame)

    def __exit__(self, kind, *_):
        """After an exception nothing new starts, and what runs is stopped: by its own thread, even if this fails."""
        try: self._leave(kind)  # On the same line: then there is no step that an exception could hit before.
        finally: self.stop = True

    def _leave(self, kind):
        try:
            self.stop = self.stop or kind is not None
            self.closed = True  # Without the lock: an exception could keep it. _work() looks at it after its entry.
            while wait([run.future for run in self.runs], 0.5).not_done:  # Windows needs a time to see Ctrl+C.
                pass
            with suppress(OSError):
                put(self.folder / "trial.json", dict(trial=self.trial, jobs=sum(bool(run.folder) for run in self.runs)))
        finally:
            self.stop = True
            if self.old and signal.getsignal(signal.SIGINT) == self._signal:
                signal.signal(signal.SIGINT, self.old)
        if self.signalled:
            self.old(signal.SIGINT, None)

    def _refused(self, run):
        """Why it must not start any more."""
        why = ("stopped" if self.stop or run.stop else "no slot is left" if self.lost >= self.slots else
               "too late" if monotonic() >= run.start_by else None)
        run.row.update(dict(state="held") if run.family in self.held else dict(state=why and "not_started", error=why))
        return run.row["state"]

    def _mark(self, run, **marks):
        """Change a job and give the free slots away. Only the threads of the jobs do this: no Ctrl+C hits them."""
        with self.lock:
            vars(run).update(marks)
            free = self.slots - sum(run.slot for run in self.runs)
            pending = {run.family for run in self.runs if run.pending}
            for run in self.runs:
                if run.waits and (self._refused(run) or free > 0 and run.family not in pending):
                    run.waits, run.slot, run.pending = False, not run.row["state"], not run.row["state"]
                    free -= run.slot
                    pending |= {run.family} if run.pending else set()
                    run.turn.set()

    def _over(self, run, seconds=0):
        """None if nobody knows: then its family waits until its thread is done."""
        with suppress(BaseException):
            return run.tree.over(seconds)

    def _work(self, run):
        """Each step is done, whatever happens in the one before. So the Future always gets its result."""
        try:
            with self.lock:
                if all(other.row["id"] != run.row["id"] for other in self.runs):
                    run.before = self.runs[-1].ready if self.runs else None
                    self.runs.append(run)
                    if self.closed:  # If not, __exit__() waits for it.
                        self.runs.pop()
                    else:
                        run.folder = self.folder / f"{self.trial}-{len(self.runs)}"
        finally:
            run.known.set()
        if not run.folder:
            return run.future.set_result(None)
        try:
            for step in self._begin, self._watch, self._end, self._judge, self._free, self._record:
                try:
                    step(run)
                except BaseException as exc:
                    run.row.update(state="unsettled", error=run.row["error"] or type(exc).__name__)
        finally:
            run.row["state"] = run.row["state"] or "unsettled"
            run.future.set_result(run.row | dict(folder=str(run.folder)))

    def _begin(self, run):
        try:
            run.folder.mkdir()
            put(run.folder / "start.json", dict(job=run.folder.name, id=run.row["id"], family=run.family))
            try:
                if run.before:
                    run.before.wait(GRACE)  # To keep the order, unless the record of the one before is held up.
                while not run.tree and not run.row["state"]:
                    self._launch(run)
            except BaseException as exc:
                run.row.update(state="not_started", error=type(exc).__name__)  # _watch() knows better if it did start.
        finally:
            run.ready.set()

    def _launch(self, run):
        """Waits for a slot and starts the CLI. Leaves no tree and no state if it has to wait again."""
        run.turn.clear()
        self._mark(run, slot=False, pending=False, waits=True)
        run.ready.set()
        while not run.turn.wait(min(max(run.start_by - monotonic(), 0), 3600)):
            self._mark(run)
        if run.row["state"]:
            return
        def gate():
            """From here until the CLI is started, `family` keeps a quota of the family from being found."""
            run.locked = family.acquire(blocking=False)
            if not run.locked:  # One of them is being judged.
                return False
            others = [other for other in [*self.runs] if other.family == run.family and other is not run]
            for other in others:
                if other.slot and other.tree and not other.shut:  # Else it is not started, or all is known.
                    over = self._over(other)
                    with self.lock:
                        if over is not False and other.slot:  # Its own thread has not noticed yet.
                            self._mark(other, slot=over is None, pending=True)
            return not (self._refused(run) or any(other.pending for other in others))
        run.tree = tree = Tree(run.limit)  # Before the start, so that no CLI gets lost.
        family, run.locked = self.family[run.family], False
        try:
            with open(run.stdin, "rb") as stdin, open(run.folder / "out", "wb") as out, \
                    open(run.folder / "err", "wb") as err:
                tree.start(run.cmd, (stdin, out, err), run.cwd, run.env, gate)
        finally:
            if run.locked:
                family.release()
            if not tree.process:
                run.tree = None
                tree.close()

    def _watch(self, run):
        """Waits for no other job: self.lock is held for no call of the system."""
        tree, row = run.tree, run.row
        if not tree:
            return
        row.update(state="unsettled", stopped=False, released=False)
        if row["error"]:  # It was started, but then something failed.
            raise ChildProcessError
        self._mark(run, pending=False)
        created = tree.stamps()[0]
        start = [tree.asked + seconds for seconds in span(tree, created - tree.wall, tree.up)]
        row["began"], late = sum(start) / 2, reached(start, run.start_by)
        while True:
            seen = clocks()
            ran = max(span(tree, seen[0] - created, seen)[0], seen[1] - tree.up[1]), math.inf
            over = tree.over()  # In this order: alive at its limit is late.
            if over or late is not False or reached(ran, run.limit) or self.stop or run.stop:
                break
            tree.over(min(run.limit - ran[0], 0.5))
        if over:
            self._mark(run, slot=False, pending=True)
            row["code"], ran = tree.code(), span(tree, tree.stamps()[1] - created, clocks())
            row["ended"] = row["began"] + sum(ran) / 2
        found = {late, reached(ran, run.limit) if over and not tree.proof else not over and ran[0] >= run.limit}
        if True not in found and None in found:
            row["error"] = "the clock was set"
        else:
            row["state"] = "timeout" if True in found else "unknown" if over else "stopped"

    def _end(self, run):
        """Until all is gone. Only a CLI that may still run keeps its slot."""
        row, until = run.row, monotonic() + STOP
        while run.tree and not row["stopped"] and monotonic() < until:
            with suppress(BaseException):
                run.tree.kill()
            over = self._over(run, 0.5)
            if not run.pending or run.slot and over:
                self._mark(run, slot=run.slot and not over, pending=True)
            with suppress(BaseException):
                row["stopped"] = not run.tree.left()
            with suppress(BaseException):
                sleep(0 if row["stopped"] else 0.02)
        if row["stopped"]:
            row["ended"] = row["ended"] or monotonic()
            if run.slot:
                self._mark(run, slot=False)
        elif run.tree:
            row["state"] = "unsettled"

    def _judge(self, run):
        """Only the family waits for it. What the output proves is kept apart from how the job ended."""
        if not run.tree:
            return
        row = run.row
        with self.family[run.family]:
            with suppress(BaseException):
                row["memory"] = run.tree.memory()
            run.shut = True  # From here no other thread looks at it.
            run.tree.close("job")
            if run.slot and self._over(run, 1):
                self._mark(run, slot=False)
            run.tree.close()
            row["evidence"], row["outputs"] = judge(self.rules[run.family], row["code"], run.folder)
            if row["evidence"] == "quota":
                self.held.add(run.family)
        if row["state"] == "unknown":
            row["state"] = {"answer": "answered", "quota": "quota"}.get(row["evidence"], "unknown")

    def _free(self, run):
        """From here its family goes on. Its slot is lost if the CLI was started and nobody knows that it has ended."""
        row = run.row
        if run.slot or run.pending:
            with self.lock:
                lost = run.slot and row["stopped"] is False
                self.lost += lost
                self._mark(run, slot=lost, pending=False)
        if run.tree and run.tree.close() and row["stopped"]:
            with suppress(OSError):  # To rename a file fails while it is in use.
                patiently(lambda: [os.rename(run.folder / name, run.folder / name) for name in ("out", "err")])
                row["released"] = True

    def _record(self, run):
        path, data = run.folder / "end.json", dict(job=run.folder.name) | run.row
        try:
            put(path, data)
        except BaseException as exc:
            with suppress(OSError):
                if patiently(path.read_bytes) == dump(data):  # It is recorded all the same.
                    return
            run.row.update(state="unsettled", error=f"record: {type(exc).__name__}")


def read(folder):
    """Confirmed results by id, the ids (or folders) of the others, and if all is there. Foreign files do not count."""
    folder = Path(folder)
    top, received, unsettled = load(folder / "trial.json"), {}, []
    jobs = {name: [load(folder / name / file) for file in ("start.json", "end.json")]
            for name in sorted(os.listdir(folder)) if re.fullmatch("[0-9a-f]{16}-[0-9]+", name)}
    trials = {name[:16] for name in jobs} | {str(found.get("job") or found.get("trial"))[:16]
                                             for both in ([top], *jobs.values()) for found in both if found}
    for name, (start, end) in jobs.items():
        good, mine = False, [found for found in (start, end) if len(trials) == 1 and found.get("job") == name]
        with suppress(OSError, KeyError):  # Of parts of several trials nobody knows what belongs together.
            outputs = None if end["began"] is None else {
                kind: scan(folder / name / kind)[0] for kind in ("out", "err")}
            good = mine == [start, end] and start == {key: end[key] for key in ("job", "id", "family")} and (
                isinstance(end["id"], str) and end["state"] in CONFIRMED and end["outputs"] == outputs)
        if good:
            received[end["id"]] = end
        else:
            unsettled.append(mine[0].get("id", name) if mine else name)
    return dict(received=received, unsettled=unsettled, complete=(
        not unsettled and len(trials) == 1 and top.get("jobs") == len(received)))


if __name__ == "__main__":
    print(json.dumps(read(sys.argv[1])))
