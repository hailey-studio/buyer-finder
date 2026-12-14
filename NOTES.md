# Build notes

How I took Buyer Finder from an idea to a tested product, and the decisions behind it.
I led the product: picking the problem, setting the quality bar, choosing between options, testing every
version with real searches and deciding what to fix next. I built it with Claude as my engineering partner,
which let me move from idea to a working, deployed tool in two days.

## The problem I chose

Small exporters find new buyers through referrals, trade fairs,
social media and data scraped by hand. It is slow, and much of what you find online is wrong or out of date.
I set one goal: an exporter types what they make and where they want to sell, and gets real importers and
distributors, proof for each one, and a first email.

From the start I decided the product had to earn trust. A list of names from an AI is easy to make and
hard to believe, so every company needs evidence a user can check.

## Key decisions

**Model and cost.** I compared providers on price, payment and access for the people this is for.
I chose DeepSeek: it is low cost, accepts WeChat Pay and is easy to use for exporters in China.
I kept a switch (`BUYER_FINDER_PROVIDER`) so the same app can run on Claude. I then cut the setup down to
one service for both AI and web search, so the whole tool runs on a single API key.
A full search costs about one US cent.

**Online from day one.** I deployed it on Streamlit Community Cloud so anyone can try it from a link,
with a password to protect my API balance.

**Show the value in five seconds.** An interviewer or a new user should not have to wait a minute to see
what the tool does. I added a saved result from a real search that anyone can open without the password.

**English first.** The people reviewing this read English, so English is the default.
Chinese is one click away for the factory owners the tool is built for.

## How I tested it

I ran the same real search every round (stainless steel kitchen hardware for Spain), read every result
myself and turned what I found into the next fix.

| Round | What I found | Cause | What I changed |
|---|---|---|---|
| 1 | The search returned an error instead of a list | Most likely the model's thinking mode used up its answer budget | Thinking off, plus one automatic retry |
| 2 | 9 of 10 companies scored 0, only 3 websites worked, the best match was ranked 4th | Scores written as "4/5" were read as 0, the website check was too strict, the sort order was wrong | Read any score format, accept any site that answers, rank by score first |
| 3 | 7 of 10 had no website; the "sources" were job sites and directories | The AI only saw directory pages | A second search for each company's official site |
| 4 | 4 websites belonged to someone else (another company, a brand directory, a reseller) | The rule only needed one word of the name in the domain | The domain must be built from the company's own name |
| 4 | 4 of 10 quotes failed the check | The AI joined parts of a page with "..." | Check each part on its own |
| 5 | 9 of 10 scored 5/5, so the score told the user nothing | The scoring rules were too easy | Scoring rules version 2 |
| 6 | All targets met. Scores now 4 or 5: every company really is a close match | The search is already narrow; the rules can't yet tell good from best | Next rule: how to treat companies that also manufacture |
| 7 | Evaluation found 2 false buyers in the round 6 sample. One scored 5/5 as a distributor, but its own homepage says it designs and makes handles. Another was linked to a guessed website that belongs to a Portuguese manufacturer | The manufacturer filter only read the AI's "type" field. Guessed websites were only checked for the company name, not the country | Check page text for "we make this" in six languages and flag the company. Drop a guessed website when the domain, language or address points to another country |
| 8 | The checks had only ever been tested on Spanish pages. 225 hand-labelled inputs in 11 languages scored 68%: Häfele read as "h fele", Müller never matched muellerbeschlaege.de, 3-letter names matched no domain, blogspot pages counted as official sites, Dutch, Polish, Turkish, Indonesian, Vietnamese and Arabic "we manufacture" was invisible, a Spanish About page came back as "language unknown" | Accents were folded with a Spanish-only table, the domain rule read only the first host label, language detection needed 15 stopword hits, no cues or stopwords for the new markets, legal forms from Mexico, Turkey, India, Japan unknown | NFKD accent folding plus the German ue/ae spelling, every host label checked, free hosts excluded, cues and stopwords for 6 more languages, 30 more legal forms, 25 more marketplaces, 20 more country endings. Benchmark 100%, kept as a CI regression test |

**Round 7: evaluation found 2 false buyers.** While building a separate test set, the round 6 sample was
checked by hand against each company's own page.
- Herrajes Ferramol: typed "distributor", scored 5/5. Its homepage says "FERRAMOL, desde 1979, diseña y fabrica
  tiradores y pomos" (designs and makes handles and knobs). It is a manufacturer.
- Fajota Iberica SL (Spain): linked to fajota.com, a guess built from the name. That site is a Portuguese
  manufacturer in Águeda: Portuguese text, +351 phone numbers, postal code 3754-909.
- Applying the new checks to the same 10 results: Ferramol flagged, Fajota's guessed website dropped, and INTHER
  also flagged (its homepage says "We use top quality materials to manufacture our fittings"). Verdú is not
  flagged: its page says "Somos fabricantes", but the next sentence says they have hardware made for them under
  their own brand.

Decision: flag, don't delete. A page that says "we manufacture" can be out of date, or the company can make one
line and import another. So a flagged company stays in the list with a warning and the sentence that triggered
it ("Page suggests they manufacture this themselves, may be a competitor"). It loses the "importer, distributor
or wholesaler" point and is not counted as fully verified. Emails are drafted for unflagged companies first.
Phrases like "mandamos a fabricar" or "made for us" mean the company buys from factories, so they cancel the flag.
On a directory or reseller page, only sentences that name the company count.
Guessed websites are different: they were only ever a guess, so one that points to another country is dropped,
and the app shows which site was rejected and why.

Round 5 also proved the evidence check works: the AI quoted "Herramientas y accesorios" (tools and
accessories) while the page says "Herrajes y accesorios" (hardware and accessories). One changed word,
and the app refused to mark the quote as checked.

**Round 8: measuring the checks themselves (14 Dec 2026).** Rounds 1 to 7 measured one real search. The deterministic
checks are where most of the trust comes from, and they had never been scored outside Spain. So round 8 built
`eval/offline_cases.json`: 225 inputs labelled by hand (79 page sentences for the manufacturer flag, 38 links for the
official-website rule, 34 sites for the not-a-buyer list, 24 guessed sites for the country check, 14 texts for page
language, 24 name pairs, 6 names for domain guessing, 6 model answers), covering Spanish, Portuguese, German, French,
Italian, English, Dutch, Polish, Turkish, Indonesian, Vietnamese and Arabic. `python eval/offline_eval.py` scored the
code before any change at 68% (153 of 225) and after the fixes at 100%. The before/after table per check is in the
README. Because the inputs were written together with the fixes, the number says what the checks now cover, not how they
do on unseen pages; the benchmark's job from here is to stop regressions (it runs in CI) and to collect every false buyer
found in real searches as a new item. The live set `eval/cases.json` was extended from 83 to 100 searches (Africa, South
Asia, East Asia and Oceania) and a manual GitHub Action runs it with the API key stored as a repository secret.

## Measuring instead of guessing

I did not want to judge the product by how it looked, so I defined one north-star metric:
**fully verified buyers per search** (the quote was found in the source and the official website opens).
This is the number of results a user can act on without checking them again.

| Metric | Before the fixes | Round 5 | Round 6 | Round 7 (same results, new checks) | Target |
|---|---|---|---|---|---|
| Fully verified buyers (of 10) | about 1 | 4 | **5** | 4 (one flagged as a possible manufacturer) | 5 or more |
| Official website confirmed | 30% | 70% | 70% (2 matched by name only) | 60% (1 matched by name only) | 70% |
| Possible manufacturers flagged | not checked | not checked | not checked | 2 | |
| Quotes checked | 80% (search summary only) | 70% | **100%** (6 on the page itself, 4 in the summary) | 100% (unchanged) | 80% |
| Cost per search | $0.011 | not recorded | not recorded | not recorded | under $0.02 |

After round 2 the metric showed that website confirmation (30%) was the bottleneck, so I fixed that first.

## Design: familiar, not flashy

- The first version looked like a class project: default styling and raw column names like `fit_score`.
- The second looked AI-generated: gradient banner, emoji cards, all-caps labels. I pushed to remove
  every generic touch and moved to a quieter style taken from trade documents.
- Then I asked a different question: what do the people judging this already use every day?
  Sales teams know Apollo and HubSpot, so I copied how those tools work, not how they look:
  navigation on the left, a list of leads, a detail panel, a status for each lead, export at the top right.
  Nobody has to learn it (Jakob's Law).
- The one new idea is the evidence column: for every company you see whether its quote was found on the page,
  only in the search summary, or not at all.

## Review: 19 issues, no shortcuts

Using the product as a user, I spotted problems such as no way back to the search and a language switch
in the wrong place. I then had the whole app reviewed against Nielsen's 10 usability heuristics and the code
read line by line. That found 19 issues: 8 logic bugs (for example, filtering the table could show the
wrong company in the detail panel), 3 trust issues (for example, saying "checked on the page" when only
the search summary had been checked) and 8 usability issues.

I asked for every one to be fixed properly, with a test so it cannot come back. The tests are in `tests/`.
Run against the old version, 25 of 27 failed; every test passes now.

## Public free version

The demo started behind a password to protect my API balance. To let anyone use it, I replaced the password
with daily limits: 3 searches per visitor and 100 for the whole app. 100 searches cost about US$1 a day on DeepSeek.
Both numbers can be changed in Secrets (`SEARCHES_PER_VISITOR_PER_DAY`, `SEARCHES_PER_DAY_TOTAL`) without touching code.

**Constraint.** Streamlit Community Cloud has no database and wipes its disk on restart. So everything is kept in memory
or written to the logs.

**How the limits work** (`public_usage.py`)
- Each browser session counts its own searches.
- A rough fingerprint also counts them: a hash of the visitor's forwarded IP, browser and language, mixed with the date,
  so the raw IP is never stored and the fingerprint changes every day. This stops the easy trick of opening a new tab.
- The fingerprint only uses the forwarded IP header. The raw connection IP can be the same for every visitor behind
  Streamlit's proxy, which would make everyone share 3 searches. With no forwarded IP the app falls back to the
  session only.
- The whole-app count is one in-memory counter per UTC day. A new day starts at 08:00 Hong Kong time.
- A search is counted when it starts, before any API call, so a cancelled or failed search still counts.
  Viewing the sample never counts.

**What it can't do, honestly**
- A determined visitor can get around the per-visitor limit: another browser, private mode plus a VPN, or a different network.
  The whole-app cap of 100 still holds, so the most anyone can cost me in a day is the same US$1.
- Both counters reset when the app restarts, redeploys or wakes from sleep. In the worst case one day could see
  100 searches before a restart and 100 after.
- If the app runs on more than one server process, each has its own counter. Community Cloud runs one.

**Feedback and stats without a database**
- Under each result there is a thumbs up or down and an optional one-line comment.
- Every search, every rating and every time a limit stops someone is printed as one JSON line starting with `BF_EVENT`.
  A search line holds only the time, the country and the length of the product text. No company details, no IP.
- If `FEEDBACK_WEBHOOK_URL` is set in Secrets, the same JSON is also posted there (for example a Google Apps Script
  that adds a row to a Google Sheet). If the webhook is slow or down the app ignores it.
- To read the numbers: open the app's logs from Manage app on Streamlit Cloud, save them as a text file and run
  `python public_usage.py stats logs.txt`. It prints searches per day, top countries, limit hits, thumbs up and down
  (the latest rating per result) and all comments. Cloud logs are not kept forever, so for numbers over weeks set the webhook.

**Errors.** Error messages are cleaned before they are shown: any API key, password or webhook address, and anything
that looks like a key (`sk-...`, `api_key=...`, `Bearer ...`), is replaced with `[hidden]`.

**What I want to learn from it.** How many people use it each day, which countries they search, how often the limit stops
someone (demand for a report checked by hand), and whether the thumbs up rate goes up when I change the search.

## Next

1. Put it in front of real exporters I know and record what they do with the results.
2. Add trade fair exhibitor lists as a source (for example Canton Fair, India ITME).
3. Save searches and statuses between visits.
4. After a few weeks of public use, read the logs and decide whether the limits are right.

## What I learned

[Write this part yourself: two or three sentences in your own words.]

## Expanded evaluation set (Nov 2026)

Rounds 1 to 7 all used one search: stainless steel kitchen hardware for Spain. The evaluation set in
`eval/cases.json` now has 83 cases, with that search kept as case BF001.

**What it covers**
- 37 countries: 29 cases in Europe (17 countries), 16 in the Middle East, 15 in Latin America,
  14 in Southeast Asia and 9 in North America (US and Canada).
- Products: food packaging (13), machinery (11), textiles (11), cosmetics OEM (11), home and furniture (10),
  electronic components (10), hardware (6) and a few others (building materials, lighting, auto parts, toys,
  sports, pet, garden, tools).
- 10 cases are typed in Chinese, to check that translation still finds local companies.

**How each case is judged.** Every case gives the input (product, country, seller), who counts as a buyer
(`counts_as_buyer`) and what a false buyer looks like for that product (`false_buyers`), plus a note on the main trap.
Some false buyers depend on the product: a garment maker is a buyer of fabric, a coffee roaster is a buyer of coffee bags,
and for cosmetics OEM the buyer is the brand owner, while a local contract manufacturer is a competitor.
Each company is labelled by hand with one of: buyer, end_user, manufacturer, platform, directory, service,
wrong_country, not_found, unclear (definitions are in the file). BF001 also lists the two false buyers found in round 7.

**How to run it**

```bash
python eval/run_eval.py --check          # check the case file, no API key needed
python eval/run_eval.py --limit 5        # first 5 cases, needs the same API key as the app
python eval/run_eval.py                  # all 83 cases
```

Each run is saved in `eval/runs/<time>/`: one JSON file per case, `summary.json` with the automatic metrics
(fully verified buyers, official website confirmed, quotes checked, possible manufacturers flagged) and `labels.csv`
with one row per company and an empty `hand_label` column to fill in. Emails are not drafted during an evaluation run.
