"""Linux-only AT-33 probe. Run as a standalone script, never as a worker service."""
import ctypes
import json
import os
import select
import signal
import subprocess
import sys

TIMEOUT = 5
# No actual task. The parent waits for termination. Its child answers a probe
# and exits on EOF. Both have a failsafe if the supervisor disappears.
WORKER = """
import os, signal
signal.alarm(20)
if os.fork():
    signal.pause()
    os._exit(1)
signal.alarm(20)
os.write(1, b'R')
while os.read(0, 1):
    os.write(1, b'Y')
os._exit(0)
"""


def receive(pipe, expected):
    if not select.select([pipe], [], [], TIMEOUT)[0]:
        raise TimeoutError("child pipe")
    if os.read(pipe.fileno(), 1) != expected:
        raise RuntimeError("unexpected child response")


def trial():
    # A new session isolates this pair. As subreaper we can explicitly wait
    # for the orphan even inside a container. No signal targets a group.
    with subprocess.Popen([sys.executable, "-I", "-B", "-c", WORKER],
                          start_new_session=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as parent:
        reaped = False

        def confirmed():
            # Use the supervisor's wait results, independently of the routing model.
            return int(parent.returncode is not None and reaped)

        try:
            receive(parent.stdout, b"R")
            parent.terminate()
            pending = confirmed()
            if parent.wait(timeout=TIMEOUT) != -signal.SIGTERM:
                raise RuntimeError("unexpected parent status")

            # The reply must come from the child *after* the parent died.
            os.write(parent.stdin.fileno(), b"?")
            receive(parent.stdout, b"Y")
            lingering = confirmed()
            # Deliberately faulty comparison ignores the child's status.
            parent_only = parent.returncode is not None

            parent.stdin.close()
            receive(parent.stdout, b"")
            _, status = os.waitpid(-parent.pid, 0)
            reaped = True
            if os.waitstatus_to_exitcode(status) != 0:
                raise RuntimeError("unexpected child status")
            finished = confirmed()
        finally:
            parent.stdin.close()
            if parent.poll() is None:
                parent.kill()
            parent.wait()
            if not reaped:
                try:
                    os.waitpid(-parent.pid, 0)  # Only our worker's session.
                except ChildProcessError:
                    pass  # Failed before fork.

    decisions = [pending, lingering, finished]
    if decisions != [0, 0, 1] or not parent_only:
        raise RuntimeError(f"unexpected reassignment decisions {decisions}")
    return {"case": "AT-33", "allowed_after_request": decisions[0],
            "allowed_while_child_alive": decisions[1], "allowed_after_both_exited": decisions[2],
            "unsafe_parent_only_allows_while_child_alive": int(parent_only)}


if __name__ == "__main__":
    if sys.platform != "linux":
        raise SystemExit("child_trial requires Linux process supervision")

    # PR_SET_CHILD_SUBREAPER applies only to this standalone supervisor.
    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_CHILD_SUBREAPER")
    print(json.dumps(trial()))
