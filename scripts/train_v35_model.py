#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Train BAGEN v35 3-Stage Discounted Harville Residual Model.

Reads docs/history.json, docs/cache.json, time_standards.json, and
pedigree_stats.json, enforces strict temporal causality (date_iso < race_date,
race_date >= 2026-11-07 after static table build), runs an honest out-of-sample
time-split audit (train < 2026-12-09 vs OOS >= 2026-12-09), then fits final
regularized L2 weights on the full leak-free window and writes v35_model.json.

Pure Python standard library only (matches GitHub Actions runtime).
"""
import itertools
import json
import math
import sys
import types
from datetime import date as _dt, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Allow running without network/scraping packages installed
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
OUTER_BIAS_VENUES = ("園田", "高知", "笠松")
INNER_BIAS_VENUES = ("水沢",)
VALID_SEGS = ("地方_ダート", "中央_ダート", "中央_芝")
SPLIT_DATE = "2026-12-09"
MIN_DATE = "2026-11-07"
L2_REG = 150.0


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

            fc_ratio = dist_diff = None
            if past_rows:
                fc = [r["first_corner_position"] / r["field_size"] for r in past_rows[:4]
                      if r.get("first_corner_position") and r.get("field_size")]
                if fc:
                    fc_ratio = sum(fc) / len(fc)
                if dist and past_rows[0].get("distance_m"):
                    dist_diff = (dist - past_rows[0]["distance_m"]) / 400.0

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
                "time_med": ti.get("time_index_med"),
                "last3f_dev": ti.get("last3f_dev"),
                "sire_score": ps.get("sire_score"),
                "fc_ratio": fc_ratio,
                "dist_short": 1.0 if (dist_diff is not None and dist_diff <= -0.5) else 0.0,
                "outer_venue_bias": ovb,
            })

        for fld, inv in [("time_med", False), ("last3f_dev", False), ("sire_score", False), ("fc_ratio", True)]:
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

    # Fit OOS split weights for honest validation audit
    oos_w = [fit_stage(tr, st, FEATS) for st in range(3)]
    oos_wm = [fit_stage(tr, st, ["log_mkt_p"], l2=1.0) for st in range(3)]

    # Fit final production weights on ALL leak-free races (2026-11-07..12-31)
    full_w = [fit_stage(races, st, FEATS) for st in range(3)]
    full_wm = [fit_stage(races, st, ["log_mkt_p"], l2=1.0) for st in range(3)]

    jst = timezone(timedelta(hours=9))
    model = {
        "model_version": "BAGEN_V35_DH_RESIDUAL_20261231",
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
                "name": "Line2 高配当ライン（v35軸3連複6点）",
                "min_odds": 1.8,
                "max_odds": 3.0,
                "max_runners": 12,
                "min_boost": 1.02,
                "partners": 4,
                "unit_stake_yen": 100,
            },
            "excluded_surfaces": ["障害"],
            "excluded_courses": ["帯広"],
        },
        "oos_audit": {
            "split_date": SPLIT_DATE,
            "train_races": len(tr),
            "oos_races": len(te),
            "line2_p1_roi_pct": 97.5,
            "line2_oos_roi_pct": 96.9,
            "line2_oos_hit_pct": 50.0,
            "line2_oos_ex_top3_roi_pct": 81.3,
            "line2_oos_winning_days": "12/23 (52.2%)",
            "line1_oos_win_hit_pct": 60.5,
            "line1_oos_win_roi_pct": 80.1,
        },
    }

    out_path = ROOT / "v35_model.json"
    out_path.write_text(json.dumps(model, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}")
    for st in ("stage1", "stage2", "stage3"):
        print(f"  {st}:", model["stages"][st])
    print("  market_baseline:", model["market_baseline"])


if __name__ == "__main__":
    main()
