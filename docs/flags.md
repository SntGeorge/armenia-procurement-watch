# Red flags

**A flag is a risk indicator, not proof.** None of these flags says anything about a company's or a buyer's intentions.
Each flag has a formula, a threshold and a caveat. Code: `src/apw/flags.py`, `src/apw/flags_extra.py`; run `python -m apw.flags data/raw reports/flags [config.json]`. Public output: `reports/flags_summary.md/.json` (aggregates only).

Population: lots of tenders in the status group `awarded` (hypothesis, see `statuses.md`). Tenders still in `evaluation` are reported separately.
The lot is judged by its own bids (`outcomes.py`), not by the tender status. The denominator is the lots with at least one valid
(not rejected) bid; lots where every bid was rejected (the lot failed) are counted separately and never flagged.

## 1. Single bid (`single_bid`)
- **Formula:** exactly one bid submitted in the lot and it was not rejected (outcome `won`).
- **Threshold:** `n_submitted == 1 and n_valid == 1`. The headline number is the share of such lots among lots with a valid bid.
  Per buyer, only buyers with at least 20 lots are ranked.
- **Caveat:** niche goods, tiny lots, regional buyers and short deadlines give single bids without any wrongdoing; compare a buyer with
  buyers of the same size and type before reading anything into the share. This is the closest equivalent of OCP's R018 on our data;
  the Cardinal version on OCDS is still to do.

## 2. All but one eliminated (`eliminated_to_one`)
- **Formula:** two or more bids submitted, exactly one not rejected. `Rejected` means removed from the evaluation after the auction
  (disqualification / non-compliance), not "outbid" (see `statuses.md`).
- **Threshold:** `n_submitted >= 2 and n_valid == 1`.
- **Caveat:** rejections are normal when documents are missing or a bid is above the estimate. The reason is in the protocol PDF
  (not collected yet). A buyer with many such lots may simply have strict or badly designed requirements. The two flags together
  equal "exactly one valid bid", the metric used in `reports/pilot.md`.

## Thresholds (config)
All thresholds live in `config/flags.json` (defaults in `src/apw/flags_config.py`; the file overrides them key by key, unknown keys or negative numbers are an error).
The summary prints the thresholds it was computed with. Changing a threshold changes the flag: change it in a commit, with a reason.

## 3. Decoy bid (`decoy`)
- **Formula:** a bid whose **last** price (incl. VAT) is at least `decoy.ratio` times the lot's estimated price, same currency. Default 10x.
  Bids with an estimate of 0 or in another currency than the estimate are skipped. Population: all lots with bids (also lots where all bids were rejected).
- **Caveat:** an extra zero typed by mistake looks the same. On our data **every** such bid was rejected, so the flag mostly marks the automatic
  "above the estimate" rejection. Read it together with the number of valid bids left: a decoy in a lot that ends with one valid bid
  is more interesting than a decoy in a lot with several valid bids. The summary shows that split.

## 4. Small price drop (`low_price_drop`)
- **Formula:** `(estimate - winner price) / estimate * 100` is below `low_price_drop.max_drop_pct` (default 1 %), for lots with a winner
  (valid place-1 bid), a comparable price and at least `min_valid_bids` valid bids (default 3).
- **Why 3 bids:** with 1-2 bidders a small drop is already covered by the single-bid flag; the signal here is "several bidders, nobody undercut the estimate".
- **Caveat:** honest bidders near a well-set estimate give the same picture; the estimate may be built from the same market prices.
  The summary lists the percentiles of the winner's drop to show what is normal (the median is about a third).

## 5. Repeat winner (`repeat_winner`)
- **Formula:** for each buyer, share of its won lots (outcome `won`) that went to one company. Flagged when the buyer has at least
  `min_won_lots` won lots (20), the company's share is at least `min_share` (50 %) and it won in at least `min_tenders` different tenders (3).
- **Why the tender minimum:** one tender can hold dozens of lots, all bought from one company; lots of one tender are not independent evidence.
  Without this minimum the first pairs on our data are single multi-lot tenders.
- **Caveat:** a specialised buyer with one capable supplier looks the same. Lots won by individual entrepreneurs count in the buyer's total
  but are never listed. Buyers whose name was cut by the site are skipped.

## 6. Co-bidding pair (`co_bidding`)
- **Formula:** unit = tender, participant = any bid (also rejected), companies only. For a pair: `joint` tenders with both, `share = joint / min(n_a, n_b)`,
  `lift = joint * N / (n_a * n_b)` (N = awarded tenders with a company bidder; lift 1 = independent). Flagged when joint >= 8, share >= 0.7,
  lift >= 3 and the pair met at >= 2 different buyers. Tenders with more than 50 participants are skipped (pairs grow quadratically).
- **Caveat:** two firms of one niche or region meet often by chance; related companies and consortia co-bid legitimately.
  A flagged pair is a reason to open the tenders, not a finding.

## Method notes and links
The definitions follow the ideas of the OCP Red Flags guide ([Red Flags for Integrity](https://www.open-contracting.org/resources/red-flags-for-integrity-giving-green-light-to-open-data-solutions/)
and its [indicator list](https://redflags.open-contracting.org/)), adapted to the data of e-auctions: single bidder (R018-like), price anomalies, repeat winners, collusion hints.
Our versions are lot-level and use the bid table, because OCDS awards and contracts are not available for this source yet. Cardinal on OCDS comes later.
Known data limits: the reason for a rejection is in the protocol PDF (not collected); the winner is derived from the bids table.

## Privacy
Only the aggregate summary (`reports/flags_summary.*`: shares by flag, by tender group and status, counts of affected buyers) is committed.
Files with buyer names or supplier ids (`reports/flags_lots.csv`, `flags_buyers.csv`, `flags_repeat_winners.csv`, `flags_co_bidding.csv`, `flags_detail.*`) are git-ignored and not published before Stage 6.
Even locally, individual entrepreneurs get no supplier id and there are no supplier names: no profiles of private persons.

## Not done yet (next batches)
Failed + relaunched (candidates are already listed in `reports/*_relaunch.csv`), Cardinal on OCDS, a manual check of the top-10 lots/pairs per flag
and false-positive notes. Thresholds are first guesses on a partial snapshot (about a third of the tids); re-check them after the full crawl.
