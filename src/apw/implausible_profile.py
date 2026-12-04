"""Local profile of the firms that place implausible bids (a last price at least ``implausible_bid.ratio`` times the estimate).

    python -m apw.implausible_profile <processed dir> <output prefix> [config json]
    -> <prefix>.md, <prefix>_firms.csv, <prefix>_pairs.csv

THE OUTPUT HAS COMPANY NAMES. It is git-ignored (``reports/implausible_profile*``) and not meant for publication before Stage 6.
Individual entrepreneurs are not in the data at all (no supplier id). An implausible bid can be a typo (an extra zero); a pattern across many
tenders and buyers is what is worth a look. A risk indicator, not proof.

Pairs: for a firm J with implausible bids and a firm W that won lots, over awarded tenders (unit = tender):
``joint`` = tenders where J has an implausible bid and W won a lot (J != W); ``share`` = joint / tenders of J with an implausible bid;
``lift`` = joint * N / (nJ * nW), N = awarded tenders with a company winner (lift 1 = independent).
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

from apw import flags_sql as S
from apw.buyers import load_synonyms
from apw.flags_config import DEFAULT_PATH, load_config


def analyse(processed_dir: str | Path, synonyms_path: str | Path | None = None, config: dict | None = None) -> dict:
    cfg = config if config is not None else load_config(DEFAULT_PATH)
    jp = cfg["implausible_profile"]
    con = S.connect(processed_dir)
    try:
        S._reference_tables(con, load_synonyms(synonyms_path))
        S._lot_tables(con, cfg)
        con.execute("""CREATE TEMP TABLE jb AS
            SELECT b.tid, b.lot_no, b.supplier_id AS sid, t.bkey, year(t.publish_time) AS yr
            FROM bj b JOIN tinfo t USING (tid)
            WHERE b.implausible AND t.grp = 'awarded' AND b.supplier_id IS NOT NULL AND NOT b.is_individual_entrepreneur""")
        con.execute("""CREATE TEMP TABLE names AS
            SELECT supplier_id AS sid, arg_max(supplier_name, tid) AS name FROM bids WHERE NOT is_individual_entrepreneur AND supplier_id IS NOT NULL GROUP BY 1""")
        n_awarded = con.execute("SELECT count(*) FROM tinfo WHERE grp = 'awarded'").fetchone()[0]
        tot = con.execute("""SELECT count(*), count(DISTINCT sid), count(DISTINCT tid), count(DISTINCT bkey) FROM jb""").fetchone()
        ie_implausible = con.execute("""SELECT count(*) FROM bj b JOIN tinfo t USING (tid) WHERE b.implausible AND t.grp = 'awarded' AND b.is_individual_entrepreneur""").fetchone()[0]

        con.execute(f"""CREATE TEMP TABLE firms AS
            SELECT j.sid, n.name, count(*) AS implausible_bids, count(DISTINCT j.tid) AS tenders, count(DISTINCT j.bkey) AS buyers,
                   coalesce(any_value(r.real_bids), 0) AS real_bids, coalesce(any_value(w.wins), 0) AS lots_won
            FROM jb j LEFT JOIN names n USING (sid)
            LEFT JOIN (SELECT supplier_id AS sid, count(*) AS real_bids FROM bj WHERE NOT implausible GROUP BY 1) r USING (sid)
            LEFT JOIN (SELECT supplier_id AS sid, count(*) AS wins FROM winner GROUP BY 1) w USING (sid)
            GROUP BY j.sid, n.name""")
        serial = int(jp["serial_min_tenders"])
        s = con.execute(f"""SELECT count(*), count(*) FILTER (WHERE real_bids = 0), count(*) FILTER (WHERE tenders >= {serial}),
                                   coalesce(sum(implausible_bids) FILTER (WHERE tenders >= {serial}), 0), count(*) FILTER (WHERE lots_won > 0) FROM firms""").fetchone()
        top10 = con.execute("SELECT coalesce(sum(implausible_bids), 0) FROM (SELECT implausible_bids FROM firms ORDER BY implausible_bids DESC LIMIT 10)").fetchone()[0]
        by_year = con.execute("SELECT yr, count(*), count(DISTINCT sid), count(DISTINCT tid) FROM jb GROUP BY 1 ORDER BY 1").fetchall()
        firm_rows = [dict(zip(("supplier_id", "name", "implausible_bids", "tenders_with_implausible_bid", "buyers", "real_bids", "lots_won"), r)) for r in con.execute(
            "SELECT sid, name, implausible_bids, tenders, buyers, real_bids, lots_won FROM firms WHERE tenders >= ? ORDER BY tenders DESC, implausible_bids DESC, sid",
            [int(jp["min_firm_tenders"])]).fetchall()]

        # pairs (implausible bidder, winner)
        con.execute("""CREATE TEMP TABLE wt AS
            SELECT DISTINCT w.supplier_id AS wid, w.tid, t.bkey FROM winner w JOIN tinfo t USING (tid)
            WHERE t.grp = 'awarded' AND w.supplier_id IS NOT NULL AND NOT w.is_ie""")
        n_win_tenders = con.execute("SELECT count(DISTINCT tid) FROM wt").fetchone()[0]
        con.execute(f"""CREATE TEMP TABLE jt AS
            SELECT DISTINCT sid, tid, bkey FROM jb WHERE sid IN (SELECT sid FROM firms WHERE tenders >= {int(jp['min_firm_tenders'])})""")
        con.execute("CREATE TEMP TABLE nj AS SELECT sid, count(DISTINCT tid) AS n FROM jt GROUP BY 1")
        con.execute("CREATE TEMP TABLE nw AS SELECT wid, count(DISTINCT tid) AS n FROM wt GROUP BY 1")
        pair_rows = []
        for sid, wid, joint, nbuy, njv, nwv, jn, wn in con.execute(f"""
                SELECT jt.sid, wt.wid, count(DISTINCT jt.tid) AS joint, count(DISTINCT jt.bkey) AS buyers, nj.n, nw.n, a.name, b.name
                FROM jt JOIN wt ON wt.tid = jt.tid AND wt.wid <> jt.sid
                JOIN nj ON nj.sid = jt.sid JOIN nw ON nw.wid = wt.wid
                LEFT JOIN names a ON a.sid = jt.sid LEFT JOIN names b ON b.sid = wt.wid
                GROUP BY jt.sid, wt.wid, nj.n, nw.n, a.name, b.name HAVING count(DISTINCT jt.tid) >= {int(jp['min_joint_tenders'])}""").fetchall():
            lift = joint * n_win_tenders / (njv * nwv)
            pair_rows.append({"implausible_bidder_id": sid, "implausible_bidder": jn, "winner_id": wid, "winner": wn, "joint_tenders": joint, "distinct_buyers": nbuy,
                              "implausible_bidder_tenders": njv, "winner_tenders": nwv, "share_of_implausible_bidder_tenders": round(joint / njv, 3), "lift": round(lift, 2)})
        pair_rows.sort(key=lambda r: (-r["lift"], -r["joint_tenders"], r["implausible_bidder_id"], r["winner_id"]))
        same = con.execute("""SELECT count(*) FROM (SELECT DISTINCT j.sid, j.tid FROM jb j JOIN wt ON wt.tid = j.tid AND wt.wid = j.sid)""").fetchone()[0]
    finally:
        con.close()
    return {"thresholds": jp, "awarded_tenders": n_awarded, "awarded_tenders_with_company_winner": n_win_tenders,
            "implausible_bids_by_companies": tot[0], "firms": tot[1], "tenders_with_implausible_bid": tot[2],
            "tenders_with_implausible_bid_pct": round(100 * tot[2] / n_awarded, 2) if n_awarded else None, "buyers": tot[3],
            "implausible_bids_by_individual_entrepreneurs_not_profiled": ie_implausible,
            "firms_without_any_real_bid": s[1], "firms_that_also_won_lots": s[4],
            "serial_firms": s[2], "serial_firms_share_of_implausible_bids_pct": round(100 * s[3] / tot[0], 1) if tot[0] else None,
            "top10_firms_share_of_implausible_bids_pct": round(100 * top10 / tot[0], 1) if tot[0] else None,
            "tenders_where_a_implausible_bidder_also_won": same,
            "by_year": [{"year": y, "implausible_bids": a, "firms": b, "tenders": c} for y, a, b, c in by_year],
            "_firms": firm_rows, "_pairs": pair_rows}


def to_markdown(s: dict) -> str:
    jp = s["thresholds"]
    L = ["# Implausible-bid participants: local profile", "",
         "**Local file with company names. Do not publish.** An implausible bid is a last price at least `implausible_bid.ratio` times the estimate; it can be a typing error. "
         "A pattern over many tenders and buyers is a risk indicator, not proof.", "",
         "## Size", "",
         "| metric | value |", "|---|---|",
         f"| firms with at least one implausible bid (awarded tenders, companies only) | {s['firms']} |",
         f"| implausible bids by those firms | {s['implausible_bids_by_companies']} |",
         f"| tenders with an implausible bid | {s['tenders_with_implausible_bid']} of {s['awarded_tenders']} ({s['tenders_with_implausible_bid_pct']}%) |",
         f"| buyers with an implausible bid in their tenders | {s['buyers']} |",
         f"| firms that never placed a real bid | {s['firms_without_any_real_bid']} |",
         f"| firms that also won lots | {s['firms_that_also_won_lots']} |",
         f"| serial firms (implausible bid in at least {jp['serial_min_tenders']} tenders) | {s['serial_firms']}, {s['serial_firms_share_of_implausible_bids_pct']}% of implausible bids |",
         f"| the 10 firms with most implausible bids | {s['top10_firms_share_of_implausible_bids_pct']}% of implausible bids |",
         f"| tenders where an implausible bidder also won a lot | {s['tenders_where_a_implausible_bidder_also_won']} |",
         f"| implausible bids by individual entrepreneurs (not profiled) | {s['implausible_bids_by_individual_entrepreneurs_not_profiled']} |", "",
         "## By year of publication", "", "| year | implausible bids | firms | tenders |", "|---|---|---|---|"]
    L += [f"| {r['year']} | {r['implausible_bids']} | {r['firms']} | {r['tenders']} |" for r in s["by_year"]]
    n = int(jp["top_n"])
    L += ["", f"## Firms with an implausible bid in at least {jp['min_firm_tenders']} tenders (top {n} of {len(s['_firms'])}; all in the CSV)", "",
          "| firm | tenders with implausible bid | implausible bids | buyers | real bids | lots won |", "|---|---|---|---|---|---|"]
    L += [f"| {r['name']} (id {r['supplier_id']}) | {r['tenders_with_implausible_bid']} | {r['implausible_bids']} | {r['buyers']} | {r['real_bids']} | {r['lots_won']} |" for r in s["_firms"][:n]]
    head = ["| implausible bidder | winner | joint | buyers | share | lift |", "|---|---|---|---|---|---|"]
    row = lambda r: f"| {r['implausible_bidder']} | {r['winner']} | {r['joint_tenders']} | {r['distinct_buyers']} | {r['share_of_implausible_bidder_tenders']} | {r['lift']} |"  # noqa: E731
    L += ["", f"## Winners seen in the same tenders as an implausible bidder (pairs with joint >= {jp['min_joint_tenders']}: {len(s['_pairs'])})", "",
          "`share` = joint tenders / tenders where the firm has an implausible bid; `lift` > 1 means they meet more often than chance (1 = independent).", "",
          f"### Highest lift (top {n})", ""] + head + [row(r) for r in s["_pairs"][:n]]
    by_joint = sorted(s["_pairs"], key=lambda r: (-r["joint_tenders"], -r["lift"], r["implausible_bidder_id"], r["winner_id"]))
    L += ["", f"### Most joint tenders (top {n})", ""] + head + [row(r) for r in by_joint[:n]]
    L += ["", "Caveats: a big winner appears in many tenders, so look at both lift and share; one buyer's repeated tenders can create a pair on their own "
          "(see the buyers column); a firm that bids high everywhere may simply be a careless bidder.", ""]
    return "\n".join(L)


def _csv(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        if rows:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not 2 <= len(args) <= 3:
        print("usage: python -m apw.implausible_profile <processed dir> <output prefix> [config json]")
        return 2
    cfg = load_config(args[2]) if len(args) == 3 else load_config(DEFAULT_PATH)
    s = analyse(args[0], "data/buyer_synonyms.csv", cfg)
    prefix = Path(args[1])
    prefix.parent.mkdir(parents=True, exist_ok=True)
    prefix.with_suffix(".md").write_text(to_markdown(s), encoding="utf-8")
    _csv(prefix.parent / (prefix.name + "_firms.csv"), s["_firms"])
    _csv(prefix.parent / (prefix.name + "_pairs.csv"), s["_pairs"])
    print(f"{s['firms']} firms, {s['tenders_with_implausible_bid']} tenders ({s['tenders_with_implausible_bid_pct']}%), {s['buyers']} buyers; "
          f"{len(s['_pairs'])} pairs -> {prefix}.md (local, has names)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
