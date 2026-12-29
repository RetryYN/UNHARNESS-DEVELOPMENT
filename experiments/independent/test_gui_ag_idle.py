"""Isolated history of the idle system message and separate process completion."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from gui_ag_idle import Display, observe
from gui_delivery import digest
from gui_notify import ag_check_text
from gui_wake import Branch


class IdleHistory(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log = Path(temp.name) / "isolated.jsonl"
        self.model = "gemini-test"
        self.code = "ac" * 12
        self.text = "ACK UH-" + self.code
        self.screen = Display("workspace-branch", digest(self.text), 1, True)
        self.head = dict(type="PLANNER_RESPONSE", step_index=62, content="armed",
                         source="MODEL", status="DONE", model=self.model)
        self.system = dict(type="SYSTEM_MESSAGE", step_index=63, source="SYSTEM",
                           status="DONE", content=ag_check_text(self.code))
        self.reply = self.head | dict(step_index=64, content=self.text)
        self.write(self.head)
        self.branch = Branch.capture(self.log)

    def write(self, *events):
        self.log.write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in events))

    def examine(self, display=None):
        return observe(self.log, self.branch, self.code, self.model,
                       binding=self.screen.binding, display=display)

    def test_background_command_completion_is_separate(self):
        self.write(self.head, self.system, self.reply,
                   self.system | dict(step_index=65, content="Command finished"),
                   self.reply | dict(step_index=66, content="command ended"))
        self.assertEqual(self.examine(self.screen),
                         dict(checkpoint=62, system=63, ack=64, model=self.model, visible=True))

    def test_response_is_not_automatically_visible(self):
        self.write(self.head, self.system, self.reply)
        self.assertFalse(self.examine()["visible"])
        for edit in (dict(response=digest("other")), dict(binding="different"),
                     dict(visible_matches=0), dict(visible_matches=2), dict(visible_matches=True),
                     dict(after_checkpoint=False)):
            self.assertFalse(self.examine(replace(self.screen, **edit))["visible"])

    def test_old_branch_duplicate_or_interruption_refused(self):
        for variant in ((self.head | {"step_index": 61}, self.system, self.reply),
                        (self.head, self.system, self.reply | {"step_index": 4}),
                        (self.head, self.system, self.reply, self.reply | {"step_index": 65}),
                        (self.head, self.system, self.reply, self.system | {"step_index": 65}),
                        (self.head, self.system, self.reply | {"step_index": 65}),
                        (self.head, self.system)):
            self.write(*variant)
            with self.assertRaises(ValueError):
                self.examine(self.screen)

    def test_displayed_prompt_or_ordinary_chat_is_not_ack(self):
        for change in (dict(type="USER_INPUT"), dict(source="USER_EXPLICIT"),
                       dict(content=self.system["content"] + self.text),
                       dict(content=self.code), dict(status="PENDING")):
            self.write(self.head, self.system | change, self.reply)
            with self.assertRaises(ValueError):
                self.examine(self.screen)
        for change in (dict(content=self.text + " done"), dict(type="SYSTEM_MESSAGE"),
                       dict(model="claude-other"), dict(source="USER_EXPLICIT"),
                       dict(tool_calls=[{"name": "example"}]), dict(status="PENDING")):
            self.write(self.head, self.system, self.reply | change)
            with self.assertRaises(ValueError):
                self.examine(self.screen)
