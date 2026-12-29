"""Optional AT-20/37 request shape checks. Read local bytes only, never start a server."""
import hashlib
import json
import os
import unittest
from pathlib import Path

from jsonschema import Draft4Validator

SOURCE = os.environ.get("STRIPE_MOCK_SPEC")
# Embedded stable spec in stripe-mock v0.208.0, Linux amd64. Excludes trailing newline.
SHA256 = "7cff4cc46d0654101a36a3302f7544640f5f73e4f3cad6f264f0e23c19fa1776"


@unittest.skipUnless(SOURCE, "set STRIPE_MOCK_SPEC to a local binary or matching spec3.json")
class RequestShapes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = Path(SOURCE).read_bytes()
        start = data.index(b'{\n  "components": {')
        spec = data[start:data.index(b'\n}', start) + 2]
        if hashlib.sha256(spec).hexdigest() != SHA256:
            raise ValueError("unexpected stable OpenAPI fixture")
        cls.paths = json.loads(spec)["paths"]

    def validator(self, path, method):
        body = self.paths[path][method]["requestBody"]["content"]
        # Only exercise common JSON Schema keywords on decoded values. No wire coercion.
        return Draft4Validator(body["application/x-www-form-urlencoded"]["schema"])

    def test_cancel_shape(self):
        cancel = self.validator("/v1/subscriptions/{subscription_exposed_id}", "delete")
        self.assertTrue(cancel.is_valid({"invoice_now": False}))
        self.assertFalse(cancel.is_valid({"invoice_now": ["invalid"]}))
        self.assertFalse(cancel.is_valid({"unknown": True}))
        # Valid with no knowledge of who is authorized to stop which subscription.
        self.assertTrue(cancel.is_valid({}))

    def test_payment_shape(self):
        payment = self.validator("/v1/payment_intents", "post")
        payload = {"amount": 100, "currency": "jpy"}
        self.assertTrue(payment.is_valid(payload))
        self.assertFalse(payment.is_valid({"amount": 100}))
        self.assertFalse(payment.is_valid(dict(payload, amount="wrong")))
        self.assertFalse(payment.is_valid(dict(payload, unknown=True)))
        # A synthetic 100-yen consent cap and our data minimization are not API syntax.
        self.assertTrue(payment.is_valid(dict(payload, amount=101)))
        self.assertTrue(payment.is_valid(dict(payload, metadata={"message": "fixture"})))


if __name__ == "__main__":
    unittest.main(verbosity=2)
