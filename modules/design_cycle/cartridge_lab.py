"""Offline cartridge explorer. Outputs are observations, not authorization."""
import argparse
import json
import sys
from pathlib import Path

from engine import PACKS, load_cartridge, model_report


def collect(names=(), *, directory=PACKS, probes=False, risks=()):
    if not names:
        names = sorted(p.stem for p in directory.glob("*.json"))
    result = {"items": [], "errors": {}}
    for name in dict.fromkeys(names):
        try:
            pack = load_cartridge(name, directory)
            item = model_report(pack, risks=risks)
            if probes:
                from probes import probe
                item["probe"] = probe(pack)
            result["items"].append(item)
        except (OSError, ValueError, TypeError, RecursionError, KeyError, ArithmeticError) as error:
            result["errors"][name] = str(error)
    return result


def outcome(result, probes):
    if any(not case["match"] for item in result["items"] for case in item["checks"]) or any(
            not item["replay"]["match"] or item["probe"]["status"] == "mismatch" for item in result["items"]):
        return 1
    if not result["items"] or result["errors"] or any(
            item["plan"]["design"]["gaps"] or (probes and item["probe"]["status"] == "unverified")
            for item in result["items"]):
        return 2
    return 0


def html(result):
    template = Path(__file__).with_name("view.template.html").read_text(encoding="utf-8")
    payload = json.dumps(result, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    return template.replace("/*CARTRIDGE_DATA*/", payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", action="append", help="one cartridge id, repeatable")
    parser.add_argument("--risk", action="append", default=[], help="additional planning risk")
    parser.add_argument("--probes", action="store_true", help="also run disposable local probes")
    parser.add_argument("--json", action="store_true", help="full report on stdout")
    parser.add_argument("--html", type=Path, help="new standalone explorer")
    args = parser.parse_args()
    result = collect(args.pack, probes=args.probes, risks=args.risk)
    if args.html:
        try:
            with args.html.open("x", encoding="utf-8") as f:
                f.write(html(result))
        except OSError as error:
            parser.error(str(error))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        for item in result["items"]:
            d = item["plan"]["design"]
            cases = item["checks"]
            print(f"{item['title']}　設計記入 {len(d['filled'])}/{len(d['required'])}　"
                  f"期待と一致 {sum(c['match'] for c in cases)}/{len(cases)}　"
                  f"最小停止条件 {len(item['cuts'])}組　隔離照合 {item['probe']['status']}")
            for key in d["gaps"]:
                row = d["obligations"][key]
                print(f"  未記入　{row['step']}　{row['label']}")
            for c in cases:
                if not c["match"]:
                    print(f"  期待と相違　{c['label']}　{c['expected']} → {c['actual']}")
        for name, error in result["errors"].items():
            print(f"保留　{name}　{error}", file=sys.stderr)
        print("モデルの比較です。製品の実行、受入、配備は行いません。")
    return outcome(result, args.probes)


if __name__ == "__main__":
    raise SystemExit(main())
