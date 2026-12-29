"""Wake an open GUI conversation (AG, Claude, Codex) when an Issue needs attention.

Claude Code runs "hook claude" as an asyncRewake hook. It waits outside the conversation
and exit code 2 wakes the idle session, so the model never has to start a wait itself.
AG can use a synchronous Stop hook or a push to the registered conversation.
Codex accepts a queued message even while busy. For changes, withdrawals and stop
requests use send --update. Group only explicit replies to registered Codex requests
with send --reply-to. For changes, give a recently active tool hook a bounded first
chance to read the Issue. No signal by itself changes the current assignment.
A GUI without hooks can run "wait" as a background command and is woken when it ends.
Another conversation runs "send" with an Issue URL.
Only a pinned Issue URL is carried. A notice is neither an approval nor a receipt.
sending/ holds outstanding or uncertain calls. sent/ records handoff, not receipt.
Neither directory is a retry queue. A manually started wait still requires --done.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time

LANES = ("ag", "claude", "codex")
ROOT = Path(__file__).resolve().parents[2] / "work" / "gui-lane"
REF = re.compile(r"https://github\.com/example/project/(?:issues|pull)/[1-9][0-9]{0,8}"
                 r"(?:#issuecomment-[1-9][0-9]{0,18})?")
NAME = re.compile(r"[0-9]{19}-[0-9a-f]{8}")
ALIVE = 5  # A waiter touches its file every second. The reported presence is only a hint.
ACTIVE_FOR = 30  # Only a recent invocation for this exact destination is a hint.
UPDATE_GRACE = 10  # Seconds before falling back to the existing queue or push.
QUEUE_TIMEOUT = 60


class DeliveryUnknown(ValueError):
    """Dispatch may have succeeded. Never retry through another route."""


def box(lane, root=None):
    if lane not in LANES:
        raise ValueError("unknown lane")
    folder = (root or ROOT) / lane
    for name in ("done", "shown", "unseen", "sending", "sent"):
        (folder / name).mkdir(parents=True, exist_ok=True)
    return folder


def new_name(after=()):
    """Unique and later than the given names, even if the clock was set back."""
    stamp = max([time.time_ns(), *(int(name[:19]) + 1 for name in after)])
    return f"{stamp:019d}-{secrets.token_hex(4)}"


def retry(action, *args, **kwargs):
    """Windows refuses some file operations while another process has the file open."""
    for _ in range(40):
        try:
            return action(*args, **kwargs)
        except PermissionError:
            time.sleep(.05)
    return action(*args, **kwargs)


def _records(folder):
    for path in sorted(folder.glob("*.json")):
        try:
            row = json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            continue  # Marked as done by a concurrent call.
        except (OSError, ValueError):
            continue  # Not a notice, or busy. The next poll reads it again.
        if (NAME.fullmatch(path.stem) and isinstance(row, dict) and row.get("from") in LANES
                and isinstance(row.get("ref"), str) and REF.fullmatch(row["ref"])):
            yield path.stem, row


def unread(folder, *, updates_only=False, target=None):
    return [(key, row["from"], row["ref"]) for key, row in _records(folder)
            if (not updates_only or row.get("update") is not False)
            and (target is None or row.get("to", target) == target)]


def waiters(folder):
    """Names of live waiters, oldest first. The newest one owns the lane."""
    live = []
    for path in folder.glob("*.wait"):
        try:
            if NAME.fullmatch(path.stem) and abs(time.time() - path.stat().st_mtime) < ALIVE:
                live.append(path.stem)
        except (FileNotFoundError, PermissionError):
            pass  # Removed, or being removed on Windows.
    return sorted(live)


def send(sender, lane, ref, root=None, *, update=None):
    """Store first, then report whether anyone is listening.

    Every call stores its own notice. Reusing an unread one would lose the second call
    when the receiver has already read the Issue and is about to mark the first as done.
    """
    if sender not in LANES or sender == lane or not REF.fullmatch(ref):
        raise ValueError("expected another lane and an Issue or PR URL of this project")
    folder = box(lane, root)
    key = new_name()
    draft = folder / (key + ".tmp")
    row = {"from": sender, "ref": ref}
    bound = _pin(folder)
    if bound is None:
        raise ValueError("invalid local conversation registration")
    if bound:
        row["to"] = bound
    if sender == "codex":
        address = _pin(folder.parent / "codex")
        if address and address == os.environ.get("CODEX_THREAD_ID"):
            row["return_to"] = address
    if update is not None:  # Existing, unclassified notices remain readable.
        row["update"] = update
    draft.write_text(json.dumps(row), "utf-8")
    retry(os.replace, draft, folder / (key + ".json"))
    return key, bool(waiters(folder))


def _claim(source, target):
    """On Windows two concurrent renames of the same file can both succeed.

    Serialize just the rename. Windows deletes the exclusive guard even if the
    process dies. POSIX rename already removes the source name atomically.
    """
    if os.name != "nt":
        return os.replace(source, target)
    try:
        guard = os.open(source.with_suffix(".claim"),
                        os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_TEMPORARY)
    except FileExistsError:
        raise PermissionError("another reader is claiming this notice") from None
    try:
        os.replace(source, target)
    finally:
        os.close(guard)


def _take(folder, notices):
    """Only the process that moves an unread file can emit the notice."""
    held = []
    for key, sender, ref in notices:
        name = key + ".json"
        try:
            retry(_claim, folder / name, folder / "sending" / name)
        except FileNotFoundError:
            continue  # Another sender, an idle waiter or the in-turn hook won.
        except OSError:
            _move(folder, held, "")
            raise
        held.append((key, sender, ref))
    return held


def _move(folder, notices, state):
    for key, _, _ in notices:
        name = key + ".json"
        try:
            retry(_claim, folder / "sending" / name, folder / state / name)
        except FileNotFoundError:
            # A receipt can be verified before the sender returns.
            if not (folder / "done" / name).exists():
                raise


def _pending(folder, key, target):
    return [row for row in unread(folder, target=target) if key is None or row[0] == key]


def _accepted(result):
    if result.returncode == 0:
        return True
    # A nonzero exit can follow a successful write. Only a connection refused
    # before sending is a negative answer. Never log the command or diagnostic.
    diagnostic = (result.stderr or b"").strip().lower()
    if (result.returncode == 1 and re.fullmatch(
            rb"(?:error: )?(?:dial tcp 127\.0\.0\.1:\d+: )?connect(?:ex)?: (?:connection refused|"
            rb"no connection could be made because the target machine actively refused it\.?)",
            diagnostic)):
        return False
    raise DeliveryUnknown("delivery outcome unknown")


def _codex_binary():
    try:
        tools = sorted(path for path in (Path.home() / ".vscode" / "extensions").glob(
            "openai.chatgpt-*/bin/*/codex*") if path.name in ("codex", "codex.exe") and path.is_file())
        return tools[-1] if tools else None
    except OSError:
        return None


def _queue(binary, thread, text, run=None):
    import subprocess
    try:
        result = (run or subprocess.run)(
            [str(binary), "queue", "--thread", thread, "--message", text],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            timeout=QUEUE_TIMEOUT, check=False)
    except (FileNotFoundError, PermissionError):
        return False
    except (OSError, subprocess.SubprocessError):
        raise DeliveryUnknown("queue outcome unknown") from None
    return _accepted(result)


def _codex_session(thread):
    hits = list((Path.home() / ".codex/sessions").glob(f"????/??/??/rollout-*-{thread}.jsonl"))
    return hits[0] if len(hits) == 1 else None


def codex_queue(root=None, run=None, *, key=None):
    """Queue once. A busy conversation can defer delivery until the next turn.

    A confirmed refusal restores the unread file. No reply after dispatch is
    ambiguous, so sending/ is retained for reconciliation, never a blind retry.
    """
    folder = box("codex", root)
    thread = _pin(folder)
    if not thread:
        return False
    notices = _pending(folder, key, thread)
    binary = _codex_binary() if notices else None
    if not binary:
        return False
    notices = _take(folder, notices)
    if not notices:
        return False
    if _pin(folder) != thread:
        _move(folder, notices, "")
        return False
    accepted = _queue(binary, thread, hook_text("codex", notices), run)
    _move(folder, notices, "sent" if accepted else "")
    return accepted


def _hosts_conversation(run, binary, talk, env):
    """Resolve the registered conversation without sending a notification."""
    import subprocess
    try:
        result = run([str(binary), "agentapi", "get-conversation-metadata", talk],
                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                     timeout=5, check=False, env=env)
        if result.returncode:
            return False
        data = json.loads(result.stdout)["response"]["conversationMetadata"]["metadata"]
        return data["rootConversationId"] == talk and data.get("conversationId", talk) == talk
    except (KeyError, TypeError, AttributeError, OSError, ValueError, subprocess.SubprocessError):
        return False  # Metadata lookup has no delivery side effect.


def ag_push(root=None, run=None, hubs=None, *, key=None):
    """Push into the idle AG conversation with AG's bundled "agentapi send-message".

    The user allowed reading AG's own local connection files for this. The token goes only
    into the child's environment: never to a log, an argument, a file or the output.
    The host names the conversation in work/gui-lane/ag/conversation.
    """
    import subprocess
    folder = box("ag", root)
    talk = _pin(folder)
    if not talk:
        return False
    notices = _pending(folder, key, talk)
    if not notices:
        return False
    try:
        home = Path.home() / ".gemini"
        binary = home / "bin" / ("agy.exe" if os.name == "nt" else "agy")
        files = hubs if hubs is not None else sorted(
            (home / "antigravity" / "daemon").glob("hub_*.json"),
            key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        return False
    keep = {name: os.environ[name] for name in ("SystemRoot", "USERPROFILE", "HOME")
            if name in os.environ}
    notices = _take(folder, notices)
    if not notices:
        return False
    for path in files:
        try:
            hub = json.loads(Path(path).read_text("utf-8"))
            port, token = hub.get("httpPort"), hub.get("csrfToken")
            if (hub.get("subclientType") != "hub" or type(port) is not int
                    or not 0 < port < 65536 or not isinstance(token, str) or not token):
                continue
        except (OSError, ValueError, AttributeError):
            continue  # No dispatch attempted for a missing or invalid hub record.
        env = keep | {"ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{port}",
                      "ANTIGRAVITY_CSRF_TOKEN": token, "ANTIGRAVITY_CONVERSATION_ID": talk}
        if not _hosts_conversation(run or subprocess.run, binary, talk, env):
            continue
        if _pin(folder) != talk:
            break
        try:
            result = (run or subprocess.run)(
                [str(binary), "agentapi", "send-message", talk, hook_text("ag", notices, root)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                timeout=20, check=False, env=env)
        except (FileNotFoundError, PermissionError):
            break
        except (OSError, ValueError, subprocess.SubprocessError):
            raise DeliveryUnknown("push outcome unknown") from None
        if _accepted(result):
            _move(folder, notices, "sent")
            note("push sent", root)
            return True
    _move(folder, notices, "")
    note("push failed", root)
    return False


def done(lane, keys, root=None):
    folder = box(lane, root)
    for key in keys:
        if not NAME.fullmatch(key):
            raise ValueError("invalid notice id")
        target = folder / "done" / (key + ".json")
        try:
            retry(_claim, folder / (key + ".json"), target)
        except FileNotFoundError:
            if not target.exists():  # A repeated or concurrent call has already moved it.
                raise ValueError("unknown notice id") from None


def shown(lane, notices, transcript, root=None, *, reserved=False):
    """Record which conversation gets a notice. Call before handing it over."""
    folder = box(lane, root)
    won = notices if reserved else _take(folder, notices)
    try:
        _annotate(folder, won, transcript=str(transcript))
    except (OSError, ValueError):
        _move(folder, won, "")
        raise
    _move(folder, won, "shown")
    return won


def _annotate(folder, notices, **data):
    for key, _, _ in notices:
        path = folder / "sending" / (key + ".json")
        row = json.loads(path.read_text("utf-8"))
        draft = path.with_suffix(".tmp")
        draft.write_text(json.dumps(row | data), "utf-8")
        retry(os.replace, draft, path)


def _delivered_text(lane, row):
    # Read only the message fields of an already classified event. Both AG
    # and Claude may prepend delivery metadata to the first notification.
    content = row.get("content")
    if lane == "codex":
        content = row["payload"].get("content")
    elif lane == "claude" and row.get("type") == "attachment":
        attachment = row["attachment"]
        if attachment.get("type") == "hook_additional_context":
            parts = attachment.get("content")
            if isinstance(parts, list):
                yield from (part for part in parts if isinstance(part, str))
            return
        content = attachment.get("prompt", content)
    elif lane == "claude" and row.get("type") == "user":
        content = row.get("message", content)
        if isinstance(content, dict):
            content = content.get("content")
    if isinstance(content, str):
        yield content
    elif isinstance(content, list):
        for part in content:
            if (isinstance(part, dict) and part.get("type") in ("input_text", "text")
                    and isinstance(part.get("text"), str)):
                yield part["text"]


def _ag_injection(row):
    """Only the notification lines inside the observed AG PreInvocation envelope."""
    body = row.get("content")
    if (row.get("type") != "SYSTEM_MESSAGE" or row.get("status") != "DONE"
            or not isinstance(body, str)):
        return ()
    header = "<SYSTEM_MESSAGE>\nThe following system message was injected by a PreInvocation hook:\n"
    _, start, rest = body.replace("\r\n", "\n").partition(header)
    inside, end, _ = rest.partition("\n</SYSTEM_MESSAGE>")
    if not start or not end:
        return ()
    return tuple(line for line in inside.splitlines() if line.startswith("UH-CHECK "))


def received(lane, transcript, keys, *, expected=None, queued=None):
    """Diagnostics include queued IDs. Settlement separates them from message inputs."""
    found = set()
    try:
        with open(transcript, encoding="utf-8") as rows:
            for line in rows:
                hits = [key for key in keys if f"UH-CHECK {key} from=" in line]
                if not hits:
                    continue
                row = json.loads(line)
                if lane == "ag" and row.get("source") == "SYSTEM_SDK":
                    injected = _ag_injection(row)
                    for key in hits:
                        prefix = f"UH-CHECK {key} from="
                        if expected is None:
                            if any(text.startswith(prefix) for text in injected):
                                found.add(key)
                        else:
                            sender, ref = expected[key]
                            if f"{prefix}{sender} {ref}" in injected:
                                found.add(key)
                    continue
                if lane == "ag":
                    system = row.get("source") == "SYSTEM" and row.get("type") == "SYSTEM_MESSAGE"
                elif lane == "codex":
                    # Codex turns the Stop reason into a new user prompt.
                    system = (row.get("type") == "response_item"
                              and isinstance(row.get("payload"), dict)
                              and row["payload"].get("role") == "user")
                else:
                    # Written by Claude Code itself: at once when idle, queued while busy.
                    system = ((row.get("type") == "user" and isinstance(row.get("origin"), dict)
                               and row["origin"].get("kind") == "task-notification")
                              or (row.get("type") == "queue-operation"
                                  and row.get("operation") == "enqueue")
                              or (row.get("type") == "attachment"
                                  and isinstance(row.get("attachment"), dict)
                                  and (row["attachment"].get("type") == "queued_command"
                                       or (row["attachment"].get("type") == "hook_additional_context"
                                           and row["attachment"].get("hookEvent") == "PostToolUse"))))
                if system:
                    if expected is None:
                        found.update(hits)
                        continue
                    for key in hits:
                        sender, ref = expected[key]
                        notice = f"UH-CHECK {key} from={sender} {ref}"
                        pattern = r"(?<![\w-])" + re.escape(notice) + r"(?=\r?\n|$)"
                        if any(re.search(pattern, text) for text in _delivered_text(lane, row)):
                            if (lane == "claude" and queued is not None and
                                    (row.get("type") == "queue-operation" or
                                     (row.get("type") == "attachment" and
                                      row["attachment"].get("type") == "queued_command"))):
                                queued.add(key)
                            else:
                                found.add(key)
    except (OSError, TypeError, ValueError, AttributeError):
        pass  # An unreadable conversation proves nothing. The notice is offered again.
    return found


def verify(lane, root=None):
    """Explicit, batched check of local message records. No retries or GUI calls.

    A matching input establishes delivery to that transcript only. It says
    nothing about the visible tab, authorship, start of work or acceptance.
    """
    folder = box(lane, root)
    bound = _pin(folder)
    home = Path.home()
    if lane != "claude" and not bound:
        return set()
    if lane == "codex":
        transcript = _codex_session(bound)
        if transcript is None:
            return set()
    elif lane == "ag":
        transcript = home / ".gemini/antigravity/brain" / bound / ".system_generated/logs/transcript.jsonl"
    groups = {}
    for state in ("sent", "sending", "unseen"):
        for key, row in _records(folder / state):
            if state == "unseen" and row.get("via") != "peek":
                continue
            if lane == "claude":
                if not isinstance(row.get("transcript"), str):
                    continue
                transcript = Path(row["transcript"]).resolve()
                if (transcript.suffix != ".jsonl" or
                        not transcript.is_relative_to((home / ".claude/projects").resolve())):
                    continue
            elif row.get("to") != bound:
                continue  # Never infer the original target from a later registration.
            groups.setdefault(transcript, {})[key] = (row["from"], row["ref"])
    confirmed = set()
    for transcript, expected in groups.items():
        for key in received(lane, transcript, expected, expected=expected, queued=set()):
            name = key + ".json"
            for state in ("sending", "sent", "unseen"):
                try:
                    retry(_claim, folder / state / name, folder / "done" / name)
                except FileNotFoundError:
                    continue
                confirmed.add(key)
                break
    return confirmed


def settle(lane, root=None, grace=60):
    """Close the notices that their own conversation really received.

    Any conversation may run this, because each record names the one it was handed to.
    A missing notice returns to the inbox a single time, so a GUI that closed during the
    handover loses nothing. After that it stays listed as unseen and wakes nobody.
    """
    folder = box(lane, root)
    for path in list((folder / "shown").glob("*.json")):
        again = path.with_suffix(".again")
        try:
            row = json.loads(path.read_text("utf-8"))
            sender, ref = row.get("from"), row.get("ref")
            if (sender not in LANES or sender == lane or not isinstance(ref, str)
                    or not REF.fullmatch(ref) or not NAME.fullmatch(path.stem)):
                continue
            queued = set()
            if received(lane, row.get("transcript"), [path.stem],
                        expected={path.stem: (sender, ref)}, queued=queued):
                target = "done"
            elif queued:
                target = "sent"  # Enqueued only. Never wake the same conversation twice.
            elif time.time() - path.stat().st_mtime < grace:
                continue  # Possibly still on its way.
            elif again.exists():
                target = "unseen"
            else:
                again.touch()
                retry(_claim, path, folder / path.name)
                continue
            retry(_claim, path, folder / target / path.name)
            again.unlink(missing_ok=True)
        except (OSError, ValueError, AttributeError):
            pass  # Settled by a concurrent hook, or busy until the next turn.


def parent_alive():
    """Return a check for the GUI process that started this hook."""
    parent = os.getppid()
    if os.name != "nt":
        return lambda: os.getppid() == parent
    import ctypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    handle = kernel.OpenProcess(0x00100000, False, parent)  # SYNCHRONIZE only.
    return lambda: bool(handle) and kernel.WaitForSingleObject(handle, 0) == 0x102


def wait(lane, seconds, root=None, pause=1, alive=lambda: True, *, target=None, reserve=False):
    """Return (state, notices). A newer wait removes the older one's file to take over.

    Reporting requires renaming its own file, so a wait that was taken over never reports,
    even if the new one has already ended. A closed GUI cannot block the lane either.
    Manual waits return unfinished notices until --done. A hook must first win
    the notice. If another route wins, keep this waiter and the original deadline.
    """
    folder = box(lane, root)
    if target is None:
        target = _pin(folder)
    mine = folder / (new_name(p.stem for p in folder.glob("*.wait") if NAME.fullmatch(p.stem))
                     + ".wait")
    mine.touch(exist_ok=False)
    try:
        for path in folder.glob("*.wait"):
            if path.stem < mine.stem:
                retry(path.unlink, missing_ok=True)
        deadline = time.monotonic() + seconds
        while True:
            current = _pin(folder)
            if target is None:
                target = current
            if current is not None and current != target:
                return "replaced", []
            notices = unread(folder, target=target) if current is not None else []
            if not alive():
                return "closed", []
            if not mine.exists() or any(name > mine.stem for name in waiters(folder)):
                return "replaced", []
            if reserve and notices:
                notices = _take(folder, notices)
            if notices:
                try:
                    retry(os.replace, mine, mine.with_suffix(".ended"))
                except OSError as error:
                    if reserve:
                        _move(folder, notices, "")
                    if isinstance(error, FileNotFoundError):
                        return "replaced", []
                    raise
                return "check", notices
            left = deadline - time.monotonic()
            if left <= 0:
                return "timeout", []
            time.sleep(min(pause, left))
            try:
                os.utime(mine)  # Unlike touch, this never recreates a removed file.
            except FileNotFoundError:
                return "replaced", []
            except PermissionError:
                pass
    finally:
        retry(mine.unlink, missing_ok=True)
        retry(mine.with_suffix(".ended").unlink, missing_ok=True)


def report(lane, state, notices):
    again = f"py -3.14 -I -B experiments/independent/gui_lane.py wait {lane}"
    if state == "replaced":
        return "UH-REPLACED Another conversation now waits for this lane. Do not start a new wait."
    if state == "timeout":
        return f"UH-TIMEOUT No notice. Reply in one line and run this in the background again:\n{again}"
    lines = [f"UH-CHECK {key} from={who} {ref}" for key, who, ref in notices]
    keys = " ".join(key for key, _, _ in notices)
    return "\n".join(lines + [
        "Read each Issue. If it already has an answer to this notice, do not repeat the work.",
        "Work only within its scope and the permissions you already have.",
        "If an answer is needed, post it in the Issue, then notify the sender. Do not answer a "
        "mere thanks or receipt:",
        f"py -3.14 -I -B experiments/independent/gui_lane.py send {lane} <sender> <comment URL>",
        "Finally run this in the background to mark these notices as done and wait again:",
        f"{again} --done {keys}"])


def _reply_hints(lane, notices, root):
    for key, who, ref in notices:
        if who != "codex":
            continue
        try:
            request = _original_request(lane, key, root)
        except (ValueError, OSError):
            continue
        if request["ref"] != ref:
            continue
        if request.get("update") is True:
            yield (f"{key} changes existing work. Keep any response with the original request. "
                   "Do not send a separate reply to this change.")
            continue
        yield (f"For a reply on the same Issue to Codex request {key}, append "
               f"--reply-to {key} to that command. Never combine it with --update.")


def hook_text(lane, notices, root=None):
    return "\n".join([f"UH-CHECK {key} from={who} {ref}" for key, who, ref in notices] + [
        "Read each Issue. If it already has an answer to this notice, do not repeat the work.",
        "Work only within its scope and the permissions you already have.",
        "If an answer is needed, post it in the Issue, then notify the sender. Do not answer a "
        "mere thanks or receipt:",
        f"py -3.14 -I -B experiments/independent/gui_lane.py send {lane} <sender> <comment URL>",
        *_reply_hints(lane, notices, root),
        "Do not start a wait. Use --update only when notifying a change, withdrawal or stop."])


def note(text, root=None, lane="ag"):
    """Local trace of hook runs, without conversation text or IDs."""
    with (box(lane, root) / "hook.log").open("a", encoding="utf-8") as log:
        log.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")


def no_new_input(transcript):
    """Return a check that turns false once the user writes to this conversation."""
    path = Path(transcript)
    start = path.stat().st_size

    def check():
        with path.open("rb") as rows:
            rows.seek(start)
            return b'"type":"USER_INPUT"' not in rows.read()
    return check


def ag_hook(stream, output, root=None, seconds=0, pause=1):
    """Hold a normal end of the turn, never one the user cancelled."""
    event = json.loads(stream.read(1_048_577))
    folder = box("ag", root)
    bound = _pin(folder)
    if (not isinstance(event, dict) or event.get("hookEventName") != "Stop"
            or event.get("terminationReason") != "NO_TOOL_CALL" or event.get("error")
            or event.get("fullyIdle") is not True
            or not _matches(folder, event, bound)):
        note("stop not held", root)
        output.write("{}\n")
        return 0
    verify("ag", root)
    settle("ag", root)
    note("hold", root)
    state, notices = wait("ag", seconds, root, pause, no_new_input(event["transcriptPath"]),
                          target=bound, reserve=True)
    note(state, root)
    notices = shown("ag", notices, event["transcriptPath"], root, reserved=True)
    result = {"decision": "continue", "reason": hook_text("ag", notices, root)} if notices else {}
    output.write(json.dumps(result) + "\n")
    return 0


def _pin(folder):
    name = {"codex": "thread", "ag": "conversation"}.get(folder.name)
    if not name:
        return ""
    try:
        tag = (folder / name).read_text("utf-8").strip()
        pattern = "[0-9a-f-]{36}" if name == "thread" else "[A-Za-z0-9][A-Za-z0-9_-]{0,127}"
        return tag if re.fullmatch(pattern, tag) else None
    except FileNotFoundError:
        return ""
    except (OSError, ValueError):
        return None


def _matches(folder, event, bound):
    """Ignore other windows and subagents. An unpinned lane still supports local hooks."""
    if not isinstance(event, dict) or event.get("agent_id"):
        return False
    if folder.name == "ag":
        current = event.get("conversationId")
        if event.get("rootConversationId") not in (None, "", current):
            return False
    else:
        current = event.get("thread_id") or event.get("session_id")
    return bound == "" or bool(bound and bound == current)


def active(folder):
    path = folder / "active"
    try:
        current = "claude-vscode" if folder.name == "claude" else _pin(folder)
        return bool(current and abs(time.time() - path.stat().st_mtime) < ACTIVE_FOR
                    and path.read_text("utf-8") == current)
    except (OSError, ValueError):
        return False


def _recheck_updates(folder, bound, event, grace=60):
    """Once, at a later step of this same conversation, ask to reconcile the Issue.

    Never repeat UH-CHECK, start another turn, or treat this hint as receipt.
    A late original input can still settle the record from unseen/.
    """
    pending = []
    for key, row in _records(folder / "sent"):
        if row.get("via") != "peek" or row.get("update") is not True:
            continue
        if folder.name == "claude":
            if not row.get("transcript") or row["transcript"] != event.get("transcript_path"):
                continue
        elif not bound or row.get("to") != bound:
            continue
        path = folder / "sent" / (key + ".json")
        try:
            if time.time() - path.stat().st_mtime >= grace:
                pending.append((path, row))
        except FileNotFoundError:
            continue
    if not pending:
        return []
    verify(folder.name, folder.parent)
    hints = []
    for path, row in pending:
        try:
            retry(_claim, path, folder / "unseen" / path.name)
        except FileNotFoundError:
            continue
        hints.append(f"UH-VERIFY {path.stem} from={row['from']} {row['ref']}")
    if hints:
        hints.append("Unconfirmed change. Check the current assignment on the Issue now. "
                     "Do not start or repeat work, send a receipt, or infer permission from this hint.")
    return hints


def peek_hook(lane, output, root=None, *, event=None):
    """Hand over current-work updates at the next tool or model call."""
    folder = box(lane, root)
    if event is not None:
        (folder / "peek-called").touch()
        bound = _pin(folder)
        field, kind = (("hookEventName", "PreInvocation") if lane == "ag" else
                       ("hook_event_name", "PostToolUse"))
        if (not _matches(folder, event, bound) or event.get(field) != kind
                or (lane == "claude" and os.environ.get("CLAUDE_CODE_ENTRYPOINT") != "claude-vscode")):
            output.write("{}\n")
            return 0
        if bound or lane == "claude":
            (folder / "active").write_text(bound or "claude-vscode", "utf-8")
        hints = _recheck_updates(folder, bound, event)
        pending = unread(folder, updates_only=True, target=bound)
    else:
        hints, pending = [], unread(folder)
    notices = _take(folder, pending)
    result = {}
    if notices:
        try:
            metadata = {"via": "peek"}
            if lane == "claude" and event and event.get("transcript_path"):
                metadata["transcript"] = str(event["transcript_path"])
            _annotate(folder, notices, **metadata)
            note("peek offered", root, lane)
        except (OSError, ValueError):
            _move(folder, notices, "")
            raise
        hints.append(hook_text(lane, notices, root) + (
            "\nCheck changes, withdrawals and stops for current work now. "
            "Check new assignments after the current task. A notice grants no authority."))
    if hints:
        text = "\n".join(hints)
        if lane == "ag":  # PreInvocation
            result = {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}
        else:  # PostToolUse of Claude Code and Codex
            result = {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                             "additionalContext": text}}
    output.write(json.dumps(result) + "\n")
    output.flush()
    _move(folder, notices, "sent")
    return 0


def codex_hook(stream, output, root=None, seconds=0, pause=1):
    """Synchronous Stop hook. Blocking the stop makes Codex continue with the notice."""
    event = json.loads(stream.read(1_048_577))
    notices = []
    note("stop", root, "codex")
    folder = box("codex", root)
    bound = _pin(folder)
    if _matches(folder, event, bound) and event.get("hook_event_name") == "Stop":
        verify("codex", root)
        settle("codex", root)
        state, notices = wait("codex", seconds, root, pause, parent_alive(), target=bound, reserve=True)
        notices = shown("codex", notices, event.get("transcript_path"), root, reserved=True)
    result = {"decision": "block", "reason": hook_text("codex", notices)} if notices else {}
    output.write(json.dumps(result) + "\n")
    return 0


def claude_hook(stream, errors, root=None, seconds=23 * 3600, pause=1):
    """Stop or SessionStart with asyncRewake. Exit code 2 wakes the session with stderr.

    The model does not mark anything. The next Stop checks the conversation instead.
    """
    event = json.loads(stream.read(1_048_577))
    if (os.environ.get("CLAUDE_CODE_ENTRYPOINT") != "claude-vscode" or not isinstance(event, dict)
            or event.get("hook_event_name") not in ("Stop", "SessionStart") or event.get("agent_id")):
        return 0
    verify("claude", root)
    settle("claude", root)
    state, notices = wait("claude", seconds, root, pause, parent_alive(), reserve=True)
    if state != "check":
        return 0
    notices = shown("claude", notices, event.get("transcript_path"), root, reserved=True)
    if not notices:
        return 0
    errors.write(hook_text("claude", notices, root) + "\n")
    return 2


class SenderBusy(TimeoutError):
    """The reply is saved but this sender has not tried the queue."""


def _try_lock(handle):
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def _locked(path):
    """Serialize senders, allowing a whole queue attempt plus local bookkeeping."""
    with path.open("a+b") as handle:
        deadline = time.monotonic() + QUEUE_TIMEOUT + 5
        attempts = 0
        while True:
            try:
                _try_lock(handle)
                break
            except (BlockingIOError, PermissionError):
                left = deadline - time.monotonic()
                if left <= 0:
                    raise SenderBusy("another sender still holds the lock") from None
                # Short bursts of saves should not pay a full queue retry per reply.
                time.sleep(min(.005 if attempts < 10 else .05, left))
                attempts += 1
        yield  # Closing the handle releases the OS lock, even after process death.


def _original_request(who, parent, root):
    if who not in ("claude", "ag") or not NAME.fullmatch(parent):
        raise ValueError("expected the original Codex request ID")
    peer = box(who, root)
    thread = _pin(peer.parent / "codex")
    for state in ("sending", "shown", "sent", "unseen", "done", ""):
        # An unconfirmed first delivery can be returned to the inbox once.
        # A new, never-offered request has no such evidence.
        if not state and not (peer / "shown" / (parent + ".again")).exists():
            continue
        try:
            request = json.loads((peer / state / (parent + ".json")).read_text("utf-8"))
        except FileNotFoundError:
            continue
        if (thread and isinstance(request, dict) and request.get("from") == "codex"
                and request.get("return_to") == thread and request.get("to", "") == _pin(peer)
                and isinstance(request.get("ref"), str) and REF.fullmatch(request["ref"])):
            return request
        break
    raise ValueError("no matching request for this sender, Issue and registered Codex thread")


def _wake_text(key):
    cmd = "py -3.14 -I -B experiments/independent/gui_lane.py replies"
    return "\n".join([
        f"UH-REPLIES {key}",
        f"Collect replies once without waiting. Run {cmd} --wake {key}",
        "If empty, finish. Check each linked Issue within existing permissions. "
        "Skip answered work. Do not answer a mere receipt.",
        f"After checking, run {cmd} --seen <only the checked IDs> and check any remaining items.",
        "Do not start a wait."])


def _uncollected_turn_ended(path, session):
    """Avoid a second wake while Codex is reading the first. A later root turn
    or a matching end after the input can recover an interrupted collection.
    """
    if session is None:
        return False
    marker = f"UH-REPLIES {path.stem}"
    needle = marker.encode()
    turn = notified = None
    try:
        with session.open("rb") as stream:
            offset = int(path.read_text("ascii"))
            if not 0 <= offset <= os.fstat(stream.fileno()).st_size:
                offset = 0
            stream.seek(offset)
            looking_back = False
            for line in stream:
                if needle not in line and b'"event_msg"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or not isinstance(row.get("payload"), dict):
                    continue
                payload = row["payload"]
                if (row.get("type") == "response_item" and payload.get("role") == "user"
                        and payload.get("type") in (None, "message") and needle in line
                        and any(text.splitlines()[:1] == [marker]
                                for text in _delivered_text("codex", row))):
                    # In-turn input may follow a task_started before dispatch.
                    # Look back once for turn context, never for earlier inputs.
                    if offset and not looking_back and turn is None:
                        looking_back = True
                        stream.seek(0)
                        continue
                    if turn and stream.tell() > offset:
                        notified = turn
                if row.get("type") != "event_msg":
                    continue
                key = payload.get("turn_id")
                if (not isinstance(key, str) or not key
                        or payload.get("root_turn_id") not in (None, "", key)):
                    continue
                if payload.get("type") == "task_started":
                    if notified and key != notified:
                        return True
                    turn = key
                elif payload.get("type") in ("task_complete", "turn_aborted"):
                    if notified == key:
                        return True
                    if turn == key:
                        turn = None
    except (OSError, ValueError, OverflowError):
        pass
    return False


def _open_wake(inbox, key):
    # The receiver can run before the queue command returns. Never clear a
    # newer wake or move an acknowledged wake back into the enqueued state.
    opened = inbox / (key + ".opened")
    for state in (".ringing", ".rung"):
        try:
            retry(_claim, inbox / (key + state), opened)
            return
        except FileNotFoundError:
            continue
    if not opened.exists():
        raise ValueError("unknown wake ID for this thread")


def _wake(inbox, key, folder):
    thread = inbox.name
    if not (inbox / (key + ".json")).exists():
        return "already checked"
    session = _codex_session(thread)
    for marker in inbox.glob("*.rung"):
        if not NAME.fullmatch(marker.stem):
            continue
        if _uncollected_turn_ended(marker, session):
            _open_wake(inbox, marker.stem)
        elif marker.exists():
            return "grouped with queued wake, arrival unconfirmed"
    binary = _codex_binary()
    if not binary or _pin(folder) != thread:
        return "stored, no wake sent"
    pending = inbox / (new_name() + ".ringing")
    pending.write_text(str(session.stat().st_size if session else 0), "ascii")
    if not _queue(binary, thread, _wake_text(pending.stem)):
        retry(_claim, pending, pending.with_suffix(".refused"))
        return "stored, wake refused"
    try:
        retry(_claim, pending, pending.with_suffix(".rung"))
    except FileNotFoundError:
        if not pending.with_suffix(".opened").exists():
            raise
    return "queued wake, arrival unconfirmed"


def reply(who, parent, ref, root=None):
    """Save each explicit reply before deciding whether to wake this thread."""
    if not REF.fullmatch(ref) or "#issuecomment-" not in ref:
        raise ValueError("expected a reply comment URL")
    request = _original_request(who, parent, root)
    if request["ref"] == ref or request["ref"].partition("#")[0] != ref.partition("#")[0]:
        raise ValueError("expected a different comment on the same Issue")
    thread = request["return_to"]
    folder = box("codex", root)
    inbox = folder / "replies" / thread
    (inbox / "read").mkdir(parents=True, exist_ok=True)
    with _locked(inbox / "save.lock"):
        if _pin(folder) != thread:
            raise ValueError("the registered thread changed")
        for directory in (inbox, inbox / "read"):
            for key, row in _records(directory):
                if row["from"] == who and row["ref"] == ref and row.get("to") == thread:
                    return key, "already stored, no repeat"
        key = new_name()
        draft = inbox / (key + ".tmp")
        draft.write_text(json.dumps({"from": who, "to": thread, "ref": ref, "request": parent}), "utf-8")
        retry(os.replace, draft, inbox / (key + ".json"))
    try:
        # Readers and urgent updates never acquire this sender lock.
        with _locked(inbox / "wake.lock"):
            return key, _wake(inbox, key, folder)
    except SenderBusy:
        return key, "stored, sender busy, no wake attempted"
    except (OSError, DeliveryUnknown):
        return key, "stored, wake outcome unknown"


class IncompleteReplies(OSError):
    """Usable replies from a scan that cannot establish the unread count."""
    def __init__(self, items):
        super().__init__("incomplete reply inbox")
        self.items = items


def _reply_row(path, thread):
    row = json.loads(path.read_text("utf-8"))
    if (not isinstance(row, dict) or row.get("to") != thread
            or row.get("from") not in ("ag", "claude")
            or not isinstance(row.get("request"), str) or not NAME.fullmatch(row["request"])
            or not isinstance(row.get("ref"), str) or not REF.fullmatch(row["ref"])
            or "#issuecomment-" not in row["ref"]):
        raise ValueError("invalid reply record")
    return row


def _unread_replies(inbox, thread):
    # Path.glob can silently turn directory access errors into an empty result.
    try:
        paths = sorted(inbox.iterdir())
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise IncompleteReplies([]) from exc
    items, incomplete = [], False
    for path in paths:
        if path.suffix != ".json" or not NAME.fullmatch(path.stem):
            continue
        try:
            try:
                row = _reply_row(path, thread)
            except FileNotFoundError:
                # A concurrent collector may have finished checking this exact ID.
                _reply_row(inbox / "read" / path.name, thread)
                continue
        except (OSError, ValueError):
            incomplete = True
            continue
        items.append((path.stem, row["from"], row["ref"]))
    if incomplete:
        raise IncompleteReplies(items)
    return items


def replies(root=None, *, wake=None, seen=()):
    """Nonblocking inbox. Close only the listed IDs after checking their Issues."""
    folder = box("codex", root)
    thread = _pin(folder)
    if not thread or thread != os.environ.get("CODEX_THREAD_ID"):
        raise ValueError("open the registered Codex thread to collect replies")
    inbox = folder / "replies" / thread
    if wake is not None:
        if not NAME.fullmatch(wake) or seen:
            raise ValueError("expected a single wake ID")
        _open_wake(inbox, wake)  # Retire first. A reply after the snapshot needs a fresh wake.
    if seen:
        if any(not NAME.fullmatch(key) for key in seen):
            raise ValueError("invalid reply ID")
        if not inbox.is_dir():
            raise ValueError("no replies for this thread")
        with _locked(inbox / "save.lock"):
            if _pin(folder) != thread:
                raise ValueError("the registered thread changed")
            pending = set()
            for key in set(seen):
                try:
                    _reply_row(inbox / (key + ".json"), thread)
                except FileNotFoundError:
                    try:
                        _reply_row(inbox / "read" / (key + ".json"), thread)
                    except FileNotFoundError:
                        raise ValueError("unknown reply ID") from None
                else:
                    pending.add(key)
            if _pin(folder) != thread:
                raise ValueError("the registered thread changed")
            for key in pending:
                name = key + ".json"
                retry(_claim, inbox / name, inbox / "read" / name)
    try:
        return _unread_replies(inbox, thread)
    finally:
        # A partial scan also carries visible results. Discard them on a rebind.
        if _pin(folder) != thread:
            raise ValueError("the registered thread changed") from None


def dispatch(lane, key, live, update, root=None):
    """Dispatch only this ID. None means stored with no immediate handoff."""
    folder = box(lane, root)
    path = folder / (key + ".json")
    if live and waiters(folder):
        return "waiting"
    if update and lane in ("ag", "codex") and active(folder):
        deadline = time.monotonic() + UPDATE_GRACE
        while path.exists():
            left = deadline - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(.1, left))
    if waiters(folder):
        return "waiting"
    if lane == "codex" and codex_queue(root, key=key):
        return "queued to Codex, arrival unconfirmed"
    if lane == "ag" and ag_push(root, key=key):
        return "pushed to AG, arrival unconfirmed"
    try:
        path.stat()
    except FileNotFoundError:
        # A competing claim in sending/ is not evidence of a successful handoff.
        if any((folder / state / path.name).is_file() for state in ("shown", "sent", "done")):
            return "handoff in another path, arrival unconfirmed"
        raise DeliveryUnknown("handoff outcome unknown") from None
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    one = sub.add_parser("wait")
    one.add_argument("lane", choices=LANES)
    one.add_argument("--minutes", type=int, default=480)
    one.add_argument("--done", nargs="+", default=[], metavar="ID")
    one = sub.add_parser("send")
    one.add_argument("sender", choices=LANES)
    one.add_argument("lane", choices=LANES)
    one.add_argument("ref")
    mode = one.add_mutually_exclusive_group()
    mode.add_argument("--update", action="store_true",
                      help="change, withdrawal or stop of a running assignment")
    mode.add_argument("--reply-to", metavar="ID",
                      help="group a reply to a registered Codex request on the same Issue")
    one = sub.add_parser("replies", help="collect Codex replies without waiting")
    mode = one.add_mutually_exclusive_group()
    mode.add_argument("--wake", metavar="ID", help="consume this wake before listing replies")
    mode.add_argument("--seen", nargs="+", default=[], metavar="ID",
                      help="mark only checked replies as read, not approved")
    one = sub.add_parser("status")
    one.add_argument("--verify", action="store_true",
                     help="check exact input records locally without waking or retrying")
    one = sub.add_parser("hook")
    one.add_argument("lane", choices=("claude", "ag", "codex"))
    one.add_argument("--minutes", type=int, default=0, help="AG and Codex, below the hook timeout")
    one.add_argument("--peek", action="store_true", help="deliver during a running turn")
    args = parser.parse_args(argv)
    try:
        if args.action == "hook" and args.peek:
            try:
                event = {} if sys.stdin.isatty() else json.loads(sys.stdin.buffer.read(1_048_577))
            except ValueError:
                event = {}
            return peek_hook(args.lane, sys.stdout, event=event if isinstance(event, dict) else {})
        if args.action == "hook":
            if args.lane == "ag":
                return ag_hook(sys.stdin.buffer, sys.stdout, seconds=args.minutes * 60)
            if args.lane == "codex":
                return codex_hook(sys.stdin.buffer, sys.stdout, seconds=args.minutes * 60)
            return claude_hook(sys.stdin.buffer, sys.stderr)
        if args.action == "wait":
            if not 1 <= args.minutes <= 720:
                raise ValueError("expected 1 to 720 minutes")
            done(args.lane, args.done)
            print(report(args.lane, *wait(args.lane, args.minutes * 60)), flush=True)
        elif args.action == "replies":
            incomplete = False
            try:
                items = replies(wake=args.wake, seen=args.seen)
            except IncompleteReplies as exc:
                items, incomplete = exc.items, True
            for key, sender, ref in items:
                print(f"UH-REPLY {key} from={sender} {ref}")
            if incomplete:
                print("UH-ERROR incomplete inbox, check the Issue and collect again without resending",
                      file=sys.stderr)
                return 1
            print(f"unchecked replies {len(items)}")
        elif args.action == "send" and args.reply_to is not None:
            if args.lane != "codex":
                raise ValueError("reply grouping is only for Codex")
            key, state = reply(args.sender, args.reply_to, args.ref)
            print(f"UH-REPLY {key} {state}")
            if state.startswith("stored,"):
                return 1
        elif args.action == "send":
            key, live = send(args.sender, args.lane, args.ref, update=args.update)
            try:
                state = dispatch(args.lane, key, live, args.update)
            except (DeliveryUnknown, OSError):
                print(f"UH-UNKNOWN {key} check before retrying", file=sys.stderr)
                return 1
            if state is None and args.lane != "claude":
                print(f"UH-UNAVAILABLE {key} immediate dispatch unavailable, stored for possible "
                      "hook pickup, check the Issue before retrying", file=sys.stderr)
                return 1
            # A waiter is only a hint. Claude can pick up a notice in a later Stop.
            if state is None or state == "waiting":
                hint = state or "stored for possible hook pickup"
                print(f"UH-PENDING {key} {hint}, arrival unconfirmed")
            else:
                print(f"UH-SENT {key} {state}")
        else:
            for lane in LANES:
                folder = box(lane)
                if args.verify:
                    print(f"{lane}: {len(verify(lane))} newly matched input records")
                print(f"{lane}: {'waiting' if waiters(folder) else 'not waiting'}, "
                      f"recent matching hook {active(folder)}, unread {len(unread(folder))}, "
                      f"sending/unknown {len(unread(folder / 'sending'))}, "
                      f"sent without receipt {len(unread(folder / 'sent'))}, "
                      f"unconfirmed {len(list((folder / 'shown').glob('*.json')))}, "
                      f"unseen {len(list((folder / 'unseen').glob('*.json')))}")
                if lane == "codex" and (thread := _pin(folder)):
                    inbox = folder / "replies" / thread
                    try:
                        count = len(_unread_replies(inbox, thread))
                    except IncompleteReplies:
                        count = "unknown"
                    print(f"codex replies: unchecked {count}, "
                          f"queued wakes {len(list(inbox.glob('*.rung')))}, "
                          f"in flight/unknown {len(list(inbox.glob('*.ringing')))}")
    except (ValueError, OSError) as error:
        print(f"UH-ERROR {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
