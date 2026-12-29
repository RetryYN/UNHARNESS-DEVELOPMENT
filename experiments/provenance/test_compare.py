"""Make the unregistered link sort first regardless of filesystem ordering."""
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from compare import check_links, check_pack, record


class Delivery(unittest.TestCase):
    def test_unregistered_neighbor_first(self):
        original = Path.glob

        def ordered(folder, pattern):
            return iter(sorted(original(folder, pattern), key=lambda p: p.name != "build.00000000.link"))

        with TemporaryDirectory() as folder, chdir(folder):
            key = record("substitution")
            self.assertEqual(check_pack(key), "wrong pack")
            from in_toto.models.metadata import Metadata
            from in_toto.verifylib import in_toto_verify
            in_toto_verify(Metadata.load("root.layout"), {key["keyid"]: key},
                           persist_inspection_links=False)
            with patch.object(Path, "glob", ordered):
                self.assertEqual(check_links(key), "changed delivery")

    def test_marker_is_not_a_delivery(self):
        with TemporaryDirectory() as folder, chdir(folder):
            key = record("neighbor")
            Path("passed").unlink()
            self.assertEqual(check_links(key), "pass")


if __name__ == "__main__":
    unittest.main()
