# Data model (parser output, stage 1)

One tender detail page produces one `Tender`, its `Lot`s and its `Bid`s (`src/apw/parse.py`).
`buyers` and `suppliers` tables are derived later from these (stage 2, DuckDB).
All times are site-local (Armenia), stored naive. All money is `Decimal`, currency as published (AMD so far).

## tenders
| field | meaning |
|---|---|
| tid | sequential id on the site. Not contiguous: tids ~4000-33000 return 404 |
| code | tender code as published, e.g. `ՀՀՎԱ-ԷԱՃԱՇՁԲ-26/11` |
| title, procurer | as published (English where the site has it, otherwise Armenian) |
| | note: early tenders (e.g. tid 1, 500) are titled just `Invitation` on the site itself; this is not a parser error |
| procurer_id | id from a link on the procurer field if the page has one. None in all 20 samples |
| procurement_type | Goods / Services / Works |
| status | the site's own value. Seen in the pilot: Finished, Award, Failed, Changed, Canceled, Accept rating, Accept correction rating, Before accept correction, Published, End bid and one Armenian `Նոր`. Exact meanings not yet documented. Changed / Canceled / Published / End bid / Նոր pages have no bids |
| publish_time, bid_end_time, auction_time, clarification_deadline | "Publish time", "Bid end time", "Reverse auction", "You can send request before" |
| has_changed_versions | page lists "Tender changed version(s)" (an earlier version was amended) |
| source_url, is_archive | where it was fetched; old tenders redirect to `/tender_details_archive/` |

## lots
| field | meaning |
|---|---|
| tid, lot_no | key |
| cpv, title | from the "Live" table; empty for some lots and pages |
| site_lot_id, initial_price, initial_currency, start_time, lot_status | only on early-stage pages (status End bid etc.), where the "Bids" table is a lot listing (ID, Lot number, Lot title, initial price, start date). A cancelled lot has no price and `Canceled` in the start-date cell |

A lot that has bids but is missing from the "Live" table still gets a row (cpv/title empty).

## bids  (one row per participant per lot)
| field | meaning |
|---|---|
| tid, lot_no, place | `place` = "Occupied place" after the reverse auction. Unique among non-rejected bids of a lot; rejected bids can repeat a place |
| supplier_id | id from the participant's `bo_details` link. **Use this as the supplier key**, names are spelled inconsistently |
| supplier_name | as published |
| is_individual_entrepreneur | name contains ԱՁ / Ա/Ձ / I/E / "individual entrepreneur". Heuristic, can miss other spellings |
| estimated_price | buyer's estimate for the lot (incl. VAT as published); 0 in a few bids |
| estimated_currency, first_currency, last_currency | usually AMD. A few bids are in EUR / USD / RUR, with the last bid in AMD: never compare amounts across currencies |
| first_value, first_vat_pct, first_price | first bid: value, VAT %, price incl. VAT |
| last_value, last_vat_pct, last_price | last bid after the live reverse auction |
| participant_status / rejected | raw text; empty = not rejected, `Rejected` = rejected |

## Processed tables (`python -m apw.build`)
`data/processed/tenders.parquet`, `lots.parquet`, `bids.parquet` (git-ignored) have the fields above, sorted by key, with:
money as DECIMAL(38,8) (exact; the fresh data has up to 6 decimals), VAT percent DECIMAL(9,4), `tenders.fetched_at` (UTC, when the saved page was fetched),
`bids.row_no` (row order in the page, part of the key). Individual entrepreneurs are masked as in the parser output (name replaced, supplier id empty).
The build is incremental: only tids whose `fetched_at` changed are parsed again; `--full` rebuilds everything. `_build_report.json` has the counts.

## Individual entrepreneurs
A bidder is treated as an individual entrepreneur when its name carries a marker: ԱՁ, I/E, IE, PE, P/E, P.E., IP, ИП, "individual / private entrepreneur", "private enterprise",
"sole proprietor(ship)", "անհատ ձեռնարկատեր". Their name and supplier id are removed in every table and output. A person's name written with no marker at all cannot be
recognised by rule, so a few such bidders may still appear as companies (a list of exceptions can be added if they are found).

## Known data oddities (from the pilot)
- Amounts like `1e16 AMD` and a last price of `0.00` next to a huge last value appear; they are stored as published.
- The same buyer appears under several spellings (Armenian / English); the page has no buyer id, so buyers are keyed by name for now.
- Several tenders can share one code (re-launches and `Changed` versions).

## Not parsed yet
The live auction log inside the "Live" table (who bid what and when), the "Tender changed version(s)" table,
and all linked documents (out of scope for the MVP).
