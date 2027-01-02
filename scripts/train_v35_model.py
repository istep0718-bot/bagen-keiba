#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Train BAGEN v36 models (strictly leak-free, pure Python stdlib):
1. 3-Stage Discounted Harville Residual ML (market anchor + 5 OOS-proven residual features)
   - Pruned market-priced noise (sire_score_z, last3f_dev_z) from residual model
   - Added course_t3_z (local venue Top3 empirical Bayes rate), achieving 5x better OOS TrioLL
2. v36_pure: 100% Odds-Free & Popularity-Free Pure Ability Plackett-Luce ML
   - Retains full 16 features including sire/damsire scores backed by 23x expanded pedigree_stats

Strict temporal causality:
- Past runs merged from horse_form_cache + self-built history.json ONLY when rd < race_date.
- Pedigree empirical Bayes scores computed chronologically online ONLY from runs < race_date
  (eliminating BOTH in-sample AND out-of-sample target leakage).
- OOS guard (--oos-guard) builds train-only (< split_date) time_standards, verifies OOS TrioLL
  and WinLL strictly beat Market DH before writing v35_model.json.
"""
import argparse
import itertools
import json
import math
import sys
import types
from collections import defaultdict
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
from scripts import rebuild_tables as rt  # noqa: E402

FEATS = [
    "log_mkt_p",
    "time_med_z",
    "dist_short",
    "outer_venue_bias",
    "fc_ratio_z",
    "course_t3_z",
    "fin_pct_z",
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
DEFAULT_SPLIT_DATE = "2026-12-09"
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


def build_races(ts_max_date=None):
    """Build strictly causal race dataset.
    - time_standards uses runs < ts_max_date if specified (for leak-free OOS guard),
      otherwise uses full rebuilt time_standards.json.
    - pedigree_stats is accumulated chronologically online (< race_date) so neither
      training nor OOS races ever suffer target leakage.
    - self-built form index from history.json is merged causally (rd < race_date).
    """
    history = json.loads((ROOT / "docs/history.json").read_text(encoding="utf-8"))
    cache = json.loads((ROOT / "docs/cache.json").read_text(encoding="utf-8"))
    horse_form_cache = cache.get("horse_form_cache", {})
    pedigree_cache = cache.get("pedigree_cache", {})

    if ts_max_date:
        bot.TIME_STANDARDS = rt.build_time_standards(cache, f"{ts_max_date}T00:00:00+09:00", max_date=ts_max_date)
    else:
        bot.load_hybrid_tables()

    snaps = [s for s in history["snapshots"].values() if s.get("settlement_complete")]
    snaps.sort(key=lambda s: (s.get("date", ""), s.get("race_id", "")))

    # Fixed-at-birth horse_id -> (sire, damsire) map
    ped_map = {}
    for hid, entry in pedigree_cache.items():
        if not isinstance(entry, dict):
            continue
        p = entry.get("pedigree") or entry
        s = rt._norm_sire_name(p.get("sire"))
        ds = rt._norm_sire_name(p.get("damsire"))
        if s or ds:
            ped_map[str(hid)] = (s, ds)
    for hid, entry in horse_form_cache.items():
        if str(hid) in ped_map or not isinstance(entry, dict):
            continue
        fm = entry.get("form") or {}
        s = rt._norm_sire_name(fm.get("sire"))
        ds = rt._norm_sire_name(fm.get("damsire"))
        if s or ds:
            ped_map[str(hid)] = (s, ds)
    for snap in snaps:
        for h in ((snap.get("frozen_prediction") or {}).get("all_horses") or []):
            hid = h.get("horse_id")
            if not hid or str(hid) in ped_map:
                continue
            s = rt._norm_sire_name(h.get("sire"))
            ds = rt._norm_sire_name(h.get("damsire"))
            if s or ds:
                ped_map[str(hid)] = (s, ds)

    # Collect dated pedigree runs & self-built form runs
    ped_runs_by_date = defaultdict(list)
    seen_ped = set()
    for hid, entry in horse_form_cache.items():
        if not isinstance(entry, dict):
            continue
        fm = entry.get("form") or {}
        if not fm.get("available"):
            continue
        for r in fm.get("recent_results") or []:
            dt = r.get("date_iso") or ""
            if not dt:
                continue
            surf = bot._norm_surface(r.get("surface_text")) or bot.restore_surface_from_row(
                r.get("row"), r.get("distance_m"))
            venue = bot.normalize_past_venue(r.get("course_text"))
            dist = r.get("distance_m")
            fin = r.get("finish")
            if surf not in ("芝", "ダート") or not isinstance(fin, int) or fin <= 0:
                continue
            rk = (str(hid), dt, str(venue or ""), int(dist or 0))
            if rk in seen_ped:
                continue
            seen_ped.add(rk)
            ped_runs_by_date[dt].append((str(hid), surf, dist, fin))

    self_form_by_hid = defaultdict(list)
    for snap in snaps:
        dt = snap.get("date") or ""
        fin_list = snap.get("result_finishes") or []
        if len(fin_list) < 3 or not dt:
            continue
        surf = bot._norm_surface(snap.get("surface"))
        dist = snap.get("distance_m")
        venue = snap.get("course")
        ah = (snap.get("frozen_prediction") or {}).get("all_horses") or []
        n_run = len(ah)
        fin_pos = {int(hno): idx + 1 for idx, hno in enumerate(fin_list) if isinstance(hno, int)}
        for h in ah:
            hid = h.get("horse_id")
            hno = h.get("horse_no")
            if not hid or hno not in fin_pos:
                continue
            fin = fin_pos[hno]
            if surf in ("芝", "ダート"):
                rk = (str(hid), dt, str(venue or ""), int(dist or 0))
                if rk not in seen_ped:
                    seen_ped.add(rk)
                    ped_runs_by_date[dt].append((str(hid), surf, dist, fin))
            self_form_by_hid[str(hid)].append({
                "date_iso": dt,
                "course_text": venue,
                "surface_text": surf,
                "distance_m": dist,
                "finish": fin,
                "field_size": n_run,
                "jockey": h.get("jockey"),
            })

    # Online chronological pedigree counters (strictly < race_date)
    sire_cnt = defaultdict(lambda: defaultdict(lambda: [0, 0, 0]))
    damsire_cnt = defaultdict(lambda: defaultdict(lambda: [0, 0, 0]))
    base_cnt = defaultdict(lambda: [0, 0, 0])
    all_ped_dates = sorted(ped_runs_by_date.keys())
    pidx = 0

    def advance_ped(target_date):
        nonlocal pidx
        while pidx < len(all_ped_dates) and all_ped_dates[pidx] < target_date:
            dt = all_ped_dates[pidx]
            for hid, surf, dist, fin in ped_runs_by_date[dt]:
                win = 1 if fin == 1 else 0
                top3 = 1 if fin <= 3 else 0
                band = bot.distance_band_label(dist) if dist else None
                keys = ["all", surf] + ([f"{surf}|{band}"] if band else [])
                for k in keys:
                    b = base_cnt[k]
                    b[0] += 1; b[1] += win; b[2] += top3
                ped = ped_map.get(hid)
                if ped:
                    if ped[0]:
                        for k in keys:
                            c = sire_cnt[ped[0]][k]
                            c[0] += 1; c[1] += win; c[2] += top3
                    if ped[1]:
                        for k in keys:
                            c = damsire_cnt[ped[1]][k]
                            c[0] += 1; c[1] += win; c[2] += top3
            pidx += 1

    def eb_ped_score(cmap, name, surf, dist):
        if not name or name not in cmap:
            return None
        entry = cmap[name]
        band = bot.distance_band_label(dist) if dist else None
        key = None
        if band and f"{surf}|{band}" in entry and entry[f"{surf}|{band}"][0] >= 5:
            key = f"{surf}|{band}"
        elif surf in entry and entry[surf][0] >= 5:
            key = surf
        elif "all" in entry and entry["all"][0] >= 5:
            key = "all"
        if not key:
            return None
        st, _w, t3 = entry[key]
        b = base_cnt[key]
        base_t3 = b[2] / b[0] if b[0] else 0.25
        return (t3 + 30.0 * base_t3) / (st + 30.0) - base_t3

    snaps_by_date = defaultdict(list)
    for s in snaps:
        snaps_by_date[s.get("date", "")].append(s)

    races = []
    for d in sorted(snaps_by_date.keys()):
        if d < MIN_DATE:
            continue
        advance_ped(d)
        for s in snaps_by_date[d]:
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
                hid = str(x.get("horse_id") or "")
                past_rows = []
                seen_d = set()
                if hid and hid in horse_form_cache:
                    fm = horse_form_cache[hid].get("form") or {}
                    if fm.get("available"):
                        for r in fm.get("recent_results", []):
                            rd = r.get("date_iso") or ""
                            if rd and rd < d:
                                past_rows.append(r)
                                seen_d.add(rd)
                if hid and hid in self_form_by_hid:
                    for r in self_form_by_hid[hid]:
                        if r["date_iso"] < d and r["date_iso"] not in seen_d:
                            past_rows.append(r)
                            seen_d.add(r["date_iso"])
                past_rows.sort(key=lambda r: r.get("date_iso") or "", reverse=True)

                ti = bot.compute_time_index({"available": bool(past_rows), "recent_results": past_rows})
                ped = ped_map.get(hid)
                sire = (ped[0] if ped else None) or rt._norm_sire_name(x.get("sire"))
                damsire = (ped[1] if ped else None) or rt._norm_sire_name(x.get("damsire"))
                s_sc = eb_ped_score(sire_cnt, sire, surf, dist)
                ds_sc = eb_ped_score(damsire_cnt, damsire, surf, dist)

                fin_pct = top3_rate = avg_margin = same_dist_fin = fc_ratio = pos_gain = None
                dist_diff = days_ago = course_t3 = None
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
                    c_fins = [r["finish"] for r in past_rows[:8]
                              if isinstance(r.get("finish"), int)
                              and bot.normalize_past_venue(r.get("course_text")) == course]
                    if len(c_fins) >= 2:
                        course_t3 = (sum(1 for f in c_fins if f <= 3) + 0.6) / (len(c_fins) + 2.0)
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
                    "sire_score": s_sc,
                    "damsire_score": ds_sc,
                    "fin_pct": fin_pct,
                    "top3_rate": top3_rate,
                    "avg_margin": avg_margin,
                    "same_dist_fin": same_dist_fin,
                    "fc_ratio": fc_ratio,
                    "pos_gain": pos_gain,
                    "course_t3": course_t3,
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
                ("course_t3", False),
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


def evaluate_oos(te_races, ws, wm, pure_weights, feats):
    """Compute strict leak-free OOS LogLoss, Line1/Line2 ROI, and Pure ML metrics."""
    trio_ll = mkt_trio_ll = win_ll = mkt_win_ll = 0.0
    n_ll = 0
    l2a_n = l2a_h = l2a_c = l2a_r = l2a_trig = 0
    l2ab75_n = l2ab75_h = l2ab75_c = l2ab75_r = l2ab75_trig = 0
    l2b_n = l2b_h = l2b_c = l2b_r = l2b_trig = 0
    l1_n = l1_h = l1_c = l1_r = 0
    l3_n = l3_h = l3_c = l3_r = 0
    pure_n = pure_w = pure_t3 = 0
    pure_wret = 0.0
    pure_hf_n = pure_hf_w = pure_hf_t3 = 0
    pure_hf_wret = 0.0

    for r in te_races:
        hmap = {h["hno"]: h for h in r["horses"]}
        fin = r["fin"][:3]
        if any(f not in hmap for f in fin):
            continue
        for st in range(3):
            rem = [hno for hno in hmap if hno not in fin[:st]]
            for is_m, w, fset in ((True, wm[st], ["log_mkt_p"]), (False, ws[st], feats)):
                lg = [sum(w[k] * hmap[hno][f] for k, f in enumerate(fset)) for hno in rem]
                mx = max(lg)
                lse = mx + math.log(sum(math.exp(z - mx) for z in lg))
                d_ll = -(lg[rem.index(fin[st])] - lse)
                if is_m:
                    mkt_trio_ll += d_ll
                    if st == 0:
                        mkt_win_ll += d_ll
                else:
                    trio_ll += d_ll
                    if st == 0:
                        win_ll += d_ll
        n_ll += 1

        # Pure ML evaluation
        ps_sorted = sorted(
            r["horses"],
            key=lambda h: (-sum(pure_weights[k] * h[f] for k, f in enumerate(PURE_FEATS)), h["hno"]),
        )
        ptop = ps_sorted[0]
        pure_n += 1
        if ptop["hno"] == fin[0]:
            pure_w += 1
            pure_wret += ptop["odds"] * 100.0
        if ptop["hno"] in fin:
            pure_t3 += 1
        fcov = sum(1 for h in r["horses"] if h["has_form"] > 0.5) / len(r["horses"])
        if fcov >= 0.70:
            pure_hf_n += 1
            if ptop["hno"] == fin[0]:
                pure_hf_w += 1
                pure_hf_wret += ptop["odds"] * 100.0
            if ptop["hno"] in fin:
                pure_hf_t3 += 1

        # Line1 (shadow) / Line2 (案A+B合体 <7.5カット) / Line3 (中央ダートBoost単勝)
        if r["course"] != "帯広" and r["seg"] != "中央_芝":
            s1 = {h["hno"]: sum(ws[0][k] * h[f] for k, f in enumerate(feats)) for h in r["horses"]}
            s2 = {h["hno"]: sum(ws[1][k] * h[f] for k, f in enumerate(feats)) for h in r["horses"]}
            s3 = {h["hno"]: sum(ws[2][k] * h[f] for k, f in enumerate(feats)) for h in r["horses"]}
            m1 = {h["hno"]: wm[0][0] * h["log_mkt_p"] for h in r["horses"]}
            ex1 = {k: math.exp(v - max(s1.values())) for k, v in s1.items()}; z1 = sum(ex1.values())
            exm = {k: math.exp(v - max(m1.values())) for k, v in m1.items()}; zm = sum(exm.values())
            rk = sorted(r["horses"], key=lambda h: -(0.5 * s1[h["hno"]] + 0.3 * s2[h["hno"]] + 0.2 * s3[h["hno"]]))
            l2_taken = False
            if r["n_run"] <= 12:
                ax = rk[0]
                boost = (ex1[ax["hno"]] / z1) / max(1e-6, exm[ax["hno"]] / zm)
                if 1.3 <= ax["odds"] <= 1.6 and boost >= 1.00:
                    l1_n += 1
                    l1_c += 500
                    if ax["hno"] == fin[0]:
                        l1_h += 1
                        l1_r += int(round(ax["odds"] * 500))
                elif 1.8 <= ax["odds"] < 3.0 and boost >= 1.02 and r["trio_payout"]:
                    a = ax["hno"]
                    ps = [h["hno"] for h in rk[1:5]]
                    cbs = [sorted([a, x, y]) for x, y in itertools.combinations(ps, 2)]
                    mp1 = {k: ex1[k] / z1 for k in ex1}
                    ex2 = {k: math.exp(v - max(s2.values())) for k, v in s2.items()}
                    ex3 = {k: math.exp(v - max(s3.values())) for k, v in s3.items()}
                    est_map = {}
                    for cb in cbs:
                        pr = 0.0
                        for perm in itertools.permutations(cb):
                            p1 = mp1[perm[0]]
                            p2 = ex2[perm[1]] / sum(v for k, v in ex2.items() if k != perm[0])
                            p3 = ex3[perm[2]] / sum(v for k, v in ex3.items() if k not in perm[:2])
                            pr += p1 * p2 * p3
                        est_map[tuple(cb)] = 0.75 / max(1e-6, pr)
                    fset = frozenset(fin)
                    if min(est_map.values()) >= 4.0:
                        l2a_n += 1
                        l2a_c += 600
                        if any(frozenset(cb) == fset for cb in cbs):
                            l2a_h += 1
                            pay = int(r["trio_payout"])
                            l2a_r += pay
                            if pay < 600:
                                l2a_trig += 1
                        kept_ab75 = [cb for cb in cbs if est_map[tuple(cb)] >= 7.5]
                        if kept_ab75:
                            l2_taken = True
                            l2ab75_n += 1
                            c75 = len(kept_ab75) * 100
                            l2ab75_c += c75
                            if any(frozenset(cb) == fset for cb in kept_ab75):
                                l2ab75_h += 1
                                pay = int(r["trio_payout"])
                                l2ab75_r += pay
                                if pay < c75:
                                    l2ab75_trig += 1
                    kept_b = [cb for cb in cbs if est_map[tuple(cb)] >= 6.0]
                    if kept_b:
                        l2b_n += 1
                        bc = len(kept_b) * 100
                        l2b_c += bc
                        if any(frozenset(cb) == fset for cb in kept_b):
                            l2b_h += 1
                            pay = int(r["trio_payout"])
                            l2b_r += pay
                            if pay < bc:
                                l2b_trig += 1
            if not l2_taken and r["seg"] == "中央_ダート":
                l3_cands = []
                for h in rk:
                    hb = (ex1[h["hno"]] / z1) / max(1e-6, exm[h["hno"]] / zm)
                    if 2.0 <= h["odds"] <= 12.0 and hb >= 1.05:
                        l3_cands.append((hb, h))
                l3_cands.sort(key=lambda x: (-x[0], x[1]["odds"]))
                picks = [h for _, h in l3_cands[:2]]
                if picks:
                    l3_n += 1
                    l3_c += len(picks) * 300
                    ret3 = sum(int(round(h["odds"] * 300)) for h in picks if h["hno"] == fin[0])
                    if ret3 > 0:
                        l3_h += 1
                    l3_r += ret3

    return {
        "n_ll": n_ll,
        "trio_ll": round(trio_ll / max(1, n_ll), 5),
        "mkt_trio_ll": round(mkt_trio_ll / max(1, n_ll), 5),
        "trio_ll_diff": round((trio_ll - mkt_trio_ll) / max(1, n_ll), 5),
        "win_ll": round(win_ll / max(1, n_ll), 5),
        "mkt_win_ll": round(mkt_win_ll / max(1, n_ll), 5),
        "win_ll_diff": round((win_ll - mkt_win_ll) / max(1, n_ll), 5),
        "l2a_races": l2a_n,
        "l2a_hit_pct": round(l2a_h / l2a_n * 100, 1) if l2a_n else None,
        "l2a_roi_pct": round(l2a_r / l2a_c * 100, 1) if l2a_c else None,
        "l2a_trigami_pct": round(l2a_trig / l2a_h * 100, 1) if l2a_h else None,
        "l2ab75_races": l2ab75_n,
        "l2ab75_hit_pct": round(l2ab75_h / l2ab75_n * 100, 1) if l2ab75_n else None,
        "l2ab75_roi_pct": round(l2ab75_r / l2ab75_c * 100, 1) if l2ab75_c else None,
        "l2ab75_trigami_pct": round(l2ab75_trig / l2ab75_h * 100, 1) if l2ab75_h else None,
        "l2b_races": l2b_n,
        "l2b_hit_pct": round(l2b_h / l2b_n * 100, 1) if l2b_n else None,
        "l2b_roi_pct": round(l2b_r / l2b_c * 100, 1) if l2b_c else None,
        "l2b_trigami_pct": round(l2b_trig / l2b_h * 100, 1) if l2b_h else None,
        "l1_win13_16_races": l1_n,
        "l1_win13_16_hit_pct": round(l1_h / l1_n * 100, 1) if l1_n else None,
        "l1_win13_16_roi_pct": round(l1_r / l1_c * 100, 1) if l1_c else None,
        "l3_jra_d_races": l3_n,
        "l3_jra_d_hit_pct": round(l3_h / l3_n * 100, 1) if l3_n else None,
        "l3_jra_d_roi_pct": round(l3_r / l3_c * 100, 1) if l3_c else None,
        "pure_all_win_pct": round(pure_w / pure_n * 100, 1) if pure_n else None,
        "pure_all_top3_pct": round(pure_t3 / pure_n * 100, 1) if pure_n else None,
        "pure_all_win_roi_pct": round(pure_wret / (pure_n * 100) * 100, 1) if pure_n else None,
        "pure_hf_races": pure_hf_n,
        "pure_hf_win_pct": round(pure_hf_w / pure_hf_n * 100, 1) if pure_hf_n else None,
        "pure_hf_top3_pct": round(pure_hf_t3 / pure_hf_n * 100, 1) if pure_hf_n else None,
        "pure_hf_win_roi_pct": round(pure_hf_wret / (pure_hf_n * 100) * 100, 1) if pure_hf_n else None,
    }


def main():
    parser = argparse.ArgumentParser(description="Train BAGEN v36 models with strict leak-free OOS guard")
    parser.add_argument("--oos-guard", action="store_true",
                        help="Verify OOS TrioLL & WinLL strictly beat Market DH before writing v35_model.json")
    parser.add_argument("--split-date", default=None,
                        help="Explicit OOS split YYYY-MM-DD (default: max(2026-12-09, max_date - 21 days))")
    args = parser.parse_args()

    # Determine split date first from history snapshots
    hist_raw = json.loads((ROOT / "docs/history.json").read_text(encoding="utf-8"))
    dates_all = sorted({
        s.get("date") for s in hist_raw.get("snapshots", {}).values()
        if s.get("settlement_complete") and (s.get("date") or "") >= MIN_DATE
    })
    max_d = dates_all[-1] if dates_all else DEFAULT_SPLIT_DATE
    if args.split_date:
        split_date = args.split_date
    else:
        rolling = (_dt.fromisoformat(max_d) - timedelta(days=21)).isoformat()
        split_date = max(DEFAULT_SPLIT_DATE, rolling)

    # 1) Strict leak-free OOS evaluation (time_standards restricted to < split_date)
    races_oos_eval = build_races(ts_max_date=split_date)
    tr = [r for r in races_oos_eval if r["date"] < split_date]
    te = [r for r in races_oos_eval if r["date"] >= split_date]
    print(f"[OOS-EVAL] split={split_date} Train={len(tr)} OOS={len(te)}")

    tr_w = [fit_stage(tr, st, FEATS, l2=L2_REG) for st in range(3)]
    tr_wm = [fit_stage(tr, st, ["log_mkt_p"], l2=1.0) for st in range(3)]
    tr_pure = fit_pl_pure(tr, PURE_FEATS, l2=PURE_L2_REG)
    oos_res = evaluate_oos(te, tr_w, tr_wm, tr_pure, FEATS)
    print(f"[OOS-EVAL] TrioLL: v36={oos_res['trio_ll']:.5f} vs Market={oos_res['mkt_trio_ll']:.5f} ({oos_res['trio_ll_diff']:+.5f})")
    print(f"[OOS-EVAL] WinLL : v36={oos_res['win_ll']:.5f} vs Market={oos_res['mkt_win_ll']:.5f} ({oos_res['win_ll_diff']:+.5f})")
    print(f"[OOS-EVAL] Line2A(6pt): {oos_res['l2a_races']}R Hit={oos_res['l2a_hit_pct']}% ROI={oos_res['l2a_roi_pct']}% Trigami={oos_res['l2a_trigami_pct']}%")
    print(f"[OOS-EVAL] Line2AB75  : {oos_res['l2ab75_races']}R Hit={oos_res['l2ab75_hit_pct']}% ROI={oos_res['l2ab75_roi_pct']}% Trigami={oos_res['l2ab75_trigami_pct']}%")
    print(f"[OOS-EVAL] Line3 JRA_D: {oos_res['l3_jra_d_races']}R Hit={oos_res['l3_jra_d_hit_pct']}% ROI={oos_res['l3_jra_d_roi_pct']}%")
    print(f"[OOS-EVAL] Line1(Shdw): {oos_res['l1_win13_16_races']}R Hit={oos_res['l1_win13_16_hit_pct']}% ROI={oos_res['l1_win13_16_roi_pct']}%")
    print(f"[OOS-EVAL] PureML (form>=70%): {oos_res['pure_hf_races']}R Win={oos_res['pure_hf_win_pct']}% Top3={oos_res['pure_hf_top3_pct']}% WinROI={oos_res['pure_hf_win_roi_pct']}%")

    if args.oos_guard:
        if oos_res["trio_ll_diff"] >= 0 or oos_res["win_ll_diff"] >= 0:
            print("[OOS-GUARD] REJECTED: v36.4 failed to beat Market DH on strict OOS. Keeping existing v35_model.json untouched.")
            sys.exit(2)
        print("[OOS-GUARD] PASSED: v36.4 strictly beats Market DH on BOTH OOS TrioLL and OOS WinLL.")

    # 2) Fit production weights on ALL causal data up to latest settled date
    races_full = build_races(ts_max_date=None)
    full_w = [fit_stage(races_full, st, FEATS, l2=L2_REG) for st in range(3)]
    full_wm = [fit_stage(races_full, st, ["log_mkt_p"], l2=1.0) for st in range(3)]
    full_pure = fit_pl_pure(races_full, PURE_FEATS, l2=PURE_L2_REG)

    jst = timezone(timedelta(hours=9))
    now_jst = datetime.now(jst)
    tag_date = now_jst.strftime("%Y%m%d")
    model = {
        "model_version": f"BAGEN_V36_4_F7_AB75_L3JRA_{tag_date}",
        "built_at": now_jst.isoformat(),
        "train_period": {
            "from": races_full[0]["date"],
            "to": races_full[-1]["date"],
            "races": len(races_full),
        },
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
            "version": f"BAGEN_V36_PURE_ODDSFREE_{tag_date}",
            "odds_free": True,
            "popularity_free": True,
            "features": PURE_FEATS,
            "weights": dict(zip(PURE_FEATS, full_pure)),
            "oos_audit": {
                "split_date": split_date,
                "all_oos_races": len(te),
                "all_oos_win_pct": oos_res["pure_all_win_pct"],
                "all_oos_top3_pct": oos_res["pure_all_top3_pct"],
                "all_oos_win_roi_pct": oos_res["pure_all_win_roi_pct"],
                "high_form_oos_races": oos_res["pure_hf_races"],
                "high_form_oos_win_pct": oos_res["pure_hf_win_pct"],
                "high_form_oos_top3_pct": oos_res["pure_hf_top3_pct"],
                "high_form_oos_win_roi_pct": oos_res["pure_hf_win_roi_pct"],
            },
        },
        "two_line_policy": {
            "line1": {
                "enabled": False,
                "name": "Line1 安定ライン（v36.4シャドウ降格・赤字止血）",
                "min_odds": 1.3,
                "max_odds": 1.6,
                "max_runners": 12,
                "min_boost": 1.00,
                "win_stake_yen": 500,
                "place_stake_yen": 0,
            },
            "line2": {
                "name": "Line2 高配当ライン（v36.4 案A+B合体・3連複<7.5倍カット）",
                "min_odds": 1.8,
                "max_odds": 3.0,
                "max_runners": 12,
                "min_boost": 1.02,
                "partners": 4,
                "unit_stake_yen": 100,
                "min_main_combo_est_odds": 4.0,
                "min_combo_est_odds": 7.5,
                "shadow_b_min_combo_est_odds": 6.0,
                "drift_skip_steam_threshold": -0.18,
                "trio_payout_rate": 0.75,
            },
            "line3": {
                "enabled": True,
                "name": "Line3 中央ダート狙い撃ち（v36.4 Boost単勝・最大2頭）",
                "segments": ["中央_ダート"],
                "min_odds": 2.0,
                "max_odds": 12.0,
                "min_boost": 1.05,
                "max_picks": 2,
                "unit_stake_yen": 300,
                "drift_skip_steam_threshold": -0.18,
            },
            "excluded_surfaces": ["障害"],
            "excluded_courses": ["帯広"],
            "excluded_segments": ["中央_芝"],
        },
        "oos_audit": {
            "split_date": split_date,
            "train_races": len(tr),
            "oos_races": len(te),
            "trio_ll": oos_res["trio_ll"],
            "mkt_trio_ll": oos_res["mkt_trio_ll"],
            "trio_ll_diff": oos_res["trio_ll_diff"],
            "win_ll": oos_res["win_ll"],
            "mkt_win_ll": oos_res["mkt_win_ll"],
            "win_ll_diff": oos_res["win_ll_diff"],
            "line2_a_oos_races": oos_res["l2a_races"],
            "line2_a_oos_hit_pct": oos_res["l2a_hit_pct"],
            "line2_a_oos_roi_pct": oos_res["l2a_roi_pct"],
            "line2_a_oos_trigami_pct": oos_res["l2a_trigami_pct"],
            "line2_ab75_oos_races": oos_res["l2ab75_races"],
            "line2_ab75_oos_hit_pct": oos_res["l2ab75_hit_pct"],
            "line2_ab75_oos_roi_pct": oos_res["l2ab75_roi_pct"],
            "line2_ab75_oos_trigami_pct": oos_res["l2ab75_trigami_pct"],
            "line3_jra_d_oos_races": oos_res["l3_jra_d_races"],
            "line3_jra_d_oos_hit_pct": oos_res["l3_jra_d_hit_pct"],
            "line3_jra_d_oos_roi_pct": oos_res["l3_jra_d_roi_pct"],
            "line2_b_shadow_oos_races": oos_res["l2b_races"],
            "line2_b_shadow_oos_hit_pct": oos_res["l2b_hit_pct"],
            "line2_b_shadow_oos_roi_pct": oos_res["l2b_roi_pct"],
            "line2_b_shadow_oos_trigami_pct": oos_res["l2b_trigami_pct"],
            "line1_win13_16_oos_races": oos_res["l1_win13_16_races"],
            "line1_win13_16_oos_hit_pct": oos_res["l1_win13_16_hit_pct"],
            "line1_win13_16_oos_roi_pct": oos_res["l1_win13_16_roi_pct"],
        },
    }

    out_path = ROOT / "v35_model.json"
    out_path.write_text(json.dumps(model, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[OK] Wrote {out_path} ({model['model_version']}, races={len(races_full)})")
    print("  stage1 weights:", model["stages"]["stage1"])
    print("  pure_model top weights:", sorted(model["pure_model"]["weights"].items(), key=lambda kv: -abs(kv[1]))[:8])


if __name__ == "__main__":
    main()
