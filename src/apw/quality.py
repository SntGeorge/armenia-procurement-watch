"""Data-quality report and first look for a raw crawl directory.

``python -m apw.quality data/raw reports/pilot``  ->  pilot.md + pilot.json
Every number in the report is computed here; nothing is typed by hand.
A flag is a risk signal, not proof: this report only counts, it does not name companies.
"""
from __future__ import annotations

import csv
import json
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

from apw.buyers import group_buyers, load_synonyms
from datetime import datetime

from apw.collect import RECHECK_AWARD_DAYS, STATUS_LOG, load_index
from apw.flags_config import DEFAULT_PATH, load_config
from apw.outcomes import RELAUNCH_FIELDS, competition, mixed_outcome_examples, relaunch_candidates
from apw.parse import ParseResult, Tender, parse_file
from apw.statuses import is_final, status_group

IMPLAUSIBLE_BID_RATIO = Decimal(str(load_config(DEFAULT_PATH)["implausible_bid"]["ratio"]))  # bid >= this x the estimate = implausible bid (config/flags.json)
HUGE = Decimal(10) ** 12
_OPTIONAL_TENDER_FIELDS = [f for f in Tender.model_fields if f not in {"tid", "source_url", "is_archive", "procurer_id", "has_changed_versions"}]


def left_final(row: dict) -> bool:
    """True if a logged status change leaves a status we treat as final (Finished/Failed/Canceled/Changed/Award older than
    RECHECK_AWARD_DAYS at the auction time). Award shortly after the auction is not final yet, so its change is expected."""
    old = row.get("old_status")
    if not is_final(old):
        return False
    if old == "Award":
        try:
            auction = datetime.fromisoformat(row["old_auction_time"])
            seen = datetime.fromisoformat(row["seen_at"])
        except (KeyError, TypeError, ValueError):
            return True  # cannot tell: count it, the report must not hide a broken assumption
        return (seen.replace(tzinfo=None) - auction).days > RECHECK_AWARD_DAYS
    return True


def _pct(n: int, d: int) -> float:
    return round(100 * n / d, 2) if d else 0.0


# Hypothesis (not confirmed by the site): the site's tender total leaves out re-published versions, cancelled tenders, drafts and
# not-yet-open tenders. The rows below show how close our count gets when these statuses are left out.
SITE_NOT_COUNTED_HYPOTHESIS = ("Changed", "Canceled", "Published", "Նոր")


def completeness(tenders: int, lots: int, site_totals: dict | None, by_status: dict | None = None) -> dict | None:
    """Ours vs the totals the site itself shows (config/flags.json -> site_totals). None if no totals are configured."""
    if not site_totals:
        return None
    out = {}
    for key, ours in (("tenders", tenders), ("lots", lots)):
        theirs = int(site_totals[key])
        out[key] = {"ours": ours, "theirs": theirs, "difference": ours - theirs,
                    "ours_pct_of_theirs": round(100 * ours / theirs, 2) if theirs else None}
    if by_status:
        kept = sum(v["tenders"] for k, v in by_status.items() if k not in SITE_NOT_COUNTED_HYPOTHESIS)
        theirs = int(site_totals["tenders"])
        out["by_status"] = by_status
        out["hypothesis"] = {"left_out_statuses": list(SITE_NOT_COUNTED_HYPOTHESIS), "tenders_left_out": tenders - kept,
                             "ours_without_them": kept, "difference_vs_site": kept - theirs}
    return out


def _by_status(results: list[ParseResult]) -> dict:
    out: dict[str, dict] = {}
    for r in results:
        row = out.setdefault(str(r.tender.status), {"tenders": 0, "lots": 0, "distinct_codes": set()})
        row["tenders"] += 1
        row["lots"] += len(r.lots)
        row["distinct_codes"].add(r.tender.code)
    return {k: {"tenders": v["tenders"], "lots": v["lots"], "distinct_codes": len(v["distinct_codes"])}
            for k, v in sorted(out.items(), key=lambda kv: -kv[1]["tenders"])}


def analyse(raw_dir: str | Path, synonyms_path: str | Path | None = None, config: dict | None = None) -> dict:
    raw = Path(raw_dir)
    config = config if config is not None else load_config(DEFAULT_PATH)
    index = load_index(raw)
    http = Counter(row["status"] for row in index.values())
    results: list[ParseResult] = []
    crashes: list[dict] = []
    for tid, row in sorted(index.items()):
        if row["status"] != 200:
            continue
        try:
            results.append(parse_file(raw / f"{tid}.html.gz", source_url=row["url"]))
        except Exception as e:  # a crash is a quality finding, not a reason to stop
            crashes.append({"tid": tid, "error": f"{type(e).__name__}: {e}"})
    n200 = http.get(200, 0)
    with_warnings = [r for r in results if r.warnings]

    tenders = [r.tender for r in results]
    empty = {f: sum(1 for t in tenders if getattr(t, f) in (None, "")) for f in _OPTIONAL_TENDER_FIELDS}
    codes = Counter(t.code for t in tenders if t.code)
    bids = [b for r in results for b in r.bids]

    odd = Counter()
    for b in bids:
        if b.estimated_price is None:
            odd["bid_without_estimate"] += 1
        elif b.estimated_price == 0:
            odd["bid_with_zero_estimate"] += 1
        same_cur = b.estimated_currency == b.first_currency  # ratios only make sense in one currency
        if same_cur and b.estimated_price and b.first_value is not None and b.first_value >= IMPLAUSIBLE_BID_RATIO * b.estimated_price:
            odd["bid_first_value_ge_implausible_ratio"] += 1
            if b.rejected:
                odd["...of which rejected"] += 1
        if b.first_currency != b.estimated_currency or b.last_currency != b.estimated_currency:
            odd["bid_in_other_currency_than_estimate"] += 1
        elif b.first_price is not None and b.last_price is not None and b.last_price > b.first_price:
            odd["last_bid_above_first_bid_same_currency"] += 1
        if b.supplier_id is None:
            odd["bid_without_supplier_id"] += 1
        if b.first_value is not None and b.first_value >= HUGE:
            odd["bid_first_value_ge_1e12"] += 1
        for v, p, pr in ((b.first_value, b.first_vat_pct, b.first_price), (b.last_value, b.last_vat_pct, b.last_price)):
            if None not in (v, p, pr) and abs(v * (1 + p / 100) - pr) > 1:
                odd["price_not_value_plus_vat"] += 1
    # a place may repeat among rejected bids (site quirk); among non-rejected ones it must be unique
    dup_places = Counter((b.tid, b.lot_no, b.place) for b in bids if not b.rejected)
    odd["duplicate_place_among_non_rejected"] = sum(1 for c in dup_places.values() if c > 1)

    # lots with at least one bid
    per_lot: dict[tuple[int, int], list] = {}
    for b in bids:
        per_lot.setdefault((b.tid, b.lot_no), []).append(b)
    dist = Counter(min(len(v), 5) for v in per_lot.values())
    single_bid = sum(1 for v in per_lot.values() if len(v) == 1)
    single_valid = sum(1 for v in per_lot.values() if sum(not b.rejected for b in v) == 1)
    zero_valid = sum(1 for v in per_lot.values() if all(b.rejected for b in v))
    by_status: dict[str, list[int]] = {}
    for r in results:
        lots_here: dict[int, int] = {}
        for b in r.bids:
            lots_here[b.lot_no] = lots_here.get(b.lot_no, 0) + 1
        row = by_status.setdefault(str(r.tender.status), [0, 0])
        row[0] += len(lots_here)
        row[1] += sum(1 for n in lots_here.values() if n == 1)
    single_by_status = {k: {"lots_with_bids": v[0], "single_bid_lots": v[1], "pct": _pct(v[1], v[0])}
                        for k, v in sorted(by_status.items()) if v[0]}
    groups_count = Counter(status_group(t.status) for t in tenders)
    buyer_groups = group_buyers(Counter(t.procurer for t in tenders if t.procurer), load_synonyms(synonyms_path))
    top_buyers = sorted(((g["display"], g["tenders"]) for g in buyer_groups.values() if not g["ambiguous"]), key=lambda x: -x[1])[:10]
    buyers = Counter(t.procurer for t in tenders if t.procurer)
    n_lots_total = sum(len(r.lots) for r in results)
    ie_bids = sum(b.is_individual_entrepreneur for b in bids)

    transitions: Counter = Counter()
    final_exits: Counter = Counter()
    log_path = raw / STATUS_LOG
    if log_path.exists():
        for line in log_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                transitions[f"{row['old_status']} -> {row['new_status']}"] += 1
                if left_final(row):
                    final_exits[f"{row['old_status']} -> {row['new_status']}"] += 1
    relaunch = relaunch_candidates(results)

    return {
        "_relaunch_rows": relaunch,
        "status_transitions_logged": dict(transitions),
        "transitions_out_of_final_status": sum(final_exits.values()),
        "transitions_out_of_final_status_detail": dict(final_exits),
        "test_participant_bids": sum(b.is_test_participant for b in bids),
        "test_participant_tenders": len({b.tid for b in bids if b.is_test_participant}),
        "relaunch_candidates": dict(Counter(r["reason"] for r in relaunch)),
        "competition_awarded": competition(results, {"awarded"}),
        "competition_evaluation": competition(results, {"evaluation"}),
        "competition_failed_tenders": competition(results, {"failed"}),
        "mixed_outcome_examples": mixed_outcome_examples(results, 3, {"awarded"}),
        "fetched_tids": len(index),
        "http_status": {str(k): v for k, v in sorted(http.items())},
        "pages_200": n200,
        "parsed_without_crash": len(results),
        "parse_crashes": crashes,
        "pages_with_warnings": len(with_warnings),
        "parsed_clean_pct": _pct(len(results) - len(with_warnings), n200),
        "warning_samples": sorted({w for r in with_warnings for w in r.warnings})[:15],
        "tender_status": dict(Counter(t.status for t in tenders)),
        "procurement_type": dict(Counter(t.procurement_type for t in tenders)),
        "empty_tender_fields": {k: v for k, v in empty.items() if v},
        "tenders": len(tenders),
        "lots": n_lots_total,
        "completeness_vs_site": completeness(len(tenders), n_lots_total, config.get("site_totals"), _by_status(results)),
        "bids": len(bids),
        "individual_entrepreneur_bids": ie_bids,
        "duplicate_codes": {"codes_seen_more_than_once": sum(1 for c in codes.values() if c > 1),
                            "tenders_involved": sum(c for c in codes.values() if c > 1)},
        "odd_values": dict(odd),
        "lots_with_bids": len(per_lot),
        "bids_per_lot": {("5+" if k == 5 else str(k)): v for k, v in sorted(dist.items())},
        "single_bid_lots": single_bid,
        "single_bid_lots_pct": _pct(single_bid, len(per_lot)),
        "lots_with_exactly_one_non_rejected_bid": single_valid,
        "lots_with_exactly_one_non_rejected_bid_pct": _pct(single_valid, len(per_lot)),
        "lots_where_all_bids_rejected": zero_valid,
        "lots_where_all_bids_rejected_pct": _pct(zero_valid, len(per_lot)),
        "tender_status_group": dict(groups_count),
        "single_bid_by_tender_status": single_by_status,
        "distinct_buyers_normalized": len(buyer_groups),
        "ambiguous_buyer_names": sum(1 for g in buyer_groups.values() if g["ambiguous"]),
        "top_buyers_by_tenders": top_buyers,
        "distinct_buyers": len(buyers),
        "distinct_suppliers": len({b.supplier_id for b in bids if b.supplier_id}),
    }


def _competition_table(s: dict, table) -> str:
    rows = []
    for label, key in (("awarded tenders (headline)", "competition_awarded"),
                       ("evaluation tenders (not final, shown separately)", "competition_evaluation"),
                       ("failed tenders (for information)", "competition_failed_tenders")):
        c = s[key]
        rows.append((label, c["tenders"], c["lots_with_bids"], c["lots_won"], c["lots_winner_unclear"], c["lots_no_valid_bid"],
                     f"{c['single_valid_lots']} of {c['lots_with_valid_bid']} ({c['single_valid_pct']}%)",
                     f"{c['single_submitted_lots']} ({c['single_submitted_pct']}%)"))
    return table(rows, ("tender group", "tenders", "lots with bids", "won", "winner unclear", "no valid bid",
                        "exactly 1 valid bid (of lots with a valid bid)", "exactly 1 bid submitted"))


def to_markdown(s: dict) -> str:
    def table(rows, head):
        out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
        out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
        return "\n".join(out)

    L = ["# Data-quality report", "", "_Generated by `python -m apw.quality`. A flag is a risk signal, not proof._", ""]
    L += ["## Fetch and parse", "",
          table([("tids processed", s["fetched_tids"]), ("pages with data (HTTP 200)", s["pages_200"]),
                 ("parsed without crash", s["parsed_without_crash"]), ("parsed with no warnings, %", s["parsed_clean_pct"]),
                 ("pages with warnings", s["pages_with_warnings"]), ("HTTP statuses", s["http_status"])], ("metric", "value")), ""]
    c = s.get("completeness_vs_site")
    if c:
        L += ["## Completeness against the site totals", "",
              table([(k, c[k]["ours"], c[k]["theirs"], f"{c[k]['difference']:+d}", f"{c[k]['ours_pct_of_theirs']}%") for k in ("tenders", "lots")],
                    ("what", "ours", "site", "difference (ours - site)", "ours as % of site")), ""]
        if "by_status" in c:
            h = c["hypothesis"]
            L += ["Our tenders by status:", "",
                  table([(k, v["tenders"], v["lots"], v["distinct_codes"]) for k, v in c["by_status"].items()],
                        ("status", "tenders", "lots", "distinct codes")), "",
                  f"Hypothesis (not confirmed by the site): its total leaves out {', '.join(h['left_out_statuses'])}. That removes {h['tenders_left_out']} of our tenders, "
                  f"leaving {h['ours_without_them']}, which is {h['difference_vs_site']:+d} against the site.", ""]
        L += [
              "Site totals are typed into `config/flags.json` (`site_totals`) from the counters the site shows; update them when the site grows. "
              "Our numbers count tenders and lots parsed from saved pages (HTTP 200).", ""]
    if s["parse_crashes"]:
        L += ["Parser crashes:", ""] + [f"- tid {c['tid']}: {c['error']}" for c in s["parse_crashes"]] + [""]
    if s["warning_samples"]:
        L += ["Distinct warnings (first 15):", ""] + [f"- {w}" for w in s["warning_samples"]] + [""]
    L += ["## Volume", "",
          table([("tenders", s["tenders"]), ("lots", s["lots"]), ("bids", s["bids"]),
                 ("distinct buyer names as published", s["distinct_buyers"]),
                 ("distinct buyers after normalization", s["distinct_buyers_normalized"]),
                 ("buyer names too cut to identify", s["ambiguous_buyer_names"]), ("distinct suppliers (by id)", s["distinct_suppliers"]),
                 ("bids by individual entrepreneurs", s["individual_entrepreneur_bids"])], ("metric", "value")), "",
          f"Status: {s['tender_status']}  ", f"Status groups (hypothesis, see docs/statuses.md): {s['tender_status_group']}  ", f"Type: {s['procurement_type']}", ""]
    if s["mixed_outcome_examples"]:
        L += ["## Tenders whose lots ended differently (examples, awarded group)", ""]
        for e in s["mixed_outcome_examples"]:
            L.append(f"- tid {e['tid']} ({e['status']}, {e['code']}): {e['lots']} lots, outcomes {e['outcomes']}; "
                     f"first lots as (place, bid): {e['sample']}")
        L.append("")
    L += ["## Re-launch candidates and status transitions", "",
          f"Candidates for a future re-launch flag (details in the `_relaunch.csv` next to this report): {s['relaunch_candidates'] or 'none'}  ",
          f"Status transitions seen when a saved page was fetched again: {s['status_transitions_logged'] or 'none yet (needs the daily re-check)'}  ",
          f"Transitions OUT OF a final status (Finished/Failed/Canceled/Changed/old Award): **{s['transitions_out_of_final_status']}**"
          + (f" {s['transitions_out_of_final_status_detail']}" if s["transitions_out_of_final_status"] else " (as assumed: final tenders do not change)"), ""]
    if s["transitions_out_of_final_status"]:
        L += ["> **Warning:** our assumption that final statuses never change is wrong for these tenders; the rotation re-check and `docs/statuses.md` must be revisited.", ""]
    L += ["## Test participants", "",
          f"Bids by test participants (name contains Տեստ / Test / Тест): {s['test_participant_bids']} in {s['test_participant_tenders']} tenders. "
          "They are not counted as participants, like implausible bids (`docs/flags.md`).", ""]
    L += ["## Empty fields (tenders)", "", str(s["empty_tender_fields"] or "none"), ""]
    L += ["## Duplicates and odd values", "",
          f"Codes appearing in more than one tender (re-launch signal): {s['duplicate_codes']}", "",
          table(sorted(s["odd_values"].items()), ("check", "count")), ""]
    L += ["## First look", "",
          table(sorted(s["bids_per_lot"].items()), ("bids in lot", "lots")), "",
          table([("lots with bids", s["lots_with_bids"]),
                 ("lots with exactly 1 bid", f"{s['single_bid_lots']} ({s['single_bid_lots_pct']}%)"),
                 ("lots with exactly 1 non-rejected bid", f"{s['lots_with_exactly_one_non_rejected_bid']} ({s['lots_with_exactly_one_non_rejected_bid_pct']}%)"),
                 ("lots where every bid is rejected", f"{s['lots_where_all_bids_rejected']} ({s['lots_where_all_bids_rejected_pct']}%)")],
                ("metric", "value")), "",
          _competition_table(s, table), "",
          "Lot outcomes (derived from the bids table, see docs/statuses.md): `won` = a not-rejected bid has place 1; "
          "`winner_unclear` = valid bids exist but the place-1 bid was rejected; `no_valid_bid` = the lot failed.", "",
          "Single-bid lots by tender status (statuses are the site's own; their exact meaning is not yet documented):", "",
          table([(k, v["lots_with_bids"], v["single_bid_lots"], f"{v['pct']}%") for k, v in s["single_bid_by_tender_status"].items()],
                ("status", "lots with bids", "1-bid lots", "share")), "",
          "Top buyers by number of tenders (normalized with `apw.buyers`; names cut by the site are left out):", "",
          table(s["top_buyers_by_tenders"], ("buyer", "tenders")), ""]
    return "\n".join(L)


README_START, README_END = "<!-- pilot-findings:start -->", "<!-- pilot-findings:end -->"


def findings_markdown(s: dict) -> str:
    """Three plain-language observations; every number comes from the summary dict."""
    odd = s["odd_values"]
    ge10 = odd.get("bid_first_value_ge_implausible_ratio", 0)
    rej = odd.get("...of which rejected", 0)
    return "\n".join([
        f"1. **Coverage.** Crawl of {s['fetched_tids']} consecutive tids: {s['pages_200']} had a tender page, "
        f"{s['http_status'].get('404', 0)} returned 404 (the tid sequence has gaps). "
        f"{s['parsed_clean_pct']}% of pages parsed with no warnings; {s['tenders']} tenders, {s['lots']} lots, {s['bids']} bids.",
        f"2. **Competition.** In tenders with status group awarded (hypothesis, `docs/statuses.md`), "
        f"{s['competition_awarded']['single_valid_pct']}% of the {s['competition_awarded']['lots_with_valid_bid']} lots "
        f"that have at least one valid (not rejected) bid have exactly one valid bid; "
        f"{s['competition_awarded']['lots_no_valid_bid']} more lots had no valid bid at all. "
        f"Tenders still in evaluation are reported separately. "
        f"This is a risk indicator, not proof: a lot can be single-bid for ordinary reasons.",
        f"3. **Very high first bids are common.** {ge10} of {s['bids']} bids "
        f"({_pct(ge10, s['bids'])}%) have a first bid at least {IMPLAUSIBLE_BID_RATIO}x the estimate; {rej} of those were rejected. "
        f"The first bid is placed before the live auction, so the `implausible_bid` rule (`docs/flags.md`) looks at the last price instead; implausible bids are not counted as participants.",
    ])


def update_readme(summary: dict, readme: Path) -> None:
    text = readme.read_text(encoding="utf-8")
    block = f"{README_START}\n{findings_markdown(summary)}\n{README_END}"
    if README_START in text and README_END in text:
        head, rest = text.split(README_START, 1)
        text = head + block + rest.split(README_END, 1)[1]
    else:
        text = text.rstrip("\n") + f"\n\n## Findings (generated)\n\n{block}\n"
    readme.write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (2, 3):
        print("usage: python -m apw.quality <raw dir> <output prefix, e.g. reports/pilot> [README.md to update]")
        return 2
    summary = analyse(args[0], "data/buyer_synonyms.csv")
    relaunch_rows = summary.pop("_relaunch_rows")
    prefix = Path(args[1])
    prefix.parent.mkdir(parents=True, exist_ok=True)
    with prefix.with_name(prefix.name + "_relaunch.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=RELAUNCH_FIELDS)
        w.writeheader()
        w.writerows(relaunch_rows)
    prefix.with_suffix(".json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    prefix.with_suffix(".md").write_text(to_markdown(summary), encoding="utf-8")
    if len(args) == 3:
        update_readme(summary, Path(args[2]))
    print(f"{summary['pages_200']} pages, {summary['parsed_clean_pct']}% clean -> {prefix}.md / .json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
