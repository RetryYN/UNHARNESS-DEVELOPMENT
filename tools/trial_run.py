"""Run the CLIs of a trial side by side. One that reaches its time limit ends alone.

Each CLI has a host: a process that starts it, keeps its time, stops it, judges its output and writes its result.
Each job has a folder: request.json comes before its host, and result.json comes from its host. No job waits for the
files of another one. Hosts of one family meet only at its lock: who starts a CLI takes it alone, for a moment, and
who has seen the end of a CLI shares it until the output is judged.
Example, states and fields: docs/governance/supervisor-trial.md. `trial_run.py FOLDER` lists unconfirmed IDs.
"""
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import suppress
import ctypes
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

WINDOWS = sys.platform == "win32"  # 64-bit Python: sizes and places in its structures are fixed below.
if WINDOWS:
    import msvcrt
    KERNEL = ctypes.WinDLL("kernel32", use_last_error=True)
    KERNEL.CreateJobObjectW.restype = ctypes.c_void_p
else:
    import fcntl
TICK = 0.02  # Seconds between two looks.
GRACE = 2  # Seconds for children to end by themselves after the CLI.
STOP = 10  # Seconds to confirm that everything has ended.
MARGIN = 30  # More seconds for a host to judge and write before it is stopped.
# Not the launcher of a virtual environment: the host must be the process that is started here.
HOST = [getattr(sys, "_base_executable", None) or sys.executable, "-I", "-S", "-B", os.path.abspath(__file__), "--host"]
BLANK = dict.fromkeys(("id", "family", "folder", "code", "evidence", "error", "began", "ended", "memory", "state"))


def put(path, data):
    """The whole file or none, also after a crash."""
    seal = hashlib.sha256(json.dumps(data).encode()).hexdigest()
    for _ in range(500):
        with suppress(PermissionError):  # Windows: a virus scanner may have it open.
            with open(f"{path}.tmp", "w") as file:
                json.dump(dict(data=data, sha256=seal), file)
                file.flush()
                os.fsync(file.fileno())
            return os.replace(f"{path}.tmp", path)
        time.sleep(TICK)
    raise PermissionError(path)


def get(path):
    found = json.loads(Path(path).read_bytes())
    if hashlib.sha256(json.dumps(found["data"]).encode()).hexdigest() != found["sha256"]:
        raise ValueError("damaged")
    return found["data"]


def lock(file, shared=False):
    """Try once. The system releases it when the file is closed or its process ends."""
    if WINDOWS:  # LOCKFILE_FAIL_IMMEDIATELY, LOCKFILE_EXCLUSIVE_LOCK
        handle, place = ctypes.c_void_p(msvcrt.get_osfhandle(file.fileno())), (ctypes.c_uint64 * 4)()
        return bool(KERNEL.LockFileEx(handle, 1 if shared else 3, 0, 1, 0, place))
    with suppress(BlockingIOError):
        fcntl.flock(file, fcntl.LOCK_NB | (fcntl.LOCK_SH if shared else fcntl.LOCK_EX))
        return True
    return False


class WindowsTree:
    """The CLI and its descendants in a job. The host is in an outer one: when it ends, the kernel ends them all."""
    def __init__(self):
        self._job(-1)  # The host itself. Only its end closes this handle.

    def _job(self, process):
        job, process = ctypes.c_void_p(KERNEL.CreateJobObjectW(None, None)), ctypes.c_void_p(process)
        rule = (ctypes.c_uint64 * 18)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        rule[2] = 0x2000  # KILL_ON_JOB_CLOSE
        if not (KERNEL.SetInformationJobObject(job, 9, rule, ctypes.sizeof(rule))
                and KERNEL.AssignProcessToJobObject(job, process)):
            raise ctypes.WinError(ctypes.get_last_error())
        return job

    def start(self, cmd, gate, **options):
        """It is made suspended, and runs only if gate() lets it. Otherwise it ends with the host."""
        self.cli = subprocess.Popen(cmd, creationflags=0x08000004, **options)  # CREATE_NO_WINDOW | CREATE_SUSPENDED
        process = int(self.cli._handle)
        self.job = self._job(process)
        with gate(self.cli.pid):
            if ctypes.WinDLL("ntdll").NtResumeProcess(ctypes.c_void_p(process)) < 0:
                raise OSError("not resumed")

    def _ask(self, kind, data):
        if not KERNEL.QueryInformationJobObject(self.job, kind, data, ctypes.sizeof(data), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return data

    def look(self):
        """Exit code of the CLI, and whether any process is left."""
        code = self.cli.poll()
        return code, code is None or self._ask(1, (ctypes.c_uint32 * 12)())[10] > 0  # ActiveProcesses

    def gone(self):
        """True if the recorder has closed the input of this host, or has died."""
        return not KERNEL.PeekNamedPipe(ctypes.c_void_p(msvcrt.get_osfhandle(0)), None, 0, None, None, None)

    def kill(self):
        KERNEL.TerminateJobObject(self.job, 9)

    def memory(self):
        return self._ask(9, (ctypes.c_uint64 * 18)())[17]  # PeakJobMemoryUsed


class LinuxTree:
    """Every orphan becomes a child of the host. Signals go only to own children that were not waited for: such a
    PID cannot be reused. If the host dies, the kernel ends the CLI, but not what the CLI has started."""
    def __init__(self):
        self.libc, self.code, self.input = ctypes.CDLL(None, use_errno=True), None, os.dup(0)
        if self.libc.prctl(36, 1):  # PR_SET_CHILD_SUBREAPER
            raise OSError(ctypes.get_errno(), "no subreaper")

    def start(self, cmd, gate, **options):
        """gate() runs in the new process, just before it becomes the CLI. That closes the lock."""
        host = os.getpid()
        def enter():
            if self.libc.prctl(1, signal.SIGKILL) or os.getppid() != host:  # PR_SET_PDEATHSIG
                raise OSError("the host has gone")
            self.passed = gate(os.getpid())
        self.cli = subprocess.Popen(cmd, start_new_session=True, preexec_fn=enter, **options)

    def look(self):
        try:
            while (found := os.waitpid(-1, os.WNOHANG))[0]:
                if found[0] == self.cli.pid and self.code is None:
                    self.code = os.waitstatus_to_exitcode(found[1])
            return self.code, True
        except ChildProcessError:
            return self.code, False

    def gone(self):
        return bool(select.select([self.input], [], [], 0)[0])

    def kill(self):
        for path in Path("/proc").glob("[0-9]*/stat"):
            with suppress(OSError, IndexError):  # It has just ended, or may not be stopped and is seen again.
                if int(path.read_text(errors="replace").rpartition(")")[2].split()[1]) == os.getpid():
                    os.kill(int(path.parent.name), signal.SIGKILL)


def settle(tree, order, row, files, family):
    """From the started CLI to its final row. If anything could not be seen once, its output is no evidence."""
    limit, until, stopping, code, alive, shared = order["deadline"], None, None, None, True, False
    while alive and not (stopping and time.monotonic() >= stopping + STOP):
        gone = False
        try:
            if stopping:
                tree.kill()
            code, alive = tree.look()
            gone = tree.gone()
        except Exception as exc:
            row["error"] = type(exc).__name__
        now = time.monotonic()  # After the look: an end seen in time was in time.
        if until is None and (code is not None or now >= limit or row["error"] or gone):
            row.update(code=code, ended=now, state="timeout" if now >= limit else "unknown")
            if code is None and now < limit and not row["error"]:
                row.update(state="unsettled", error="the recorder has gone")
            until = min(now + GRACE, limit)
        shared = shared or until is not None and lock(family, shared=True)  # No stop waits for it.
        if not stopping and (row["error"] or gone or until is not None and now >= until):
            stopping = now
        elif alive:
            time.sleep(TICK)
    while not shared and time.monotonic() < now + STOP:  # Another host is just starting a CLI.
        time.sleep(TICK)
        shared = lock(family, shared=True)
    with suppress(Exception):  # It is only a measurement.
        row["memory"] = tree.memory() if WINDOWS else None
    if alive:
        row["state"] = "unsettled"
    elif not row["error"]:
        row["evidence"] = judge(order["rules"], row["code"], files)
        if row["evidence"] == "quota":
            row["state"] = "quota"
        elif row["evidence"] and row["state"] == "unknown":  # A late answer stays a timeout.
            row["state"] = "answered"


def judge(rules, code, files):
    for file in files.values():
        file.seek(0)
    texts = {source: file.read() for source, file in files.items()}
    for evidence, source, text, codes in rules:
        if (codes is None or code in codes) and text.encode() in texts[source]:
            return evidence


def host():
    """Nothing starts before the whole order has come."""
    me, began = os.getpid(), time.time()
    order = json.loads(sys.stdin.buffer.readline())  # Raises if it is not whole.
    if dict(os.environ) != order["ambient"]:  # Otherwise Windows keeps the spelling of the names.
        os.environ.clear()
        os.environ.update(order["ambient"])
    place, closed, row = order["place"], order["lock"] + ".closed", BLANK | order["row"] | dict(state="not_started")
    tree = WindowsTree() if WINDOWS else LinuxTree()

    def refusal():
        """Why the CLI must not run. What was true once stays true."""
        if tree.gone():
            return "the recorder has gone"
        if os.path.exists(closed):
            return "quota"
        if time.monotonic() >= min(order["deadline"], order["start_by"]):
            return "too late"

    def gate(pid):
        """The file with the lock: until it is closed, nothing of the family is judged, and nothing else starts."""
        put(f"{place}/processes.json", dict(host=me, host_began=began, cli=pid, cli_began=time.time()))
        file = open(order["lock"], "ab")
        while True:
            passed = lock(file)
            if reason := refusal():
                raise OSError(reason)
            if passed:
                return file
            time.sleep(TICK)

    with open(order["lock"], "ab") as family:  # Until the result is written.
        try:
            with open(order["stdin"], "rb") as i, open(f"{place}/out", "x+b") as o, open(f"{place}/err", "x+b") as e:
                tree.start(order["cmd"], gate, stdin=i, stdout=o, stderr=e, cwd=order["cwd"], env=order["env"])
                row.update(began=time.monotonic(), state="unknown")
                settle(tree, order, row, dict(out=o, err=e), family)
        except Exception as exc:  # Once the CLI runs, only reading its output can fail here.
            row["error"] = type(exc).__name__
            if row["began"] is None and (reason := refusal()):
                row.update(error=reason, state="held" if reason == "quota" else "not_started")
        if row["state"] == "quota":
            Path(closed).touch()
        put(f"{place}/result.json", row)


def name(kind, text):
    """Different for any two texts on any file system."""
    return f"{kind}-{hashlib.sha256(text.encode()).hexdigest()[:40]}"


def received(place, **row):
    """What the folder of a job tells."""
    with suppress(OSError, ValueError, KeyError, TypeError):
        if (found := get(f"{place}/result.json"))["folder"] == os.path.basename(place):
            return found
    return BLANK | row | dict(folder=os.path.basename(place), state="unsettled", error="no result of its host")


def unsettled(folder):
    """IDs that were requested and whose end is not confirmed. Without a readable request: names of their folders."""
    found = []
    for request in sorted(Path(folder).glob("job-*/request.json")):
        if received(request.parent)["state"] == "unsettled":
            found.append(request.parent.name)
            with suppress(OSError, ValueError, KeyError, TypeError):
                found[-1] = get(request)["id"]
    return found


def checked_rule(evidence, source, text, codes):
    """A copy. Nothing that could hang or fail later is accepted, such as a function."""
    codes = None if codes is None else [*codes]
    if not (evidence in ("answer", "quota") and source in ("out", "err") and isinstance(text, str) and text.encode()
            and codes != [] and all(code is None or type(code) is int for code in codes or ())):
        raise ValueError("wrong rule")
    return evidence, source, text, codes


def checked_job(rules, id, family, cmd, limit, start_by=None, stdin=os.devnull, cwd=None, env=None):
    """A copy for the host. Nothing of the caller is used later."""
    cmd = [] if isinstance(cmd, (str, bytes)) else [os.fsdecode(part) for part in cmd]
    start_by = 1e99 if start_by is None else start_by
    if not (isinstance(id, str) and id.isprintable() and isinstance(family, str) and family in rules and cmd
            and {type(limit), type(start_by)} <= {int, float} and 0 < limit <= 1e6 and start_by == start_by):
        raise ValueError("wrong job")
    request = dict(id=id, family=family, cmd=cmd, limit=limit, start_by=start_by, rules=rules[family],
                   stdin=os.path.abspath(os.fsdecode(stdin)), cwd=None if cwd is None else os.fsdecode(cwd))
    order = request | dict(row=dict(id=id, family=family, folder=name("job", id)), ambient=dict(os.environ),
                           env=None if env is None else {os.fsdecode(key): os.fsdecode(env[key]) for key in env})
    return SimpleNamespace(id=id, request=request, order=order, here=os.getcwd())


class Runs:
    """The only recorder of a folder. Each job is looked after by the thread that asks for it, and by no other."""
    def __init__(self, folder, rules):
        self.rules = {family: [checked_rule(*values) for values in found] for family, found in rules.items()}
        self.folder, self.jobs, self.hosts = os.path.abspath(folder), {}, set()
        self.guard, self.closed = threading.Lock(), False
        self.lock = open(f"{self.folder}/recorder.lock", "ab")
        if not lock(self.lock):
            self.lock.close()
            raise BlockingIOError("another recorder uses this folder")

    def close(self):
        """What still runs is ended and stays unsettled."""
        with self.guard:
            self.closed = True
        wait(self.jobs.values(), STOP + MARGIN)
        for host in list(self.hosts):
            host.kill()
        wait(self.jobs.values())
        self.lock.close()

    def launch(self, **job):
        """Run one CLI to its end and return its result. If its ID is known, only the result is waited for."""
        return self._launch(checked_job(self.rules, **job))

    def run(self, jobs, slots):
        """Give each free slot the next job. Whatever happens to one job, the others go on."""
        jobs = [checked_job(self.rules, **job) for job in jobs]
        if not (type(slots) is int and slots > 0 and len({job.id for job in jobs}) == len(jobs)):
            raise ValueError("wrong number of slots or duplicate id")
        with ThreadPoolExecutor(slots) as lanes:
            try:
                return dict(zip([job.id for job in jobs], lanes.map(self._launch, jobs)))
            finally:
                lanes.shutdown(wait=False, cancel_futures=True)  # After an interruption nothing new starts.

    def _launch(self, job):
        with self.guard:
            if self.closed:
                raise RuntimeError("closed")
            first, future = job.id not in self.jobs, self.jobs.setdefault(job.id, Future())
        if first:
            try:
                future.set_result(self._result(job))
            except BaseException as exc:
                future.set_exception(exc)
                raise
        return dict(future.result())

    def _result(self, job):
        row = job.order["row"]
        place = f"{self.folder}/{row['folder']}"
        try:
            os.makedirs(place, exist_ok=True)
            known = "request.json" in os.listdir(place)
            if not known:
                put(f"{place}/request.json", job.request)
        except OSError as exc:  # Nothing was started now.
            return BLANK | row | dict(state="not_started", error=type(exc).__name__)
        if not known:
            with suppress(OSError):
                self._host(job, place)
        return received(place, **row)

    def _host(self, job, place):
        """Start the host and wait for its end. A host that hangs is stopped by a timer, which does nothing else."""
        deadline = time.monotonic() + job.request["limit"]
        family = f"{self.folder}/{name('family', job.request['family'])}"
        order = job.order | dict(place=place, deadline=deadline, lock=family)
        host = subprocess.Popen(
            HOST, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=job.here,
            start_new_session=True, creationflags=8 if WINDOWS else 0)  # DETACHED_PROCESS
        timer = threading.Timer(max(0, deadline + STOP + MARGIN - time.monotonic()), host.kill)
        timer.daemon = True
        timer.start()
        self.hosts.add(host)
        try:
            with suppress(OSError):  # It may have ended.
                host.stdin.write(json.dumps(order).encode() + b"\n")
                host.stdin.flush()
            while host.poll() is None:
                with suppress(subprocess.TimeoutExpired, OSError):
                    if self.closed:
                        host.stdin.close()
                    host.wait(0.1)
        finally:
            timer.cancel()
            self.hosts.discard(host)
            with suppress(OSError):
                host.stdin.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["--host"]:
        host()
    elif len(sys.argv) == 2:
        print(json.dumps(unsettled(sys.argv[1]), ensure_ascii=False))
    else:
        sys.exit(__doc__)
