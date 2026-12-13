"""The offline scorer must give the same numbers the README and NOTES.md report for the sample.
Run:  python -m pytest tests  (no API key or internet needed)."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "eval"))
import score_results as sr  # noqa: E402

SAMPLE = os.path.join(os.path.dirname(__file__), "..", "sample_result.json")


def test_sample_numbers_match_readme():
    with open(SAMPLE, encoding="utf-8") as f:
        m = sr.score(json.load(f)["companies"])
    assert m == {"companies": 10, "fully_verified": 4, "website_confirmed": 6, "website_by_name_only": 1,
                 "quotes_checked": 10, "quotes_on_page": 6, "possible_manufacturers": 2}


def test_flagged_or_guessed_companies_are_not_fully_verified():
    ok = {"evidence_verified": True, "website_ok": True}
    assert sr.fully_verified(ok)
    assert not sr.fully_verified({**ok, "maker_flag": {"sentence": "fabricamos"}})
    assert not sr.fully_verified({**ok, "website_guessed": True})
    assert not sr.fully_verified({**ok, "evidence_verified": False})


def test_saved_summary_mismatch_is_reported(tmp_path):
    with open(SAMPLE, encoding="utf-8") as f:
        data = json.load(f)
    data["summary"]["fully_verified"] = 9
    path = tmp_path / "result.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert sr.main([str(path)]) == 1
    assert sr.main([SAMPLE]) == 0


def test_cost_and_time_say_not_recorded_instead_of_zero():
    assert sr.cost_and_time({"usage": {"cost": None}, "seconds": None}) == ("not recorded", "not recorded")
    assert sr.cost_and_time({"usage": {"cost": 0.0112, "currency": "$"}, "seconds": 41}) == ("$0.011", "41 s")
