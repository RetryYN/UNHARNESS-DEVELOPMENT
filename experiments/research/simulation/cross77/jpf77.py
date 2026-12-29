"""OpenJDK 11 in JPF_JAVA_HOME. Set JPF_HOME to the built jpf-core directory.
Alternatively use JPF_ZIP with the source at
https://codeload.github.com/javapathfinder/jpf-core/zip/c517709377c52fc91f04544fa8e3c2eaed9b3341
"""
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from optional_inputs import source as model_source
import re
import subprocess
import tempfile
import zipfile

SHA256 = "8f2ce4ee4d73be9daadebf7aae0fef11cdf36dd2af8e30a9820c509353d3df8b"


def _build(jdk, temp):
    """Compile the runtime and modeled JDK classes without Gradle or network access."""
    archive = Path(os.environ["JPF_ZIP"])
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise ValueError("Unexpected jpf-core source archive")
    with zipfile.ZipFile(archive) as z:
        z.extractall(temp)
    root, = temp.glob("jpf-core-*")

    def build(tool, *args):
        subprocess.run([jdk / tool, *args], cwd=root, check=True, timeout=120)

    def sources(*names):
        return [f.relative_to(root) for name in names for f in (root / "src" / name).rglob("*.java")]

    build("javac", "-encoding", "UTF-8", "--add-exports", "java.base/jdk.internal.misc=ALL-UNNAMED",
          "-d", "build/main", *sources("main", "annotations", "peers"))
    flags = ["-encoding", "UTF-8", "--add-reads", "java.base=ALL-UNNAMED"]
    for mod in ("java.base", "java.logging", "java.xml"):
        flags.extend(["--patch-module", f"{mod}=src/classes/modules/{mod}"])
    for pkg in ("sun.net.www.protocol.http", "jdk.internal.access", "jdk.internal.misc"):
        flags.extend(["--add-exports", f"java.base/{pkg}=ALL-UNNAMED"])
    build("javac", *flags, "-cp", "build/main", "-d", "build/classes",
          *sources("classes/gov", "classes/org"))
    build("javac", *flags, "-cp", os.pathsep.join(("build/main", "build/classes")),
          "-d", "build/classes/modules", "--module-source-path", "src/classes/modules",
          *sources("classes/modules"))
    build("jar", "cf", "build/jpf.jar", "-C", "build/main", ".")
    build("jar", "cf", "build/jpf-classes.jar", "-C", "build/classes", ".",
          "-C", "build/main", "gov/nasa/jpf/vm/Verify.class")
    return root


def run():
    jdk = Path(os.environ["JPF_JAVA_HOME"]).resolve() / "bin"
    source = model_source("cross77/OrdersJPF.java")
    with tempfile.TemporaryDirectory() as tmp:
        root = _build(jdk, Path(tmp)) if os.getenv("JPF_ZIP") else Path(os.environ["JPF_HOME"]).resolve()
        jar = root / "build/jpf.jar"
        subprocess.run([jdk / "javac", "-cp", jar, "-d", tmp, source], check=True, timeout=30)
        log = subprocess.check_output([jdk / "java", "-Duser.home=" + tmp, "-cp", jar,
                                       "gov.nasa.jpf.JPF", "+classpath=" + tmp, "OrdersJPF"],
                                      cwd=tmp, text=True, timeout=60)
    if "no errors detected" not in log or not re.search(r"states:.*end=96\b", log):
        raise ValueError("JPF search failed")
    cases = {case: {} for case in ("live_slot", "stale_slot", "live_full", "stale_full")}
    for line in log.splitlines():
        if not line.startswith("AT33 "):
            continue
        row = re.fullmatch(r"AT33 ([LS])([+-])([FPCR]{4})([01])([01])", line)
        if not row:
            raise ValueError(line)
        age, slot, order, start, mutant = row.groups()
        case = ("live" if age == "L" else "stale") + ("_slot" if slot == "+" else "_full")
        if sorted(order) != list("CFPR") or order in cases[case]:
            raise ValueError(line)
        cases[case][order] = (start, mutant)
    if any(len(rows) != 24 for rows in cases.values()):
        raise ValueError("Incomplete JPF enumeration")
    return {case: {k: sorted(o for o, flags in rows.items() if flags[i] == "1")
                   for i, k in enumerate(("starts", "mutant"))} for case, rows in cases.items()}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
