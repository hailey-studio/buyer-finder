"""Score saved Buyer Finder results offline. No API key, no internet, no cost.

    python eval/score_results.py                          # scores sample_result.json
    python eval/score_results.py my_search.json other.json
    python eval/score_results.py --markdown eval/REPORT.md # also write a Markdown report

A result file is the JSON the app saves (it has a "companies" list). The script recomputes the same
numbers the app and NOTES.md use, straight from the saved fields, so anyone can check them:

- fully verified buyers: quote found in the source, own website confirmed (not a guess), and no sign
  on the page that the company makes the product itself
- official website confirmed
- quotes checked (on the page itself, or only in the search summary)
- possible manufacturers flagged

It does not run a new search. To run new searches you need an API key (see README).
Cost and time are shown only if the file recorded them."""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_FILE = os.path.join(os.path.dirname(HERE), "sample_result.json")


def fully_verified(c: dict) -> bool:
    """Same rule as the app's summary line (app.py) and NOTES.md."""
    return bool(c.get("evidence_verified") and c.get("website_ok") and not c.get("website_guessed")
                and not c.get("maker_flag"))


def score(companies: list) -> dict:
    n = len(companies)
    count = lambda test: sum(1 for c in companies if test(c))  # noqa: E731
    return {
        "companies": n,
        "fully_verified": count(fully_verified),
        "website_confirmed": count(lambda c: c.get("website_ok")),
        "website_by_name_only": count(lambda c: c.get("website_ok") and c.get("website_guessed")),
        "quotes_checked": count(lambda c: c.get("evidence_verified")),
        "quotes_on_page": count(lambda c: c.get("evidence_verified") and c.get("evidence_level") == "page"),
        "possible_manufacturers": count(lambda c: c.get("maker_flag")),
    }


def pct(k: int, n: int) -> str:
    return f"{round(100 * k / n)}%" if n else "n/a"


def cost_and_time(data: dict) -> tuple:
    usage = data.get("usage") or {}
    cost = usage.get("cost") if isinstance(usage, dict) else None
    cost_txt = f"{usage.get('currency', '$')}{cost:.3f}" if isinstance(cost, (int, float)) else "not recorded"
    secs = data.get("seconds")
    time_txt = f"{secs} s" if isinstance(secs, (int, float)) else "not recorded"
    return cost_txt, time_txt


def report_rows(path: str) -> list:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    m = score(data.get("companies", []))
    n = m["companies"]
    cost_txt, time_txt = cost_and_time(data)
    label = f"{data.get('product', '?')} / {data.get('country', '?')}"
    return [
        ("Search", label),
        ("Companies returned", str(n)),
        ("Fully verified buyers", f"{m['fully_verified']} of {n}"),
        ("Official website confirmed", f"{m['website_confirmed']} of {n} ({pct(m['website_confirmed'], n)}), "
                                       f"{m['website_by_name_only']} matched by name only"),
        ("Quotes checked", f"{m['quotes_checked']} of {n} ({pct(m['quotes_checked'], n)}), "
                           f"{m['quotes_on_page']} on the page itself"),
        ("Possible manufacturers flagged", str(m["possible_manufacturers"])),
        ("Cost of this search", cost_txt),
        ("Time for this search", time_txt),
    ], m, data


def check_against_saved_summary(m: dict, data: dict) -> list:
    """If the file carries the app's own summary, say where the recomputed numbers differ."""
    saved = data.get("summary") or {}
    pairs = (("fully_verified", "fully_verified"), ("website_confirmed", "website_confirmed"),
             ("website_matched_by_name_only", "website_by_name_only"),
             ("possible_manufacturers", "possible_manufacturers"),
             ("evidence_checked", "quotes_checked"), ("evidence_on_page", "quotes_on_page"))
    return [f"{k}: file says {saved[k]}, recomputed {m[ours]}" for k, ours in pairs
            if k in saved and saved[k] != m[ours]]


def to_markdown(blocks: list) -> str:
    out = ["# Buyer Finder offline score", "",
           "Recomputed from saved results by `python eval/score_results.py`. No new search was run.", ""]
    for path, rows, data, mismatches in blocks:
        out += [f"## {os.path.basename(path)}", ""]
        if data.get("note"):
            out += [f"> {data['note']}", ""]
        out += ["| Metric | Value |", "|---|---|"] + [f"| {k} | {v} |" for k, v in rows] + [""]
        out += (["Differences from the summary saved in the file:", ""] + [f"- {x}" for x in mismatches]
                if mismatches else ["Matches the summary saved in the file."]) + [""]
    return "\n".join(out)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="*", default=[DEFAULT_FILE], help="saved result JSON files")
    parser.add_argument("--markdown", help="also write the report to this Markdown file")
    args = parser.parse_args(argv)

    blocks, failed = [], False
    for path in args.files:
        rows, m, data = report_rows(path)
        mismatches = check_against_saved_summary(m, data)
        failed |= bool(mismatches)
        blocks.append((path, rows, data, mismatches))
        print(f"\n{os.path.basename(path)}")
        for k, v in rows:
            print(f"  {k:<32} {v}")
        for x in mismatches:
            print(f"  MISMATCH {x}")
    if args.markdown:
        with open(args.markdown, "w", encoding="utf-8") as f:
            f.write(to_markdown(blocks))
        print(f"\nReport written to {args.markdown}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
