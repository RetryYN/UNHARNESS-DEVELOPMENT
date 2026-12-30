"""Synthetic input only. Never import, run or check out the project under inspection."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch as mock

from identity_plan import CONSTANTS, GENERATOR, IDENTITY, LOCK, PACKAGE, PRODUCT, PROJECT, SOURCE, plan

AT = chr(64)  # Keep package selectors distinct from addresses in the public text check.
OPENED = None


def record(event, args):
    if OPENED is not None and event in ("open", "os.listdir", "os.scandir"):
        OPENED.append(os.fspath(args[0]) if isinstance(args[0], (str, os.PathLike)) else args[0])


sys.addaudithook(record)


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

    def dependencies(self, spec=None, entry=None, path="node_modules/fake", name="fake"):
        package, lock = (json.loads((self.root / n).read_bytes()) for n in (PACKAGE, LOCK))
        if spec is not None:
            package["dependencies"] = lock["packages"][""]["dependencies"] = {name: spec}
        lock["packages"] = {"": lock["packages"][""], **({path: entry} if entry is not None else {})}
        self.save(PACKAGE, package)
        self.save(LOCK, lock)

    def held_unopened(self, reason, outside):
        """The preview may open its fixed inputs, but nothing in the referenced directory."""
        global OPENED
        before = {p: p.read_bytes() for p in outside.rglob("*") if p.is_file()}
        OPENED = []
        try:
            result = plan(self.root)
        finally:
            opened, OPENED = OPENED, None
        self.assertEqual((result["state"], result["blockers"]), ("hold", [reason]))
        self.assertEqual((result["files"], result["edits"]), ([], []))
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertTrue(any(str(p).endswith(PACKAGE) for p in opened))
        self.assertFalse([p for p in opened if "SECRET" in str(p) or "node_modules" in str(p)])
        self.assertEqual({p: p.read_bytes() for p in outside.rglob("*") if p.is_file()}, before)

    def outside(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        outside = Path(tmp.name).resolve() / "SECRET"
        outside.mkdir()
        (outside / PACKAGE).write_bytes(b'{"name":"fake"}')
        return outside

    def test_ordinary_dependencies_remain_previewable(self):
        for spec in ("1", "^1.2.3", "~1.2", ">=1 <2 || 3.x", "1.0.0 - 2.0.0", "*", "latest",
                     "npm:other" + AT + "^1", "npm:" + AT + "scope/other" + AT + "1.x", "owner/repo",
                     "owner/.github#v1", "github:owner/repo#semver:^1", "gitlab:group/sub/repo",
                     "git" + AT + "github.com:owner/repo.git", "git+ssh://git" + AT + "example.invalid/a/b.git#main",
                     "https://example.invalid/a/-/a-1.0.0.tgz", "git://example.invalid/a.git",
                     ">=1.0, <2", "1.0.0-rc.1+build", "=1.0.0", "v1", "next-14"):
            with self.subTest(spec=spec):
                self.dependencies(spec)
                self.assertEqual(plan(self.root)["state"], "preview")
        entry = {"version": "1.0.0", "resolved": "https://registry.example.invalid/fake/-/fake-1.0.0.tgz",
                 "integrity": "sha512-fixture", "dependencies": {"other": "^2"}, "peerDependencies": {"peer": "*"}}
        for path in ("node_modules/fake", "node_modules/" + AT + "scope/a/node_modules/b"):
            for row in (entry, {"version": "1.0.0", "inBundle": True}, {**entry, "link": False}):
                with self.subTest(path=path, row=row):
                    self.dependencies("1", row, path)
                    self.assertEqual(plan(self.root)["state"], "preview")
        for name in ("JSONStream", "a.b", "a_b", "x" * 214, AT + "types/node"):
            with self.subTest(name=name):
                self.dependencies("1", {"version": "1.0.0", "dependencies": {name: ""}}, "node_modules/" + name, name)
                self.assertEqual(plan(self.root)["state"], "preview")
        (self.root / "node_modules/fake").mkdir(parents=True)
        self.dependencies("1", entry)
        self.assertEqual(plan(self.root)["state"], "preview")

    BAD_NAMES = ("../SECRET", "..", "", ".a", "a.", "a ", " a", "a\n", "a\0", "a/b", "a//b", "a/../b", "a\uff41",
                 "x" * 215, "Node_Modules", AT + "s", AT + "s/", AT + "/a", AT + "s./a", AT + "s/a/b",
                 AT + "s/node_modules")

    def test_local_dependency_specs_are_held_unopened(self):
        outside = self.outside()
        for spec in ("file:../SECRET", "FILE:../SECRET", "file:" + outside.as_posix(), outside.as_uri(),
                     "link:../SECRET", "portal:../SECRET", "workspace:*", "workspace:../SECRET", "../SECRET",
                     "./vendor/SECRET", "file:vendor/SECRET", " ../SECRET", "..", "~/SECRET", "/SECRET",
                     "..\\SECRET", "Z:SECRET", "Z:/SECRET", "\\\\host\\SECRET", "a/b/SECRET", "a/..",
                     "SECRET.tgz", "vendor/SECRET.tar.gz", "git+file:///SECRET", "git+file://host/SECRET",
                     "file://host/SECRET", "npm:file:../SECRET",
                     "npm:other" + AT + "../SECRET", "https:/SECRET", "1\n../SECRET", str(outside),
                     " ", "1\t", "1\0", "https://example.invalid/a\0b", "SECRET.tgz.", "x" * 4097):
            with self.subTest(spec=spec):
                self.dependencies(spec)
                self.held_unopened("link-or-local-dependency:" + PACKAGE, outside)
        for name in self.BAD_NAMES:
            with self.subTest(name=name):
                self.dependencies("1", name=name)
                self.held_unopened("link-or-local-dependency:" + PACKAGE, outside)

    def test_lock_links_are_held_unopened(self):
        outside = self.outside()
        for row in ({"resolved": "../SECRET", "link": True}, {"link": True}, {"link": "true"},
                    {"resolved": "../SECRET"}, {"resolved": "file:../SECRET.tgz"}, {"resolved": "vendor/SECRET"},
                    {"resolved": outside.as_uri()}, {"resolved": ["../SECRET"]},
                    *({k: {"other": "file:../SECRET"}} for k in
                      ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")),
                    {"dependencies": {"other": None}}, {"dependencies": ["../SECRET"]}, {"resolved": None},
                    {"version": "file:../SECRET"}, {"version": "../SECRET"}, {"version": None},
                    {"dependencies": {"../SECRET": "1"}}, {"dependencies": {"other": " "}}):
            with self.subTest(row=row):
                self.dependencies("1", {"version": "1.0.0", **row})
                self.held_unopened("link-or-local-dependency:" + LOCK, outside)
        for path in ("node_modules/../../SECRET", "node_modules/..\\..\\SECRET", "node_modules/Z:/SECRET",
                     "node_modules/a/SECRET", "node_modules/a/node_modules", "node_modules/a/node_modules/",
                     "node_modules/node_modules/a", *("node_modules/" + name for name in self.BAD_NAMES)):
            with self.subTest(path=path):
                self.dependencies("1", {"version": "1.0.0"}, path)
                self.held_unopened("link-or-local-dependency:" + LOCK, outside)

    def test_nesting_is_bounded_and_stops_at_a_missing_parent(self):
        def visited():
            seen, original = [], os.lstat

            def lstat(path, **options):
                if "node_modules" in str(path):
                    seen.append(Path(path).relative_to(self.root).as_posix())
                return original(path, **options)

            with mock("os.lstat", lstat):
                return plan(self.root), seen

        for depth, state in ((32, "preview"), (33, "hold")):
            with self.subTest(depth=depth):
                self.dependencies("1", {"version": "1.0.0"}, "/".join(["node_modules/a"] * depth))
                self.assertEqual(plan(self.root)["state"], state)
        self.dependencies("1", {"version": "1.0.0"}, "/".join(["node_modules/" + "x" * 200] * 20))
        self.assertEqual(plan(self.root)["state"], "hold")  # Allowed names and depth, but too long in total.
        self.dependencies("1", {"version": "1.0.0"}, "/".join(["node_modules/a"] * 32))
        result, seen = visited()
        self.assertEqual((result["state"], seen), ("preview", ["node_modules"]))
        (self.root / "node_modules/a").mkdir(parents=True)
        result, seen = visited()
        self.assertEqual(result["state"], "preview")
        self.assertCountEqual(seen, ["node_modules", "node_modules/a", "node_modules/fake", "node_modules/a/node_modules"])

    def test_unverifiable_install_path_is_held(self):
        reason, original = "link-or-local-dependency:node_modules", os.lstat

        def denied(path, **options):
            if "node_modules" in str(path):
                raise PermissionError("SECRET")
            return original(path, **options)

        with mock("os.lstat", denied):
            self.assertEqual(plan(self.root)["blockers"], [reason])
        (self.root / "node_modules").write_bytes(b"not a directory")
        self.assertEqual(plan(self.root)["blockers"], [reason])

    def test_link_beyond_the_windows_path_limit_is_held(self):
        key = "node_modules/" + "x" * 200 + "/node_modules/" + "y" * 200
        self.dependencies("1", {"version": "1.0.0"}, key)
        prefix = "\\\\?\\" if os.name == "nt" else ""
        path = Path(prefix + str(self.root / key))
        with self.link(path, self.outside()):
            self.held_unopened("link-or-local-dependency:node_modules", self.outside())
        # Without the link, Windows cannot distinguish a missing path from one that is too long.
        self.assertEqual(plan(self.root)["state"], "hold" if os.name == "nt" else "preview")

    @contextmanager
    def link(self, path, target):
        path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":  # A junction needs no symlink privilege.
            import _winapi
            _winapi.CreateJunction(str(target), str(path))
        else:
            path.symlink_to(target, target_is_directory=True)
        try:
            yield
        finally:  # Remove the link itself, so that a failed case cannot redirect the next one.
            (os.rmdir if os.name == "nt" else os.unlink)(path)

    def test_installed_links_are_held_unopened(self):
        outside = self.outside()
        (outside / "fake").mkdir()
        for path, key in (("node_modules", None), ("node_modules/fake", None),
                          ("node_modules/a/node_modules/b", "node_modules/a/node_modules/b"),
                          ("node_modules/" + AT + "scope", "node_modules/" + AT + "scope/a")):
            with self.subTest(path=path):
                self.dependencies("1", {"version": "1.0.0"} if key else None, key)
                with self.link(self.root / path, outside):
                    self.held_unopened("link-or-local-dependency:node_modules", outside)
                self.assertEqual(plan(self.root)["state"], "preview")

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
