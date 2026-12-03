# Red flags

**A flag is a risk indicator, not proof.** None of these flags says anything about a company's or a buyer's intentions.
Each flag has a formula, a threshold and a caveat. Code: `src/apw/flags.py`; run `python -m apw.flags data/raw reports/flags`. Public output: `reports/flags_summary.md/.json` (aggregates only).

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

## Privacy
Only the aggregate summary (`reports/flags_summary.*`: shares by flag, by tender group and status, counts of affected buyers) is committed.
Files with buyer names or supplier ids (`reports/flags_lots.csv`, `flags_buyers.csv`, `flags_detail.*`) are git-ignored and not published before Stage 6.
Even locally, individual entrepreneurs get no supplier id and there are no supplier names: no profiles of private persons.

## Not done yet (next batches)
Decoy bids (> 10x estimate), repeat winner per buyer, failed + relaunched (candidates are already listed in `reports/*_relaunch.csv`),
small price drop with many bidders, co-bidding pairs, Cardinal on OCDS. Also still to do: a manual check of the top-10 lots/buyers per flag
and false-positive notes.
