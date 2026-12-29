"""Only the setup step needs network access. No npm scripts or configuration."""
import base64
import hashlib
import io
from pathlib import Path
import sys
import tarfile
from urllib.request import build_opener, ProxyHandler

URL = "https://registry.npmjs.org/ccusage/-/ccusage-19.0.3.tgz"
PIN = "10dKbFiRtqYThjl6L3CcAusSp+VDH9IX64S/fg8DJvaJcfADAXwqFHJCjWJXGoI6EAlc9eWThj43XIchWengpw=="


def unpack(directory):
    with build_opener(ProxyHandler({})).open(URL, timeout=30) as response:
        data = response.read()
    if hashlib.sha512(data).digest() != base64.b64decode(PIN):
        raise ValueError("ccusage integrity mismatch")
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(directory, filter="data")


if __name__ == "__main__":
    target = Path(sys.argv[1])
    target.mkdir()
    unpack(target)
