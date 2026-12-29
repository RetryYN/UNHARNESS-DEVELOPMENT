"""Run the workflow step with Bash. Keep arbitrary fixture and test output off the public log."""
import re
import subprocess
import sys
import tempfile


def run(script):
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", script],
                                stdout=output, stderr=subprocess.STDOUT)
        output.seek(0)
        for line in output:
            # Only fixed-format counters. A test name, path or error can contain private input.
            if re.fullmatch(rb"(?:Ran \d{1,8} tests? in [\d.]{1,12}s|[^\w\n]{0,4}(?:tests|pass|fail|skipped) \d{1,8})\r?\n", line):
                print(line.decode("utf-8", "replace").strip())
    if result.returncode:
        print("Step failed. Run the command shown above locally for details.")
        return 1
    print("Step completed.")
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1]))
