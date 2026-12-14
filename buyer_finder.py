"""
Buyer Finder: an AI agent that helps exporters find overseas buyers.

Step 1  research_buyers()  -> searches the web and returns a list of
                              potential importers / distributors.
Step 1b verify_websites()  -> opens every website and flags dead or
                              made-up links.
Step 2  draft_emails()     -> writes a personalised first email to the
                              best-fit companies, in English or the
                              buyer's own language.

Every step also reports its usage, so the app can show what a run cost.
"""

import html
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
import threading
import unicodedata
from dataclasses import dataclass, field

import anthropic

# Which AI to use. Change PROVIDER to switch, no code changes needed.
#   "claude"   -> Claude Haiku 5.5 with Claude's built-in web search
#   "deepseek" -> DeepSeek Flash (V4.1-Flash-1017), with DeepSeek's own Search API
#                 (set BUYER_FINDER_SEARCH=serpapi to use SerpAPI instead)
PROVIDER = os.getenv("BUYER_FINDER_PROVIDER", "deepseek").lower()

SETTINGS = {
    "claude": {
        "model": "claude-haiku-5-5",
        "base_url": None,
        "key_env": "ANTHROPIC_API_KEY",
        # USD; Haiku 5.5 prompts up to 100K tokens; web search is $10 per 1,000 searches
        "currency": "$", "input_per_m": 0.10, "output_per_m": 0.50, "per_search": 0.01,
    },
    "deepseek": {
        "model": "deepseek-flash",
        # DeepSeek accepts the same request format as Claude at this address
        "base_url": "https://api.deepseek.com/anthropic",
        "key_env": "DEEPSEEK_API_KEY",
        # USD, deepseek-flash peak-hour price (off-peak is half); DeepSeek Search is $0.75 per 1,000 searches
        "currency": "$", "input_per_m": 0.30, "output_per_m": 1.20, "per_search": 0.00075,
    },
}


def settings():
    if PROVIDER not in SETTINGS:
        raise ValueError(f"Unknown provider '{PROVIDER}'. Use 'claude' or 'deepseek'.")
    return SETTINGS[PROVIDER]


def model_name():
    return os.getenv("BUYER_FINDER_MODEL") or settings()["model"]


_client = None


def get_client():
    """Create the AI client on first use, for whichever provider is switched on."""
    global _client
    if _client is None:
        cfg = settings()
        key = os.getenv(cfg["key_env"])
        if not key:
            raise ValueError(
                f"API key missing: set {cfg['key_env']}. / 缺少 API 密钥：请设置 {cfg['key_env']}。")
        _client = anthropic.Anthropic(api_key=key, base_url=cfg["base_url"]) if cfg["base_url"] else anthropic.Anthropic(api_key=key)
    return _client


def ask(messages, max_tokens, **kwargs):
    """One model call. DeepSeek's thinking mode is switched off so the whole budget goes to the answer."""
    if PROVIDER == "deepseek":
        kwargs.setdefault("thinking", {"type": "disabled"})
    return get_client().messages.create(model=model_name(), max_tokens=max_tokens, messages=messages, **kwargs)


@dataclass
class Usage:
    """Adds up tokens and searches across all calls in one run."""
    input_tokens: int = 0
    output_tokens: int = 0
    searches: int = 0
    # Several threads add to the same counters at once, so updates go through a lock
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def add(self, response):
        u = getattr(response, "usage", None)
        if u is None:
            return
        tools = getattr(u, "server_tool_use", None)
        with self._lock:
            self.input_tokens += getattr(u, "input_tokens", 0) or 0
            self.output_tokens += getattr(u, "output_tokens", 0) or 0
            self.searches += (getattr(tools, "web_search_requests", 0) or 0) if tools else 0

    def add_search(self, count: int = 1):
        with self._lock:
            self.searches += count

    @property
    def cost(self) -> float:
        cfg = settings()
        return (self.input_tokens * cfg["input_per_m"] / 1e6
                + self.output_tokens * cfg["output_per_m"] / 1e6
                + self.searches * cfg["per_search"])

    @property
    def currency(self) -> str:
        return settings()["currency"]


RESEARCH_PROMPT = """You are a B2B researcher helping a Chinese exporter find buyers abroad.

Seller: {seller}
Product: {product}
Target country: {country}

Use web search to find {n} real companies in {country} that are likely to buy this
product in bulk: importers, distributors, wholesalers or retail chains.
Prefer companies that already sell similar products. Only include companies you
found evidence for in your searches. Do not invent companies, websites or people.
Do not include personal phone numbers or personal email addresses.

For each company, give:
- name
- website (official site, or "" if not found)
- city
- type (importer / distributor / wholesaler / retailer / other)
- what_they_sell (one sentence, in {language})
- why_fit (one sentence, specific to this seller, in {language})
- next_step (one short, practical tip for how to approach this company, in {language})
- sells_same_products (true/false: they already sell or distribute this category of product)
- exact_products (true/false: the evidence names the specific products the seller makes, e.g. "hinges"
  or "drawer slides", not only the general category such as "hardware")
- trade_buyer (true/false: importer, distributor or wholesaler that buys in bulk, not only a shop)
- imports_or_same_material (true/false: there is evidence they import, or sell products of the same material)
- source (the URL where you found it)
- evidence (a short quote, at most 25 words, copied WORD FOR WORD from the source text,
  that shows this company sells or distributes this kind of product; "" if there is none)

Only include companies that BUY or DISTRIBUTE this kind of product. Leave out
manufacturers and suppliers that would compete with the seller, B2B marketplaces
(e.g. Alibaba, Made-in-China), directories and yellow pages, job sites and social media pages.

Every company must have ALL the fields above. Answer each true/false field from the
evidence you have; if you are not sure, use false. The evidence stays in its original language.

Return ONLY a JSON array inside <json></json> tags."""

# For DeepSeek: we search first (SerpAPI), then ask the model to pick buyers from the results.
PICK_PROMPT = RESEARCH_PROMPT.replace(
    "Use web search to find {n} real companies",
    "Below are web search results. From them, pick up to {n} real companies",
).replace(
    "Only include companies you\nfound evidence for in your searches.",
    "Only use companies that appear in these results, and set source to the result's URL.",
) + """

Search results:
{results}"""


EMAIL_PROMPT = """Write a short first email (under 120 words) from this seller to this company.

Seller: {seller}
Product: {product}
Company: {company}

Rules:
- Write the email in {language}.
- Mention one specific thing about the company (from what_they_sell or why_fit).
- One clear ask: a short call or a product catalogue.
- Plain and friendly. No exaggeration, no claims about the seller that are not given above.
- No em dashes (—). Use short sentences instead.
- Start with a subject line: "Subject: ..."
"""


def _text_from(response) -> str:
    """Join all text blocks in a Claude response (search results are skipped)."""
    return "".join(block.text for block in response.content if block.type == "text")


def _loads_lenient(text: str):
    """json.loads, and if that fails, once more without trailing commas ("[{...},]"), a common model slip."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return json.loads(re.sub(r",\s*([\]}])", r"\1", text))


def _extract_json(text: str):
    """Pull the JSON array out of <json>...</json> tags.
    Also copes with a trailing comma, and with text before the list that has its own brackets
    ("see [1] and [2]"): then the first bracket that starts a list of companies is used."""
    match = re.search(r"<json>(.*?)</json>", text, re.DOTALL)
    raw = match.group(1) if match else text
    start, end = raw.find("["), raw.rfind("]")
    if start == -1 or end == -1:
        raise ValueError("The agent did not return a list of companies. Please try again.")
    try:
        data = _loads_lenient(raw[start : end + 1])
    except json.JSONDecodeError as e:
        data = None
        for m in re.finditer(r"\[", raw):
            try:
                candidate = _loads_lenient(raw[m.start() : end + 1])
            except json.JSONDecodeError:
                continue
            if isinstance(candidate, list) and (not candidate or any(isinstance(x, dict) for x in candidate)):
                data = candidate
                break
        if data is None:
            raise ValueError("The agent's answer was cut off or badly formatted. Please try again.") from e
    if not isinstance(data, list):
        raise ValueError("The agent did not return a list of companies. Please try again.")
    return [c for c in data if isinstance(c, dict)]


# Fit score rubric: the model answers four yes/no questions, the code adds up the points.
# The same answers always give the same score, and the app can show why.
# Version 2 (21 Nov 2026): in test 3, 9 of 10 companies scored 5/5 because "sells to businesses" was true
# for almost every distributor and every company started at 1. Now there is no starting point, and one
# point needs the evidence to name the exact products, so scores spread out.
RUBRIC = (("sells_same_products", 2), ("exact_products", 1), ("trade_buyer", 1), ("imports_or_same_material", 1))


def _truthy(value) -> bool:
    return value is True or str(value).strip().lower() in ("true", "yes", "1")


def _rubric_score(company):
    """The points for each "yes" (0 to 5). None if the model gave no rubric answers."""
    if not any(key in company for key, _ in RUBRIC):
        return None
    reasons = [key for key, _ in RUBRIC if _truthy(company.get(key))]
    company["score_reasons"] = reasons
    return float(min(5, sum(points for key, points in RUBRIC if key in reasons)))


def _score(company) -> float:
    """fit_score as a number from 0 to 5, even if the model wrote "4", "4/5", "4 out of 5" or "high"."""
    value = next((company[k] for k in ("fit_score", "score", "fit", "rating", "fitScore")
                  if company.get(k) not in (None, "")), 0)
    if isinstance(value, (int, float)):
        return float(max(0, min(5, value)))
    text = str(value or "").strip().lower()
    match = re.search(r"\d+(\.\d+)?", text)
    if match:
        return float(max(0, min(5, float(match.group()))))
    words = {"very high": 5, "high": 4, "medium": 3, "moderate": 3, "low": 2}
    for word, score in words.items():
        if word in text:
            return float(score)
    return 0.0


# Sites that are never a buyer: marketplaces, directories, social media, job boards.
# Learned from open-source export tools that filter these out before scoring.
NOT_A_BUYER_DOMAINS = (
    "alibaba.com", "aliexpress.", "made-in-china.com", "globalsources.com", "dhgate.com",
    "indiamart.com", "tradeindia.com", "ec21.com", "kompass.com", "europages.",
    "yellowpages", "paginasamarillas", "yelp.", "linkedin.com", "facebook.com",
    "instagram.com", "twitter.com", "x.com", "youtube.com", "tiktok.com",
    "indeed.", "glassdoor.", "wikipedia.org", "amazon.",
    # Marketplaces and supplier directories in other markets (expanded evaluation set, Nov 2026)
    "tradekey.", "exportersindia.", "go4worldbusiness.", "ecplaza.", "tradewheel.", "ebay.", "etsy.",
    "mercadolibre.", "mercadolivre.", "lazada.", "shopee.", "tokopedia.", "noon.com", "jumia.",
    "thomasnet.com", "wlw.", "gelbeseiten.", "pagesjaunes.", "paginegialle.", "goudengids.", "yell.com",
    "hotfrog.", "manta.com",
    # Offline benchmark, Dec 2026: marketplaces, classifieds, job boards and review sites in Africa,
    # South Asia, East Asia and Latin America, and the Chinese wholesale platforms
    "bukalapak.", "blibli.", "flipkart.", "daraz.", "1688.com", "taobao.com", "tmall.com", "jd.com",
    "rakuten.", "temu.", "olx.", "gumtree.", "craigslist.", "dubizzle.", "opensooq.", "zoominfo.", "b2bhint.",
    "trustpilot.", "jobstreet.", "glints.", "naukri.", "bayt.com", "gulftalent.", "jobsdb.", "seek.",
    "trademe.", "konga.", "kilimall.", "jiji.", "pricena.",
    # Retail chains such as Falabella, Americanas or Walmart are NOT listed: a chain that buys in bulk is a buyer.
)

# Free website builders and hosted pages: a company can have a page there, but it is not its own domain,
# so such a link never counts as a confirmed official website (ferramol.blogspot.com is a blog, not ferramol.es).
HOSTED_DOMAINS = (
    "blogspot.", "wordpress.com", "wixsite.com", "wix.com", "weebly.", "squarespace.com", "webnode.",
    "jimdosite.com", "jimdofree.com", "github.io", "business.site", "godaddysites.com", "sites.google.com",
    "yolasite.com", "strikingly.com", "site123.me", "carrd.co", "notion.site", "linktr.ee", "webflow.io",
    "netlify.app", "vercel.app", "pages.dev", "mystrikingly.com", "wordpress.", "tumblr.com", "medium.com",
    "about.me", "wa.me", "t.me", "bit.ly",
)

# Sites that list companies but are not the company's own website (found in real test runs).
DIRECTORY_DOMAINS = NOT_A_BUYER_DOMAINS + (
    "infojobs.", "brandfetch.", "rocketreach.", "prospeo.", "zoominfo.", "construying.",
    "furnscout.", "aecoctrade.", "empresite.", "eleconomista.", "einforma.", "axesor.",
    "infoempresa.", "dnb.com", "crunchbase.", "opencorporates.", "cylex", "infobel.",
    "datoscif.", "iberinform.", "libreborme.", "emis.com", "signalhire.", "apollo.io",
    "lusha.", "kompass.", "google.", "bing.", "maps.", "wikipedia.", "pinterest.",
    # Trade data sites ("top hinge importers in Spain"): they name real importers, but are not their sites
    "volza.", "panjiva.", "importgenius.", "importyeti.", "tradeatlas.", "seair.", "zauba", "52wmb.",
    "tendata.", "bbb.org",
)


def _host(link: str) -> str:
    """The host name of a link, lower case, without "www." and port: "https://www.Micel.es/x" -> "micel.es"."""
    host = urllib.parse.urlparse(link if "//" in link else "https://" + link).netloc.lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def _domain_listed(link: str, domains) -> bool:
    """True if the link's host is one of these sites. Entries are matched on whole name parts, so "x.com"
    matches x.com but not grupinox.com, and "amazon." matches amazon.es but not someamazon.es.
    Entries without a dot ("yellowpages", "cylex") may appear anywhere in the host.
    (Before Nov 2026 this was a plain substring test, which threw away every buyer whose domain ended in
    "x.com", such as stainless steel "inox" distributors.)"""
    host = _host(link or "")
    if not host:
        return False
    for d in domains:
        if "." not in d:
            if d in host:
                return True
        elif d.endswith("."):
            if re.search(rf"(^|\.){re.escape(d)}", host):
                return True
        elif host == d or host.endswith("." + d):
            return True
    return False

LEGAL_WORDS = {"sl", "slu", "sa", "sau", "s", "l", "u", "a", "ltd", "llc", "inc", "gmbh", "srl",
               "spa", "group", "grupo", "co", "company", "the", "de", "y", "and", "del", "la", "el",
               # Common trade words: too generic to prove a domain belongs to this company
               "herrajes", "distribuciones", "distribution", "distribuidora", "comercial", "industrial",
               "industrias", "hardware", "handles", "kitchen", "import", "export", "trading", "international",
               "iberica", "iberia", "spain", "espana", "españa", "fabricados", "suministros", "solutions"}


# German names are often spelt with ae/oe/ue/ss in domains: Müller Beschläge -> muellerbeschlaege.de
_GERMAN_SPELLING = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def _spellings(name: str) -> list:
    """The name in plain letters, and (when it has umlauts) in the ae/oe/ue spelling used in domains.
    Accents of any language are removed with NFKD, so Häfele, Şan Metal and Łódź are read correctly
    (the old table only knew Spanish and French accents and turned "Häfele" into "h fele")."""
    plain = _plain(name)
    forms = [plain]
    if any(ch in name.lower() for ch in "äöüß"):
        forms.append(_plain(name.lower().translate(_GERMAN_SPELLING)))
    return forms


def _words_of(name: str) -> list:
    """All words of a name, lower case, accents removed, brackets dropped: "Al Futtaim Trading (UAE)" ->
    ["al", "futtaim", "trading"]."""
    return re.findall(r"[a-z0-9]+", re.sub(r"\(.*?\)", " ", _plain(name)))


def _name_words(name: str) -> list:
    """Distinctive words in a company name, e.g. "Herrajes Ferramol S.L.U." -> ["ferramol"].
    Words of 4+ letters that are not generic; when the name has none ("ABC Trading Co., Ltd."),
    3-letter words count, so short names and acronyms can still be matched to a domain."""
    words = [w for w in _words_of(name) if w not in LEGAL_WORDS and w not in LEGAL_FORMS]
    long_words = [w for w in words if len(w) >= 4]
    return long_words or [w for w in words if len(w) == 3]


ACCENTS = str.maketrans("áéíóúñüàèòç", "aeiounuaeoc")   # kept for callers that fold short strings

# Words a domain often adds after the company's own name: ferramolgroup.com, lkqcorp.com, grupinoxonline.es
DOMAIN_FILLERS = {"group", "grupo", "corp", "inc", "ltd", "co", "company", "trading", "intl", "international",
                  "global", "online", "shop", "store", "web", "site", "official", "hardware", "herrajes",
                  "industries", "industrial", "solutions", "distribution", "distributors", "distribuidora",
                  "import", "imports", "export", "exports", "supply", "supplies", "tech", "the", "and",
                  "hk", "uk", "usa", "eu", "de", "es", "fr", "it", "mx", "br", "uae", "me", "asia", "europe",
                  "latam", "africa", "sa", "ltda", "srl", "gmbh", "bv", "llc", "pty", "sdn", "pte"}


def _all_name_words(name: str) -> set:
    """Every word in the name, generic ones included, in both spellings, plus the usual domain fillers
    (used to read domains like herrajesmonastil.es or ferramolgroup.com)."""
    words = set()
    for form in _spellings(name):
        words.update(w for w in re.findall(r"[a-z0-9]+", form) if len(w) >= 2)
    return words | DOMAIN_FILLERS


def _made_of(label: str, words: set) -> bool:
    """True if the label can be split entirely into words from the name, e.g. "herrajesmonastil"."""
    if not label:
        return True
    return any(label.startswith(w) and _made_of(label[len(w):], words) for w in words)


def _host_labels(host: str) -> list:
    """The parts of a host that can carry the company's name: "shop.ferramol.co.uk" -> ["shop", "ferramol"].
    The public suffix (co.uk, com.tr, de, ...) is left out."""
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "net", "org", "ac", "gov", "edu", "or", "ne") and len(parts[-1]) == 2:
        parts = parts[:-2]
    else:
        parts = parts[:-1]
    return [p for p in parts if p]


def _looks_like_official_site(link: str, name: str) -> bool:
    """True if the link is not a directory and its domain name is built from the company's own name.
    Accepts monastil.es, herrajesmonastil.es, verdu-herrajes.com, en.hettich.com, muellerbeschlaege.de;
    rejects cauchoverdu.com (another company), ferramol.blogspot.com (a free host, not their domain)
    and ferramol-distributors-spain-directory.com (the name is only the start of a long label)."""
    host = _host(link)
    if not host or _domain_listed(host, DIRECTORY_DOMAINS) or _domain_listed(host, HOSTED_DOMAINS):
        return False
    distinctive = set()
    for form in _spellings(name):
        distinctive.update(_name_words(form))
    distinctive = sorted(distinctive, key=len, reverse=True)
    every = _all_name_words(name)
    for label in _host_labels(host):
        label = label.replace("-", "")
        if not any(w in label for w in distinctive):
            continue
        if _made_of(label, every):
            return True
        # The label starts with a distinctive word and only a short tail follows (ferramolshop, grupinox2000)
        if any(label.startswith(w) and len(w) >= 5 and len(label) - len(w) <= 8 for w in distinctive):
            return True
    return False


def _domain_in_path(link: str) -> str:
    """Directory pages like brandfetch.com/micel.es carry the real domain in the path."""
    first = urllib.parse.urlparse(link).path.strip("/").split("/")[0]
    return f"https://{first}" if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", first or "") else ""


def check_given_websites(companies: list) -> None:
    """The model sometimes puts a directory or a reseller's page in the website field.
    Keep a website only if it looks like the company's own; otherwise clear it so it gets looked up."""
    for c in companies:
        site, name = c.get("website") or "", c.get("name", "")
        if not site or _looks_like_official_site(site, name):
            continue
        fixed = _domain_in_path(site)
        c["website"] = fixed if fixed and _looks_like_official_site(fixed, name) else ""


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9áéíóúñü]+", " ", (text or "").lower()).strip()


BROWSER_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                                 "(KHTML, like Gecko) Chrome/120 Safari/537.36"}


def _fetch_text(url: str, timeout: int = 8) -> str:
    """Download a page and return its visible text as written (one line per block). "" if it can't be opened.
    Callers that compare words use _fold() on it; the original is kept so a sentence can be shown to the user."""
    if not (url or "").startswith(("http://", "https://")):
        return ""
    lenient = ssl.create_default_context()
    lenient.check_hostname = False
    lenient.verify_mode = ssl.CERT_NONE
    try:
        request = urllib.request.Request(url, headers=BROWSER_HEADERS)
        with urllib.request.urlopen(request, timeout=timeout, context=lenient) as r:
            raw = r.read(600_000).decode("utf-8", "ignore")
    except Exception:
        return ""
    raw = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw)
    # Block tags become line breaks, so headings and paragraphs stay separate sentences
    raw = re.sub(r"(?i)<(br|/p|/div|/h[1-6]|/li|/td|/tr|/title|/section|/header|/footer)\b[^>]*>", "\n", raw)
    text = html.unescape(re.sub(r"(?s)<[^>]+>", " ", raw))
    return re.sub(r"[ \t\r\f\v]+", " ", text)


def _fold(text: str) -> str:
    """Lower case, accents removed: the form used to compare quotes and names with a page."""
    return (text or "").lower().translate(ACCENTS)


def _quote_pieces(evidence: str) -> list:
    # The model often joins pieces of the page with "...": every piece must be found
    pieces = [_normalize(p.translate(ACCENTS)) for p in re.split(r"\.\.\.|…", evidence or "")]
    return [p for p in pieces if p]


def _check_evidence(companies: list, results: list) -> None:
    """Check every quote, and record how it was checked:
    "page"    = found word for word on the source page itself (the page was opened)
    "snippet" = the page could not be opened, but the quote is in the search result summary of that page
    "none"    = not found, so it may be the AI's own wording.
    evidence_verified is True for "page" and "snippet"; the app shows which one."""
    by_link = {r["link"]: _normalize(f"{r['title']} {r['snippet']}".translate(ACCENTS)) for r in results}

    def check(c):
        pieces = _quote_pieces(c.get("evidence", ""))
        level = "none"
        if pieces and sum(len(p) for p in pieces) >= 12:
            raw_page = _fetch_text(c.get("source", ""))
            page = _normalize(_fold(raw_page))
            # The page is already open: look for signs that the company makes this itself
            own_site = _looks_like_official_site(c.get("source", ""), c.get("name", ""))
            flag_maker(c, raw_page, c.get("source", ""), about_company_only=not own_site)
            if page and all(p in page for p in pieces):
                level = "page"
            elif all(p in by_link.get(c.get("source"), "") for p in pieces):
                level = "snippet"
        c["evidence_level"] = level
        c["evidence_verified"] = level != "none"

    if companies:
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(check, companies))


COUNTRY_TLDS = {
    "spain": "es", "españa": "es", "西班牙": "es", "mexico": "mx", "méxico": "mx", "墨西哥": "mx",
    "germany": "de", "德国": "de", "france": "fr", "法国": "fr", "italy": "it", "意大利": "it",
    "portugal": "pt", "葡萄牙": "pt", "netherlands": "nl", "荷兰": "nl", "poland": "pl", "波兰": "pl",
    "united kingdom": "co.uk", "uk": "co.uk", "英国": "co.uk", "brazil": "com.br", "巴西": "com.br",
    "chile": "cl", "智利": "cl", "colombia": "co", "哥伦比亚": "co", "india": "in", "印度": "in",
    "saudi arabia": "sa", "沙特": "sa", "沙特阿拉伯": "sa", "turkey": "com.tr", "土耳其": "com.tr",
    "australia": "com.au", "澳大利亚": "com.au", "japan": "jp", "日本": "jp", "vietnam": "vn", "越南": "vn",
    # Added with the expanded evaluation set (Nov 2026), so every test country gets local domain guesses
    # and the country check. US companies almost all use .com, so .com is the "local" ending there.
    "united states": "com", "usa": "com", "us": "com", "美国": "com", "canada": "ca", "加拿大": "ca",
    "united arab emirates": "ae", "uae": "ae", "阿联酋": "ae", "qatar": "qa", "卡塔尔": "qa",
    "kuwait": "com.kw", "科威特": "com.kw", "egypt": "com.eg", "埃及": "com.eg",
    "indonesia": "co.id", "印度尼西亚": "co.id", "印尼": "co.id", "thailand": "co.th", "泰国": "co.th",
    "malaysia": "com.my", "马来西亚": "com.my", "philippines": "com.ph", "菲律宾": "com.ph",
    "singapore": "com.sg", "新加坡": "com.sg", "argentina": "com.ar", "阿根廷": "com.ar",
    "peru": "com.pe", "秘鲁": "com.pe", "belgium": "be", "比利时": "be", "austria": "at", "奥地利": "at",
    "switzerland": "ch", "瑞士": "ch", "sweden": "se", "瑞典": "se", "denmark": "dk", "丹麦": "dk",
    "ireland": "ie", "爱尔兰": "ie", "greece": "gr", "希腊": "gr", "romania": "ro", "罗马尼亚": "ro",
    "czech republic": "cz", "czechia": "cz", "捷克": "cz", "south africa": "co.za", "南非": "co.za",
    # Dec 2026: the 100-case set adds Africa, South Asia, East Asia and Oceania
    "nigeria": "com.ng", "尼日利亚": "com.ng", "kenya": "co.ke", "肯尼亚": "co.ke", "morocco": "ma", "摩洛哥": "ma",
    "ghana": "com.gh", "加纳": "com.gh", "new zealand": "co.nz", "新西兰": "co.nz", "pakistan": "com.pk",
    "巴基斯坦": "com.pk", "bangladesh": "com.bd", "孟加拉国": "com.bd", "孟加拉": "com.bd", "sri lanka": "lk",
    "斯里兰卡": "lk", "south korea": "co.kr", "korea": "co.kr", "韩国": "co.kr", "hong kong": "com.hk",
    "香港": "com.hk", "taiwan": "com.tw", "台湾": "com.tw", "norway": "no", "挪威": "no", "finland": "fi",
    "芬兰": "fi", "hungary": "hu", "匈牙利": "hu", "israel": "co.il", "以色列": "co.il", "jordan": "jo", "约旦": "jo",
    "oman": "om", "阿曼": "om", "bahrain": "bh", "巴林": "bh", "russia": "ru", "俄罗斯": "ru", "ukraine": "ua",
    "乌克兰": "ua", "kazakhstan": "kz", "哈萨克斯坦": "kz", "uzbekistan": "uz", "乌兹别克斯坦": "uz",
}


# ---------- Does the page say they make this themselves? (round 7) ----------
# The model's "type" field said "distributor" for a company whose own homepage says
# "FERRAMOL, desde 1979, diseña y fabrica tiradores y pomos". So the page text is checked too.
# Patterns run on text that is lower case with all accents removed.
# A word between "is a" and "manufacturer" may be an adjective ("a leading Italian manufacturer"), but not a
# trade role or a preposition: "Vertriebspartner führender Hersteller", "distributeur du fabricant",
# "the exclusive distributor of manufacturer X" are distributors talking about their suppliers (Nov 2026).
_NOT_ROLE = (r"(?!(?:distribu|import|export|agent|agenz|represent|rappresent|vertret|vertrieb|partner|resell|"
             r"revend|rivend|handel|handl|dealer|wholesal|grossist|grossh|supplier|fournisseur|fornitor|"
             r"lieferant|stockist|retail)\w*\s)")
_NOT_PREP = r"(?!(?:for|of|by|from|with|del|dei|degli|delle|des|du|di|da|von|vom|fur|mit|per|para|pour|van|de)\s)"
_ADJ = rf"{_NOT_ROLE}{_NOT_PREP}\w+\s+"

MAKER_CUES = [re.compile(p) for p in (
    # Spanish / Portuguese
    r"\bfabricamos\b", r"\bproduzimos\b", r"\bproducimos\b",
    r"\b(disena|disenamos|desarrolla|desarrollamos|produce|producimos|crea|creamos|concebe)\s+y\s+fabrica(mos)?\b",
    r"\bsomos\s+(una\s+empresa\s+|uma\s+empresa\s+|los\s+|unos\s+)?(fabricantes?|productores?)\b",
    r"\b(nuestra|nuestras|nossa|nossas|propia|propias|propria)\s+(fabrica|fabricas|planta\s+de\s+produccion)\b",
    r"\bfabrica(cao|cion)?\s+(propia|propria)\b",   # "fábrica propia", "fabricación propia", "fabricação própria"
    r"\b(empresa|compania)\s+(es\s+)?fabricante\b", r"\be\s+uma?\s+(empresa\s+)?fabricante\b",
    r"\b(la\s+empresa|la\s+compania|a\s+empresa)\s+fabrica\b",
    r"\b(dedica-se|dedicamo-nos|se\s+dedica)\b[^.]{0,60}\b(ao\s+fabrico|a\s+la\s+fabricacion|a\s+fabricar)\b",
    r"\bespecializad[ao]s?\s+(en\s+la|na|no)\s+(fabricacion|produccion|producao|fabrico|fabricacao)\b",
    # German
    r"\bwir\s+(fertigen|produzieren|entwickeln\s+und\s+(fertigen|produzieren))\b", r"\bwir\s+stellen\b[^.]{0,60}\bher\b",
    r"\b(eigene|eigener|eigenen)\s+(herstellung|fertigung|produktion)\b",
    r"\bwir\s+sind\s+(ein|eine|einer\s+der)?\s*(" + _ADJ + r"){0,2}hersteller\b",
    r"\bunsere?\s+(fabrik|fertigung|produktionsstatte)\b", r"\bals\s+hersteller\b",
    r"\bspezialisiert\s+auf\s+die\s+(herstellung|fertigung|produktion)\b",
    # French
    r"\bnous\s+(fabriquons|produisons|concevons\s+et\s+fabriquons)\b", r"\bnotre\s+usine\b",
    r"\bnous\s+sommes\s+(un\s+)?(" + _ADJ + r"){0,2}fabricant\b",
    r"\b(concoit|developpe|cree|produit)\s+et\s+fabrique\b",
    r"\bspecialisee?s?\s+dans\s+la\s+(fabrication|production|conception\s+et\s+la\s+fabrication)\b",
    # Italian
    r"\b(fabbrichiamo|produciamo)\b", r"\b(il\s+)?nostro\s+stabilimento\b", r"\bnostra\s+(fabbrica|produzione)\b",
    r"\bsiamo\s+(un\s+|una\s+|un')?(" + _ADJ + r"){0,2}(produttori?|fabbricanti?|azienda\s+produttrice)\b",
    r"\bspecializzat[aio]\s+nella\s+(produzione|fabbricazione|realizzazione)\b", r"\bproduzione\s+propria\b",
    # English
    r"\bwe\s+(design\s+and\s+|develop\s+and\s+)?(manufacture|produce|fabricate)\b", r"\bmanufacture\s+our\b",
    r"\bwe\s+have\s+been\s+(manufacturing|producing)\b",
    r"\bour\s+(own\s+)?(factory|factories|manufacturing\s+(plant|facility|facilities|site)|production\s+"
    r"(plant|plants|facility|facilities|site|sites|line|lines))\b",
    r"\bour\s+own\s+(facility|facilities|plant|workshop|mill|foundry|forge)\b",
    r"\bwe\s+are\s+(a|an|the)\s+(" + _ADJ + r"){0,3}manufacturer\b",
    r"\bwe\s+are\s+one\s+of\s+the\s+(" + _ADJ + r"){0,3}(manufacturers|producers)\b",
    r"\bin-house\s+(production|manufacturing)\b",
    r"\bwe\s+speciali[sz]e\s+in\s+(the\s+)?(manufacture|manufacturing|production)\s+of\b",
    r"\b(family[- ]owned|family[- ]run|independent|specialist)\s+manufacturer\s+of\b",
    # Dutch
    r"\bwij\s+(produceren|fabriceren|vervaardigen|ontwikkelen\s+en\s+produceren)\b",
    r"\b(onze|eigen)\s+(fabriek|productie|productiefaciliteit)\b",
    r"\bwij\s+zijn\s+(een\s+)?(\w+\s+){0,2}(fabrikant|producent)\b",
    # Polish
    r"\bprodukujemy\b", r"\bjestesmy\s+(\w+\s+){0,2}producentem\b", r"\b(nasza|w[lł]asna|w[lł]asnej)\s+(fabryka|fabryce|produkcja|produkcji)\b",
    # Turkish
    r"\buretiyoruz\b", r"\bimal\s+ediyoruz\b", r"\buretici\s+firma\b", r"\bimalatc[iı]\s+firma\b", r"\bfabrikam[iı]z\b",
    r"\bkendi\s+uretim(imiz)?\b",
    # Indonesian / Malay
    r"\bkami\s+(memproduksi|membuat|mengeluarkan|mengilang)\b", r"\b(pabrik|kilang)\s+kami\b",
    # Vietnamese (accents removed: "chúng tôi sản xuất" -> "chung toi san xuat")
    r"\bchung\s+toi\s+(san\s+xuat|che\s+tao|truc\s+tiep\s+san\s+xuat)\b", r"\bnha\s+may\s+(cua\s+)?chung\s+toi\b",
    r"\bla\s+nha\s+san\s+xuat\b",
    # Arabic
    r"نحن\s+نصنع", r"نقوم\s+بتصنيع", r"مصنعنا", r"شركة\s+مصنعة", r"نحن\s+مصنعون",
    # A heading that starts with "Factory of ..." / "Manufacturers of ..." (weakest, so last)
    r"^(fabrica|fabricantes?|manufacturers?|producers?|hersteller|fabricants?|produttori?|fabrikant|producent)"
    r"(\s+(and|et|und|e|y)\s+\w+|\s+\w+)?\s+(de|of|von|fur|di|d'|van)\b",
)]

# "X is a manufacturer" can be about anyone: on a distributor's own site it is often a supplier brand
# ("Hettich is a leading manufacturer of hinges"). These count only in a sentence that names the company.
NAMED_MAKER_CUES = [re.compile(p) for p in (
    r"\b(ist|sind)\s+(ein|eine|einer\s+der)?\s*(" + _ADJ + r"){0,2}hersteller\b",
    r"\b(sommes|est)\s+(un\s+)?(" + _ADJ + r"){0,2}fabricant\b",
    r"\b(is|are)\s+(a|an|the)\s+(" + _ADJ + r"){0,3}manufacturer\b",
    r"\b(is|are)\s+one\s+of\s+the\s+(" + _ADJ + r"){0,3}(manufacturers|producers)\b",
    # Dutch, Polish, Turkish, Indonesian: "X is een fabrikant van", "X jest producentem", "X üreticisidir",
    # "X adalah produsen" are about whoever the sentence names (often a supplier brand on a distributor's site)
    r"\bis\s+(een\s+)?(\w+\s+){0,2}(fabrikant|producent)\b", r"\bjest\s+(\w+\s+){0,2}producentem\b",
    r"\bureticisi(dir)?\b",
    r"\b(adalah|merupakan)\s+((?!(?:distributor|importir|agen|pemasok|supplier|penyalur|pengedar)\w*\s)\w+\s+){0,2}(produsen|pengeluar|pengilang)\b",
)]
# "The company is a leading manufacturer" / "Unser Unternehmen ist Hersteller" is about the company itself
SELF_REFERENCE = re.compile(r"\b(the|our|this)\s+(company|firm|group|business)\b|\b(unser|unsere|das)\s+unternehmen\b"
                            r"|\b(la|notre|cette|l')\s*(societe|entreprise)\b|\b(la\s+nostra|l')\s*azienda\b")

# They have the product made for them under their own brand: that is an OEM buyer, not a manufacturer.
OEM_BUYER_CUES = [re.compile(p) for p in (
    r"\bmandamos\s+(a\s+)?fabricar\b", r"\bencargamos\b[^.]{0,40}\bfabrica", r"\bfabricad[oa]s?\s+para\s+(nosotros|nos)\b",
    r"\b(manufactured|made|produced)\s+for\s+us\b", r"\bhave\b[^.]{0,40}\b(made|manufactured|produced)\s+(under|to|for)\s+our\b",
    r"\b(lassen|liessen)\b[^.]{0,60}\b(fertigen|herstellen|produzieren)\b", r"\bfur\s+uns\s+(gefertigt|hergestellt|produziert)\b",
    r"\bfaisons\s+fabriquer\b", r"\bfabriques?\s+pour\s+nous\b", r"\bfacciamo\s+(produrre|fabbricare)\b",
    r"\b(prodotti|fabbricati)\s+per\s+noi\b",
)]


def _plain(text: str) -> str:
    """Lower case with every accent removed (also ã, ê, ü), for pattern matching in any language."""
    decomposed = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _sentences(text: str) -> list:
    """Split page text into sentences and headings (line breaks, full stops, "|" separators in titles)."""
    text = html.unescape(re.sub(r"<[^>]+>", "\n", text or ""))   # in case raw HTML is passed in
    parts = re.split(r"\n+|(?<=[.!?;])\s+|\s\|\s", text)
    return [re.sub(r"\s+", " ", p).strip() for p in parts if p and p.strip()]


def maker_sentence(text: str, name: str = "", about_company_only: bool = False) -> str:
    """The first sentence in which the page says the company makes things itself, or "".
    about_company_only: the page is someone else's (a directory, a reseller), so only sentences
    that name the company count. A sentence next to an OEM cue ("mandamos a fabricar ... bajo nuestra
    marca", "made for us") is ignored: they have products made for them, so they are buyers."""
    sentences = _sentences(text)
    plain = [_plain(s) for s in sentences]
    words = [_plain(w) for w in _name_words(name)] if name else []

    def names_company(s):
        return any(re.search(rf"\b{re.escape(w)}\b", s) for w in words)

    def about_itself(s):
        return names_company(s) or SELF_REFERENCE.search(s)
    # Cues that need the company's name: with no usable name, they count anywhere (as before)
    cues = [(c, False) for c in MAKER_CUES[:-1]] + [(c, bool(words)) for c in NAMED_MAKER_CUES] + [(MAKER_CUES[-1], False)]
    for cue, needs_subject in cues:
        for i, s in enumerate(plain):
            if not cue.search(s):
                continue
            if about_company_only and not names_company(s):
                continue
            if needs_subject and not about_itself(s):
                continue
            nearby = " ".join(plain[max(0, i - 1): i + 2])
            if any(oem.search(nearby) for oem in OEM_BUYER_CUES):
                continue
            return sentences[i][:300]
    return ""


def flag_maker(company: dict, text: str, url: str, about_company_only: bool = False) -> bool:
    """If the page says the company makes this itself, record the sentence in maker_flag.
    A flagged company keeps its place in the list (the page may be wrong, or they may also import),
    but it loses the trade_buyer point and the app does not count it as fully verified."""
    if company.get("maker_flag") or not text:
        return bool(company.get("maker_flag"))
    sentence = maker_sentence(text, company.get("name", ""), about_company_only)
    if not sentence:
        return False
    company["maker_flag"] = {"sentence": sentence, "url": url}
    reasons = company.get("score_reasons")
    if isinstance(reasons, list) and "trade_buyer" in reasons:
        company["score_reasons"] = [r for r in reasons if r != "trade_buyer"]
        company["fit_score"] = float(min(5, sum(p for k, p in RUBRIC if k in company["score_reasons"])))
        company["intent"] = TIERS.get(round(company["fit_score"]), "Low / 低")
    return True


# ---------- Is a guessed website in the right country? (round 7) ----------
# fajota.com was accepted for "Fajota Iberica SL" (Spain) because the name matched, but it is a
# Portuguese manufacturer: Portuguese text, +351 phone number, postal code 3754-909 Águeda.
GENERIC_TLDS = {"com", "net", "org", "eu", "info", "biz", "io", "co", "shop", "store", "online", "site", "global"}
TLD_LANGS = {"es": {"es", "ca"}, "mx": {"es"}, "cl": {"es"}, "co": {"es"}, "pt": {"pt"}, "com.br": {"pt"},
             "de": {"de"}, "fr": {"fr"}, "it": {"it"}, "co.uk": {"en"}, "in": {"en"}, "com.au": {"en"},
             "com.ar": {"es"}, "com.pe": {"es"}, "at": {"de"}, "ch": {"de", "fr", "it"}, "ca": {"en", "fr"},
             "com": {"en", "es"}, "ie": {"en"}, "co.za": {"en"},
             # Dec 2026: Dutch, Polish, Turkish, Indonesian/Malay and Vietnamese pages are now recognised too
             "nl": {"nl"}, "be": {"fr", "nl", "de"}, "pl": {"pl"}, "com.tr": {"tr"}, "co.id": {"id"},
             "com.my": {"en", "id"}, "vn": {"vi"},
             # Markets whose own languages can't be detected here (Arabic, Thai, Japanese, ...): a page in
             # one of the languages above still points to another country.
             "ae": {"en"}, "sa": {"en"}, "qa": {"en"}, "com.kw": {"en"}, "com.eg": {"en"}, "co.th": {"en"},
             "com.ph": {"en"}, "com.sg": {"en"}, "jp": {"en"}, "co.kr": {"en"}, "com.hk": {"en"}, "com.tw": {"en"},
             "co.nz": {"en"}, "com.ng": {"en"}, "co.ke": {"en"}, "com.gh": {"en"}, "ma": {"fr"}, "com.pk": {"en"},
             "com.bd": {"en"}, "lk": {"en"}, "co.il": {"en"}, "jo": {"en"}, "om": {"en"}, "bh": {"en"},
             "se": {"en"}, "dk": {"en"}, "no": {"en"}, "fi": {"en"}, "gr": {"en"}, "ro": {"en"}, "cz": {"en"},
             "hu": {"en"}, "ru": {"en"}, "ua": {"en"}, "kz": {"en"}, "uz": {"en"}}
PHONE_CODES = {"es": "34", "pt": "351", "mx": "52", "de": "49", "fr": "33", "it": "39", "com.br": "55",
               "co.uk": "44", "nl": "31", "pl": "48", "cl": "56", "co": "57", "in": "91", "sa": "966",
               "com.tr": "90", "com.au": "61", "jp": "81", "vn": "84",
               "ae": "971", "qa": "974", "com.kw": "965", "com.eg": "20", "co.id": "62", "co.th": "66",
               "com.my": "60", "com.ph": "63", "com.sg": "65", "com.ar": "54", "com.pe": "51", "be": "32",
               "at": "43", "ch": "41", "se": "46", "dk": "45", "ie": "353", "gr": "30", "ro": "40",
               "cz": "420", "co.za": "27",
               "com.ng": "234", "co.ke": "254", "ma": "212", "com.gh": "233", "co.nz": "64", "com.pk": "92",
               "com.bd": "880", "lk": "94", "co.kr": "82", "com.hk": "852", "com.tw": "886", "no": "47",
               "fi": "358", "hu": "36", "co.il": "972", "jo": "962", "om": "968", "bh": "973", "ru": "7",
               "ua": "380", "kz": "7", "uz": "998", "com": "1", "ca": "1"}
POSTAL_PATTERNS = {"pt": r"\b\d{4}-\d{3}\b", "com.br": r"\b\d{5}-\d{3}\b"}
LANG_NAMES = {"es": "Spanish", "pt": "Portuguese", "de": "German", "fr": "French", "it": "Italian", "en": "English",
              "nl": "Dutch", "pl": "Polish", "tr": "Turkish", "id": "Indonesian or Malay", "vi": "Vietnamese"}
# Short words that appear in one language and not in its neighbours (no "la", "de", "a", "con", "una", "e").
# Accents are removed before matching, so "für" is "fur" and "są" is "sa"... which is why "sa" is not used.
STOPWORDS = {
    "es": {"el", "los", "las", "del", "y", "es", "al", "por", "nuestro", "nuestra", "nuestros", "su", "sus", "muy",
           "hasta", "tambien", "usted", "ustedes", "nuestras"},
    "pt": {"o", "os", "do", "da", "dos", "das", "e", "com", "uma", "em", "na", "ao", "nao", "sao", "nossa", "nosso",
           "nossos", "nossas", "voce", "isso", "pelo", "pela", "tambem", "aos"},
    "de": {"der", "die", "das", "und", "mit", "fur", "ist", "wir", "unsere", "ein", "eine", "von", "zu", "auf",
           "sie", "sich", "nicht", "auch", "bei", "oder", "wird", "werden", "ihre", "ihnen", "uns", "dem"},
    "fr": {"le", "les", "des", "et", "avec", "pour", "est", "nous", "notre", "du", "sur", "dans", "vous",
           "une", "aux", "sont", "votre", "vos", "pas", "tout", "toute", "ainsi", "donc", "chez"},
    "it": {"il", "gli", "della", "delle", "per", "sono", "nostro", "nostra", "che", "di", "anche", "nostri",
           "nostre", "dei", "degli", "nel", "nella", "alla", "questo", "questa", "tutto", "tutti", "siamo"},
    "en": {"the", "and", "with", "for", "our", "we", "is", "of", "to", "you", "are", "that", "this", "your",
           "from", "have", "which", "been", "their", "they", "what", "who"},
    "nl": {"het", "een", "van", "wij", "onze", "voor", "met", "zijn", "ook", "bij", "dat", "niet",
           "uw", "wordt", "worden", "heeft", "naar", "aan", "deze", "ons", "daarom", "graag"},
    "pl": {"w", "z", "nie", "jest", "oraz", "dla", "sie", "przez", "nasze", "nasza", "nasz", "naszymi",
           "jako", "ktore", "ktory", "tym", "tego", "lub", "jak", "od", "po", "panstwa", "panstwu", "dlatego"},
    "tr": {"ve", "bir", "ile", "icin", "olarak", "gibi", "kadar", "olan", "tum", "sonra", "cok", "daha", "bu",
           "ise", "ama", "veya", "bizim", "sizin", "biz", "siz", "bizden", "bizimle"},
    "id": {"dan", "yang", "untuk", "dengan", "kami", "adalah", "ini", "dari", "pada", "juga", "atau", "tidak",
           "sebagai", "telah", "anda", "itu", "akan", "dalam", "oleh", "serta", "sudah", "bisa", "lebih"},
    "vi": {"va", "cua", "cac", "trong", "cho", "nhung", "khong", "mot", "san", "pham", "cong", "ty",
           "chung", "toi", "duoc", "ban", "hang", "den", "theo", "tai", "nhu", "nay", "khach", "vay"},
}


def _page_language(text: str) -> str:
    """The language most of the page is written in, or "" if there is not enough text to tell.
    Needs at least 8 stopword hits (about 60 words of running text) and a clear lead over the runner-up."""
    # Vietnamese đ and Polish ł have no accent to strip, so they are mapped by hand
    tokens = re.findall(r"[a-z]+", _plain(text).replace("đ", "d").replace("ł", "l"))
    counts = {lang: sum(1 for t in tokens if t in words) for lang, words in STOPWORDS.items()}
    ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
    (top, n1), (_, n2) = ranked[0], ranked[1]
    return top if n1 >= 8 and n1 >= 1.5 * n2 else ""


def country_mismatch(url: str, text: str, country: str) -> str:
    """Why a guessed website looks like a company in another country, or "" if nothing points that way.
    Checks the domain ending, the page language and phone/postal codes in the address."""
    target = COUNTRY_TLDS.get((country or "").strip().lower())
    if not target:
        return ""
    host = urllib.parse.urlparse(url if "//" in url else "https://" + url).netloc.lower().split(":")[0]
    reasons = []
    known = set(COUNTRY_TLDS.values()) | {"uk", "br", "tr", "au", "at", "ch", "be", "ar", "pe", "cn", "us"}
    suffix = next((t for t in sorted(known, key=len, reverse=True) if host.endswith("." + t)), "")
    # .pe and .com.pe, .uk and .co.uk are the same country; for the US, .us counts as local too
    same = suffix.split(".")[-1] == target.split(".")[-1] or (target == "com" and suffix == "us")
    if suffix and not same and suffix not in GENERIC_TLDS:
        reasons.append(f"domain ends in .{suffix}")
    lang = _page_language(text)
    if lang and lang != "en" and target in TLD_LANGS and lang not in TLD_LANGS[target]:
        reasons.append(f"page is in {LANG_NAMES[lang]}")
    # Address: phone numbers and postal codes of another country, and none of the target country.
    # One foreign phone number alone is not enough (a Spanish company can list its Italian branch),
    # so it takes two foreign numbers, or a foreign number plus a foreign postal code.
    found = re.findall(r"\+ ?(\d{2,3})\)?[ .\-]?\(?\d{2,}", text or "")
    foreign = [code for code in found if code in PHONE_CODES.values() and code != PHONE_CODES.get(target)]
    postal = [m.group() for tld, p in POSTAL_PATTERNS.items() if tld != target for m in [re.search(p, text or "")] if m]
    if PHONE_CODES.get(target) not in found and len(foreign) + len(postal) >= 2 and foreign:
        reasons.append("address " + ", ".join([f"+{c}" for c in dict.fromkeys(foreign)] + postal))
    return "; ".join(reasons)


def _mentions_company(text: str, name: str) -> bool:
    """Check that the distinctive words of the company name appear in the page text.
    Used for guessed domains, so a parked page or another company is not accepted."""
    words = [w.translate(ACCENTS) for w in _name_words(name)]
    text = _fold(text)
    if not words or not text:
        return False
    if any(p in text for p in ("domain is for sale", "dominio en venta", "buy this domain", "parked")):
        return False
    # Every distinctive word must appear (up to two), so "almir.es" of another Almir is not accepted
    return all(w in text for w in dict.fromkeys(words[:2]))


def _guess_domains(name: str, country: str) -> list:
    """Likely domains built only from the company name, e.g. "Fajota Iberica S.L." -> fajota.es,
    fajotaiberica.es, fajota-iberica.es; "Al Futtaim Trading LLC" -> futtaim.ae, alfuttaim.ae, al-futtaim.ae;
    "Müller Beschläge GmbH" -> muller.de and mueller.de (both spellings). Legal forms (S.L., LLC, GmbH) are
    never part of a domain; descriptive words (Iberica, Trading) sometimes are, so both versions are tried."""
    labels = []
    for form in _spellings(name):
        distinctive = _name_words(form)
        if not distinctive:
            continue
        words = [w for w in re.findall(r"[a-z0-9]+", form) if w not in LEGAL_FORMS and len(w) >= 2]
        core = [w for w in words if w not in LEGAL_WORDS or w in distinctive]
        labels += [distinctive[0], "".join(distinctive), "".join(core), "-".join(core), "".join(words), "-".join(words)]
    if not labels:
        return []
    tld = COUNTRY_TLDS.get(country.strip().lower())
    tlds = [tld, "com"] if tld and tld != "com" else ["com"]
    seen, result = set(), []
    for label in dict.fromkeys(labels):
        for t in tlds:
            domain = f"{label}.{t}"
            if 3 <= len(label) <= 40 and domain not in seen:
                seen.add(domain)
                result.append(f"https://{domain}")
    return result[:10]


def find_missing_websites(companies: list, country: str, usage: "Usage") -> list:
    """For companies without a trustworthy website, try three ways, stopping at the first that works:
    1. search "name country official website"   2. search "name city"
    3. guess domains from the name and keep one only if the page mentions the company.
    A search result is only accepted if its domain is built from the company's own name."""
    missing = [c for c in companies if not c.get("website")]
    if not missing:
        return companies

    def from_search(query, name):
        try:
            results = web_search(query)
        except ValueError:
            return ""
        usage.add_search()
        for r in results:
            if _looks_like_official_site(r["link"], name):
                parts = urllib.parse.urlparse(r["link"])
                return f"{parts.scheme}://{parts.netloc}"
        return ""

    def lookup(company):
        name = company.get("name", "")
        queries = [f"{name} {country} official website"]
        if company.get("city"):
            queries.append(f"{name} {company['city']}")
        for q in queries:
            site = from_search(q, name)
            if site:
                company["website"] = site
                return
        for url in _guess_domains(name, country):
            text = _fetch_text(url)
            if not _mentions_company(text, name):
                continue
            # A matching name is not enough: the site must also look like it is in the target country
            reason = country_mismatch(url, text, country)
            if reason:
                company.setdefault("websites_rejected", []).append(
                    {"url": url, "reason": f"looks like a company outside {country}: {reason}"})
                continue
            company["website"] = url
            company["website_guessed"] = True
            flag_maker(company, text, url)
            return

    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lookup, missing))
    return companies


TIERS = {5: "Very high / 极高", 4: "High / 高", 3: "Medium / 中"}


def _is_not_a_buyer(company) -> bool:
    kind = (company.get("type") or "").strip().lower()
    return _domain_listed(company.get("website") or "", NOT_A_BUYER_DOMAINS) or kind in ("manufacturer", "supplier")


def _linkedin_search(company) -> str:
    """A search link (not scraping): opens LinkedIn people search for buyers at this company."""
    name = urllib.parse.quote(f"{company.get('name', '')} purchasing manager")
    return f"https://www.linkedin.com/search/results/people/?keywords={name}"


# Legal forms and filler words that don't change which company a name refers to
LEGAL_FORMS = {"sl", "slu", "sa", "sau", "sas", "sarl", "srl", "srls", "spa", "snc", "ltd", "limited", "llc", "inc",
               "incorporated", "corp", "corporation", "co", "company", "cia", "plc", "pty", "gmbh", "mbh", "ag",
               "kg", "ohg", "ug", "ek", "bv", "nv", "oy", "ab", "as", "aps", "sro", "sp", "z", "oo", "lda", "ltda",
               "llp", "lp", "pte", "bhd", "sdn", "tbk", "pt", "jsc", "wll", "fze", "fzco", "fzc", "fzllc",
               "the", "and", "y", "e", "et", "und",
               # Dec 2026, from the offline benchmark: Mexico (S.A. de C.V., S. de R.L.), Peru/Chile (EIRL),
               # Turkey (San. ve Tic. A.Ş., Ltd. Şti.), India (Pvt. Ltd.), the Balkans (d.o.o.), Canada (Ltée),
               # Portugal (Unipessoal Lda), Japan (K.K.), Spain (S.L.N.E.), Hungary and the Baltics
               "de", "cv", "rl", "eirl", "san", "tic", "ve", "sti", "pvt", "private", "doo", "ltee",
               "unipessoal", "kk", "kabushiki", "kaisha", "slne", "sia", "uab", "ou", "kft", "zrt", "bt", "ooo",
               "zao", "oao", "ehf", "hf", "sas", "sapi", "sca", "scs", "gie", "eurl", "sprl", "cvba", "bvba",
               "vof", "ivs", "oyj", "mepe", "epe", "ike"}


def _name_key(name: str) -> str:
    """A name in a form that ignores case, accents, punctuation, the legal form and anything in brackets,
    so "Ferramol, S.L.U.", "FERRAMOL SLU" and "Ferramol S.L.U" count as one company."""
    plain = _plain(re.sub(r"\(.*?\)", " ", name or "")).replace(".", "").replace("&", " and ")
    words = re.findall(r"[a-z0-9]+", plain)
    # A single letter is a legal form (A/S, S. de R.L.) unless it is the first word ("A Trading")
    core = [w for i, w in enumerate(words) if w not in LEGAL_FORMS and (len(w) >= 2 or i == 0)]
    return " ".join(core or words)


def _clean(companies: list) -> list:
    """Remove duplicates (same website or same name) and sort by fit score."""
    seen, result = set(), []
    for c in companies:
        key = (c.get("website") or "").lower().replace("https://", "").replace("http://", "").replace("www.", "").strip("/")
        key = key or _name_key(c.get("name") or "")
        if key and key in seen:
            continue
        seen.add(key)
        if _is_not_a_buyer(c):
            continue
        site = (c.get("website") or "").strip()
        if site and not site.startswith(("http://", "https://")):
            c["website"] = "https://" + site.lstrip("/")   # "micel.es" -> "https://micel.es", so it is a link
        rubric = _rubric_score(c)
        c["fit_score"] = rubric if rubric is not None else _score(c)
        c["intent"] = TIERS.get(round(c["fit_score"]), "Low / 低")
        c["linkedin_search"] = _linkedin_search(c)
        result.append(c)
    return sorted(result, key=_score, reverse=True)


COUNTRY_NAMES_EN = {
    "西班牙": "Spain", "墨西哥": "Mexico", "德国": "Germany", "法国": "France", "意大利": "Italy",
    "葡萄牙": "Portugal", "荷兰": "Netherlands", "波兰": "Poland", "英国": "United Kingdom", "美国": "United States",
    "巴西": "Brazil", "智利": "Chile", "哥伦比亚": "Colombia", "印度": "India", "沙特": "Saudi Arabia",
    "沙特阿拉伯": "Saudi Arabia", "土耳其": "Turkey", "澳大利亚": "Australia", "日本": "Japan", "越南": "Vietnam",
    "加拿大": "Canada", "阿联酋": "United Arab Emirates", "南非": "South Africa", "俄罗斯": "Russia",
    "卡塔尔": "Qatar", "科威特": "Kuwait", "埃及": "Egypt", "印度尼西亚": "Indonesia", "印尼": "Indonesia",
    "泰国": "Thailand", "马来西亚": "Malaysia", "菲律宾": "Philippines", "新加坡": "Singapore",
    "阿根廷": "Argentina", "秘鲁": "Peru", "比利时": "Belgium", "奥地利": "Austria", "瑞士": "Switzerland",
    "瑞典": "Sweden", "丹麦": "Denmark", "爱尔兰": "Ireland", "希腊": "Greece", "罗马尼亚": "Romania",
    "捷克": "Czech Republic",
    "尼日利亚": "Nigeria", "肯尼亚": "Kenya", "摩洛哥": "Morocco", "加纳": "Ghana", "新西兰": "New Zealand",
    "巴基斯坦": "Pakistan", "孟加拉国": "Bangladesh", "孟加拉": "Bangladesh", "斯里兰卡": "Sri Lanka",
    "韩国": "South Korea", "香港": "Hong Kong", "台湾": "Taiwan", "挪威": "Norway", "芬兰": "Finland",
    "匈牙利": "Hungary", "以色列": "Israel", "约旦": "Jordan", "阿曼": "Oman", "巴林": "Bahrain",
    "乌克兰": "Ukraine", "哈萨克斯坦": "Kazakhstan", "乌兹别克斯坦": "Uzbekistan",
}


def to_english(product: str, country: str, usage: "Usage") -> tuple:
    """Searches work best in English: a Chinese product or country name would return Chinese pages.
    Known country names are translated from a table; anything else is translated by the model."""
    country_en = COUNTRY_NAMES_EN.get(country.strip(), country.strip())
    if product.isascii() and country_en.isascii():
        return product.strip(), country_en
    response = ask([{"role": "user", "content":
                     "Translate into short, plain English as used in international trade. Return only JSON "
                     f'like {{"product": "...", "country": "..."}}.\nproduct: {product}\ncountry: {country_en}'}], 300)
    usage.add(response)
    try:
        data = json.loads(re.search(r"\{.*\}", _text_from(response), re.S).group())
        return (data.get("product") or product).strip(), (data.get("country") or country_en).strip()
    except Exception:
        return product.strip(), country_en


def research_buyers(seller: str, product: str, country: str, n: int = 10,
                    max_searches: int = 5, usage: Usage | None = None, progress=None,
                    language: str = "English"):
    """Step 1: find potential buyers (list of dicts), using whichever provider is switched on.
    progress(stage, **details) is called at each step so the app can show what is happening.
    language is the language for the AI's own text (what they sell, why they fit, next step)."""
    usage = usage or Usage()
    progress = progress or (lambda stage, **details: None)
    product, country = to_english(product, country, usage)
    if PROVIDER == "claude":
        progress("claude_search")
        companies = _research_with_claude(seller, product, country, n, max_searches, usage, language)
        return _finish(companies, [], country, usage, progress)
    return _research_with_search_api(seller, product, country, n, usage, progress, language)


def _norm_url(url: str) -> str:
    """Compare links loosely: http/https, www., a trailing slash or #anchor don't make them different."""
    url = (url or "").strip().lower().split("#")[0]
    url = re.sub(r"^https?://", "", url).replace("www.", "", 1)
    return url.rstrip("/")


def _dedupe_by_website(companies: list) -> list:
    """After websites are filled in, two rows can turn out to be the same company: keep the better one."""
    best = {}
    for c in companies:
        host = urllib.parse.urlparse(c.get("website") or "").netloc.lower().replace("www.", "")
        key = host or f'name:{_name_key(c.get("name") or "")}'
        if key not in best or c.get("fit_score", 0) > best[key].get("fit_score", 0):
            best[key] = c
    kept = set(map(id, best.values()))
    return [c for c in companies if id(c) in kept]


def _finish(companies, results, country, usage, progress) -> list:
    """Same checks for every provider: clean, check websites and evidence, fill in websites, dedupe."""
    companies = _clean(companies)
    check_given_websites(companies)
    _check_evidence(companies, results)
    missing = sum(1 for c in companies if not c.get("website"))
    if missing:
        progress("websites", count=missing)
    companies = find_missing_websites(companies, country, usage)
    # A maker flag can lower a score, so sort again
    return sorted(_dedupe_by_website(companies), key=_score, reverse=True)


def _research_with_claude(seller, product, country, n, max_searches, usage, language="English"):
    """Claude searches the web itself (built-in web search tool)."""
    messages = [{
        "role": "user",
        "content": RESEARCH_PROMPT.format(seller=seller, product=product, country=country, n=n, language=language),
    }]
    tools = [{"type": "web_search_20250305", "name": "web_search", "max_uses": max_searches}]

    # Long searches can pause mid-way ("pause_turn"); send the partial answer back to continue.
    for _ in range(3):
        response = ask(messages, 8000, tools=tools)
        usage.add(response)
        if getattr(response, "stop_reason", None) != "pause_turn":
            break
        messages = messages + [{"role": "assistant", "content": response.content}]

    return _extract_json(_text_from(response))


def serp_search(query: str, timeout: int = 20) -> list:
    """One Google search through SerpAPI. Returns [{title, link, snippet}]."""
    key = os.getenv("SERPAPI_API_KEY")
    if not key:
        raise ValueError("Search key missing: set SERPAPI_API_KEY. / 缺少搜索密钥：请设置 SERPAPI_API_KEY。")
    params = urllib.parse.urlencode({"engine": "google", "q": query, "num": 10, "api_key": key})
    with urllib.request.urlopen(f"https://serpapi.com/search.json?{params}", timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    if data.get("error"):
        raise ValueError(f"Search error: {data['error']}")
    return [{"title": x.get("title", ""), "link": x.get("link", ""), "snippet": x.get("snippet", "")}
            for x in data.get("organic_results", [])]


def deepseek_search(query: str, timeout: int = 30) -> list:
    """One web search through DeepSeek's Search API (same key as the model). Returns [{title, link, snippet}]."""
    key = os.getenv("DEEPSEEK_API_KEY")
    if not key:
        raise ValueError("API key missing: set DEEPSEEK_API_KEY. / 缺少 API 密钥：请设置 DEEPSEEK_API_KEY。")
    body = json.dumps({"query": query[:128], "count": 15, "need_content": False}).encode("utf-8")
    request = urllib.request.Request(
        "https://api.deepseek.com/v1/tools/search", data=body, method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "ignore")[:200]
        if e.code == 402 or "balance" in detail.lower():
            raise ValueError("Not enough balance. Top up your DeepSeek account. / DeepSeek 余额不足，请充值。") from e
        if e.code == 401:
            raise ValueError("DeepSeek API key wrong. / DeepSeek 密钥错误。") from e
        raise ValueError(f"Search error {e.code}: {detail}") from e
    results = []
    for x in data.get("results", []):
        snippet = x.get("summary") or x.get("snippet") or x.get("short_summary") or (x.get("content") or "")[:300]
        results.append({"title": x.get("title", ""), "link": x.get("url") or x.get("link", ""), "snippet": snippet})
    return results


def web_search(query: str) -> list:
    """Pick the search service: DeepSeek's own by default, SerpAPI if asked for."""
    if os.getenv("BUYER_FINDER_SEARCH", "deepseek").lower() == "serpapi":
        return serp_search(query)
    return deepseek_search(query)


def search_queries(product: str, country: str) -> list:
    """Three angles that buyers of a product usually show up under."""
    return [f"{product} distributor {country}",
            f"{product} importer {country}",
            f"{product} wholesaler {country}"]


def _research_with_search_api(seller, product, country, n, usage, progress=None, language="English"):
    """Search the web first (DeepSeek Search or SerpAPI), then let the model pick real buyers from the results."""
    progress = progress or (lambda stage, **details: None)
    results, seen = [], set()
    queries = search_queries(product, country)
    for i, q in enumerate(queries, 1):
        progress("search", i=i, total=len(queries), query=q)
        usage.add_search()
        for r in web_search(q):
            if r["link"] and r["link"] not in seen:
                seen.add(r["link"])
                results.append(r)
    progress("results", count=len(results))
    if not results:
        return []

    listing = "\n".join(f"[{i}] {r['title']}\n    URL: {r['link']}\n    {r['snippet']}"
                        for i, r in enumerate(results[:40], 1))
    messages = [{"role": "user", "content": PICK_PROMPT.format(
        seller=seller, product=product, country=country, n=n, results=listing, language=language)}]
    progress("pick")
    companies = None
    for attempt in range(2):
        response = ask(messages, 8000)
        usage.add(response)
        text = _text_from(response)
        try:
            companies = _extract_json(text)
            break
        except ValueError:
            # Shows up in the app logs (Manage app) so a bad answer can be checked
            print(f"[buyer-finder] attempt {attempt + 1}: stop_reason={response.stop_reason}, "
                  f"answer started with: {text[:500]!r}", file=sys.stderr)
            if attempt == 1:
                raise
            messages = messages + [
                {"role": "assistant", "content": text or "(empty)"},
                {"role": "user", "content": "Reply with only the list in <json>[...]</json> tags. "
                                            "If none of the results are buyers, reply <json>[]</json>."},
            ]

    # Keep only companies whose source really is one of the search results (no made-up sources).
    # Links are compared loosely, so a missing "/" or "www." doesn't throw a real buyer away.
    by_norm = {_norm_url(r["link"]): r["link"] for r in results}
    kept = []
    for c in companies:
        link = by_norm.get(_norm_url(c.get("source", "")))
        if link:
            c["source"] = link
            kept.append(c)
    return _finish(kept, results, country, usage, progress)


def check_website(url: str, timeout: int = 10) -> bool:
    """Return True if the company website exists. Catches made-up or dead links.
    Only asks "does this site answer?", so it also accepts sites with old security certificates."""
    if not url:
        return False
    if not url.startswith("http"):
        url = "https://" + url
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                             "(KHTML, like Gecko) Chrome/120 Safari/537.36"}
    lenient = ssl.create_default_context()
    lenient.check_hostname = False
    lenient.verify_mode = ssl.CERT_NONE
    for context in (None, lenient):
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
                return response.status < 500
        except urllib.error.HTTPError as e:
            # The server answered, so the site exists (many block automated visits with 403 etc.)
            return e.code < 500 and e.code not in (404, 410)
        except Exception:
            continue
    return False


def verify_websites(companies: list) -> list:
    """Step 1b: open every website at the same time, mark the ones that work, and check each homepage
    for signs that the company makes this itself (see flag_maker)."""
    if not companies:
        return companies
    def check(company):
        site = company.get("website", "")
        if site and not site.startswith("http"):
            site = "https://" + site
        # One request does both jobs: if the homepage text comes back, the site works and its text
        # is checked for signs that the company makes this itself. Otherwise fall back to the plain check
        # (it also accepts sites that block automated visits with 403 and similar).
        text = _fetch_text(site) if site else ""
        if text.strip():
            flag_maker(company, text, site)
            return True
        return check_website(site)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(check, companies))
    for company, ok in zip(companies, results):
        company["website_ok"] = ok
    # Best fit first; among equal scores, working websites first
    return sorted(companies, key=lambda c: (-_score(c), not c.get("website_ok")))


def _draft_one(seller, product, company, language, usage):
    response = ask(
        max_tokens=1500,
        messages=[{
            "role": "user",
            "content": EMAIL_PROMPT.format(
                seller=seller,
                product=product,
                company=json.dumps(company, ensure_ascii=False),
                language=language,
            ),
        }],
    )
    usage.add(response)
    return {"company": company.get("name", ""), "email": _text_from(response).strip()}


def draft_emails(seller: str, product: str, companies: list, top: int = 3,
                 language: str = "English", usage: Usage | None = None):
    """Step 2: write a first email to each of the top companies (in parallel, to save time)."""
    usage = usage or Usage()
    chosen = companies[:top]
    with ThreadPoolExecutor(max_workers=max(1, len(chosen))) as pool:
        return list(pool.map(lambda c: _draft_one(seller, product, c, language, usage), chosen))


def friendly_error(e: Exception) -> str:
    """Turn API errors into a message a non-technical user can act on."""
    text = str(e)
    if isinstance(e, anthropic.AuthenticationError):
        return f"API key wrong. Check {settings()['key_env']}. / API 密钥错误，请检查 {settings()['key_env']}。"
    if "insufficient" in text.lower() and "balance" in text.lower():
        return "Not enough balance. Top up your API account. / 余额不足，请给 API 账户充值。"
    if "credit balance" in text.lower():
        return "Not enough API credits. Add funds in the Claude Console. / API 余额不足，请在 Claude Console 充值。"
    if isinstance(e, anthropic.RateLimitError):
        return "Too many requests. Wait a minute and try again. / 请求太频繁，请等一分钟再试。"
    if isinstance(e, ValueError):
        return text
    return f"Something went wrong: {text} / 出错了，请重试。"
