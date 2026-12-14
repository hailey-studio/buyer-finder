"""The offline benchmark (eval/offline_cases.json) must stay at 100%: every item was checked by hand, so a
failure here means a check regressed. No API key or internet needed. December 2026 (round 8)."""
import os
import sys

os.environ["BUYER_FINDER_PROVIDER"] = "deepseek"
os.environ.setdefault("DEEPSEEK_API_KEY", "test")
ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "eval"))
import buyer_finder as bf  # noqa: E402
import offline_eval  # noqa: E402


def test_offline_benchmark_is_all_green():
    results = offline_eval.run(offline_eval.load())
    failures = {s: r["failures"] for s, r in results.items() if r["failures"]}
    assert not failures, failures
    assert results["all"]["total"] >= 200


def test_benchmark_has_every_section_and_both_answers():
    doc = offline_eval.load()
    assert set(doc["sections"]) == set(offline_eval.SCORERS)
    maker = doc["sections"]["maker"]["items"]
    assert {i["expect"] for i in maker} == {"flag", "clear"}
    assert len({i["lang"] for i in maker}) >= 10
    sites = doc["sections"]["official_site"]["items"]
    assert {i["expect"] for i in sites} == {True, False}


# ---------- the behaviours the benchmark made us fix, as small readable examples ----------
def test_R8_accented_and_short_names_match_their_domains():
    assert bf._looks_like_official_site("https://www.hafele.de", "Häfele SE & Co KG")
    assert bf._looks_like_official_site("https://www.muellerbeschlaege.de", "Müller Beschläge GmbH")
    assert bf._looks_like_official_site("https://abctrading.co.th", "ABC Trading Co., Ltd.")
    assert bf._looks_like_official_site("https://en.hettich.com/es", "Hettich Iberia S.L.")
    assert bf._looks_like_official_site("https://www.lkqcorp.com", "LKQ Corporation")


def test_R8_free_hosts_and_long_directory_labels_are_not_official_sites():
    for link in ("https://ferramol.blogspot.com", "https://ferramol.wixsite.com/home", "https://ferramol.business.site",
                 "https://www.ferramol-distributors-spain-directory.com/ferramol"):
        assert not bf._looks_like_official_site(link, "Ferramol"), link
    assert bf._looks_like_official_site("https://ferramolshop.com", "Ferramol")


def test_R8_maker_cues_in_more_languages():
    for text in ("Fabricación propia de guías para cajones.", "Als Hersteller von Möbelbeschlägen beliefern wir den Fachhandel.",
                 "Fabricant français de poignées de meuble.", "Azienda specializzata nella produzione di guide per cassetti.",
                 "Wij produceren scharnieren in onze fabriek.", "Jesteśmy producentem zawiasów meblowych.",
                 "Mobilya menteşeleri üretiyoruz.", "Kami memproduksi engsel di pabrik kami.",
                 "Chúng tôi sản xuất bản lề tại nhà máy ở Bình Dương.", "نحن نصنع المفصلات في مصنعنا."):
        assert bf.maker_sentence(text, "Grupinox S.L."), text
    for text in ("Wij zijn importeur en groothandel van meubelbeslag.", "Jesteśmy dystrybutorem okuć wiodących producentów.",
                 "Kami adalah distributor produsen ternama dari Eropa.", "Avrupa'nın önde gelen üreticilerinin distribütörüyüz."):
        assert bf.maker_sentence(text, "Grupinox S.L.") == "", text


def test_R8_a_semicolon_separates_two_statements():
    text = "Acme Trading is a leading importer of fittings; our supplier Blum is a leading manufacturer of hinges."
    assert bf.maker_sentence(text, "Acme Trading Ltd") == ""


def test_R8_page_language_in_new_markets():
    dutch = ("Wij zijn een bedrijf dat zich richt op de distributie van beslag voor meubels en hout. Onze klanten zijn de "
             "schrijnwerkers en de winkels in de sector en daarom bieden wij een snelle service in het hele land met het "
             "advies dat u van ons verwacht. Neem contact met ons op voor de catalogus en de prijzen.")
    assert bf._page_language(dutch) == "nl"
    assert "Dutch" in bf.country_mismatch("https://acmebeslag.com", dutch, "Spain")
    assert bf.country_mismatch("https://acmebeslag.com", dutch, "Belgium") == ""
    assert "domain ends in .co.nz" in bf.country_mismatch("https://acme.co.nz", "", "Australia")


def test_R8_legal_forms_from_more_countries_are_ignored_in_duplicates():
    pairs = [("Mega Metal San. ve Tic. A.Ş.", "Mega Metal"), ("Herrajes del Norte S.A. de C.V.", "Herrajes del Norte"),
             ("Acme Hardware Pvt. Ltd.", "Acme Hardware Private Limited"), ("Nordic Fittings A/S", "Nordic Fittings ApS"),
             ("Tokyo Kanamono Kabushiki Kaisha", "Tokyo Kanamono K.K.")]
    for a, b in pairs:
        assert bf._name_key(a) == bf._name_key(b), (a, b)
    assert bf._name_key("A Trading") != bf._name_key("B Trading")
    assert bf._name_key("Hinge Masters Ltd") != bf._name_key("Hinge Masters Trading Ltd")


def test_R8_domain_guesses_use_both_spellings_and_descriptive_words():
    assert {"https://fajota.es", "https://fajotaiberica.es"} <= set(bf._guess_domains("Fajota Iberica S.L.", "Spain"))
    assert {"https://muller.de", "https://mueller.de"} <= set(bf._guess_domains("Müller Beschläge GmbH", "Germany"))
    assert "https://abctrading.co.th" in bf._guess_domains("ABC Trading Co., Ltd.", "Thailand")
    assert bf._guess_domains("Hardware Solutions SL", "Spain") == []
    assert len(bf._guess_domains("Al Futtaim Trading LLC", "United Arab Emirates")) <= 10
