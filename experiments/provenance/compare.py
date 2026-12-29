"""Offline Pack comparison. Run only on the trusted local test fixtures."""
from contextlib import chdir
from functools import lru_cache
import ctypes
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "experiments/pack"), str(ROOT / "tools")]
import dependencies
import trial
import source_repo
from test_trial import checkout_inputs


@lru_cache(maxsize=1)
def reference():
    """Pin the trusted local input, independent of the delivery under test."""
    repo, sha = source_repo.candidate()
    expected = trial._digest(trial._archive(sha, checkout_inputs()))
    changed = (ROOT / "unharness/runtime.py").read_bytes() + b"\n# other version\n"
    other = source_repo.commit(repo, {"unharness/runtime.py": changed}, parent=sha)
    return repo, sha, other, expected


CASES = ("clean", "revision", "modified", "omitted", "wrong-key", "extra", "missing",
         "neighbor", "substitution", "replay")
INPUTS = ("commit.input", "recipe.input")


def rules(paths, source=None):
    result = []
    for path in paths:
        result.append(["REQUIRE", path])
        result.append(["MATCH", path, "WITH", "PRODUCTS", "FROM", source]
                      if source else ["ALLOW", path])
    return result + [["DISALLOW", "*"]]


def record(case):
    from in_toto.models.layout import Layout, Step
    from in_toto.models.metadata import Metablock
    from in_toto.runlib import in_toto_record_start as start, in_toto_record_stop as stop
    from securesystemslib.signer import CryptoSigner

    def public(signer):
        key = signer.public_key
        return dict(key.to_dict(), keyid=key.keyid)

    owner, source, builder, tester = [CryptoSigner.generate_ed25519() for _ in range(4)]
    layout = Layout()
    for name, signer, materials, products in (
        ("input", source, rules([]), rules(INPUTS)),
        ("build", builder, rules(INPUTS, "input"), rules(["pack.zip"])),
        ("test", tester, rules(["pack.zip"], "build"), rules(["passed"])),
    ):
        layout.add_functionary_key(public(signer))
        layout.steps.append(Step(name=name, pubkeys=[signer.public_key.keyid],
                                 expected_materials=materials, expected_products=products))
    signed = Metablock(signed=layout)
    signed.create_signature(owner)
    signed.dump("root.layout")

    start("input", [], signer=source)
    commit, recipe = map(Path, INPUTS)
    repo, sha, other, _ = reference()
    commit.write_text(other if case == "replay" else sha, encoding="ascii")
    recipe.write_bytes(Path(trial.__file__).read_bytes())
    stop("input", list(INPUTS), signer=source)

    if case == "revision":
        commit.write_text(other, encoding="ascii")
    elif case == "extra":
        Path("extra.input").touch()
    elif case == "missing":
        recipe.unlink()

    actual = CryptoSigner.generate_ed25519() if case == "wrong-key" else builder
    start("build", sorted(p.name for p in Path.cwd().glob("*.input")), signer=actual)
    archive = Path("pack.zip")
    archive.write_bytes(trial.build(repo, commit.read_text(encoding="ascii"), Path.cwd()))
    stop("build", [archive.name], signer=actual)
    if case == "wrong-key":
        # Supply the expected filename so verification has to check the signature.
        link = Path(f"build.{actual.public_key.keyid[:8]}.link")
        link.rename(f"build.{builder.public_key.keyid[:8]}.link")
    if case == "modified":
        with archive.open("ab") as stream:
            stream.write(b"changed")
    if case != "omitted":
        start("test", [archive.name], signer=tester)
        data = archive.read_bytes()
        pins = dependencies.inventory(data, trial._digest(data))
        if pins["missing"]:
            raise RuntimeError(pins["missing"])
        Path("passed").touch()
        stop("test", ["passed"], signer=tester)
    if case in ("neighbor", "substitution"):
        stranger = CryptoSigner.generate_ed25519()
        start("build", list(INPUTS), signer=stranger)
        if case == "substitution":
            with archive.open("ab") as stream:
                stream.write(b"after test")
        stop("build", [archive.name], signer=stranger)
        Path(f"build.{stranger.public_key.keyid[:8]}.link").rename("build.00000000.link")
    return public(owner)


def check_pack(key):
    try:
        trial._verified(Path("pack.zip").read_bytes(), reference()[3])
    except ValueError as error:
        if str(error) != "wrong pack":
            raise
        return str(error)
    return "pass"


def check_links(key):
    from in_toto import exceptions, verifylib
    from in_toto.models.link import FILENAME_FORMAT
    from in_toto.models.metadata import Metadata
    from in_toto.runlib import in_toto_match_products

    try:
        signed = Metadata.load("root.layout")
        verifylib.in_toto_verify(signed, {key["keyid"]: key},
                                 persist_inspection_links=False)
        layout = signed.get_payload()
        build, = (step for step in layout.steps if step.name == "build")
        builder, = build.pubkeys
        metadata = Metadata.load(FILENAME_FORMAT.format(step_name="build", keyid=builder))
        metadata.verify_signature(layout.keys[builder])
    except (exceptions.RuleVerificationError, exceptions.ThresholdVerificationError,
            exceptions.LinkNotFoundError, exceptions.SignatureVerificationError) as error:
        return type(error).__name__
    link = metadata.get_payload()
    return "changed delivery" if any(in_toto_match_products(link, ["pack.zip"])) else "pass"


def report(label, wall, cpu):
    if sys.platform == "win32":
        counters = (ctypes.c_size_t * 11)()
        if not ctypes.windll.psapi.GetProcessMemoryInfo(
                ctypes.c_void_p(-1), ctypes.byref(counters), ctypes.sizeof(counters)):
            raise ctypes.WinError()
        peak = counters[8 // ctypes.sizeof(ctypes.c_size_t)]
    else:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform != "darwin":
            peak *= 1024
    print(f"{label}: wall={time.perf_counter()-wall:.4f}s cpu={time.process_time()-cpu:.4f}s "
          f"peak={peak/2**20:.2f} MiB", flush=True)


def compare(mode):
    check = {"pack": check_pack, "links": check_links}[mode]
    keys = json.load(sys.stdin)
    for run in (1, 2):
        wall, cpu = time.perf_counter(), time.process_time()
        for case in CASES:
            with chdir(case):
                result = check(keys[case])
            if run == 1:
                print(mode, case, result)
            expected = case in ("clean", "neighbor")
            if mode == "pack":
                expected |= case in ("omitted", "wrong-key", "extra", "missing")
            else:
                expected |= case == "replay"
            if (result == "pass") != expected:
                raise AssertionError((mode, case, result))
        report(f"{mode} run {run}", wall, cpu)


def main():
    with tempfile.TemporaryDirectory() as scratch, chdir(scratch):
        wall, cpu = time.perf_counter(), time.process_time()
        keys = {}
        for case in CASES:
            Path(case).mkdir()
            with chdir(case):
                keys[case] = record(case)
        report("record", wall, cpu)
        for mode in ("pack", "links"):
            subprocess.run([sys.executable, "-B", __file__, mode], check=True,
                           input=json.dumps(keys), text=True)


if __name__ == "__main__":
    main() if len(sys.argv) == 1 else compare(sys.argv[1])
