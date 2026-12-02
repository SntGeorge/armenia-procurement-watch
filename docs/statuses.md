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
| awarded | Award, Finished | yes | every tender has at least one non-rejected bid. **Cannot tell Award from Finished** by data: both occur in the same weeks, and an `Award` tender from 2021 is still `Award`. Guess: Award = winner selected, Finished = procedure closed |
| failed | Failed | yes | only 20 of 104 have a non-rejected bid; 44 have no bids at all |
| canceled | Canceled | yes | no bids |
| superseded | Changed | yes | 84 of 103 have another tender with the same code in the window (the rest are probably replaced by a tid after 48999). Count only the replacing tender, otherwise a re-launch is counted twice |

## Used for
- Incremental update re-checks tenders whose status is not final (`is_final`), unknown statuses included.
- Competition metrics use the groups `evaluation` + `awarded` (`is_competed`).

## To confirm
1. What exactly separates `Award` from `Finished`?
2. Does `Failed` always mean "no valid bid / rejected all", or can it be set by the buyer?
3. Can an `awarded` tender change later (for example Award -> Finished)? Until known, the daily update also re-checks `Award` tenders for the first 30 days after the auction.
