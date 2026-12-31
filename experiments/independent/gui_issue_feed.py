"""Backward-compatible shim for unharness/issue_feed.py."""
from pathlib import Path
import sys

_UNHARNESS = str(Path(__file__).resolve().parents[2] / "unharness")
_ADDED = _UNHARNESS not in sys.path
if _ADDED:
    sys.path.insert(0, _UNHARNESS)
try:
    from issue_feed import _declaration, _item, main, pickup
finally:
    if _ADDED and sys.path and sys.path[0] == _UNHARNESS:
        sys.path.pop(0)

__all__ = ["_declaration", "_item", "main", "pickup"]

if __name__ == "__main__":
    main()
