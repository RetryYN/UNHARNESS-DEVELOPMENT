"""Build a standalone screen index from the checked-in design documents."""
import argparse
from html import escape
import json
from pathlib import Path
import re
import sys


DOCS = Path(__file__).resolve().parents[2] / "docs/vmodel"


def screen_names(screens):
    pairs = re.findall(r"^\| (SC-\d{3}) \| ([^|]+?) \|", screens, re.M)
    if not pairs or len(dict(pairs)) != len(pairs):
        raise ValueError("expected unique screen definitions")
    return dict(pairs)


def inventory(screens, standard):
    names = screen_names(screens)
    bindings = {}
    for line in standard.splitlines():
        if not line.startswith("| SC-"):
            continue
        fields = line.split("|")
        component = fields[2].strip().strip("`")
        if not re.fullmatch(r".+ 版 [0-9]+", component):
            raise ValueError("expected a versioned component")
        for key in re.findall(r"SC-\d{3}", fields[1]):
            if key in bindings:
                raise ValueError("repeated screen assignment")
            bindings[key] = component
    if bindings.keys() != names.keys():
        raise ValueError("reconcile screen inventory before narrowing checks")
    return bindings


def screen_inventory():
    return inventory((DOCS / "L2-screen-list.md").read_text(encoding="utf-8"),
                     (DOCS / "L4-ui-standard.md").read_text(encoding="utf-8"))


def preview():
    names = screen_names((DOCS / "L2-screen-list.md").read_text(encoding="utf-8"))
    bindings = screen_inventory()
    rows = "\n".join(
        f'<tr><th scope="row">{key}</th><td>{escape(names[key])}</td><td>{escape(component)}</td></tr>'
        for key, component in sorted(bindings.items())
    )
    return f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>画面と部品の対応 | UNHARNESS</title>
<style>
body {{ margin:0 auto; max-width:54rem; padding:clamp(1rem,5vw,4rem); color:#162637;
        background:#f8fafb; font:1rem/1.65 system-ui,sans-serif }}
h1 {{ margin:.2em 0; line-height:1.3; font-size:clamp(1.5rem,4vw,2.4rem) }}
strong {{ color:#006355; letter-spacing:.1em }}
table {{ width:100%; border-collapse:collapse; background:white }}
th,td {{ padding:.8em; text-align:left; border-bottom:1px solid #cedbe0; overflow-wrap:anywhere }}
thead {{ background:#123744; color:white }}
tbody th {{ color:#066159; white-space:nowrap; font:600 .9rem monospace }}
</style></head><body><main><strong>UNHARNESS</strong>
<h1>画面と部品の対応</h1><p>設計上の {len(names)} 画面と {len(set(bindings.values()))} 種類の部品を表示しています。実際の利用状況は含みません。</p>
<table aria-label="設計上の対応表"><thead><tr><th>番号</th><th>画面名</th><th>部品と版</th></tr></thead>
<tbody>{rows}</tbody></table></main></body></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html", action="store_true", help="write the standalone preview to stdout")
    args = parser.parse_args()
    result = preview() if args.html else json.dumps(screen_inventory(), ensure_ascii=False, indent=2)
    sys.stdout.buffer.write((result + "\n").encode("utf-8"))
