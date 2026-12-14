# Buyer Finder

[![tests](https://github.com/hailey-studio/buyer-finder/actions/workflows/tests.yml/badge.svg)](https://github.com/hailey-studio/buyer-finder/actions/workflows/tests.yml)

An AI research agent that helps small exporters find overseas buyers.
Type a product and a target country. Buyer Finder finds real local importers and distributors, shows the evidence for each one, and drafts a first email. English and Chinese interface.

**[Try the live demo](https://buyer-finder-txxd9mw4zwaewnsz5tqo3h.streamlit.app)**: click *View a sample result* to see a real search without a password or an API key.

![Buyer Finder showing ten Spanish distributors for stainless steel kitchen hardware, with the evidence for one of them](screenshot.png)

<!-- TODO (Hailey): record a 20 to 30 second GIF of one search (type product and country, results appear,
     open one company's evidence) and put it here as demo.gif. -->

## Results

Same real search every round: stainless steel kitchen hardware for Spain, 10 companies, every result checked by hand.

| Metric | First version | Latest |
|---|---|---|
| Official website confirmed | 30% | **60%** |
| Fully verified buyers (quote checked, own website confirmed, not flagged as a possible manufacturer) | about 1 | **4** |
| Quotes checked | 80% (search summary only) | **100%** (6 on the company's own page) |
| False buyers caught by the manufacturer and country checks | not checked | **2** |
| Cost per search (DeepSeek) | about US$0.01 | about US$0.01 |

The latest numbers can be recomputed from the saved result, with no API key:

```bash
python eval/score_results.py
```

Full test log, round by round, is in [NOTES.md](NOTES.md). Sample outputs are in [samples/](samples/).

### Round 8: the checks measured on 11 languages and 40 markets

The checks that run after the AI has answered (manufacturer flag, official-website rule, not-a-buyer list,
country check, page language, duplicate names, domain guessing) were only ever tested on the Spanish search.
Round 8 wrote 225 hand-labelled inputs for them in Spanish, Portuguese, German, French, Italian, English,
Dutch, Polish, Turkish, Indonesian, Vietnamese and Arabic, scored the code, then fixed what failed.

| Check | Before | After | What was wrong |
|---|---|---|---|
| Manufacturer flag (79 page sentences) | 70% | **100%** | No cues for Dutch, Polish, Turkish, Indonesian, Vietnamese or Arabic; "fabricación propia", "als Hersteller", "fabricant français de", "specialised in the manufacture of" were missed |
| Official website rule (38 links) | 71% | **100%** | Häfele became "h fele" (only Spanish accents were known), Müller never matched muellerbeschlaege.de, 3-letter names (ABC Trading) matched nothing, language subdomains (en.hettich.com) failed, blogspot and wixsite pages passed as official sites |
| Not-a-buyer list (34 sites) | 65% | **100%** | Marketplaces and job boards in Africa, South Asia, East Asia and Latin America were missing (Flipkart, Daraz, Bukalapak, Taobao, OLX, Bayt, ...) |
| Country check (24 guessed sites) | 75% | **100%** | Dutch, Polish, Turkish and Indonesian pages were invisible to the language check; .co.nz, .co.za, .co.ke and 20 other endings were unknown |
| Page language (14 texts) | 50% | **100%** | Needed 15 stopword hits, so a normal About page in Spanish or Italian came back as "unknown" |
| Duplicate company names (24 pairs) | 62% | **100%** | Legal forms from Mexico, Turkey, India, Canada, Japan and the Balkans (S.A. de C.V., A.Ş., Pvt. Ltd., Ltée, K.K., d.o.o.) were not ignored |
| Domain guessing (6 names) | 50% | **100%** | fajotaiberica.es was never tried, nor the German ue/ae spelling, nor anything for ABC Trading |
| **All 225 items** | **68%** | **100%** | |

Honest reading: the inputs were written together with the fixes, so 100% means "every pattern we thought
of now works", not accuracy on unseen pages. The benchmark is kept as a regression test (CI fails if any
item breaks) and grows with every false buyer found in real searches.

```bash
python eval/offline_eval.py --verbose      # no API key, runs in a second
```

The live evaluation set ([eval/cases.json](eval/cases.json)) now has 100 searches across Europe, the Middle
East, Latin America, North America, Southeast Asia, Africa, South Asia, East Asia and Oceania, 12 of them
typed in Chinese. `python eval/run_eval.py` runs them with an API key (about US$0.01 each on DeepSeek) and
writes a sheet to label by hand; the GitHub Action **live evaluation** does the same from the Actions tab
once the repository secret `DEEPSEEK_API_KEY` is set.

## Case study

**Problem.** Small exporters still find new buyers through referrals, trade fairs, social media and data dug up online by hand. It is slow, and a lot of what you find online is wrong or out of date: one by one checks take too much time, referrals are limited and everyone is chasing the same buyers. An AI can list company names in seconds, but a list you can't trust is worth nothing.

**Approach.** I treated trust as the product. The AI is never the last word:

- It must quote its source word for word, and the code opens the page to check the quote is really there.
- A website only counts if its domain is built from the company's own name. A guessed website is dropped if the domain ending, page language or phone and postal codes point to another country.
- If the company's own page says it makes the product ("fabricamos", "we manufacture", in six languages), it is flagged as a possible competitor instead of counted as a buyer.
- The score comes from four yes/no questions added up by code, so the same answers always give the same score, with reasons shown.

**Results.** Over 7 rounds of the same real search, the share of confirmed official websites went from 30% to 60%. An evaluation pass found 2 false buyers in a result that looked good: a "distributor" scoring 5/5 whose own homepage says it designs and makes handles, and a company linked to a guessed website that belonged to a Portuguese manufacturer. I added the manufacturer flag and the country check, and both are now caught automatically.

**What I'd do next.**
- Put it in front of exporters I know and record what they do with the results.
- Measure on many products and countries, not one search, and record cost and time for every run.
- Add trade fair exhibitor lists as a source (for example Canton Fair, India ITME).
- Save searches and statuses between visits.

## How it works

```mermaid
flowchart LR
    A["Product + target country<br/>(English or Chinese)"] --> B["Translate to English"]
    B --> C["Web search x3<br/>importers, distributors, wholesalers"]
    C --> D["AI picks companies<br/>and quotes its source"]
    D --> E{"Filter"}
    E -->|"marketplace, directory,<br/>social media, job site"| X["Dropped"]
    E --> F["Open source page<br/>check the quote"]
    F --> G["Confirm official website<br/>domain = company name"]
    G -->|"guessed site in<br/>another country"| Y["Website dropped"]
    G --> H["Manufacturer check<br/>'we make this' in 6 languages"]
    H -->|"makes it itself"| Z["Kept, flagged as<br/>possible competitor"]
    H --> I["Score: 4 yes/no questions<br/>added up by code"]
    Z --> I
    I --> J["Draft first emails<br/>for the best matches"]
    J --> K["Leads table, evidence panel,<br/>status, CSV export"]
```

1. **Search.** Three web searches for importers, distributors and wholesalers in the target market. Product and country are translated to English first, so a search typed in Chinese still finds local companies.
2. **Filter.** Manufacturers, B2B marketplaces, directories, social media and job sites are removed. A company is kept only if its source really is one of the search results, so the AI can't invent one.
3. **Check the evidence.** The app opens the source page and looks for the AI's quote. Each company shows whether the quote was found on the page, only in the search summary, or not at all.
4. **Confirm the website.** If the AI gives no website, the app searches for one and only accepts a domain built from the company's own name. Guessed sites are labelled as such.
5. **Score.** The AI answers four yes/no questions (sells this category, sells your exact products, buys in bulk, already imports or uses the same material) and the code adds up the points.
6. **Draft.** Short first emails for the best matches with a confirmed website, in English or the buyer's language. Buyer Finder never sends anything: you read the drafts and decide.

Then you work through the list like in a sales tool: a table of leads, a detail panel, a status for each company (new, contacted, replied, not a fit) and CSV export.

| File | What it does |
|---|---|
| `buyer_finder.py` | Search, filters, evidence check, website check, manufacturer flag, scoring, email drafts |
| `app.py` | Streamlit interface (English and Chinese), sample result, daily limits, feedback |
| `public_usage.py` | Daily limits for the public version and a log reader for usage stats |
| `eval/score_results.py` | Recomputes the metrics from saved results, no API key needed |
| `tests/` | 85 automated tests, no API key needed |
| `eval/offline_cases.json`, `eval/offline_eval.py` | 225 hand-labelled inputs for the checks, scored offline |
| `eval/cases.json`, `eval/run_eval.py` | 100 real searches to run with an API key and label by hand |

## Run it yourself

Buyer Finder works with two AI setups. Switch with one setting, no code changes.

| Setting | Search | Model | Cost per search |
|---|---|---|---|
| `deepseek` (default) | DeepSeek Search API (or [SerpAPI](https://serpapi.com)) | DeepSeek Flash | about US$0.01 |
| `claude` | Claude's built-in web search | Claude Haiku 5.5 | about US$0.06 |

```bash
git clone https://github.com/hailey-studio/buyer-finder.git
cd buyer-finder
pip install -r requirements.txt

# DeepSeek setup: one key does both search and the model
export BUYER_FINDER_PROVIDER=deepseek
export DEEPSEEK_API_KEY="your-deepseek-key"

# or Claude setup
# export BUYER_FINDER_PROVIDER=claude
# export ANTHROPIC_API_KEY="your-claude-key"

streamlit run app.py
```

To deploy on Streamlit Community Cloud, put the same values in the app's **Secrets**, plus a password if you want one:

```toml
BUYER_FINDER_PROVIDER = "deepseek"
DEEPSEEK_API_KEY = "your-deepseek-key"
APP_PASSWORD = "choose-a-password"
```

## Tests

85 automated tests, one or more for every issue found in review (logic bugs, trust issues and usability problems) and for every check in the offline benchmark. Every network call is replaced, so they run without an API key. They also run on every push (badge at the top), together with the offline benchmark and a check of the evaluation case file.

```bash
pip install -r requirements-dev.txt
python -m pytest tests
```

## Public free version

The live demo is open to everyone, with two daily limits so the API bill stays small: 3 searches per visitor per day, and 100 searches per day for the whole app (at most about US$1 a day). When a limit is reached the visitor sees a short note in Chinese and English with my WeChat (haileyyy_qz) for a report checked by hand. Viewing the sample result never counts.

Settings, all optional, in the app's **Secrets**:

```toml
SEARCHES_PER_VISITOR_PER_DAY = 3
SEARCHES_PER_DAY_TOTAL = 100
FEEDBACK_WEBHOOK_URL = "https://..."   # also send every search and every rating here as JSON
LIMIT_SALT = "any-random-text"         # mixed into the visitor fingerprint
```

Each search and each thumbs up or down is written to the app logs as one line starting with `BF_EVENT` (country and product length only, never the product text). To count them, download the logs and run `python public_usage.py stats logs.txt`. How the limits work and what they can't stop is in [NOTES.md](NOTES.md).

## Limitations

- Live results so far come from one search (one product, one country). The 100-case set covers other markets but has not been run yet; the offline benchmark only measures the checks, not the AI's picks.
- Web search misses companies with little online presence, and it can't verify emails or phone numbers.
- Searches and statuses are kept only while the browser tab is open.
- The daily limits live in memory, so they reset when the app restarts, and a determined visitor can get around the per-visitor limit.
- Built for a first list of leads, not for sending emails at scale.

## Learned from

I studied open-source tools that solve similar problems and borrowed what works:
[b2b-buyer-discovery](https://github.com/Tommy-old/b2b-buyer-discovery) and [dsh-waimao](https://github.com/shine-233/dsh-waimao) (filtering out non-buyers, emails in the buyer's language),
[OpenOutreach](https://github.com/eracle/OpenOutreach) (a plain-language reason for every lead),
[company-research-agent](https://github.com/guy-hartstein/company-research-agent) (source-backed research).
Buyer Finder aims to be the simplest of these to use: one web page, in Chinese or English, with no setup for the end user.

## Built with

Python, Streamlit, [DeepSeek API](https://api-docs.deepseek.com) (model and search) or [Claude API](https://docs.claude.com). Developed with Claude as a coding assistant.
