"""Synthetic setup/restore trial. No client configuration or hook code is read or run."""
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


# Normalized adapter, event, selector, action. Source and wrapper use different launchers.
COMMON = (
    ("claude", "PreToolUse", "Agent|Task", "agent-guard"),
    ("claude", "PreToolUse", "Edit|Write|MultiEdit", "work-guard"),
    ("claude", "SessionStart", "", "session-start"),
    ("claude", "PostToolUse", "Edit|Write|MultiEdit|Bash|PowerShell", "post-tool-use"),
    ("claude", "Stop", "", "session-summary"),
    ("claude", "Stop", "", "claude-memory-wake"),
    ("claude", "SubagentStop", "", "subagent-stop"),
    ("codex", "PreToolUse", "collaborationspawn_agent|spawn_agent|spawn_agents_on_csv", "agent-guard"),
    ("codex", "PreToolUse", "apply_patch|write_file", "work-guard"),
    ("codex", "SessionStart", "", "session-start"),
    ("codex", "PostToolUse", "apply_patch|write_file|exec_command|local_shell|Bash", "post-tool-use"),
    ("codex", "Stop", "", "session-summary"),
)
USER = ("claude", "Stop", "", "user-notes", "user")
PROMPT = ("codex", "UserPromptSubmit", "", "prompt-hook", "source")
EVENTS = {
    "claude": (("SessionStart", ""), ("PreToolUse", "Agent"), ("PreToolUse", "Edit"),
               ("PostToolUse", "Edit"), ("SubagentStop", ""), ("Stop", "")),
    "codex": (("SessionStart", ""), ("UserPromptSubmit", ""), ("PreToolUse", "spawn_agent"),
              ("PreToolUse", "apply_patch"), ("PostToolUse", "exec_command"), ("Stop", "")),
}


def wrapper_only(settings):
    """Model UT's per-adapter presence check on the normalized fixture."""
    rows = settings["hooks"]
    present = {row[0] for row in rows if row[4] == "wrapper"}
    return {**settings, "hooks": rows + [(*key, "wrapper") for key in COMMON if key[0] not in present]}


def install(settings, desired=COMMON):
    """Only the known source/wrapper pairs in this fixture are interchangeable."""
    rows = settings["hooks"]
    added = []
    for key in desired:
        matches = [row for row in rows if row[:4] == key]
        if not matches:
            added.append((*key, "wrapper"))
        elif len(matches) != 1 or matches[0][4] not in ("source", "wrapper"):
            raise ValueError("ambiguous registration")
    return {**settings, "hooks": rows + added}, added


def restore(settings, added):
    rows = settings["hooks"].copy()
    for entry in added:
        matches = [row for row in rows if row[:4] == entry[:4]]
        if matches and matches != [entry]:
            raise ValueError("changed registration")
        if matches:
            rows.remove(entry)
    return {**settings, "hooks": rows}


def observe(settings):
    """Count completed launches by receipts from a fixed offline Python probe."""
    child = "import json,os,sys; print(json.dumps([os.getpid(), *sys.argv[1:]]))"
    seen = Counter()
    with TemporaryDirectory() as folder:
        for adapter, events in EVENTS.items():
            for event, tool in events:
                for client, trigger, matcher, action, route in settings["hooks"]:
                    if (client, trigger) != (adapter, event) or (matcher and tool not in matcher.split("|")):
                        continue
                    receipt = subprocess.check_output(
                        [sys.executable, "-I", "-S", "-B", "-c", child, client, trigger, matcher, action, route],
                        cwd=folder, timeout=10)
                    pid, *row = json.loads(receipt)
                    if pid <= 0:
                        raise ValueError("invalid launch receipt")
                    seen[tuple(row)] += 1
    return seen


class HookRehearsal(unittest.TestCase):
    def test_source_duplicate_survives_presence_check(self):
        before = dict(hooks=[USER, PROMPT, *((*key, "source") for key in COMMON)], language="ja")
        # A wrapper-path-only check finds no wrapper and appends the whole pack.
        duplicate = wrapper_only(before)
        self.assertEqual(wrapper_only(duplicate), duplicate)
        launched = observe(duplicate)
        self.assertEqual(launched, Counter(duplicate["hooks"]))
        self.assertTrue(all((*key, "wrapper") in launched for key in COMMON))
        self.assertEqual(Counter(row[:4] for row in launched.elements() if row[:4] in COMMON),
                         Counter({key: 2 for key in COMMON}))
        installed, added = install(before)
        reapplied, extra = install(installed)
        self.assertEqual(added + extra, [])
        for stage in (reapplied, restore(reapplied, added)):
            self.assertEqual(stage, before)
            self.assertEqual(observe(stage), Counter(before["hooks"]))

    def test_consumer_resumes_and_preserves_user_edits(self):
        before = dict(hooks=[USER], language="ja", checks=["project"])
        self.assertEqual(observe(before), Counter([USER]))
        partial, first = install(before, COMMON[:4])
        self.assertEqual(observe(partial), Counter([USER, *first]))
        missing = set(COMMON) - {row[:4] for row in wrapper_only(partial)["hooks"]}
        self.assertEqual(missing, set(COMMON[4:7]))
        with TemporaryDirectory() as folder:
            journal = Path(folder) / "fixture.json"
            journal.write_text(json.dumps([partial, first]), encoding="utf-8")
            current, original = json.loads(journal.read_text(encoding="utf-8"))
            current["hooks"] = list(map(tuple, current["hooks"]))
        complete, second = install(current)
        again, extra = install(complete)
        self.assertEqual((len(original), len(second), extra), (4, 8, []))
        self.assertEqual(observe(again), Counter([USER, *((*key, "wrapper") for key in COMMON)]))
        late = ("codex", "Stop", "", "user-audit", "user")
        again["hooks"].append(late)
        again["checks"] = [*again["checks"], "peer"]
        journal_entries = list(map(tuple, original)) + second
        restored = restore(again, journal_entries)
        self.assertEqual(restored, dict(hooks=[USER, late], language="ja", checks=["project", "peer"]))
        self.assertEqual(restore(restored, journal_entries), restored)
        self.assertEqual(observe(restored), Counter([USER, late]))

    def test_unknown_or_changed_registration_is_not_overwritten(self):
        row = (*COMMON[0], "user-edit")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            install(dict(hooks=[USER, row]))
        installed, added = install(dict(hooks=[USER]))
        installed["hooks"].append(added[0])
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            install(installed)
        installed["hooks"].pop()
        installed["hooks"][-1] = (*COMMON[-1], "user-edit")
        snapshot = installed["hooks"].copy()
        with self.assertRaisesRegex(ValueError, "changed"):
            restore(installed, added)
        self.assertEqual(installed["hooks"], snapshot)
        installed["hooks"].pop()
        self.assertEqual(restore(installed, added)["hooks"], [USER])
