"""Run Coyote's controlled integer choices in an isolated .NET 8 project."""
import itertools
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from optional_inputs import source as model_source
import shutil
import subprocess
import tempfile


def run():
    with tempfile.TemporaryDirectory(prefix="coyote77-") as tmp:
        for name in ("Orders.cs", "Orders.csproj"):
            shutil.copyfile(model_source("cross77/" + name), Path(tmp, name))
        env = dict(os.environ, DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1")
        env.setdefault("NUGET_PACKAGES", str(Path(tmp, "packages")))
        # Use the operator's offline package cache. Never restore from a registry.
        config = Path(tmp, "NuGet.Config")
        config.write_text("<configuration><packageSources><clear/></packageSources></configuration>")
        subprocess.run(["dotnet", "restore", "Orders.csproj", "--configfile", str(config)],
                       cwd=tmp, env=env, check=True, timeout=120, capture_output=True)
        output = subprocess.check_output(
            ["dotnet", "run", "--no-restore", "--project", "Orders.csproj"],
            cwd=tmp, text=True, env=env, timeout=180,
        )
    rows = json.loads(output.splitlines()[-1])
    expected = {"".join(p) for p in itertools.permutations("FPCR")}
    if rows.keys() != expected:
        raise ValueError(f"Coyote coverage mismatch: {sorted(rows.keys() ^ expected)}")
    modes = {"live_slot", "stale_slot", "live_full", "stale_full"}
    for row in rows.values():
        if row.keys() != modes or any(len(pair) != 2 or any(type(x) is not bool for x in pair)
                                      for pair in row.values()):
            raise ValueError(f"Invalid Coyote observation: {row}")
    return {
        mode: {key: sorted(order for order, row in rows.items() if row[mode][i])
               for i, key in enumerate(("starts", "mutant"))}
        for mode in sorted(modes)
    }


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
