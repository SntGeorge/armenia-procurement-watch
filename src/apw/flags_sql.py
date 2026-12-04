"""The red flags in SQL (DuckDB) over the processed tables: same formulas, same thresholds, same output as ``apw.flags``.

    python -m apw.flags_sql <processed dir, e.g. data/processed> <output prefix, e.g. reports/flags> [config json]

The tables come from ``python -m apw.build``. Lot flags, group counts, repeat winners and co-bidding pairs are computed in SQL;
money is DECIMAL, so every comparison with a threshold is exact. Reference data that is not arithmetic (buyer-name normalization,
tender status groups) is mapped once per distinct value in Python (``apw.buyers``, ``apw.statuses``) and joined. The summary is
assembled by the same functions as in ``apw.flags``, and ``tests/test_flags_sql.py`` checks that both give identical results.
Individual entrepreneurs are already masked in the tables (no supplier id), so they never reach a supplier-level output.
"""
from __future__ import annotations

import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

import duckdb

from apw import flags as F
from apw.buyers import load_synonyms, normalize
from apw.flags_config import load_config
from apw.flags_extra import MAX_PARTICIPANTS_FOR_PAIRS, short_submission
from apw.statuses import status_group

FLAG_ORDER = ("single_bid", "eliminated_to_one", "low_price_drop", "single_bid_no_drop")


def _dec(x) -> str:
    return f"CAST('{Decimal(str(x))}' AS DECIMAL(38,8))"


def connect(processed_dir: str | Path) -> duckdb.DuckDBPyConnection:
    d = Path(processed_dir)
    con = duckdb.connect()
    for t in ("tenders", "lots", "bids"):
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_parquet('{str(d / (t + '.parquet')).replace(chr(39), chr(39) * 2)}')")
    return con


def _reference_tables(con, synonyms) -> None:
    """One row per distinct status / procurer: the group and the normalized buyer (rules live in Python)."""
    con.execute("CREATE TEMP TABLE status_map (status VARCHAR, grp VARCHAR)")
    for (st,) in con.execute("SELECT DISTINCT status FROM tenders").fetchall():
        con.execute("INSERT INTO status_map VALUES (?, ?)", [st, status_group(st)])
    con.execute("CREATE TEMP TABLE buyer_map (procurer VARCHAR, bkey VARCHAR, bname VARCHAR, bamb BOOLEAN)")
    for (p,) in con.execute("SELECT DISTINCT coalesce(procurer, '') FROM tenders").fetchall():
        b = normalize(p, synonyms)
        con.execute("INSERT INTO buyer_map VALUES (?, ?, ?, ?)", [p, b.key, b.name, b.ambiguous])
    con.execute("""CREATE TEMP TABLE tinfo AS
        SELECT t.tid, t.code, t.status, t.publish_time, t.bid_end_time, s.grp, m.bkey, m.bname, m.bamb
        FROM tenders t JOIN status_map s ON s.status IS NOT DISTINCT FROM t.status
                       JOIN buyer_map m ON m.procurer = coalesce(t.procurer, '')""")


def _lot_tables(con, cfg) -> None:
    """Implausible split, lot counts, winner, best valid bid, cheaper-rejected count, price drop: the lot-level formulas."""
    ratio = _dec(cfg["implausible_bid"]["ratio"])
    con.execute(f"""CREATE TEMP TABLE bj AS
        SELECT *, (NOT coalesce(is_test_participant, FALSE) AND comparable AND last_price >= {ratio} * estimated_price) AS implausible,
               coalesce(is_test_participant, FALSE) AS is_test,
               (coalesce(is_test_participant, FALSE) OR (comparable AND last_price >= {ratio} * estimated_price)) AS excluded FROM (
            SELECT *, (estimated_price IS NOT NULL AND estimated_price > 0 AND last_price IS NOT NULL
                       AND coalesce(estimated_currency, 'AMD') = coalesce(last_currency, 'AMD')) AS comparable FROM bids)""")
    con.execute("""CREATE TEMP TABLE lot AS
        SELECT tid, lot_no, count(*) AS n_raw,
               count(*) FILTER (WHERE implausible) AS n_implausible,
               count(*) FILTER (WHERE implausible AND NOT rejected) AS n_implausible_valid,
               count(*) FILTER (WHERE NOT excluded) AS n_sub,
               count(*) FILTER (WHERE NOT excluded AND NOT rejected) AS n_valid,
               count(*) FILTER (WHERE NOT excluded AND NOT rejected AND place = 1) AS n_p1
        FROM bj GROUP BY tid, lot_no""")
    con.execute("""CREATE TEMP TABLE winner AS
        SELECT DISTINCT ON (tid, lot_no) tid, lot_no, estimated_price AS est, last_price AS price, comparable,
               supplier_id, supplier_name, is_individual_entrepreneur AS is_ie
        FROM bj WHERE NOT excluded AND NOT rejected AND place = 1 ORDER BY tid, lot_no, row_no""")
    con.execute("""CREATE TEMP TABLE ref AS
        SELECT DISTINCT ON (tid, lot_no) tid, lot_no, last_value, last_currency
        FROM bj WHERE NOT excluded AND NOT rejected ORDER BY tid, lot_no, place NULLS LAST, row_no""")
    con.execute("""CREATE TEMP TABLE cheap AS
        SELECT b.tid, b.lot_no, count(*) AS n FROM bj b JOIN ref r USING (tid, lot_no)
        WHERE NOT b.excluded AND b.rejected AND b.last_value IS NOT NULL AND r.last_value IS NOT NULL AND b.last_value < r.last_value
          AND b.comparable AND b.last_price <= b.estimated_price
          AND coalesce(b.last_currency, 'AMD') = coalesce(r.last_currency, 'AMD')
        GROUP BY b.tid, b.lot_no""")
    con.execute("""CREATE TEMP TABLE first_valid AS
        SELECT DISTINCT ON (tid, lot_no) tid, lot_no, supplier_id, is_individual_entrepreneur AS is_ie
        FROM bids WHERE NOT rejected ORDER BY tid, lot_no, row_no""")
    lo, sb, mv = _dec(cfg["low_price_drop"]["max_drop_pct"]), _dec(cfg["single_bid_no_drop"]["max_drop_pct"]), int(cfg["low_price_drop"]["min_valid_bids"])
    con.execute(f"""CREATE TEMP TABLE lotf AS
        SELECT l.*, t.code, t.grp, t.bkey, t.bname, t.bamb,
               CASE WHEN l.n_valid = 0 THEN 'no_valid_bid' WHEN l.n_p1 > 0 THEN 'won' ELSE 'winner_unclear' END AS outcome,
               (l.n_sub = 1 AND l.n_valid = 1) AS single, (l.n_sub >= 2 AND l.n_valid = 1) AS elim,
               coalesce(c.n, 0) AS n_cheap,
               (w.tid IS NOT NULL AND w.comparable) AS has_drop,
               CASE WHEN w.tid IS NOT NULL AND w.comparable THEN CAST((w.est - w.price) * 100 AS DOUBLE) / CAST(w.est AS DOUBLE) END AS drop_pct,
               (w.tid IS NOT NULL AND w.comparable AND l.n_valid >= {mv}) AS in_drop_pop,
               (w.tid IS NOT NULL AND w.comparable AND l.n_valid >= {mv} AND (w.est - w.price) * 100 < {lo} * w.est) AS low_drop,
               (l.n_sub = 1 AND l.n_valid = 1 AND w.tid IS NOT NULL AND w.comparable AND (w.est - w.price) * 100 < {sb} * w.est) AS sbnd
        FROM lot l JOIN tinfo t USING (tid) LEFT JOIN winner w USING (tid, lot_no) LEFT JOIN cheap c USING (tid, lot_no)""")


def analyse_connection(con, synonyms: dict[str, str] | None, cfg: dict) -> dict:
    _reference_tables(con, synonyms)
    _lot_tables(con, cfg)
    min_lots = int(cfg["min_lots_for_buyer_ranking"])
    summary: dict = {"flag_definitions": F.FLAGS, "thresholds": cfg, "groups": {}}

    # ---- groups
    rows = con.execute("""SELECT grp, count(*), count(*) FILTER (WHERE n_sub = 0), count(*) FILTER (WHERE outcome = 'no_valid_bid'),
                                 count(*) FILTER (WHERE n_valid > 0), count(*) FILTER (WHERE single), count(*) FILTER (WHERE elim),
                                 count(*) FILTER (WHERE sbnd), count(*) FILTER (WHERE n_valid > 0 AND n_cheap > 0)
                          FROM lotf WHERE grp IN ('awarded', 'evaluation') GROUP BY grp""").fetchall()
    tenders = dict(con.execute("SELECT grp, count(*) FROM tinfo GROUP BY grp").fetchall())
    by_grp = {r[0]: r for r in rows}
    for g in ("awarded", "evaluation"):
        r = by_grp.get(g, (g, 0, 0, 0, 0, 0, 0, 0, 0))
        c = Counter({"tenders": tenders.get(g, 0), "lots_with_bids": r[1], "lots_only_implausible_bids": r[2], "outcome_no_valid_bid": r[3],
                     "lots_with_valid_bid": r[4], "single_bid": r[5], "eliminated_to_one": r[6], "single_bid_no_drop": r[7],
                     "cheaper_rejected": r[8]})
        c["outcome_no_valid_bid"] = r[3]
        summary["groups"][g] = F._group_summary(c)

    # ---- buyers (awarded, lots with a valid bid)
    buyer_rows = []
    for name, amb, n_tids, n, sb, el in con.execute("""
            SELECT arg_max(bname, tid), arg_max(bamb, tid), count(DISTINCT tid), count(*), count(*) FILTER (WHERE single), count(*) FILTER (WHERE elim)
            FROM lotf WHERE grp = 'awarded' AND n_valid > 0 GROUP BY bkey""").fetchall():
        buyer_rows.append({"buyer": name, "ambiguous_name": amb, "tenders": n_tids, "lots_with_valid_bid": n, "single_bid": sb,
                           "single_bid_pct": round(100 * sb / n, 1), "eliminated_to_one": el,
                           "eliminated_to_one_pct": round(100 * el / n, 1)})
    F.buyer_sections(summary, buyer_rows, min_lots)
    summary["min_lots_for_buyer_ranking"] = min_lots

    # ---- by tender status
    by_status = {}
    for st, n, sb, el in con.execute("""SELECT t.status, count(*), count(*) FILTER (WHERE l.single), count(*) FILTER (WHERE l.elim)
                                        FROM lotf l JOIN tinfo t USING (tid) WHERE l.n_valid > 0 GROUP BY t.status""").fetchall():
        by_status[str(st)] = {"group": status_group(st), "lots_with_valid_bid": n, "single_bid": sb, "single_bid_pct": round(100 * sb / n, 1),
                              "eliminated_to_one": el, "eliminated_to_one_pct": round(100 * el / n, 1)}
    summary["by_tender_status"] = dict(sorted(by_status.items(), key=lambda kv: -kv[1]["lots_with_valid_bid"]))

    # ---- extra counters (awarded)
    e = con.execute("""SELECT count(*), count(*) FILTER (WHERE n_implausible > 0), coalesce(sum(n_implausible), 0), coalesce(sum(n_implausible_valid), 0),
                              count(*) FILTER (WHERE n_implausible > 0 AND n_valid = 0), count(*) FILTER (WHERE n_implausible > 0 AND n_valid = 1),
                              count(*) FILTER (WHERE n_implausible > 0 AND n_valid >= 2), count(*) FILTER (WHERE in_drop_pop),
                              count(*) FILTER (WHERE low_drop), count(*) FILTER (WHERE single AND has_drop), count(*) FILTER (WHERE sbnd),
                              count(*) FILTER (WHERE n_sub > n_valid AND n_valid > 0), count(*) FILTER (WHERE n_valid > 0 AND n_cheap > 0)
                       FROM lotf WHERE grp = 'awarded'""").fetchone()
    extra = Counter({"lots_with_bids": e[0], "implausible_lots": e[1], "implausible_bids": int(e[2]), "implausible_bids_not_rejected": int(e[3]),
                     "implausible_lots_real_valid_0": e[4], "implausible_lots_real_valid_1": e[5], "implausible_lots_real_valid_2plus": e[6],
                     "drop_population": e[7], "low_price_drop": e[8], "sbnd_population": e[9], "sbnd": e[10],
                     "rejected_population": e[11], "cheaper_rejected": e[12]})
    drops = [d for (d,) in con.execute("SELECT drop_pct FROM lotf WHERE grp = 'awarded' AND has_drop ORDER BY drop_pct").fetchall()]

    # ---- flagged lots (private rows)
    lots_rows = []
    for (tid, code, lot_no, bname, n_raw, n_sub, n_valid, outcome, single, elim, low, sbnd, n_cheap, drop, n_implausible, sup, ie) in con.execute("""
            SELECT l.tid, l.code, l.lot_no, l.bname, l.n_raw, l.n_sub, l.n_valid, l.outcome, l.single, l.elim, l.low_drop, l.sbnd, l.n_cheap,
                   l.drop_pct, l.n_implausible, f.supplier_id, f.is_ie
            FROM lotf l LEFT JOIN first_valid f USING (tid, lot_no)
            WHERE l.grp = 'awarded' AND (l.single OR l.elim OR l.low_drop OR l.sbnd OR l.n_cheap > 0)
            ORDER BY l.tid, l.lot_no""").fetchall():
        names = [k for k, v in zip(FLAG_ORDER, (single, elim, low, sbnd)) if v]
        if n_cheap:
            names.append("cheaper_rejected")
        lots_rows.append({"tid": tid, "code": code, "lot_no": lot_no, "buyer": bname, "n_submitted_raw": n_raw, "n_submitted_real": n_sub,
                          "n_valid": n_valid, "outcome": outcome, "flags": ";".join(names),
                          "drop_pct": "" if drop is None else round(drop, 2), "n_implausible_bids": n_implausible, "n_cheaper_rejected": n_cheap,
                          "valid_supplier_id": "" if sup is None or ie else (sup or "")})

    rw_summary, rw_pairs = _repeat_winners(con, cfg)
    cb_summary, cb_pairs = _co_bidding(con, cfg)
    short_rows = [{"tid": tid, "code": code, "buyer_key": k, "buyer": n, "ambiguous": a, "publish_time": p, "bid_end_time": b, "days": d}
                  for tid, code, k, n, a, p, b, d in con.execute("""
                      SELECT tid, code, bkey, bname, bamb, publish_time, bid_end_time, (epoch(bid_end_time) - epoch(publish_time)) / 86400.0
                      FROM tinfo WHERE grp = 'awarded' AND publish_time IS NOT NULL AND bid_end_time IS NOT NULL ORDER BY tid""").fetchall()]
    sh_summary, sh_tenders, sh_buyers = short_submission(short_rows, cfg)
    summary["extra_flags"] = F._extra_flags(extra, drops, summary["groups"]["awarded"], rw_summary, cb_summary, sh_summary)
    summary["_lots"], summary["_buyers"] = lots_rows, buyer_rows
    summary["_repeat_pairs"], summary["_co_pairs"] = rw_pairs, cb_pairs
    summary["_short_tenders"], summary["_short_buyers"] = sh_tenders, sh_buyers
    return summary


def _repeat_winners(con, cfg) -> tuple[dict, list[dict]]:
    c = cfg["repeat_winner"]
    con.execute("""CREATE TEMP TABLE won AS
        SELECT w.tid, w.lot_no, t.bkey, t.bname, t.bamb, w.supplier_id, w.supplier_name, w.is_ie
        FROM winner w JOIN tinfo t USING (tid) WHERE t.grp = 'awarded'""")
    skipped = con.execute("SELECT count(*) FROM won WHERE bamb").fetchone()[0]
    buyers = {k: (n, w) for k, n, w in con.execute("SELECT bkey, arg_max(bname, tid), count(*) FROM won WHERE NOT bamb GROUP BY bkey").fetchall()}
    evaluated = {k: v for k, v in buyers.items() if v[1] >= int(c["min_won_lots"])}
    pairs = []
    for bkey, sid, sname, lots, n_tids in con.execute("""
            SELECT bkey, supplier_id, arg_max(supplier_name, tid), count(*), count(DISTINCT tid)
            FROM won WHERE NOT bamb AND NOT is_ie AND supplier_id IS NOT NULL GROUP BY bkey, supplier_id""").fetchall():
        if bkey not in evaluated:
            continue
        bname, won = evaluated[bkey]
        share = lots / won
        if share >= float(c["min_share"]) and n_tids >= int(c["min_tenders"]):
            pairs.append({"buyer": bname, "supplier_id": sid, "supplier_name": sname, "won_lots": lots, "buyer_won_lots": won,
                          "share_pct": round(100 * share, 1), "tenders": n_tids})
    pairs.sort(key=lambda p: (-p["share_pct"], -p["won_lots"], p["buyer"], p["supplier_id"]))
    total = sum(w for _, w in evaluated.values())
    in_pairs = sum(p["won_lots"] for p in pairs)
    return {"buyers_with_won_lots": len(buyers), "buyers_evaluated": len(evaluated), "buyers_flagged": len({p["buyer"] for p in pairs}),
            "pairs_flagged": len(pairs), "won_lots_in_evaluated_buyers": total, "won_lots_in_flagged_pairs": in_pairs,
            "won_lots_in_flagged_pairs_pct": round(100 * in_pairs / total, 2) if total else 0.0,
            "lots_of_buyers_with_cut_names_skipped": skipped}, pairs


def _co_bidding(con, cfg) -> tuple[dict, list[dict]]:
    c = cfg["co_bidding"]
    min_joint = int(c["min_joint_tenders"])
    con.execute("""CREATE TEMP TABLE tp AS
        SELECT DISTINCT b.tid, b.supplier_id AS sid FROM bj b JOIN tinfo t USING (tid)
        WHERE t.grp = 'awarded' AND NOT b.excluded AND b.supplier_id IS NOT NULL AND NOT b.is_individual_entrepreneur""")
    names = dict(con.execute("""SELECT b.supplier_id, arg_min(b.supplier_name, b.tid * 100000 + b.row_no) FROM bj b JOIN tinfo t USING (tid)
                                WHERE t.grp = 'awarded' AND NOT b.excluded AND b.supplier_id IS NOT NULL AND NOT b.is_individual_entrepreneur
                                GROUP BY b.supplier_id""").fetchall())
    skipped = con.execute(f"SELECT count(*) FROM (SELECT tid FROM tp GROUP BY tid HAVING count(*) > {MAX_PARTICIPANTS_FOR_PAIRS})").fetchone()[0]
    con.execute(f"""CREATE TEMP TABLE tp2 AS
        SELECT tp.tid, tp.sid, t.bkey FROM tp JOIN tinfo t USING (tid)
        WHERE tp.tid IN (SELECT tid FROM tp GROUP BY tid HAVING count(*) <= {MAX_PARTICIPANTS_FOR_PAIRS})""")
    n_total = con.execute("SELECT count(DISTINCT tid) FROM tp2").fetchone()[0]
    con.execute("CREATE TEMP TABLE n_of AS SELECT sid, count(*) AS n FROM tp2 GROUP BY sid")
    con.execute(f"CREATE TEMP TABLE cand AS SELECT sid, n FROM n_of WHERE n >= {min_joint}")
    pairs = con.execute(f"""SELECT a.sid, b.sid, count(*), count(DISTINCT a.bkey), ca.n, cb.n
        FROM tp2 a JOIN tp2 b ON a.tid = b.tid AND a.sid < b.sid JOIN cand ca ON ca.sid = a.sid JOIN cand cb ON cb.sid = b.sid
        GROUP BY a.sid, b.sid, ca.n, cb.n HAVING count(*) >= {min_joint}""").fetchall()
    rows = []
    for a, b, j, nb, na, nbb in pairs:
        share = j / min(na, nbb)
        lift = j * n_total / (na * nbb)
        if share >= float(c["min_conditional_share"]) and lift >= float(c["min_lift"]) and nb >= int(c["min_distinct_buyers"]):
            rows.append({"supplier_a": a, "name_a": names[a], "supplier_b": b, "name_b": names[b], "joint_tenders": j,
                         "tenders_a": na, "tenders_b": nbb, "share_pct": round(100 * share, 1), "lift": round(lift, 1), "distinct_buyers": nb})
    rows.sort(key=lambda p: (-p["joint_tenders"], -p["share_pct"], p["supplier_a"], p["supplier_b"]))
    n_cand = con.execute("SELECT count(*) FROM cand").fetchone()[0]
    return {"tenders_considered": n_total, "tenders_skipped_too_many_participants": skipped, "suppliers_with_enough_tenders": n_cand,
            "pairs_with_enough_joint_tenders": len(pairs), "pairs_flagged": len(rows),
            "suppliers_in_flagged_pairs": len({r["supplier_a"] for r in rows} | {r["supplier_b"] for r in rows})}, rows


def analyse(processed_dir: str | Path, synonyms_path: str | Path | None = None, config: dict | None = None) -> dict:
    cfg = config or load_config(None)
    con = connect(processed_dir)
    try:
        return analyse_connection(con, load_synonyms(synonyms_path), cfg)
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (2, 3):
        print("usage: python -m apw.flags_sql <processed dir, e.g. data/processed> <output prefix, e.g. reports/flags> [config json, default config/flags.json]")
        return 2
    cfg = load_config(args[2] if len(args) == 3 else "config/flags.json")
    F.write_outputs(analyse(args[0], "data/buyer_synonyms.csv", cfg), Path(args[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
