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
  Implausible bids (see 3) are not counted as submitted.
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
Thresholds below are per flag; all of them live in `config/flags.json` (defaults in `src/apw/flags_config.py`; the file overrides them key by key, unknown keys or negative numbers are an error).
The summary prints the thresholds it was computed with. Changing a threshold changes the flag: change it in a commit, with a reason.

## Price basis (checked on the data)
- **Places** on the site follow the value **without VAT** (`last_value`): in 100% of 85,243 lots with several priced bids the places are ordered by it,
  but only 86% are ordered by the price incl. VAT. A bidder who is a VAT payer can hold place 1 with a higher price incl. VAT.
- **The estimate** is compared with the price **including VAT** (`last_price`): no winner with VAT is above the estimate, and of 20,715 bids
  with `value <= estimate < price` 20,712 were rejected. So "above the estimate" always uses `last_price`, and "cheaper than" uses `last_value`.
- Example `tid 16951, lot 20` (test `test_tid_16951_lot_20_...`): place 1 = 150,000 + 20% VAT = 180,000 (rejected), place 2 = 170,000 (valid, no VAT), estimate 250,000.

## Test participants
A participant whose name contains Տեստ / Test / Тест (e.g. tid 37339) is a test entry on the live portal, not a real participant. Like implausible bids it is excluded from every count
(`n_submitted_real`, single bid, winners, shares); the quality report counts these bids separately. Caveat: a real company with the word "Test" in its name would be excluded too (whole word, Latin/Cyrillic; Armenian as a prefix).

## 3. Implausible bid (`implausible_bid`): information, not a risk flag
- **Formula:** a bid whose last price (incl. VAT) is at least `implausible_bid.ratio` times the lot's estimated price, same currency. Default 10x.
  Estimates of 0 or in another currency are not comparable: such bids stay real.
- **Use:** implausible bids are **not participants**. `n_submitted_real` excludes them, and `single_bid`, `eliminated_to_one`, `low_price_drop`,
  `repeat_winner` and `co_bidding` are computed on the real bids. A lot whose only bids are implausible has no real participant and is not in any share.
- **Caveat:** an extra zero typed by mistake looks the same. Every implausible bid on our data was rejected. The summary counts implausible bids and the lots that have them,
  split by the number of real valid bids left. It does not call them a risk.

Who places implausible bids: `python -m apw.implausible_profile` writes a local, git-ignored profile (firms, tenders, buyers, and the winners they most often meet in a tender, with lift).
Implausible bids are common (about a third of awarded tenders have one), so a single implausible bid says nothing about a firm; the pattern across many buyers is what to look at.

## 3a. Cheaper bid rejected (`cheaper_rejected`)
- **Formula:** a real bid was rejected, its value without VAT is below that of the best valid bid (the winner, or the lowest-place valid bid
  when place 1 was rejected) and its price incl. VAT is not above the estimate.
- **Reading:** the bid was removed for a reason other than the price. Because places follow the value without VAT, this can only happen in lots
  where place 1 (or the places above the best valid one) was rejected, as in `tid 16951, lot 20`.
- **Caveat:** the reason is in the protocol PDF (not collected): missing documents or formal non-compliance are common. A flag is a reason to read the protocol, not a finding.

## 3b. One real bidder, no price drop (`single_bid_no_drop`)
- **Formula:** `single_bid` (one real bid, valid) and the winner's price is less than `single_bid_no_drop.max_drop_pct` % (default 1) below the estimate.
  Population: single-bid lots with a comparable price.
- **Caveat:** most single-bid lots have no drop at all (nobody to compete with), so this flag is common (see the summary) and weak alone;
  use it to sort, together with the buyer's share. A niche supplier may simply bid at a well-set estimate.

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

## 7. Short bidding window (`short_submission`)
- **Formula:** days between `publish_time` and `bid_end_time` (site-local times) of an awarded tender; flagged when below `short_submission.min_days`
  (default 7.5). Tenders with both times only. Windows below `floor_days` (6.99) are counted separately as a data check.
- **Threshold choice (full snapshot of 2026-12-04, 23,950 awarded tenders with both times):** the window has a practical floor of about 7 days.
  Percentiles 1/5/10/25/50: 7.01 / 7.18 / 9.69 / 10.04 / 10.87 days. 1,264 tenders sit between 6.99 and 7.5 days (the usual minimum), 838 between 7.5 and 8,
  576 between 8 and 10, and 3 are below 6.99 (data errors). So 7.5 marks "the buyer used the minimum"; 8.0 would add 838 tenders that are barely longer.
  Whether the floor is a legal minimum is not confirmed (the law is not checked here).
- **Era effect (checked on all statuses):** short windows (< 7.5 days) exist only in tenders published in 2018-2022 (median 7.7 days before 2022, about 11 from 2023 on;
  none in 2023, 2025 or 2026, 2 in 2024). The usual explanation would be a change of the rules or of the platform, which is not confirmed here. So the flag marks mostly the old regime;
  compare buyers within one period and do not read a share over the whole history as a buyer habit.
- **Caveat:** the flag alone says little (5.3% of tenders). The signal would be the share per buyer: buyers with at least `buyer_min_tenders` (10) tenders where at least
  `buyer_min_share` (50%) are short. In this snapshot no buyer does that (223 evaluated).
- Lists of flagged tenders and buyers are private files (`flags_short_submission*.csv`, git-ignored).

## Two implementations
`python -m apw.flags` (Python, reads raw pages) and `python -m apw.flags_sql` (DuckDB over `data/processed/*.parquet`) use the same formulas and
thresholds from `config/flags.json` and give identical summaries; `tests/test_flags_sql.py` checks this on the fixtures with the default and with lowered thresholds,
and it was checked on the full snapshot (24,080 tenders in the 2026-12-03 merge; on the 2026-12-04 merge the two summaries are byte-identical). Threshold comparisons are exact (DECIMAL, no floats).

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
and false-positive notes. Thresholds are first guesses; re-check them with the buyer and period split.
