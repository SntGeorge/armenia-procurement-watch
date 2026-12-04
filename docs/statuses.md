# Tender statuses

**Status: hypothesis, please review.** Neither the site nor the e-procurement regulation
(Government decision 386-N) defines these labels. The site legend lists them in this order:
Published, End bid, Live, Accept rating, Before accept correction, Accept correction rating,
Award, Finished, Failed. Two more appear in data but not in the legend: `Canceled`, `Changed`,
and one Armenian value `Նոր` ("New"). The grouping lives in `src/apw/statuses.py`.

| group | statuses | final? | evidence from the pilot (tids 48000-48999, 936 pages) |
|---|---|---|---|
| pre_auction | Նոր, Published, End bid | no | Published: bid end time still in the future. End bid: auction time in the future, only a lot listing, no bids. Նոր: no times filled in |
| evaluation | Live, Accept rating, Before accept correction, Accept correction rating | no | all have bids, and every such tender has at least one non-rejected bid. Order follows the site legend. `Live` was not seen |
| awarded | Award, Finished | yes | every tender has at least one non-rejected bid. **Award and Finished cannot be told apart by page content** (see below). Guess: Award = winner selected, Finished = procedure closed |
| failed | Failed | yes | not one of its 152 lots with bids has a winner (non-rejected place 1); 20 of 104 tenders still have lots with non-rejected bids (45 lots), 44 have no bids at all |
| canceled | Canceled | yes | no bids |
| superseded | Changed | yes | 84 of 103 have another tender with the same code in the window (the rest are probably replaced by a tid after 48999). Count only the replacing tender, otherwise a re-launch is counted twice |

## Award vs Finished: what the pages show (5 + 5 pages read, then all 362 + 270 compared)
- **No field differs.** Same header fields (code, title, procurer, type, times, `Status`, `Statement`, `Invitation`),
  same sections (`Bids`, `Live`). `Protocol` is present in 69% of Award and 73% of Finished pages, so it does not separate them.
  No contract, contract date or contract amount appears on either; the only per-tender links are documents (statement, invitation, protocol).
- Lot outcomes look alike: won 84.2% / 87.0%, no valid bid 15.2% / 12.8% (Award / Finished).
- Differences are in size and time only: Award tenders are bigger (mean 21.6 lots vs 7.8; 111 of 362 have 20+ lots vs 27 of 270)
  and later (median auction 16 Nov vs 3 Nov 2026). That fits "Award first, Finished later" and is exactly what the transition log below should confirm or reject.

## Lot outcome (per lot, independent of the tender status)
The bids table has no "winner" column, but each lot has its own result, derived in `src/apw/outcomes.py`:
`won` (a not-rejected bid has place 1), `winner_unclear` (valid bids exist but place 1 was rejected), `no_valid_bid` (no bids or all rejected).
In the pilot, awarded tenders contain 8,435 `won`, 50 `winner_unclear` and 1,460 `no_valid_bid` lots, so a tender status of Award/Finished
does not mean every lot was awarded. Examples of tenders whose lots ended differently (lot: (place, bid status)):
- tid 48252 (Finished): lot 1 `won` [(1 valid), (2 valid), (3 rejected), (4 rejected)]; lot 2 `no_valid_bid` [(1 rejected), (2 rejected)]
- tid 48281 (Finished): lot 1 `won` [(1 valid), (2 valid), (3 rejected)]; lot 2 `no_valid_bid` [(1 rejected), (2 rejected)]
- tid 48296 (Award): lot 1 `won` [(1 valid), (2 valid), (3 rejected), (4 rejected)]; lot 2 `no_valid_bid` [three rejected]
- `winner_unclear`, e.g. tid 48041 lot 8 (Award): place 1 rejected, places 2 and 3 valid. The site does not show who got the lot.
- Place is not always sorted by price (tid 48041 lot 8: place 1 bid 704,700, place 2 bid 594,000), so we do not recompute winners from prices.

## Bid status (participant status column)
Only two values exist in the pilot (34,666 bids): empty (22,242, treated as accepted) and `Rejected` (12,424, 35.8%).
Every bid, rejected or not, has a place and a last bid, so rejected bids did take part in the auction and were ranked.
Losing is not what `Rejected` means: ordinary losers (places 2, 3, ...) have an empty status. A rejected bid sits above the best accepted one only 103 times
(place 1 rejected, next valid bid remains), otherwise below or among accepted bids. Reading: `Rejected` = removed from the evaluation after the auction
(disqualification / non-compliance), not "outbid". The page does not say WHY (documents, price above estimate, withdrawal); that sits in the protocol PDF, out of MVP scope.

## Competition metric (README and reports)
- Headline: tenders in group `awarded` only. Share of lots with exactly one valid (not rejected) bid among lots with at least one valid bid:
  4,467 of 8,485 = 52.65% (pilot). Also shown: lots with exactly one bid submitted, 35.65% of 9,945 lots with bids. The two differ because many extra bids are rejected.
- Group `evaluation` is a separate row and is not in the headline. `failed` tenders are shown for information.
- The tender status only chooses the population; each lot is judged by its own bids.

## Status transitions (daily re-check)
Whenever a saved page is fetched again, `collect` compares the old and new status and appends
`{tid, old_status, new_status, seen_at}` to `data/raw/_status_log.jsonl` (it travels with `raw.tar`). The quality report counts the transitions.
Empty until the first daily re-check: it will show whether `Award -> Finished` and similar changes happen.

## Re-launch candidates (marker for a future flag, not a flag yet)
`python -m apw.quality` writes `<prefix>_relaunch.csv` (tid, code, status, reason, related_tid, buyer). Pilot: `failed_with_valid_bids` 20 tenders
(no related tid); `changed_replaced` 103 tenders, 84 with a replacing tender of the same code in the window, 19 without (replacement is probably after tid 48999).
Chains `Changed -> new tender` are followed by code: related_tid is the next tid with the same code. `failed_relaunched` (Failed + later tender with the same code) found none in the pilot.

## Used for
- Incremental update re-checks tenders whose status is not final (`is_final`), unknown statuses included.
- Final tenders are also re-checked in rotation (`config/collect.json`); `quality` reports changes out of final statuses (Award counts as final 30 days after the auction). Expected: 0.
- Competition metrics use group `awarded` as the headline; `evaluation` is a separate row (`is_competed` keeps both groups for other uses).

## To confirm
1. What exactly separates `Award` from `Finished`? (Pages do not differ; waiting for the transition log.)
2. Does `Failed` always mean "no lot has a winner", or can the buyer set it? (Pilot: no Failed tender has a `won` lot.)
3. Can an `awarded` tender change later (for example Award -> Finished)? Until known, the daily update also re-checks `Award` tenders for the first 30 days after the auction.
4. When place 1 is rejected, does the next valid bid win the lot (`winner_unclear`)?
