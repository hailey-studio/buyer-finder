# Sample outputs

**These are samples.** They come from one real search, not from a client, and nothing here was edited by hand.

| File | What it is |
|---|---|
| [`../sample_result.json`](../sample_result.json) | The full saved result the app opens with *View a sample result*. Search: stainless steel kitchen hardware for Spain, made on 2026-11-21 (round 6). The round 7 checks (possible manufacturer, guessed website in another country) were applied on 2026-11-22 to page text fetched that day. |
| [`sample_leads_spain_kitchen_hardware.csv`](sample_leads_spain_kitchen_hardware.csv) | The same 10 companies as a CSV, with the evidence quote, where it was found and the manufacturer sentence when one was flagged. |
| [`sample_email_drafts.md`](sample_email_drafts.md) | The 3 first-email drafts from that search. The seller details come from the app's default example profile. |

What to look at:

- `evidence_level`: `page` means the quote was found on the company's own page, `snippet` means only in the search summary.
- `possible_manufacturer`: Herrajes Ferramol and INTHER are flagged, with the sentence from their own page that triggered it. They stay in the list but do not count as fully verified buyers.
- `website_guessed`: a website found by building a domain from the company name. Fajota Iberica's guessed site (a Portuguese manufacturer) was dropped by the country check, so its website is empty.

To recompute the numbers from this file: `python eval/score_results.py`.
