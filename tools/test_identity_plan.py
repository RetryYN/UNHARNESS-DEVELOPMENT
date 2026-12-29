"""Synthetic input only. Never import, run or check out the project under inspection."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from identity_plan import CONSTANTS, GENERATOR, IDENTITY, LOCK, PACKAGE, PRODUCT, PROJECT, SOURCE, plan


class ManifestPreview(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        project = {"schema_version": "demo-agent.project/v1", "repository_identity": SOURCE}
        product = {"schema_version": "demo-agent.product/v1", "product_name": "DEMO-AGENT Agent Harness",
                   "home": SOURCE, "members": [SOURCE], "contracts": {}, "pins": {}}
        base = {"name": "demo-agent", "version": "1.0.0", "license": "Apache-2.0",
                "engines": {"node": "24"}, "dependencies": {"fake": "1"}, "devDependencies": {"fake": "1"}}
        profile = {"artifactProfile": "source", "nodeToolchain": {
            "phase": "node_production", "nodeAuthority": "sealed", "executableReceipt": "required"}}
        package = {**base, "bin": {"demo-agent": "./src/cli.ts"}, "type": "module", "private": True,
                   "description": "DEMO-AGENT Agent Harness - fixture", "packageManager": "npm@11",
                   "repository": {"type": "git", "url": "git+https://github.com/" + SOURCE + ".git"},
                   "demoAgent": profile, "scripts": {"test": "fake"}}
        lock = {"name": "demo-agent", "version": "1.0.0", "lockfileVersion": 3, "requires": True,
                "packages": {"": {**base, "bin": {"demo-agent": "src/cli.ts"}}}}
        for name, doc in [(PROJECT, project), (PRODUCT, product), (PACKAGE, package), (LOCK, lock)]:
            self.save(name, doc)
        for name, marker in [(CONSTANTS, "DEFAULT_PACK_REPO " + SOURCE + "-Pack"),
                             (GENERATOR, "demoAgent PACK_REPOSITORY_URL " + SOURCE + "-Pack.git"),
                             ("src/cli.ts", "fixture"), (IDENTITY, PROJECT)]:
            dest = self.root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(marker.encode())

    def save(self, name, obj):
        (self.root / name).write_bytes((json.dumps(obj, indent=2) + "\n").encode())

    def test_preview_deterministic_and_read_only(self):
        def contents():
            return {f: f.read_bytes() for f in self.root.rglob("*") if f.is_file()}
        before = contents()
        result = plan(self.root)
        self.assertEqual(result, plan(self.root))
        self.assertEqual(result["state"], "preview")
        self.assertEqual(result["counts"], {"files": 4, "edits": 16, "renames": 2})
        self.assertEqual(contents(), before)
        self.assertFalse(result["applied"])
        self.assertIsNone(result["pack_target"])
        self.assertFalse(result["generated_package"]["implicit_origin_allowed"])
        self.assertNotIn("fixture", json.dumps(result))
        self.assertNotIn(str(self.root), json.dumps(result))
        proposed = {"schema_version": "unharness.project/v1", "repository_identity": "example-owner/UNHARNESS"}
        canonical = (json.dumps(proposed, indent=2) + "\n").encode()
        entry = next(f for f in result["files"] if f["path"] == PROJECT)
        self.assertEqual(entry["proposed_sha256"], hashlib.sha256(canonical).hexdigest())
        self.assertEqual(entry["proposed_path"], "unharness.project.json")
        self.assertIn("/packages//bin/unharness", [e.get("pointer") for e in result["edits"]])

    def test_identity_plan_matches_four_independent_manifests(self):
        result = plan(self.root)
        self.assertEqual((result["target"], result["slug"]), ("example-owner/UNHARNESS", "unharness"))
        self.assertEqual(result["settings"], {
            "directory": ".unharness", "environment_prefix": "UNHARNESS_",
            "project": "unharness.project.json", "product": "unharness.product.json",
            "profile_key": "unharness",
        })
        self.assertEqual(result["generated_package"], {
            "name": "unharness", "bin": "unharness", "profile_pointer": "/unharness/artifactProfile",
            "profile": "pack", "repository_policy": "omit-until-configured", "implicit_origin_allowed": False,
        })
        # Build expected bytes from known fixture values, not the production constants or edits.
        expected = {
            "unharness.project.json": {
                "schema_version": "unharness.project/v1", "repository_identity": "example-owner/UNHARNESS"},
            "unharness.product.json": {
                "schema_version": "unharness.product/v1", "product_name": "UNHARNESS",
                "home": "example-owner/UNHARNESS", "members": ["example-owner/UNHARNESS"], "contracts": {}, "pins": {}},
            "package.json": json.loads((self.root / "package.json").read_bytes()),
            "package-lock.json": json.loads((self.root / "package-lock.json").read_bytes()),
        }
        package = expected["package.json"]
        package.update(name="unharness", description="UNHARNESS", bin={"unharness": "./src/cli.ts"})
        package["repository"]["url"] = "git+https://github.com/example-owner/UNHARNESS.git"
        package["unharness"] = package.pop("demoAgent")
        lock = expected["package-lock.json"]
        lock["name"] = "unharness"
        lock["packages"][""].update(name="unharness", bin={"unharness": "src/cli.ts"})
        hashes = {name: hashlib.sha256((json.dumps(data, indent=2) + "\n").encode()).hexdigest()
                  for name, data in expected.items()}
        self.assertEqual({f["proposed_path"]: f["proposed_sha256"] for f in result["files"]}, hashes)
        # Independently replay the JSON edits so a bad pointer cannot hide behind a correct hash.
        replay = {f["path"]: json.loads((self.root / f["path"]).read_bytes()) for f in result["files"]}
        for step in result["edits"]:
            if step["op"] == "rename":
                replay[step["to"]] = replay.pop(step["path"])
                continue
            *route, key = step["pointer"].strip("/").split("/")
            dest = replay[step["path"]]
            for component in route:
                dest = dest[component]
            if step["op"] == "move":
                old_route, old = step["from"].rsplit("/", 1)
                self.assertEqual(old_route, step["pointer"].rsplit("/", 1)[0])
                dest[key] = dest.pop(old)
            else:
                self.assertEqual(step["op"], "replace")
                dest[int(key) if isinstance(dest, list) else key] = step["value"]
        self.assertEqual(replay, expected)
        self.assertNotIn("demoapp-harness", json.dumps(result).lower())
        self.assertNotIn("demoappharness", json.dumps(result).lower())

    def held(self):
        result = plan(self.root)
        self.assertEqual(result["state"], "hold")
        self.assertTrue(result["blockers"])
        self.assertEqual(result["edits"], [])
        self.assertEqual(result["files"], [])
        self.assertNotIn("SECRET", json.dumps(result))

    def test_manifest_drift(self):
        for name, patch in [
            (PRODUCT, {"contracts": {"other": "SECRET"}}), (PRODUCT, {"members": [SOURCE, "other"]}),
            (PROJECT, {"repository_identity": "other/repo"}), (PROJECT, {"new_field": "SECRET"}),
            (PACKAGE, {"demoAgent": None}), (PACKAGE, {"demoappHarness": "SECRET"}),
            (PACKAGE, {"unharness": "SECRET"}),
            (PACKAGE, {"scripts": {"test": "demoapp-harness SECRET"}}),
            (PACKAGE, {"scripts": {"test": "use demoappHarness SECRET"}}),
            (PACKAGE, {"scripts": {"test": "DEMOAPP_HARNESS_HOME=SECRET"}}),
            (PACKAGE, {"private": False}), (PACKAGE, {"bin": {"demo-agent": "./other/path"}}),
            (PACKAGE, {"scripts": {"test": "demo-agent SECRET"}}), (LOCK, {"version": "9.0.0"}),
            (LOCK, {"packages": {}}),
        ]:
            with self.subTest(name=name, patch=patch):
                path = self.root / name
                original = path.read_bytes()
                self.save(name, {**json.loads(original), **patch})
                self.held()
                path.write_bytes(original)

    def test_noncanonical_or_duplicate(self):
        file = self.root / PROJECT
        file.write_bytes(file.read_bytes().rstrip())
        self.held()
        file.write_bytes(b'{"repository_identity":"SECRET","repository_identity":"x"}')
        self.held()

    def test_collision_or_relocated_generator(self):
        for name in ("Demoapp-Harness.Product.json", "UNHARNESS.Product.json", "unharness.project.json",
                     ".UnHarness", ".demoapp-harness"):
            with self.subTest(name=name):
                dest = self.root / name
                dest.touch()
                self.held()
                dest.unlink()
        (self.root / GENERATOR).rename(self.root / "elsewhere.ts")
        self.held()

    def test_link(self):
        file = self.root / "src/cli.ts"
        file.unlink()
        try:
            file.symlink_to(self.root / PROJECT)
        except OSError:
            self.skipTest("Cannot create a symlink here")
        self.held()


if __name__ == "__main__":
    unittest.main()
