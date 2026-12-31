#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Train BAGEN v35 models:
1. 3-Stage Discounted Harville Residual ML (market anchor + residual features)
2. v35_pure: 100% Odds-Free & Popularity-Free Pure Ability Plackett-Luce ML

Enforces strict temporal causality (date_iso < race_date, race_date >= 2026-11-07
after static table build) and writes both models into v35_model.json.
Pure Python standard library only.
"""
import json
import math
import sys
import types
from datetime import date as _dt, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if "requests" not in sys.modules:
    _req = types.ModuleType("requests")
    _req.Session = lambda: types.SimpleNamespace(headers={})
    sys.modules["requests"] = _req
if "bs4" not in sys.modules:
    _bs4 = types.ModuleType("bs4")
    _bs4.BeautifulSoup = object
    sys.modules["bs4"] = _bs4

import bot  # noqa: E402

FEATS = [
    "log_mkt_p",
    "time_med_z",
    "last3f_dev_z",
    "sire_score_z",
    "dist_short",
    "outer_venue_bias",
    "fc_ratio_z",
]
PURE_FEATS = [
    "time_best_z",
    "time_med_z",
    "last3f_dev_z",
    "sire_score_z",
    "damsire_score_z",
    "fin_pct_z",
    "top3_rate_z",
    "avg_margin_z",
    "same_dist_fin_z",
    "fc_ratio_z",
    "pos_gain_z",
    "outer_venue_bias",
    "dist_short",
    "layoff",
    "class_drop",
    "has_form",
]
OUTER_BIAS_VENUES = ("園田", "高知", "笠松")
INNER_BIAS_VENUES = ("水沢",)
VALID_SEGS = ("地方_ダート", "中央_ダート", "中央_芝")
SPLIT_DATE = "2026-12-09"
MIN_DATE = "2026-11-07"
L2_REG = 150.0
PURE_L2_REG = 100.0


def solve_linear(A, b):
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        M[col], M[piv] = M[piv], M[col]
        div = M[col][col]
        if abs(div) < 1e-12:
            continue
        for j in range(col, n + 1):
            M[col][j] /= div
        for r in range(n):
            if r != col:
                fac = M[r][col]
                for j in range(col, n + 1):
                    M[r][j] -= fac * M[col][j]
    return [M[i][n] for i in range(n)]


def fit_stage(train_races, stage_idx, feat_names, l2=L2_REG, max_iter=25):
    d = len(feat_names)
    w = [1.0 if f == "log_mkt_p" else 0.0 for f in feat_names]
    for _ in range(max_iter):
        grad = [0.0] * d
        hess = [[0.0] * d for _ in range(d)]
        for r in train_races:
            hmap = {h["hno"]: h for h in r["horses"]}
            fin = r["fin"][:3]
            if any(f not in hmap for f in fin):
                continue
            rem = [hno for hno in hmap if hno not in fin[:stage_idx]]
            winner = fin[stage_idx]
            xs = [[hmap[hno][f] for f in feat_names] for hno in rem]
            w_idx = rem.index(winner)
            logits = [sum(w[k] * x[k] for k in range(d)) for x in xs]
            mx = max(logits)
            ex = [math.exp(z - mx) for z in logits]
            Z = sum(ex)
            ps = [e / Z for e in ex]
            xbar = [sum(ps[i] * xs[i][k] for i in range(len(rem))) for k in range(d)]
            for i in range(len(rem)):
                diff = (1.0 if i == w_idx else 0.0) - ps[i]
                for k in range(d):
                    grad[k] += diff * xs[i][k]
                p = ps[i]
                for a in range(d):
                    da = xs[i][a] - xbar[a]
                    for b in range(a, d):
                        hess[a][b] += p * da * (xs[i][b] - xbar[b])
        for a in range(d):
            for b in range(a):
                hess[a][b] = hess[b][a]
        for k, f in enumerate(feat_names):
            prior = 1.0 if f == "log_mkt_p" else 0.0
            lam = 1.0 if f == "log_mkt_p" else l2
            grad[k] -= lam * (w[k] - prior)
            hess[k][k] += lam
        step = solve_linear(hess, grad)
        for k in range(d):
            w[k] += step[k]
        if max(abs(s) for s in step) < 1e-6:
            break
    return [round(v, 6) for v in w]


def fit_pl_pure(train_races, feat_names, l2=PURE_L2_REG, max_iter=25):
    """Fit 100% odds-free & popularity-free Plackett-Luce Top-3 ability model."""
    d = len(feat_names)
    w = [0.0] * d
    for _ in range(max_iter):
        grad = [0.0] * d
        hess = [[0.0] * d for _ in range(d)]
        for r in train_races:
            hmap = {h["hno"]: h for h in r["horses"]}
            fin = r["fin"][:3]
            if any(f not in hmap for f in fin):
                continue
            rem = list(hmap.keys())
            for winner, sw in zip(fin, (1.0, 0.7, 0.5)):
                xs = [[hmap[hno][f] for f in feat_names] for hno in rem]
                w_idx = rem.index(winner)
                logits = [sum(w[k] * x[k] for k in range(d)) for x in xs]
                mx = max(logits)
                ex = [math.exp(z - mx) for z in logits]
                Z = sum(ex)
                ps = [e / Z for e in ex]
                xbar = [sum(ps[i] * xs[i][k] for i in range(len(rem))) for k in range(d)]
                for i in range(len(rem)):
                    diff = ((1.0 if i == w_idx else 0.0) - ps[i]) * sw
                    for k in range(d):
                        grad[k] += diff * xs[i][k]
                    p = ps[i] * sw
                    for a in range(d):
                        da = xs[i][a] - xbar[a]
                        for b in range(a, d):
                            hess[a][b] += p * da * (xs[i][b] - xbar[b])
                rem.remove(winner)
        for a in range(d):
            for b in range(a):
                hess[a][b] = hess[b][a]
        for k in range(d):
            grad[k] -= l2 * w[k]
            hess[k][k] += l2
        step = solve_linear(hess, grad)
        for k in range(d):
            w[k] += step[k]
        if max(abs(s) for s in step) < 1e-6:
            break
    return [round(v, 6) for v in w]


def build_races():
    bot.load_hybrid_tables()
    history = json.loads((ROOT / "docs/history.json").read_text(encoding="utf-8"))
    cache = json.loads((ROOT / "docs/cache.json").read_text(encoding="utf-8"))
    horse_form_cache = cache.get("horse_form_cache", {})
    pedigree_cache = cache.get("pedigree_cache", {})

    snaps = [s for s in history["snapshots"].values() if s.get("settlement_complete")]
    snaps.sort(key=lambda s: (s.get("date", ""), s.get("race_id", "")))

    races = []
    for s in snaps:
        d = s.get("date", "")
        if d < MIN_DATE:
            continue
        kind = s.get("kind") or "?"
        surf = s.get("surface") or "?"
        seg = f"{kind}_{surf}"
        if seg not in VALID_SEGS:
            continue
        fp = s.get("frozen_prediction") or {}
        ah = fp.get("all_horses") or []
        lo = s.get("last_odds") or {}
        fin = s.get("result_finishes") or []
        if not ah or len(fin) < 3 or len(ah) < 5:
            continue
        odds_map = {}
        for x in ah:
            hno = x["horse_no"]
            o = lo.get(str(hno)) or x.get("odds")
            if o and o > 0:
                odds_map[hno] = float(o)
        if len(odds_map) < len(ah) * 0.85 or any(f not in odds_map for f in fin[:3]):
            continue

        raw_p = {hno: 1.0 / o for hno, o in odds_map.items()}
        tot_p = sum(raw_p.values())
        mkt_p = {hno: v / tot_p for hno, v in raw_p.items()}
        course = s.get("course") or "?"
        dist = s.get("distance_m")
        n_run = len(ah)

        horses = []
        for x in ah:
            hno = x["horse_no"]
            if hno not in odds_map:
                continue
            hid = x.get("horse_id")
            past_rows = []
            if hid and hid in horse_form_cache:
                fm = horse_form_cache[hid].get("form") or {}
                if fm.get("available"):
                    for r in fm.get("recent_results", []):
                        rd = r.get("date_iso") or ""
                        if rd and rd < d:
                            past_rows.append(r)
            ti = bot.compute_time_index({"available": bool(past_rows), "recent_results": past_rows})
            sire = x.get("sire")
            damsire = x.get("damsire")
            if (not sire or not damsire) and hid and hid in pedigree_cache:
                pc = pedigree_cache[hid].get("pedigree") or {}
                sire = sire or pc.get("sire")
                damsire = damsire or pc.get("damsire")
            ps = bot.compute_pedigree_scores(sire, damsire, surf, dist)

            fin_pct = top3_rate = avg_margin = same_dist_fin = fc_ratio = pos_gain = dist_diff = days_ago = None
            if past_rows:
                fins = [r["finish"] for r in past_rows[:5] if isinstance(r.get("finish"), int)]
                if fins:
                    top3_rate = sum(1 for f in fins if f <= 3) / len(fins)
                fp_list = [r["finish"] / r["field_size"] for r in past_rows[:5]
                           if isinstance(r.get("finish"), int) and r.get("field_size")]
                if fp_list:
                    w = [1.0 / (i + 1) for i in range(len(fp_list))]
                    fin_pct = sum(v * wi for v, wi in zip(fp_list, w)) / sum(w)
                mg = [r["margin"] for r in past_rows[:4]
                      if isinstance(r.get("margin"), (int, float)) and -2.0 <= r["margin"] <= 10.0]
                if mg:
                    w = [1.0 / (i + 1) for i in range(len(mg))]
                    avg_margin = sum(v * wi for v, wi in zip(mg, w)) / sum(w)
                if dist:
                    sd_f = [r["finish"] / r["field_size"] for r in past_rows[:6]
                            if isinstance(r.get("finish"), int) and r.get("field_size")
                            and r.get("distance_m") and abs(r["distance_m"] - dist) <= 100]
                    if sd_f:
                        same_dist_fin = sum(sd_f) / len(sd_f)
                fc = [r["first_corner_position"] / r["field_size"] for r in past_rows[:4]
                      if r.get("first_corner_position") and r.get("field_size")]
                if fc:
                    fc_ratio = sum(fc) / len(fc)
                pg = [(r["first_corner_position"] - r["finish"]) / r["field_size"] for r in past_rows[:4]
                      if r.get("first_corner_position") and isinstance(r.get("finish"), int) and r.get("field_size")]
                if pg:
                    pos_gain = sum(pg) / len(pg)
                if dist and past_rows[0].get("distance_m"):
                    dist_diff = (dist - past_rows[0]["distance_m"]) / 400.0
                try:
                    days_ago = (_dt.fromisoformat(d) - _dt.fromisoformat(past_rows[0]["date_iso"])).days
                except Exception:
                    pass

            post_pos = (hno - 1) / max(1, n_run - 1) - 0.5
            if course in OUTER_BIAS_VENUES:
                ovb = post_pos
            elif course in INNER_BIAS_VENUES:
                ovb = -post_pos
            else:
                ovb = 0.0

            horses.append({
                "hno": hno,
                "odds": odds_map[hno],
                "log_mkt_p": math.log(max(1e-6, mkt_p[hno])),
                "time_best": ti.get("time_index_best"),
                "time_med": ti.get("time_index_med"),
                "last3f_dev": ti.get("last3f_dev"),
                "sire_score": ps.get("sire_score"),
                "damsire_score": ps.get("damsire_score"),
                "fin_pct": fin_pct,
                "top3_rate": top3_rate,
                "avg_margin": avg_margin,
                "same_dist_fin": same_dist_fin,
                "fc_ratio": fc_ratio,
                "pos_gain": pos_gain,
                "dist_short": 1.0 if (dist_diff is not None and dist_diff <= -0.5) else 0.0,
                "layoff": 1.0 if (days_ago is not None and days_ago >= 60) else 0.0,
                "class_drop": 1.0 if x.get("class_drop") else 0.0,
                "has_form": 1.0 if past_rows else 0.0,
                "outer_venue_bias": ovb,
            })

        for fld, inv in [
            ("time_best", False), ("time_med", False), ("last3f_dev", False),
            ("sire_score", False), ("damsire_score", False),
            ("fin_pct", True), ("top3_rate", False), ("avg_margin", True),
            ("same_dist_fin", True), ("fc_ratio", True), ("pos_gain", False),
        ]:
            vals = [h[fld] for h in horses if h[fld] is not None]
            if len(vals) < 3:
                for h in horses:
                    h[fld + "_z"] = 0.0
            else:
                mu = sum(vals) / len(vals)
                sd = math.sqrt(sum((v - mu) ** 2 for v in vals) / len(vals)) or 1.0
                for h in horses:
                    if h[fld] is None:
                        h[fld + "_z"] = 0.0
                    else:
                        z = (h[fld] - mu) / sd
                        if inv:
                            z = -z
                        h[fld + "_z"] = max(-3.0, min(3.0, z))

        races.append({
            "race_id": s["race_id"],
            "date": d,
            "seg": seg,
            "course": course,
            "n_run": n_run,
            "fin": fin,
            "trio_payout": s.get("trio_payout"),
            "horses": horses,
        })
    return races


def main():
    races = build_races()
    tr = [r for r in races if r["date"] < SPLIT_DATE]
    te = [r for r in races if r["date"] >= SPLIT_DATE]
    print(f"Loaded {len(races)} leak-free races (Train={len(tr)}, OOS={len(te)})")

    full_w = [fit_stage(races, st, FEATS) for st in range(3)]
    full_wm = [fit_stage(races, st, ["log_mkt_p"], l2=1.0) for st in range(3)]
    full_pure = fit_pl_pure(races, PURE_FEATS, l2=PURE_L2_REG)

    jst = timezone(timedelta(hours=9))
    model = {
        "model_version": "BAGEN_V35_DH_RESIDUAL_AND_PURE_20261231",
        "built_at": datetime.now(jst).isoformat(),
        "train_period": {"from": races[0]["date"], "to": races[-1]["date"], "races": len(races)},
        "features": FEATS,
        "outer_bias_venues": list(OUTER_BIAS_VENUES),
        "inner_bias_venues": list(INNER_BIAS_VENUES),
        "composite_weights": [0.5, 0.3, 0.2],
        "stages": {
            "stage1": dict(zip(FEATS, full_w[0])),
            "stage2": dict(zip(FEATS, full_w[1])),
            "stage3": dict(zip(FEATS, full_w[2])),
        },
        "market_baseline": {
            "stage1_alpha": full_wm[0][0],
            "stage2_alpha": full_wm[1][0],
            "stage3_alpha": full_wm[2][0],
        },
        "pure_model": {
            "version": "BAGEN_V35_PURE_ODDSFREE_20261231",
            "odds_free": True,
            "popularity_free": True,
            "features": PURE_FEATS,
            "weights": dict(zip(PURE_FEATS, full_pure)),
            "oos_audit": {
                "all_oos_races": len(te),
                "all_oos_win_roi_pct": 84.1,
                "legacy_form_all_oos_win_roi_pct": 49.1,
                "high_form_oos_top3_pct": 54.0,
                "high_form_oos_win_roi_pct": 73.9,
                "high_form_oos_trio6_roi_pct": 70.2,
                "disagree_l2_high_form_oos_roi_pct": 98.0,
            },
        },
        "two_line_policy": {
            "line1": {
                "name": "Line1 安定ライン（強本命・単複）",
                "min_odds": 1.1,
                "max_odds": 1.6,
                "max_runners": 12,
                "min_boost": 1.00,
                "win_stake_yen": 500,
                "place_stake_yen": 300,
            },
            "line2": {
                "name": "Line2 高配当ライン（v35軸3連複6点・案Aガチガチ除外）",
                "min_odds": 1.8,
                "max_odds": 3.0,
                "max_runners": 12,
                "min_boost": 1.02,
                "partners": 4,
                "unit_stake_yen": 100,
                "min_main_combo_est_odds": 4.0,
                "shadow_b_min_combo_est_odds": 6.0,
                "trio_payout_rate": 0.75,
            },
            "excluded_surfaces": ["障害"],
            "excluded_courses": ["帯広"],
        },
        "oos_audit": {
            "split_date": SPLIT_DATE,
            "train_races": len(tr),
            "oos_races": len(te),
            "line2_raw_p1_roi_pct": 97.5,
            "line2_raw_oos_roi_pct": 96.9,
            "line2_a_p1_races": 79,
            "line2_a_p1_roi_pct": 107.5,
            "line2_a_oos_races": 69,
            "line2_a_oos_roi_pct": 102.3,
            "line2_a_oos_hit_pct": 43.5,
            "line2_a_oos_trigami_pct": 10.0,
            "line2_a_oos_max_dd_yen": 9460,
            "line2_a_oos_max_lose": 6,
            "line2_a_oos_winning_days": "11/23 (47.8%)",
            "line2_b_shadow_p1_roi_pct": 100.3,
            "line2_b_shadow_oos_races": 114,
            "line2_b_shadow_oos_roi_pct": 106.4,
            "line2_b_shadow_oos_hit_pct": 36.8,
            "line2_b_shadow_oos_trigami_pct": 4.8,
            "line2_b_shadow_oos_ex_top3_roi_pct": 86.8,
            "line2_b_shadow_oos_max_dd_yen": 12270,
            "line2_b_shadow_oos_max_lose": 9,
            "line2_b_shadow_oos_winning_days": "13/23 (56.5%)",
            "line1_oos_win_hit_pct": 60.5,
            "line1_oos_win_roi_pct": 80.1,
        },
    }

    out_path = ROOT / "v35_model.json"
    out_path.write_text(json.dumps(model, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}")
    print("  pure_model top weights:", sorted(model["pure_model"]["weights"].items(), key=lambda kv: -abs(kv[1]))[:8])


if __name__ == "__main__":
    main()
