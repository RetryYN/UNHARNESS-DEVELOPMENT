"""Compare scoped rechecks against full execution on temporary, isolated inputs."""
from dataclasses import dataclass
from hashlib import file_digest, sha256
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

if __package__:
    from .test_build_inputs import context, evaluate, evidence, reconcile
else:
    from test_build_inputs import context, evaluate, evidence, reconcile


PROJECTS = ("site", "cli", "docs")
MODES = ("full", "git", "scoped")


@dataclass(frozen=True)
class Tick:
    project: Path
    product_id: str
    revision: str
    cursor: tuple[int, int]
    tracked: bool = False
    notice: bool = False
    environment: str = "pass"
    fresh: bool = False

    def identity(self):
        if not all(isinstance(part, str) and part.strip() for part in (self.product_id, self.revision)):
            raise ValueError("fixture requires product ID and target revision")
        # Single local host. Fixture roots are stable while one tick is evaluated.
        return self.product_id, str(self.project.resolve()), self.revision

    def scan(self):
        return context(self.project / "source", self.project / "settings")


@dataclass(frozen=True)
class Receipt:
    inputs: tuple
    environment: str
    outcome: str
    digest: str


def check(tick, payload_digest):
    """Independent of the selector. The mandatory dynamic directory may disappear."""
    source, settings = tick.project / "source", tick.project / "settings"
    try:
        list((settings / "rules").iterdir())  # glob alone could mistake missing for empty
        verdict = evaluate(source, settings)
        if payload_digest:
            with (source / "asset").open("rb") as stream:
                if file_digest(stream, "sha256").digest() != payload_digest:
                    return "reject"
        return "reject" if tick.environment == "deny" else verdict
    except OSError:
        return "unknown"


def artifact(root, mode, identity):
    token = sha256(json.dumps(identity).encode("ascii")).hexdigest()
    return root / (mode + "-" + token)


class Strategy:
    def __init__(self, mode, root, payload_digest, *, trusted_cursor=False):
        if mode not in MODES:
            raise ValueError(mode)
        self.trusted_cursor = trusted_cursor
        self.mode, self.root, self.payload_digest = mode, root, payload_digest
        self.cache, self.cursors = {}, {}

    def decide(self, tick):
        key = tick.identity()
        prior = self.cursors.get(key)
        self.cursors[key] = tick.cursor
        saved = self.cache.get(key)
        blob = artifact(self.root, self.mode, key)
        inputs = ()
        if self.mode == "scoped":
            if saved:
                inputs = saved.inputs

                def scan():
                    nonlocal inputs
                    inputs = tick.scan()
                    return inputs

                rescan = not self.trusted_cursor or tick.tracked or tick.notice
                status = reconcile(prior, tick.cursor, rescan, inputs, scan)
                if status == "unknown":
                    inputs = None
                if status not in ("unchanged", "confirmed") or tick.environment != saved.environment:
                    saved = None
            else:
                try:
                    inputs = tick.scan()
                except (OSError, ValueError):
                    inputs = None
        elif self.mode == "full" or tick.tracked:
            saved = None
        if saved and evidence(blob, saved.digest, tick.fresh) == "cached":
            return saved.outcome, False
        verdict = check(tick, self.payload_digest)
        if verdict == "unknown" or inputs is None:
            self.cache.pop(key, None)
        else:
            data = verdict.encode("ascii")
            blob.write_bytes(data)
            self.cache[key] = Receipt(inputs, tick.environment, verdict, sha256(data).hexdigest())
        return verdict, True


def timeline(root, asset):
    """The required set for scoring is independent of the events visible to each selector."""
    a, b, c = PROJECTS
    for name in PROJECTS:
        directory = root / name
        (directory / "settings/rules").mkdir(parents=True)
        (directory / "source").mkdir()
        (directory / "source/base").write_bytes(b"pass")
        if asset:
            (directory / "source/asset").write_bytes(asset)

    cursors = dict.fromkeys(PROJECTS, (1, 0))
    versions = dict.fromkeys(PROJECTS, 1)

    def step(label, required=(), *, git=(), notice=(), deny=(), fresh=(), gap=(), restart=()):
        ticks = {}
        for name in PROJECTS:
            epoch, seq = cursors[name]
            cursors[name] = (epoch + (name in restart), seq + 1 + (name in gap))
            versions[name] += int(name in git)
            ticks[name] = Tick(root / name, "fixture/" + name, f"v{versions[name]}", cursors[name],
                               name in git, name in notice, "deny" if name in deny else "pass",
                               name in fresh)
        return label, set(required), ticks

    yield step("initial", PROJECTS)
    (root / a / "source/base").write_bytes(b"deny")
    yield step("tracked", [a], git=[a])
    (root / a / "source/base").write_bytes(b"pass")
    yield step("revert", [a], git=[a])
    extra = root / b / "settings/override"
    extra.write_bytes(b"deny")
    yield step("override", [b], notice=[b])
    extra.unlink()
    yield step("remove", [b], notice=[b])
    rules = root / c / "settings/rules"
    (rules / "added.rule").write_bytes(b"deny")
    yield step("discover", [c], notice=[c])
    (rules / "added.rule").write_bytes(b"pass")
    yield step("same-size", [c], notice=[c])
    (rules / "note.txt").write_bytes(b"deny")
    yield step("unrelated", notice=[c])
    (root / a / "settings/override").write_bytes(b"deny")
    yield step("lost-event", [a], gap=[a])
    (root / a / "settings/override").unlink()
    yield step("restart", [a], restart=[a])
    yield step("environment", [b], deny=[b])
    yield step("environment-restored", [b])
    rules.rename(rules.with_name("offline"))
    (root / a / "source/base").write_bytes(b"deny")
    yield step("unavailable", [c, a], gap=[c], git=[a])
    rules.with_name("offline").rename(rules)
    (root / a / "source/base").write_bytes(b"pass")
    yield step("recovered", [c, a], git=[a])
    yield step("fresh-only", [b], fresh=[b])
    corruption = step("corrupt", [b])
    for mode in MODES:
        artifact(root, mode, corruption[2][b].identity()).write_bytes(b"damaged")
    yield corruption
    yield step("unchanged-gap", gap=[a])
    yield step("stable")


def trial(payload_bytes=0, rotation=0, *, trusted_cursor=True):
    asset = b"x" * payload_bytes
    digest = sha256(asset).digest() if asset else None
    with TemporaryDirectory() as directory:
        root = Path(directory)
        policies = {m: Strategy(m, root, digest, trusted_cursor=trusted_cursor) for m in MODES}
        elapsed = dict.fromkeys(MODES, 0)
        rows = []
        for i, (label, required, ticks) in enumerate(timeline(root, asset)):
            shift = (i + rotation) % len(MODES)
            results = {}
            for mode in MODES[shift:] + MODES[:shift]:
                start = perf_counter_ns()
                results[mode] = {name: policies[mode].decide(tick) for name, tick in ticks.items()}
                elapsed[mode] += perf_counter_ns() - start
            for name in PROJECTS:
                expected = results["full"][name][0]
                for mode in MODES:
                    result, ran = results[mode][name]
                    rows.append((label, name, mode, name in required, ran, result, expected))
        return rows, elapsed


def counts(rows, mode):
    chosen = [(required, ran, result, expected)
              for _, _, kind, required, ran, result, expected in rows if kind == mode]
    return dict(opportunities=len(chosen), runs=sum(ran for _, ran, _, _ in chosen),
                missed=sum(required and not ran for required, ran, _, _ in chosen),
                redundant=sum(ran and not required for required, ran, _, _ in chosen),
                wrong=sum(result != expected for _, _, result, expected in chosen),
                false_allow=sum(result == "allow" and expected != "allow" for _, _, result, expected in chosen))


def benchmark(size, rounds=15, *, trusted_cursor=True):
    reference, _ = trial(size, trusted_cursor=trusted_cursor)
    samples = {mode: [] for mode in MODES}
    for i in range(rounds):
        rows, elapsed = trial(size, i, trusted_cursor=trusted_cursor)
        if rows != reference:
            raise RuntimeError("outcome changed with order")
        for name, duration in elapsed.items():
            samples[name].append(duration / 1_000_000)
    return {mode: dict(counts(reference, mode), median_ms=round(median(times), 3),
                       samples_ms=[round(t, 3) for t in times]) for mode, times in samples.items()}


if __name__ == "__main__":
    print(json.dumps({str(n): {"watched" if trusted else "rescan": benchmark(n, trusted_cursor=trusted)
                               for trusted in (True, False)} for n in (0, 1024**2)}, indent=2))
