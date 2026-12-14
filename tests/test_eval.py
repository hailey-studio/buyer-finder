"""The expanded evaluation set (eval/cases.json) and its runner. No API key or internet needed."""
import csv
import json
import os
import sys
from collections import Counter

os.environ["BUYER_FINDER_PROVIDER"] = "deepseek"
os.environ.setdefault("DEEPSEEK_API_KEY", "test")
ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "eval"))
import run_eval  # noqa: E402

DOC = run_eval.load_cases()
CASES = DOC["cases"]


def test_case_file_is_valid():
    assert run_eval.check_cases(DOC) == []
    assert 60 <= len(CASES) <= 100


def test_cases_cover_the_planned_markets_and_products():
    regions = Counter(c["region"] for c in CASES)
    assert {"Europe", "Middle East", "Southeast Asia", "Latin America", "North America"} <= set(regions)
    assert all(n >= 5 for n in regions.values()), regions
    europe = {c["country_en"] for c in CASES if c["region"] == "Europe"}
    assert len(europe) >= 8, europe
    categories = Counter(c["category"] for c in CASES)
    for needed in ("machinery", "home", "textiles", "electronics", "food_packaging", "cosmetics_oem"):
        assert categories[needed] >= 5, (needed, categories)
    assert any(c["input_language"] == "zh" for c in CASES)
    # Every case says what a false buyer looks like, and the baseline keeps the two known false buyers
    assert all(c["false_buyers"] and c["counts_as_buyer"] for c in CASES)
    baseline = CASES[0]
    assert baseline["input"] == {**baseline["input"], "product": "stainless steel kitchen hardware", "country": "Spain"}
    assert {k["label"] for k in baseline["known_false_buyers"]} == {"manufacturer", "wrong_country"}


def test_check_cases_finds_mistakes():
    doc = json.loads(json.dumps(DOC))
    doc["cases"][1]["id"] = doc["cases"][0]["id"]
    doc["cases"][2]["country_en"] = "Atlantis"
    doc["cases"][3]["false_buyers"] = []
    problems = run_eval.check_cases(doc)
    assert any("duplicate id" in p for p in problems)
    assert any("Atlantis" in p for p in problems)
    assert any("missing false_buyers" in p for p in problems)


def test_metrics_use_the_apps_definition():
    rows = [
        {"evidence_verified": True, "evidence_level": "page", "website_ok": True},                      # fully verified
        {"evidence_verified": True, "evidence_level": "snippet", "website_ok": True, "website_guessed": True},
        {"evidence_verified": True, "evidence_level": "page", "website_ok": True,
         "maker_flag": {"sentence": "We manufacture hinges.", "url": "https://a.example"}},
        {"evidence_verified": False, "evidence_level": "none", "website_ok": False},
    ]
    m = run_eval.metrics(rows)
    assert m == {"companies": 4, "fully_verified": 1, "website_confirmed": 3, "website_confirmed_pct": 75,
                 "website_guessed": 1, "quotes_checked": 3, "quotes_checked_pct": 75, "quotes_on_page": 2,
                 "possible_manufacturers": 1}
    assert run_eval.metrics([])["companies"] == 0


def test_auto_warnings():
    assert run_eval.auto_warnings({"website": "https://www.volza.com/x"}, "Spain") == ["website is a marketplace or directory"]
    assert run_eval.auto_warnings({"website": "https://fajota.pt"}, "Spain") == ["website domain ends in .pt"]
    assert run_eval.auto_warnings({"website": "https://grupinox.com"}, "Spain") == []


def test_runner_writes_results_and_label_sheet(monkeypatch, tmp_path):
    """The whole run, with the search replaced by a fixed answer."""
    def fake_research(seller, product, country, n=10, usage=None, **kw):
        return [{"name": "Grupinox S.L.", "website": "https://grupinox.com", "source": "https://grupinox.com",
                 "evidence_verified": True, "evidence_level": "page", "fit_score": 4.0}]
    monkeypatch.setattr(run_eval.bf, "research_buyers", fake_research)
    monkeypatch.setattr(run_eval.bf, "verify_websites", lambda cs: [dict(c, website_ok=True) for c in cs])
    assert run_eval.main(["--ids", "BF001", "BF014", "--out", str(tmp_path)]) == 0
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert set(summary["cases"]) == {"BF001", "BF014"}
    assert summary["total"]["fully_verified"] == 2 and summary["total"]["cases_run"] == 2
    with open(tmp_path / "labels.csv", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert [r["case_id"] for r in rows] == ["BF001", "BF014"] and all(r["hand_label"] == "" for r in rows)


def test_runner_keeps_going_when_a_case_fails(monkeypatch, tmp_path):
    def boom(*a, **kw):
        raise ValueError("API key missing")
    monkeypatch.setattr(run_eval.bf, "research_buyers", boom)
    assert run_eval.main(["--limit", "2", "--out", str(tmp_path)]) == 0
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["total"]["cases_failed"] == 2
