"""Offline incident leads for one simulation. A tag match never confirms a cause."""
import json
from pathlib import Path
from urllib.parse import urlsplit

CATALOGUE = Path(__file__).with_name("incidents.json")


def _text(value):
    return isinstance(value, str) and value and value.strip() == value and value.replace("\u3000", " ").isprintable()


def _tags(values):
    if not isinstance(values, list) or not all(map(_text, values)):
        raise ValueError("incident tags must be a list of nonempty strings")
    return list(dict.fromkeys(values))


def _unique(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("duplicate incident field")
    return record


def _catalogue():
    data = json.loads(CATALOGUE.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    if (not isinstance(data, dict) or data.keys() != {"signals", "reports"}
            or not all(isinstance(items, list) and items for items in data.values())):
        raise ValueError("invalid incident catalogue")
    checks = {}
    for item in data["signals"]:
        if (not isinstance(item, dict) or item.keys() != {"id", "label", "check", "probe"}
                or not all(map(_text, item.values())) or item["id"] in checks):
            raise ValueError("invalid or duplicate incident signal")
        checks[item["id"]] = item["probe"]
    tags, urls = set(), set()
    for report in data["reports"]:
        if (not isinstance(report, dict) or report.keys() != {"label", "url", "summary", "tags"}
                or not all(_text(report[k]) for k in ("label", "url", "summary"))
                or not report["tags"] or _tags(report["tags"]) != report["tags"]):
            raise ValueError("invalid incident report")
        url = urlsplit(report["url"])
        if url.scheme != "https" or not url.hostname or report["url"] in urls:
            raise ValueError("invalid or duplicate incident source")
        urls.add(report["url"])
        tags.update(report["tags"])
    if "other" not in checks or tags != checks.keys() - {"other"}:
        raise ValueError("incident reports and signal definitions disagree")
    return data["reports"], checks


def lookup(signals, scope):
    """Look up observations, then find missing signals within the requested scope.

    Forward lookup considers every observed tag, including unknown ones. Scope
    selects only the reverse search. Each report lists its own missing companion
    tags, even if another report fully matches the observed tags.
    """
    observations, targets = _tags(signals), _tags(scope)
    reports, checks = _catalogue()
    registered = checks.keys() - {"other"}
    unknown = set(targets) - registered
    if unknown:
        raise ValueError(f"review.scope: unregistered reverse incident tag(s) {sorted(unknown)}. "
                         f"Choose from {sorted(registered)}. Forward observations need no registration.")
    seen = set(observations)

    def row(tag):
        sources = [{**report, "missing": [key for key in report["tags"] if key not in seen]}
                   for report in reports if tag in report["tags"]]
        if tag not in seen:
            status = "uncovered"
        elif not sources:
            status = "unmatched"
        elif any(not source["missing"] for source in sources):
            status = "candidate"
        else:
            status = "partial"
        return {"tag": tag, "status": status, "sources": sources,
                "check": checks.get(tag, checks["other"])}

    return {"forward": [row(tag) for tag in observations],
            "reverse": [row(tag) for tag in targets if tag not in seen]}
