"""Run Buyer Finder on the evaluation set and write a sheet to label by hand.

    python eval/run_eval.py --check                 # check the case file only (no API key, no internet)
    python eval/run_eval.py --limit 5               # first 5 cases (needs the API key, like the app)
    python eval/run_eval.py --ids BF001 BF014       # chosen cases
    python eval/run_eval.py                         # all cases (about US$0.01 each on DeepSeek)

Each run goes to eval/runs/<time>/: one JSON file per case, summary.json with the automatic metrics,
and labels.csv with one row per company and an empty hand_label column. Label each company with one of
the labels in cases.json, using the case's counts_as_buyer and false_buyers.
Emails are not drafted: they are not part of the metrics and would only add cost."""
import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import buyer_finder as bf  # noqa: E402

CASES_PATH = os.path.join(HERE, "cases.json")
REQUIRED = ("id", "input", "country_en", "region", "category", "counts_as_buyer", "false_buyers")


def load_cases(path: str = CASES_PATH) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def check_cases(doc: dict) -> list:
    """Problems in the case file, as a list of sentences. Empty means the file is fine."""
    problems, seen = [], set()
    labels = set(doc.get("labels", {}))
    for i, case in enumerate(doc.get("cases", [])):
        cid = case.get("id", f"#{i + 1}")
        missing = [k for k in REQUIRED if not case.get(k)]
        if missing:
            problems.append(f"{cid}: missing {', '.join(missing)}")
            continue
        if cid in seen:
            problems.append(f"{cid}: duplicate id")
        seen.add(cid)
        product, country = case["input"].get("product", ""), case["input"].get("country", "")
        if not product.strip() or not country.strip():
            problems.append(f"{cid}: input needs a product and a country")
        if not isinstance(case["false_buyers"], list):
            problems.append(f"{cid}: false_buyers must be a list")
        # The app must turn the typed country into the English name, and know its domain ending,
        # otherwise the country check on guessed websites is silently skipped for this case
        if bf.COUNTRY_NAMES_EN.get(country.strip(), country.strip()) != case["country_en"]:
            problems.append(f"{cid}: the app does not translate {country!r} to {case['country_en']!r}")
        if case["country_en"].lower() not in bf.COUNTRY_TLDS:
            problems.append(f"{cid}: no domain ending for {case['country_en']} in COUNTRY_TLDS")
        for known in case.get("known_false_buyers", []):
            if known.get("label") not in labels:
                problems.append(f"{cid}: unknown label {known.get('label')!r}")
    return problems


def fully_verified(c: dict) -> bool:
    """The app's north-star test: quote checked, own website confirmed, no sign they make it themselves."""
    return bool(c.get("evidence_verified") and c.get("website_ok") and not c.get("website_guessed")
                and not c.get("maker_flag"))


def auto_warnings(c: dict, country: str) -> list:
    """Things the offline rules can still see in a finished result (a second look, not a verdict)."""
    site, warnings = c.get("website") or "", []
    if site and bf._domain_listed(site, bf.DIRECTORY_DOMAINS):
        warnings.append("website is a marketplace or directory")
    reason = bf.country_mismatch(site, "", country) if site else ""
    if reason:
        warnings.append(f"website {reason}")
    if c.get("maker_flag"):
        warnings.append("possible manufacturer")
    if c.get("websites_rejected"):
        warnings.append("guessed website rejected")
    return warnings


def metrics(companies: list) -> dict:
    """The automatic numbers for one search (the same ones the app and NOTES.md use)."""
    n = len(companies)
    pct = (lambda k: round(100 * k / n) if n else 0)
    website_ok = sum(1 for c in companies if c.get("website_ok"))
    quotes = sum(1 for c in companies if c.get("evidence_verified"))
    return {
        "companies": n,
        "fully_verified": sum(1 for c in companies if fully_verified(c)),
        "website_confirmed": website_ok,
        "website_confirmed_pct": pct(website_ok),
        "website_guessed": sum(1 for c in companies if c.get("website_ok") and c.get("website_guessed")),
        "quotes_checked": quotes,
        "quotes_checked_pct": pct(quotes),
        "quotes_on_page": sum(1 for c in companies if c.get("evidence_level") == "page"),
        "possible_manufacturers": sum(1 for c in companies if c.get("maker_flag")),
    }


LABEL_COLUMNS = ["case_id", "product", "country", "company", "website", "source", "type", "fit_score",
                 "fully_verified", "website_ok", "website_guessed", "evidence_level", "maker_sentence",
                 "auto_warnings", "hand_label", "notes"]


def label_rows(case: dict, companies: list) -> list:
    rows = []
    for c in companies:
        rows.append({
            "case_id": case["id"], "product": case["input"]["product"], "country": case["country_en"],
            "company": c.get("name", ""), "website": c.get("website", ""), "source": c.get("source", ""),
            "type": c.get("type", ""), "fit_score": c.get("fit_score", ""),
            "fully_verified": fully_verified(c), "website_ok": bool(c.get("website_ok")),
            "website_guessed": bool(c.get("website_guessed")), "evidence_level": c.get("evidence_level", "none"),
            "maker_sentence": (c.get("maker_flag") or {}).get("sentence", ""),
            "auto_warnings": "; ".join(auto_warnings(c, case["country_en"])), "hand_label": "", "notes": "",
        })
    return rows


def run_case(case: dict, n: int = 10) -> dict:
    usage = bf.Usage()
    started = time.time()
    inp = case["input"]
    seller = inp.get("seller") or f"A factory in China that makes {inp['product']} for export"
    companies = bf.research_buyers(seller, inp["product"], inp["country"], n=n, usage=usage)
    companies = bf.verify_websites(companies)
    return {"case": case, "companies": companies, "metrics": metrics(companies),
            "seconds": round(time.time() - started), "cost_usd": round(usage.cost, 4)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="only check the case file")
    parser.add_argument("--ids", nargs="*", help="run only these case ids")
    parser.add_argument("--limit", type=int, help="run only the first N cases")
    parser.add_argument("--n", type=int, default=10, help="companies per search (the app's default is 10)")
    parser.add_argument("--cases", default=CASES_PATH, help="path to the case file")
    parser.add_argument("--out", help="output folder (default eval/runs/<time>)")
    args = parser.parse_args(argv)

    doc = load_cases(args.cases)
    problems = check_cases(doc)
    if problems:
        print("\n".join(problems))
        return 1
    cases = doc["cases"]
    print(f"{len(cases)} cases OK")
    if args.check:
        return 0
    if args.ids:
        cases = [c for c in cases if c["id"] in set(args.ids)]
    if args.limit:
        cases = cases[: args.limit]

    out = args.out or os.path.join(HERE, "runs", datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    rows, summary = [], {"provider": bf.PROVIDER, "model": bf.model_name(), "cases": {}}
    for i, case in enumerate(cases, 1):
        print(f"[{i}/{len(cases)}] {case['id']} {case['input']['product']} / {case['input']['country']}", flush=True)
        try:
            result = run_case(case, n=args.n)
        except Exception as e:  # one failed case should not stop the run
            summary["cases"][case["id"]] = {"error": bf.friendly_error(e)}
            print(f"    error: {bf.friendly_error(e)}")
            continue
        with open(os.path.join(out, f"{case['id']}.json"), "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2, default=str)
        summary["cases"][case["id"]] = {**result["metrics"], "seconds": result["seconds"], "cost_usd": result["cost_usd"]}
        rows += label_rows(case, result["companies"])
        m = result["metrics"]
        print(f"    {m['companies']} companies, {m['fully_verified']} fully verified, "
              f"website {m['website_confirmed_pct']}%, quotes {m['quotes_checked_pct']}%")

    done = [m for m in summary["cases"].values() if "error" not in m]
    summary["total"] = {k: sum(m[k] for m in done) for k in
                        ("companies", "fully_verified", "website_confirmed", "website_guessed", "quotes_checked",
                         "quotes_on_page", "possible_manufacturers", "cost_usd")}
    summary["total"]["cases_run"], summary["total"]["cases_failed"] = len(done), len(summary["cases"]) - len(done)
    with open(os.path.join(out, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    with open(os.path.join(out, "labels.csv"), "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=LABEL_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"Saved to {out}. Next: fill in hand_label in labels.csv.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
