"""Score the deterministic checks against the hand-labelled offline benchmark. No API key, no internet.

    python eval/offline_eval.py              # score every section, print a table, exit 1 if anything fails
    python eval/offline_eval.py --verbose    # also list every failing item
    python eval/offline_eval.py --markdown eval/OFFLINE_REPORT.md

The benchmark (eval/offline_cases.json) holds the inputs the checks see after the AI has answered:
page sentences for the manufacturer flag, links for the official-website rule, websites for the
not-a-buyer list, guessed sites for the country check, page text for language detection, pairs of
company names for duplicate detection, names for domain guessing and model answers for JSON reading.
Each section is scored as items right / items total. The live evaluation (run_eval.py) needs an API key;
this one runs in a second and is what the tests use to stop regressions."""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import buyer_finder as bf  # noqa: E402

CASES_PATH = os.path.join(HERE, "offline_cases.json")


def load(path: str = CASES_PATH) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------- one scorer per section: returns (got, ok) ----------
def score_maker(item):
    sentence = bf.maker_sentence(item["text"], item.get("name", ""))
    got = "flag" if sentence else "clear"
    return got, got == item["expect"]


def score_official_site(item):
    got = bf._looks_like_official_site(item["link"], item["name"])
    return got, got == item["expect"]


def score_not_a_buyer(item):
    got = bf._is_not_a_buyer({"website": item["website"]})
    return got, got == item["expect"]


def score_country(item):
    reason = bf.country_mismatch(item["url"], item["text"], item["country"])
    got = "mismatch" if reason else "ok"
    return (got + (f" ({reason})" if reason else "")), got == item["expect"]


def score_language(item):
    got = bf._page_language(item["text"])
    return got, got == item["expect"]


def score_same_company(item):
    got = bf._name_key(item["a"]) == bf._name_key(item["b"])
    return got, got == item["expect"]


def score_guess_domains(item):
    got = bf._guess_domains(item["name"], item["country"])
    if item.get("expect_empty"):
        return got, got == []
    return got, all(d in got for d in item["expect_contains"])


def score_json(item):
    try:
        got = len(bf._extract_json(item["text"]))
    except ValueError as e:
        got = f"error: {e}"
    return got, got == item["expect"]


SCORERS = {
    "maker": score_maker, "official_site": score_official_site, "not_a_buyer": score_not_a_buyer,
    "country": score_country, "language": score_language, "same_company": score_same_company,
    "guess_domains": score_guess_domains, "json": score_json,
}


def run(doc: dict) -> dict:
    """{section: {"total": n, "right": k, "failures": [(id, expect, got)]}}"""
    out = {}
    for section, scorer in SCORERS.items():
        items = doc["sections"][section]["items"]
        failures = []
        for item in items:
            got, ok = scorer(item)
            if not ok:
                expect = item.get("expect", item.get("expect_contains", "[]" if item.get("expect_empty") else None))
                failures.append((item["id"], expect, got))
        out[section] = {"total": len(items), "right": len(items) - len(failures), "failures": failures}
    total = sum(s["total"] for s in out.values())
    right = sum(s["right"] for s in out.values())
    out["all"] = {"total": total, "right": right, "failures": []}
    return out


def pct(k, n):
    return f"{round(100 * k / n)}%" if n else "n/a"


def table(results: dict) -> list:
    rows = [("Section", "Right", "Total", "Score")]
    for section, s in results.items():
        rows.append((section, str(s["right"]), str(s["total"]), pct(s["right"], s["total"])))
    return rows


def to_markdown(doc: dict, results: dict, verbose: bool) -> str:
    out = [f"# {doc['name']}", "", f"Version {doc['version']}. Recomputed by `python eval/offline_eval.py`; "
           "no search was run and no API key is needed.", "",
           "| Section | Right | Total | Score |", "|---|---|---|---|"]
    for section, s in results.items():
        out.append(f"| {section} | {s['right']} | {s['total']} | {pct(s['right'], s['total'])} |")
    if verbose:
        for section, s in results.items():
            for item_id, expect, got in s["failures"]:
                out.append(f"- {section} {item_id}: expected {expect!r}, got {got!r}")
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", default=CASES_PATH)
    parser.add_argument("--verbose", action="store_true", help="list every failing item")
    parser.add_argument("--markdown", help="also write the report to this file")
    args = parser.parse_args(argv)
    doc = load(args.cases)
    results = run(doc)
    for row in table(results):
        print(f"{row[0]:<16}{row[1]:>7}{row[2]:>8}{row[3]:>8}")
    if args.verbose:
        for section, s in results.items():
            for item_id, expect, got in s["failures"]:
                print(f"  FAIL {section} {item_id}: expected {expect!r}, got {got!r}")
    if args.markdown:
        with open(args.markdown, "w", encoding="utf-8") as f:
            f.write(to_markdown(doc, results, verbose=True))
        print(f"Report written to {args.markdown}")
    return 0 if results["all"]["right"] == results["all"]["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
