"""Offline wire-format examples and real local checks. No model runs or HTTP clients."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import runtime
from provider_tools import handle, tools
from route import SAMPLE, compile_plan, demo, read


def samples(name="dispatch", args=None):
    args = {"operation": "local-op"} if args is None else args
    return {
        "openai": dict(status="completed", output=[
            dict(type="reasoning", summary=[]),
            dict(type="function_call", name=name, call_id="oa-1", arguments=json.dumps(args))]),
        "anthropic": dict(stop_reason="tool_use", role="assistant", content=[
            dict(type="text", text="Checking"),
            dict(type="tool_use", name=name, id="ant-2", input=args, caller={"type": "direct"})]),
        "gemini": dict(candidates=[dict(finishReason="STOP", content=dict(role="model", parts=[
            dict(text="Checking"), dict(thoughtSignature="opaque", functionCall=dict(name=name, id="g-3", args=args))]))])
    }


class ProviderTests(unittest.TestCase):
    def test_tools(self):
        for provider, key in (("openai", "parameters"), ("anthropic", "input_schema"),
                              ("gemini", "parametersJsonSchema")):
            defs = tools(provider)
            if provider == "gemini":
                defs = defs[0]["functionDeclarations"]
            self.assertEqual([d["name"] for d in defs], ["dispatch", "status"])
            for d in defs:
                self.assertEqual(d[key]["required"], ["operation"])
                self.assertEqual(set(d[key]["properties"]), {"operation"})
                self.assertFalse(d[key]["additionalProperties"])
        with self.assertRaises(ValueError):
            tools("other")

    def test_result_parts_preserve_failure_and_key(self):
        result = {"state": "finished", "code": 2}
        expected = {
            "openai": dict(type="function_call_output", call_id="oa-1", output=json.dumps(result)),
            "anthropic": dict(type="tool_result", tool_use_id="ant-2", content=json.dumps(result)),
            "gemini": {"functionResponse": dict(name="status", id="g-3", response=result)}
        }
        for provider, message in samples("status").items():
            rec = Mock()
            rec.status.return_value = result
            self.assertEqual(handle(provider, json.dumps(message), rec), expected[provider])
            rec.status.assert_called_once_with("local-op")
            rec.dispatch.assert_not_called()

    def test_optional_gemini_id(self):
        message = samples()["gemini"]
        del message["candidates"][0]["content"]["parts"][1]["functionCall"]["id"]
        rec = Mock()
        rec.dispatch.return_value = {"state": "reconcile"}
        self.assertEqual(handle("gemini", message, rec),
                         {"functionResponse": dict(name="dispatch", response={"state": "reconcile"})})

    def reject(self, provider, response):
        rec = Mock()
        with self.assertRaises(ValueError):
            handle(provider, response, rec)
        self.assertFalse(rec.mock_calls)

    def test_no_new_scope_or_tool(self):
        for bad in ({}, {"operation": []}, {"operation": " "}, {"operation": "bad\nkey"},
                    {"operation": "ok", "actor": "admin"}, {"operation": "ok", "budget": 99},
                    {"operation": "ok", "command": "other"}, {"operation": "ok", "provider": "other"}):
            for provider, msg in samples(args=bad).items():
                self.reject(provider, msg)
        for provider, msg in samples("grant").items():
            self.reject(provider, msg)
        self.reject("other", samples()["openai"])
        self.reject("openai", samples()["anthropic"])
        self.reject("openai", samples()["openai"] | samples()["gemini"])

    def test_duplicate_keys(self):
        msg = samples()["openai"]
        msg["output"][1]["arguments"] = '{"operation":"1","operation":"2"}'
        self.reject("openai", msg)
        for provider, message in samples().items():
            encoded = json.dumps(message)
            self.reject(provider, encoded.replace('"name":', '"name":"grant","name":'))

    def test_no_partial_calls(self):
        msg = samples()
        msg["openai"]["status"] = "incomplete"
        msg["anthropic"]["stop_reason"] = "max_tokens"
        msg["gemini"]["candidates"][0]["finishReason"] = "MAX_TOKENS"
        for provider, response in msg.items():
            self.reject(provider, response)
        msg = samples()
        msg["openai"]["output"][1].update(namespace="other")
        msg["anthropic"]["content"][1].update(caller={"type": "code_execution_20260120"})
        msg["gemini"]["candidates"][0]["content"]["parts"][1].update(thought=True)
        for provider, response in msg.items():
            self.reject(provider, response)

    def test_missing_or_multiple_calls(self):
        msg = samples()
        for provider, blocks in (("openai", msg["openai"]["output"]),
                                 ("anthropic", msg["anthropic"]["content"]),
                                 ("gemini", msg["gemini"]["candidates"][0]["content"]["parts"])):
            blocks.append(blocks[-1])
            self.reject(provider, msg[provider])
            del blocks[1:]
            self.reject(provider, msg[provider])
        gemini = samples()["gemini"]
        gemini["candidates"] *= 2
        self.reject("gemini", gemini)

    def test_three_protocols_one_local_launch(self):
        plan = compile_plan(read(SAMPLE))
        ids = ("tenant", "contract", "project", "worker")
        ticket = runtime.Ticket(*ids, "local-op", "demo", runtime.revision(plan), runtime.baseline(),
                                "test", "worker-1", "lease-1", "pool")
        with tempfile.TemporaryDirectory() as path:
            db = Path(path) / "ledger"
            ctrl = runtime.Control(db)
            ctrl.register(ticket)
            ctrl.publish(ticket, plan, demo(plan))
            ctrl.grant(ticket, enabled=True, expires=runtime.now_ms() + 60000)
            ctrl.limit(ticket, 1)
            replies = {p: handle(p, msg, runtime.Receiver(db, *ids)) for p, msg in samples().items()}
            first = json.loads(replies["openai"]["output"])
            self.assertEqual((first["state"], first["code"]), ("finished", 0))
            self.assertEqual(json.loads(replies["anthropic"]["content"]), first)
            self.assertEqual(replies["gemini"]["functionResponse"]["response"], first)
            with runtime.transaction(db) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM launches").fetchone()[0], 1)
            other = runtime.Receiver(db, *ids[:3], "another")
            reply = handle("anthropic", samples("status")["anthropic"], other)
            self.assertEqual(json.loads(reply["content"]), {"state": "not_found"})
