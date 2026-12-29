"""Run with ALLOY_JAR pointing to Maven Central org.alloytools:org.alloytools.alloy.dist:6.2.0."""
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from optional_inputs import source as model_source
import subprocess
import tempfile
import xml.etree.ElementTree as ET

SHA256 = "6037cbeee0e8423c1c468447ed10f5fcf2f2743a2ffc39cb1c81f2905c0fdb9d"


def run():
    jar = Path(os.environ["ALLOY_JAR"]).resolve()
    if hashlib.sha256(jar.read_bytes()).hexdigest() != SHA256:
        raise ValueError("Expected the Maven Central Alloy 6.2.0 distribution")
    model = model_source("cross77/Orders.als")
    cases = {case: {} for case in ("live_slot", "stale_slot", "live_full", "stale_full")}
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["java", "-jar", jar, "exec", "-q", "-s", "sat4j", "-r", "0",
                        "-t", "xml", "-o", "out", model], cwd=tmp, check=True, timeout=60)
        # XML preserves inherited fields (Event.pos) omitted from Alloy 6.2.0 JSON.
        for path in (Path(tmp) / "out").glob("*.xml"):
            fields = {f.attrib["label"]: f.findall("tuple")
                      for f in ET.parse(path).findall("instance/field")}
            positions = {int(pos.attrib["label"]): event.attrib["label"].split("$")[0]
                         for event, pos in fields["pos"]}
            order = "".join(positions[i] for i in range(4))
            case = ("live" if fields["current"] else "stale") + (
                "_slot" if fields["spare"] else "_full")
            if sorted(order) != list("CFPR") or order in cases[case]:
                raise ValueError(f"Invalid or duplicate Alloy solution: {case} {order}")
            cases[case][order] = {k for k in ("starts", "mutant") if fields[k]}
    if any(len(rows) != 24 for rows in cases.values()):
        raise ValueError("Incomplete Alloy enumeration")
    return {case: {k: sorted(order for order, flags in rows.items() if k in flags)
                   for k in ("starts", "mutant")} for case, rows in cases.items()}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
