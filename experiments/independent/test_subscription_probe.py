"""Only the documented diagnostics are permitted. No real account, service or child processes."""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import subscription_probe as probe


class Diagnostics(unittest.IsolatedAsyncioTestCase):
    async def test_codex_uses_only_limits_and_ignores_unsolicited_data(self):
        output = Mock(drain=AsyncMock())
        messages = [
            {"id": 0, "result": {"userAgent": "private"}},
            {"method": "notice", "params": {"text": "private"}},
            {"method": "unexpected", "id": 1, "params": {}},
            {"id": 1, "result": {"accountId": "private", "rateLimits": {
                "limitId": "codex", "primary": {"usedPercent": 1, "windowDurationMins": 300,
                                                 "resetsAt": 1234567890}}}},
        ]
        stream = SimpleNamespace(readline=AsyncMock(side_effect=[json.dumps(m).encode() for m in messages]))
        proc = SimpleNamespace(stdin=output, stdout=stream, returncode=None, wait=AsyncMock(return_value=0))
        with patch.object(probe.asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc)) as launch:
            result = await probe.probe("codex", Path(__file__).resolve())
        self.assertEqual(launch.call_args.args[1:], ("app-server", "--stdio"))
        sent = [json.loads(c.args[0])["method"] for c in output.write.call_args_list]
        self.assertEqual(sent, ["initialize", "initialized", "account/rateLimits/read"])
        self.assertNotIn("private", repr(result))
        self.assertEqual(result["windows"][0]["remaining_bp"], 9900)
        output.close.assert_called_once()

    async def test_status_is_separate_from_usage_and_neither_exports_account_details(self):
        data = {"loggedIn": True, "subscriptionType": "private", "email": "private"}
        ag = {"status": "SUCCESS", "response": "private", "num_turns": 0, "usage": {"total_tokens": 0},
              "command": {"name": "usage", "data": {"groups": [{"name": "private", "buckets": []}]}}}
        for provider, args, payload in (("claude", ("auth", "status", "--json"), data),
                                        ("ag", ("usage", "--json"), ag)):
            proc = SimpleNamespace(stdin=None, returncode=0,
                                   communicate=AsyncMock(return_value=(json.dumps(payload).encode(), None)))
            with patch.object(probe.asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc)) as launch:
                result = await probe.probe(provider, Path(__file__).resolve())
            self.assertNotIn("private", repr(result))
            self.assertEqual(launch.call_args.args[1:], args)
            if provider == "claude":
                self.assertEqual(result, dict(logged_in=True, subscription_listed=True, limits="unobserved"))
            else:
                self.assertTrue(result["usage_command_only"])

    async def test_unavailable_is_not_permission_or_an_alternate_launch(self):
        with patch.object(probe.asyncio, "create_subprocess_exec", new=AsyncMock(side_effect=OSError("private"))) as launch:
            for path in (Path("relative"), Path(__file__).resolve()):
                self.assertEqual(await probe.probe("ag", path), {"status": "unavailable"})
        launch.assert_awaited_once()
