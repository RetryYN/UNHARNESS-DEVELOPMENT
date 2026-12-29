"""Turn one pair of pull request listings into an observation for observe.py. Offline unless --github is given.

  python3 -B experiments/shadow/capture.py
  python3 -B experiments/shadow/capture.py --repo OWNER/NAME --baseline start.json --github

The first form replays the synthetic baseline as API pages. The second makes two GET requests with the local gh
session and writes nothing. --pages reads saved listings {"begin", "as_of", "open": [], "closed": []} instead.
Titles, descriptions, branch names and user identifiers are dropped before the comparison.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

import observe

SAMPLE_REPO = "example/demo"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def sample_pages(baseline, repo=SAMPLE_REPO, base="main", marker=""):
    """Render the baseline in the shape of the API, including the PRs which the baseline excludes."""
    pages = {"open": [], "closed": []}

    def add(row, body):
        state = "closed" if row["closed"] else "open"
        pages[state].append(dict(
            number=row["n"], state=state, draft=row["draft"], body=body, created_at=row["created"],
            updated_at=row["updated"], closed_at=row["closed"], merged_at=row["merged"], title="not retained",
            head=dict(ref="not-retained", sha=row["head"]), base=dict(ref=base, repo=dict(full_name=repo))))

    for row in baseline["rows"]:
        add(row, marker or None)
    for state, numbers in baseline["excluded"].items():
        for n in numbers:
            at = baseline["rows"][0]["created"]
            add(dict(n=n, head="0" * 40, draft=False, created=at, updated=at, merged=None,
                     closed=at if state == "closed" else None), "")
    return pages["open"], pages["closed"]


def project_pages(pages, begin, end, baseline, *, repo, base="main", marker=""):
    """Without a marker, only the PRs excluded from the baseline are left out. Unstable pages are not scored."""
    old = observe.index(baseline["rows"], observe.sec(baseline["as_of"]))
    left_out = {n for numbers in baseline["excluded"].values() for n in numbers}
    data = dict(begin=begin, as_of=end, excluded={"open": [], "closed": []}, rows=[], seen=[])
    for state, page in zip(("open", "closed"), pages, strict=True):
        data["total_" + state] = len(page)
        for pr in page:
            n = pr["number"]
            if (pr["base"]["repo"]["full_name"] != repo or pr["base"]["ref"] != base
                    or pr["state"] != state or (state == "open") != (pr["closed_at"] is None)):
                raise ValueError("inconsistent collection")
            if marker not in (pr["body"] or "") if marker else n in left_out:
                data["excluded"][state].append(n)
                continue
            if not re.fullmatch("[0-9a-f]{40}", pr["head"]["sha"]):
                raise ValueError("unverified target")
            item = dict(n=n, head=pr["head"]["sha"], created=pr["created_at"], updated=pr["updated_at"],
                        draft=pr["draft"], closed=pr["closed_at"], merged=pr["merged_at"])
            data["seen"].append(n)
            if item != old.get(n):
                data["rows"].append(item)
    observe.compare(baseline, data)
    return data


def queries(base):
    return (dict(state="open", base=base, per_page="100", sort="created", direction="asc"),
            dict(state="closed", base=base, sort="updated", direction="desc", per_page="50"))


def fetch(repo, query):
    if not re.fullmatch(r"[\w-]+/(?!\.{1,2}$)[\w.-]+", repo, re.ASCII):
        raise ValueError("invalid repository")
    fields = [part for key, value in query.items() for part in ("-f", f"{key}={value}")]
    result = subprocess.run(["gh", "api", "--hostname", "github.com", "--method", "GET", f"repos/{repo}/pulls", *fields],
                            check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
    return json.loads(result.stdout)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = ap.add_mutually_exclusive_group()
    source.add_argument("--github", action="store_true", help="make two GET requests with the local gh session")
    source.add_argument("--pages", type=Path)
    ap.add_argument("--repo")
    ap.add_argument("--base", default="main")
    ap.add_argument("--marker", default="", help="only follow PRs whose description contains this text")
    ap.add_argument("--baseline", type=Path, help="start.json format for the same repository")
    args = ap.parse_args(argv)
    live = args.github or args.pages
    if live and not (args.repo and args.baseline):
        ap.error("a repository and its own baseline are required")
    if not live and (args.repo or args.baseline):
        ap.error("choose --github or --pages")
    baseline = (json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline else observe.read("start.json"))
    if args.github:
        begin = now()
        pages = [fetch(args.repo, query) for query in queries(args.base)]
        end = now()
    elif args.pages:
        saved = json.loads(args.pages.read_text(encoding="utf-8"))
        begin, end, pages = saved["begin"], saved["as_of"], (saved["open"], saved["closed"])
    else:
        first = observe.read("samples.json")[0]
        begin, end = first["begin"], first["as_of"]
        pages = sample_pages(baseline, base=args.base, marker=args.marker)
    snapshot = project_pages(pages, begin, end, baseline, repo=args.repo or SAMPLE_REPO, base=args.base, marker=args.marker)
    print(json.dumps(dict(synthetic=not live, snapshot=snapshot, comparison=observe.compare(baseline, snapshot)),
                     ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print("Snapshot missing or inconsistent. Nothing was changed at the source.", file=sys.stderr)
        raise SystemExit(2)
