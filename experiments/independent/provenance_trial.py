"""Offline comparison of six provenance cases. Trusted observations, no publication or approval."""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from check_registry import Batch, ROOT, compare

sys.path.insert(0, str(ROOT / "tools"))
from credit_check import files, linked
from snapshot import git_options
sys.path.pop(0)


def inventory(root):
    """Re-read the isolated, quiescent unpacked tree. Keep relative names and exact bytes."""
    if any(linked(path) for path in (root, *root.parents)):
        raise ValueError("linked root")
    return tuple(sorted((name, sha256(path.read_bytes()).hexdigest()) for name, path in files(root).items()))


@dataclass(frozen=True)
class Pack:
    repository: str
    branch: str
    head: str
    files: tuple
    run: str
    required: tuple
    attempts: tuple  # Effective attempt per OS from the scheduler, independent of success reports.

    @property
    def tree(self):
        # Keep valid earlier OS reports on a partial retry, never across a changed check list.
        inputs = (self.repository, self.branch, self.head, self.files, self.required)
        return sha256(json.dumps(inputs).encode()).hexdigest()

    def matches(self, other):
        # A boolean from a malformed receipt otherwise compares equal to attempt number 1.
        return self == other and all(type(n) is int and n > 0 for _, n in other.attempts)


def preflight(selected, observe):
    """The host re-reads the target, current verified approval and runner events at point of use."""
    try:
        fresh = observe()
    except (OSError, ValueError, subprocess.CalledProcessError):
        return "unknown"
    if not fresh:
        return "unknown"
    current, approved, events = fresh
    if (not current or events is None or not current.files or
            not all((current.repository, current.branch, current.head, current.run))):
        return "unknown"
    if not current.matches(selected):
        return "changed"
    if not current.matches(approved):
        return "unapproved"
    choices = dict(current.attempts)
    if (not current.required or len(set(current.required)) != len(current.required)
            or set(choices) != set(current.required) or len(choices) != len(current.attempts)):
        return "selection_gap"
    results = []
    for name in current.required:
        attempt = choices[name]
        if type(attempt) is not int or attempt <= 0:
            return "unconfirmed_attempt"
        wanted = Batch(current.tree, str(attempt), current.run, name, "full")
        rows = []
        for batch, key, mark in events:
            if batch.suite != current.run or batch.runtime != name:
                continue
            number = batch.attempt
            if (not isinstance(number, str) or not number.isascii() or not number.isdecimal()
                    or number.startswith("0") or len(number) > len(wanted.attempt) or int(number) > attempt):
                return "unconfirmed_attempt"
            if batch.attempt == wanted.attempt:
                rows.append((batch, key, mark))
        selection = [slot for slot, _ in current.attempts if slot == name]
        results.append(compare(wanted, [name], selection, rows))
    if "defect" in results:
        return "defect"
    return next((status for status in results if status != "observed"), "observed")


def readiness(required, read):
    """Resolve each upstream source and its current approved version again before starting."""
    status = "ready"
    for source, expected in required.items():
        try:
            pair = read(source)
        except OSError:
            pair = None
        if pair is None:
            status = "unknown"
        elif not expected or pair != (expected, expected):
            return "blocked"
    return status


def audit_due(project, scopes, current, claims, issued):
    """Only plan rechecks. The host supplies current verified receipts for each audited scope."""
    due = set()
    for name, paths in scopes.items():
        inputs = {path: current.get(path) for path in paths}
        claim = claims.get(name)
        if (not inputs or not all(inputs.values()) or not isinstance(claim, tuple)
                or len(claim) != 2 or not all(claim)
                or issued.get((project, name)) != (*claim, inputs)):
            due.add(name)
    return due


# The host opens the copy. No historical path or pointer can select the write destination.
SCHEMA = """
CREATE TABLE record(id TEXT PRIMARY KEY, generation INTEGER, temporary INTEGER, format INTEGER, body BLOB);
CREATE TABLE backup(id TEXT, generation INTEGER, format INTEGER, body BLOB, PRIMARY KEY(id, generation));
CREATE TABLE reference(id TEXT, status TEXT);
CREATE TABLE retired(id TEXT PRIMARY KEY);
CREATE TABLE lookup(id TEXT PRIMARY KEY);
CREATE VIEW eligible AS SELECT id FROM record EXCEPT SELECT id FROM retired;
"""


def rollback(db, manifest):
    """The old reader only accepts UTF-8. Verify every committed value before changing any."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        records = db.execute("SELECT id,generation,temporary,format,body FROM record").fetchall()
        if not records or {row[0] for row in records} != manifest.keys():
            return False
        changes = []
        for key, generation, temporary, version, body in records:
            if not isinstance(body, bytes) or version not in (1, 2):
                return False
            try:
                expected = body.decode("utf-8" if version == 1 else "utf-16-le").encode("utf-8")
            except UnicodeError:
                return False
            if manifest[key] != (generation, temporary, sha256(expected).hexdigest()):
                return False
            if version == 2:
                previous = db.execute("SELECT format,body FROM backup WHERE id=? AND generation=?",
                                      (key, generation)).fetchone()
                if previous != (1, expected):
                    return False
                changes.append((*previous, key))
        db.executemany("UPDATE record SET format=?,body=? WHERE id=?", changes)
        return True


def retire(db):
    """Commit retirement before refreshing lookup. IDs in this fixture are never reused."""
    with db:
        return db.execute("""INSERT OR IGNORE INTO retired
            SELECT id FROM record AS r WHERE temporary=1
            AND EXISTS (SELECT 1 FROM reference WHERE id=r.id)
            AND NOT EXISTS (SELECT 1 FROM reference WHERE id=r.id AND status IS NOT 'done')""").rowcount


def visible(db):
    return {row[0] for row in db.execute("SELECT id FROM lookup INTERSECT SELECT id FROM eligible")}


def rebuild(db):
    db.execute("DELETE FROM lookup")
    db.execute("INSERT INTO lookup SELECT id FROM eligible")


def local_probe():
    """Compare two committed blobs with a temporary staging tree. There is no verified approval."""
    git, options = git_options(ROOT)

    def read(*args):
        return subprocess.check_output([*git, *args], **options)

    def tip():
        branch = read("symbolic-ref", "--short", "HEAD").decode().strip()
        head = read("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
        return branch, head

    branch, head = tip()
    with TemporaryDirectory() as tmp:
        staged = Path(tmp)
        (staged / "unharness").mkdir()
        expected = []
        for name in ("unharness/admission.ts", "unharness/review.ts"):
            body = read("cat-file", "blob", f"{head}:{name}")
            expected.append((name, sha256(body).hexdigest()))
            (staged / name).write_bytes(body)
        pinned = Pack("local", branch, head, tuple(expected), "offline", (), ())

        def observe():
            current, revision = tip()
            return replace(pinned, branch=current, head=revision, files=inventory(staged)), None, ()

        before = preflight(pinned, observe)
        with (staged / "unharness/review.ts").open("ab") as stream:
            stream.write(b"\n")
        after = preflight(pinned, observe)
        return dict(branch=branch, head=head, files=len(expected), tree=pinned.tree, before=before, after=after)


if __name__ == "__main__":
    result = local_probe()
    print(json.dumps(result))
    raise SystemExit(int((result["before"], result["after"]) != ("unapproved", "changed")))
