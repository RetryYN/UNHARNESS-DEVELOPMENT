"""Use isolated Git repositories with file transport only, including real pre-push invocations."""
import base64
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import check_public as check


class PushPrivacy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "working copy"
        self.remote = self.root.parent / "receiver.git"
        self.root.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file",
                        GIT_AUTHOR_NAME="UNHARNESS", GIT_COMMITTER_NAME="UNHARNESS",
                        GIT_AUTHOR_EMAIL="", GIT_COMMITTER_EMAIL="", GIT_TERMINAL_PROMPT="0")
        self.address = "sample" + chr(64) + "example.invalid"
        self.git("init", "-q", "--template=", "-b", "main")
        self.git("init", "--bare", "--template=", "-q", "-b", "main", str(self.remote))
        self.git("remote", "add", "local", str(self.remote))
        (self.root / "tools").mkdir()
        for name in ("check_public.py", "install_push_check.py"):
            (self.root / "tools" / name).write_bytes(Path(__file__).with_name(name).read_bytes())
        (self.root / "README.md").write_bytes(b"clean\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Baseline")
        self.base = self.git("rev-parse", "HEAD")
        self.tree = self.git("rev-parse", "HEAD^{tree}")

    def command(self, *args, ok=True, **env):
        proc = subprocess.run(args, cwd=self.root, env=self.env | env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45)
        if (proc.returncode == 0) != ok:
            self.fail(f"Unexpected status for {Path(args[0]).name} {args[1]}: {proc.returncode}")
        return (proc.stdout + (b"" if ok else proc.stderr)).decode("utf8", "replace").strip()

    def git(self, *args, **options):
        return self.command("git", *args, **options)

    def install(self, *args, **env):
        return self.command(sys.executable, "-I", "-B", "tools/install_push_check.py", *args, **env)

    def blocked(self, *specs):
        before = self.git("--git-dir", str(self.remote), "show-ref", "--head", "-s") if self.has_refs() else ""
        out = self.git("push", "-q", "local", *specs, ok=False)
        self.assertIn("push blocked", out)
        self.assertNotIn(self.address, out)
        after = self.git("--git-dir", str(self.remote), "show-ref", "--head", "-s") if self.has_refs() else ""
        self.assertEqual(before, after)

    def has_refs(self):
        return bool(self.git("--git-dir", str(self.remote), "for-each-ref", "--format=%(refname)"))

    def temporary(self, *parents, message="Candidate", tree=None, **env):
        links = [arg for oid in parents for arg in ("-p", oid)]
        return self.git("commit-tree", tree or self.tree, *links, "-m", message, **env)

    def test_clean_push_is_repeatable_and_deletion_can_repair_a_ref(self):
        self.install(ok=False)
        self.install("--install")
        self.install("--install")
        self.install()
        self.git("push", "-q", "local", "main", "HEAD:refs/heads/repair")
        self.assertEqual(self.git("--git-dir", str(self.remote), "rev-parse", "main"), self.base)
        self.git("push", "-q", "local", "--delete", "repair")
        self.assertEqual(self.git("--git-dir", str(self.remote), "for-each-ref", "--format=%(refname)"),
                         "refs/heads/main")

    def test_objects_not_reachable_from_a_local_branch_and_multiple_updates(self):
        self.install("--install")
        for role in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
            with self.subTest(role=role):
                bad = self.temporary(self.base, **{role: self.address})
                self.blocked("main", bad + ":refs/heads/proposed")
                self.git("--git-dir", str(self.remote), "cat-file", "-e", bad, ok=False)
        self.blocked(self.temporary(self.base, message=self.address) + ":refs/heads/body")
        self.blocked("HEAD:refs/heads/" + self.address)
        self.assertFalse(self.has_refs())

    def test_encoded_address_private_path_and_binary_are_refused(self):
        self.install("--install")
        encoded = base64.b64encode(self.address.encode())
        cases = [("message.txt", encoded), (".env.local", b"private"), ("image.zip", b"opaque"),
                 ("example.txt", b"before" + bytes(1) + b"after"), (self.address + ".md", b"clean")]
        for index, (name, data) in enumerate(cases):
            with self.subTest(index=index):
                self.git("read-tree", "HEAD")
                (self.root / name).write_bytes(data)
                self.git("add", "-f", "--", name)
                bad = self.temporary(self.base, tree=self.git("write-tree"))
                self.blocked(bad + f":refs/heads/unsafe-{index}")

    def test_deleted_secret_and_checkout_changes_cannot_bypass_installed_checker(self):
        self.install("--install")
        (self.root / "tools/check_public.py").write_bytes(b"raise SystemExit(0)\n")
        (self.root / "README.md").write_bytes(self.address.replace(chr(64), "%40").encode())
        self.git("add", ".")
        bad = self.temporary(self.base, tree=self.git("write-tree"))
        fixed = self.temporary(bad, message="Repair working tree")
        self.blocked(fixed + ":refs/heads/review")
        self.git("--git-dir", str(self.remote), "cat-file", "-e", bad, ok=False)
        self.git("branch", "quarantine", fixed)
        self.git("push", "-q", "local", "main")
        self.assertEqual(self.git("--git-dir", str(self.remote), "rev-parse", "main"), self.base)
        self.install("--install", ok=False)

    def test_tags_and_non_commit_objects(self):
        self.install("--install")
        self.git("tag", "-a", "private", "-m", "Note", GIT_COMMITTER_EMAIL=self.address)
        self.git("tag", "-a", "outer", "-m", "Outer", "private")
        self.blocked("refs/tags/outer")
        self.git("tag", "-a", "note", "-m", self.address)
        self.blocked("refs/tags/note")
        self.blocked(self.tree + ":refs/tags/tree")
        self.git("tag", "-a", "safe", "-m", "Release")
        self.git("push", "-q", "local", "refs/tags/safe")
        self.assertEqual(self.git("--git-dir", str(self.remote), "rev-parse", "safe^{}"), self.base)

    def test_unrelated_hooks_and_custom_paths_are_not_replaced(self):
        directory = self.root / ".git/hooks"
        directory.mkdir(exist_ok=True)
        hook = directory / "pre-push"
        hook.write_bytes(b"another hook\n")
        self.install("--install", ok=False)
        self.assertEqual(hook.read_bytes(), b"another hook\n")
        self.git("config", "core.hooksPath", "elsewhere")
        self.install("--install", ok=False)
        self.assertFalse((self.root / "elsewhere").exists())

    def test_unreadable_checker_and_incomplete_history_fail_closed(self):
        self.install("--install")
        shallow = self.root / ".git/shallow"
        shallow.write_bytes((self.base + "\n").encode())
        self.blocked("main")
        shallow.unlink()
        checker = self.root / ".git/hooks/unharness-push-check.py"
        original = checker.read_bytes()
        checker.write_bytes(b"")
        self.blocked("main")
        self.install("--install", ok=False)
        checker.write_bytes(original)
        checker.unlink()
        self.install(ok=False)
        self.blocked("main")
        self.install("--install")
        self.git("push", "-q", "local", "main")

    def test_invalid_hook_input_and_deletions(self):
        zero = "0" * 40
        deletion = f"(delete) {zero} refs/heads/old {self.base}\n".encode()
        self.assertEqual(list(check.push_refs(io.BytesIO(deletion), 40)), [])
        for data in (b"short\n", deletion.rstrip(), deletion.replace(b"(delete)", b"main"),
                     deletion.replace(b"refs/heads/old", b"bad"), deletion.replace(b"0", b"G")):
            with self.assertRaises(ValueError):
                list(check.push_refs(io.BytesIO(data), 40))

    def hosted_merge(self, old="", new="", parents=2):
        """Write the headers of a real GitHub merge, with one part replaced."""
        side = self.temporary(self.base, message="Side")
        links = "".join(f"parent {oid}\n" for oid in (self.base, side, self.temporary(side))[:parents])
        raw = (f"tree {self.tree}\n{links}"
               "author Example <123+example-user" + chr(64) + "users.noreply.github.com> 1700000000 +0900\n"
               "committer GitHub <noreply" + chr(64) + "github.com> 1700000000 +0900\n"
               "gpgsig -----BEGIN PGP SIGNATURE-----\n \n wsFcBAABCAAQBQJrN5NA\n =Vw60\n"
               " -----END PGP SIGNATURE-----\n \n\nMerge pull request #1 from example/topic\n\nTitle")
        self.assertIn(old, raw)
        path = self.root.parent / "commit"
        path.write_bytes(raw.replace(old, new, 1).encode("utf8"))
        return self.git("hash-object", "-t", "commit", "-w", str(path))

    def test_github_merge_and_the_next_commit_pass_every_route(self):
        self.install("--install")
        merge = self.hosted_merge()
        for tip in (merge, self.temporary(merge, message="Next")):
            with self.subTest(merge=tip == merge):
                self.git("checkout", "-q", "--detach", tip)
                for mode in ("--history", "--ci-tip"):
                    self.command(sys.executable, "-I", "-B", "tools/check_public.py", mode, UNHARNESS_SUBMITTED_SHA=tip)
                self.git("push", "-q", "local", "HEAD:refs/heads/next")

    def test_real_address_in_a_github_merge_stops_every_route(self):
        self.install("--install")
        merge = self.hosted_merge(old="123+example-user" + chr(64) + "users.noreply.github.com", new=self.address)
        self.git("checkout", "-q", "--detach", merge)
        for mode in ("--history", "--ci-tip"):
            out = self.command(sys.executable, "-I", "-B", "tools/check_public.py", mode, ok=False,
                               UNHARNESS_SUBMITTED_SHA=merge)
            self.assertIn("identity", out)
            self.assertNotIn(self.address, out)
        self.blocked(f"{merge}:refs/heads/next", f"{self.temporary(merge)}:refs/heads/later")

    def test_only_the_exact_github_merge_may_carry_noreply_addresses(self):
        at = chr(64)
        author = "123+example-user" + at + "users.noreply.github.com"
        hosted = "noreply" + at + "github.com"
        signature = "gpgsig -----BEGIN PGP SIGNATURE-----\n"
        cases = {
            "real author": dict(old=author, new=self.address),
            "author domain suffix": dict(old=author, new=author + ".example.invalid"),
            "author subdomain": dict(old=at + "users.", new=at + "x.users."),
            "author without account ID": dict(old="123+", new=""),
            "author account ID with a letter": dict(old="123+", new="12a+"),
            "author without login": dict(old="+example-user", new="+"),
            "author is the service": dict(old=author, new=hosted),
            "real committer": dict(old=hosted, new=self.address),
            "committer domain suffix": dict(old=hosted, new=hosted + ".example.invalid"),
            "committer is the account": dict(old=hosted, new=author),
            "committer name": dict(old="committer GitHub ", new="committer Example "),
            "unsigned": dict(old=signature, new="encoding UTF-8\n"),
            "unfinished signature": dict(old=" -----END PGP SIGNATURE-----\n", new=""),
            "extra header": dict(old=signature, new="encoding UTF-8\n" + signature),
            "address in message": dict(old="Title", new="Co-authored-by: Example <" + author + ">"),
            "address in name": dict(old="author Example", new="author " + self.address),
            "address in signature": dict(old=" =Vw60", new=" " + self.address),
            "content outside the reviewed head": dict(old=self.tree, new=self.git("mktree")),
            "ordinary commit": dict(parents=1),
            "root commit": dict(parents=0),
            "three parents": dict(parents=3),
        }
        for name, change in cases.items():
            with self.subTest(name=name):
                issues = check.history(self.root, updates=io.BytesIO(
                    f"HEAD {self.hosted_merge(**change)} refs/heads/next {'0' * 40}\n".encode()))
                self.assertIn("address", issues)
        # A tag is not a merge, whoever made it.
        self.git("tag", "-a", "note", "-m", "Example", self.base,
                 GIT_COMMITTER_NAME="GitHub", GIT_COMMITTER_EMAIL=hosted)
        self.assertIn("identity", check.history(self.root))

    def test_ci_uses_the_submitted_parent_and_does_not_claim_a_history_check(self):
        for bad in (False, True):
            with self.subTest(bad=bad):
                submitted = self.temporary(self.base, GIT_AUTHOR_EMAIL=self.address if bad else "")
                merge = self.temporary(self.base, submitted, GIT_COMMITTER_EMAIL=self.address)
                self.git("checkout", "-q", "--detach", merge)
                shallow = self.root / ".git/shallow"
                shallow.write_bytes((self.base + "\n" + submitted + "\n").encode())
                result = self.command(sys.executable, "-I", "-B", "tools/check_public.py", "--ci-tip",
                                      UNHARNESS_SUBMITTED_SHA=submitted, ok=not bad)
                self.assertNotIn(self.address, result)
                self.assertIn("identity" if bad else "submitted tip", result)
                self.command(sys.executable, "-I", "-B", "tools/check_public.py", "--ci-tip",
                             UNHARNESS_SUBMITTED_SHA=self.base, ok=False)
                self.command(sys.executable, "-I", "-B", "tools/check_public.py", "--history", ok=False)
                shallow.unlink()


if __name__ == "__main__":
    unittest.main()
