"""Wait once for a project-local check-inbox marker. No network, model or hook."""
import argparse
from pathlib import Path
import re
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from gui_notify import file_signal, listen_files


def folder_for(key):
    """Only a host-created, dedicated directory in this checkout's ignored work tree."""
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{24}", key):
        raise ValueError("invalid watch name")
    folder = HERE.parents[1] / "work" / ("ag-issue-" + key)
    if folder.resolve(strict=True) != folder or not folder.is_dir():
        raise ValueError("unexpected watch location")
    return folder


def send_marker(key, batch):
    """A filename identifies one wake. The fixed file has no issue, text, command or grant."""
    folder = folder_for(key)
    if not (folder / "waiting").is_file() or (folder / "closed").exists():
        return False
    return file_signal(folder)(batch)


def watch(folder, seconds):
    """One lease per folder. Retain arrivals between preparation and entering the wait."""
    if type(seconds) is not int or not 1 <= seconds <= 180:
        raise ValueError("expected a 1 to 180 second watch")
    deadline = time.monotonic() + seconds
    with (folder / "waiting").open("xb"):
        pass
    try:
        ignored = set()
        while (left := deadline - time.monotonic()) > 0:
            names = listen_files(folder, ignored, int(left))
            if time.monotonic() >= deadline:
                break
            for name in names:
                marker = folder / name
                if marker.is_symlink() or not marker.is_file():
                    ignored.add(name)
                    continue
                try:
                    with marker.open("rb") as f:
                        value = f.read(13)
                except OSError:
                    continue
                if value == b"check-inbox\n":
                    return "UH-CHECK " + name[:-7]
                if value:
                    ignored.add(name)
            # Include sub-second time left and the gap between creation and close.
            time.sleep(max(0, min(.1, deadline - time.monotonic())))
        return "UH-TIMEOUT"
    finally:
        with (folder / "closed").open("xb"):
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", required=True)
    parser.add_argument("--seconds", required=True, type=int)
    args = parser.parse_args()
    try:
        result = watch(folder_for(args.watch), args.seconds)
    except (ValueError, OSError):
        print("UH-UNAVAILABLE")
        return 1
    print(result, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
