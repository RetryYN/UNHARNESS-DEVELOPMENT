"""Offline comparison. Only precedent text is indexed. Labels stay with the scorer."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys
import unicodedata

HERE = Path(__file__).resolve().parent
CATALOG = HERE.parents[1] / "docs/design/precedents.json"


def read(path):
    return path.read_text(encoding="utf8")


def normalize(text):
    return re.sub(r"[^\w]", " ", unicodedata.normalize("NFKC", text).casefold())


def pairs(text):
    return [word[i:i + 2] for word in text.split() for i in range(len(word) - 1)]


def fts5(documents, queries):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE idx USING fts5(body)")
        db.executemany("INSERT INTO idx(body) VALUES (?)",
                       ((" ".join(pairs(doc)),) for doc in documents))
        ranked = {}
        for key, query in queries.items():
            expr = " OR ".join(f'"{term}"' for term in sorted(set(pairs(query))))
            ranked[key] = [i - 1 for i, in db.execute(
                "SELECT rowid FROM idx WHERE idx MATCH ? ORDER BY bm25(idx),rowid",
                (expr,))] if expr else []
    return ranked


def tfidf(documents, queries):
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity

    vectorizer = TfidfVectorizer(analyzer="char", ngram_range=(2, 4))
    docs = vectorizer.fit_transform(documents)
    sims = cosine_similarity(vectorizer.transform(list(queries.values())), docs)
    return {key: sorted((i for i, v in enumerate(row) if v > 0), key=lambda i: -row[i])
            for key, row in zip(queries, sims)}


def retrieve(rows, questions, compare_tfidf=False):
    documents = [normalize(" ".join(r[k] for k in ("boundary", "action", "observe")))
                 for r in rows]
    queries = {key: normalize(text) for key, (_, text) in questions.items()}
    ids = [r["id"] for r in rows]
    direct = {key: [r["id"] for r in rows if at in r["cases"]]
              for key, (at, _) in questions.items()}
    results = {"at_all": direct}
    engines = {"bm25": fts5}
    if compare_tfidf:
        engines["tfidf"] = tfidf
    for method, rank in engines.items():
        broad, narrow, extended, check = {}, {}, {}, {}
        for key, order in rank(documents, queries).items():
            at = questions[key][0]
            broad[key] = [ids[i] for i in order][:3]
            narrow[key] = [ids[i] for i in order if at in rows[i]["cases"]][:3]
            # The extra lead can only prompt a scope check, never extend a permission.
            fallback = [ids[i] for i in order if at not in rows[i]["cases"]]
            lead = broad[key][:1]
            check[key] = direct[key] + [item for item in lead if item not in direct[key]]
            extended[key] = direct[key] + fallback[:1]
        results[method] = broad
        results[method + "_at"] = narrow
        results[method + "_check"] = check
        results[method + "_extended"] = extended
    # Post-hoc comparisons only. They do not change the single-query policy.
    if compare_tfidf:
        results["two_methods"] = {
            k: list(dict.fromkeys(direct[k] + results["bm25"][k][:1] + results["tfidf"][k][:1]))
            for k in direct}
        results["two_bm25"] = {
            k: list(dict.fromkeys(direct[k] + results["bm25"][k][:2])) for k in direct}
    return results


def lookup(at, query):
    """Return fixed-scope leads and at most one cross-check. No labels or network."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("expected a question")
    sys.path.insert(0, str(HERE.parents[1] / "tools"))
    try:
        from precedents import leads
        from process_plan import traces
    finally:
        sys.path.pop(0)
    features = traces(sorted(p.stem for p in (CATALOG.parent / "features").glob("F-*.json")))
    if not isinstance(at, str) or not any(at in f["acceptance"] for f in features.values()):
        raise ValueError("unknown acceptance ID")
    rows = leads(features)
    direct = [dict(r, cases={at: r["cases"][at]}, scope="requested")
              for r in rows if at in r["cases"]]
    result = {"at": at, "status": "unverified", "direct": direct, "outside_review": []}
    try:
        ranked = retrieve(rows, {"query": (at, query)})["bm25"]["query"]
    except sqlite3.OperationalError as err:
        if "no such module: fts5" not in str(err).lower():
            raise
        return dict(result, search="unavailable")
    if ranked:
        top = next(r for r in rows if r["id"] == ranked[0])
        if at not in top["cases"]:
            result["outside_review"].append(dict(top, scope="outside"))
    return dict(result, search="matched" if ranked else "no_match")


def score(ranked, expected):
    if ranked.keys() != expected.keys():
        raise ValueError("question and result keys differ")
    known = [q for q, label in expected.items() if label]
    hits = [q for q in known if expected[q] in ranked[q]]
    return dict(known=len(known), first=sum(expected[q] in ranked[q][:1] for q in known),
                hits=len(hits), missed=[q for q in known if q not in hits],
                shown=sum(map(len, ranked.values())),
                unsupported=[q for q, label in expected.items() if not label and ranked[q]])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--tfidf", action="store_true", help="also compare scikit-learn")
    cli.add_argument("--holdout", action="store_true", help="use the separately written questions")
    cli.add_argument("--details", action="store_true")
    cli.add_argument("--at", help="single acceptance ID, paired with --query")
    cli.add_argument("--query", help="free-text question, paired with --at")
    args = cli.parse_args()
    if args.at is not None or args.query is not None:
        if args.at is None or args.query is None or args.tfidf or args.details or args.holdout:
            cli.error("use --at ID --query TEXT alone")
        try:
            print(json.dumps(lookup(args.at, args.query), ensure_ascii=False, indent=2))
        except ValueError as error:
            cli.error(str(error))
        sys.exit(0)
    corpus = json.loads(read(CATALOG))
    questions = json.loads(read(HERE / ("holdout.json" if args.holdout else "questions.json")))
    predictions = retrieve(corpus, questions, args.tfidf)
    if args.details:
        print(json.dumps(predictions, indent=2))
    gold = json.loads(read(HERE / ("holdout_expected.json" if args.holdout else "expected.json")))
    for method, ranked in predictions.items():
        print(method, score(ranked, gold))
