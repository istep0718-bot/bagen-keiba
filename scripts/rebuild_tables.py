#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rebuild time_standards.json and pedigree_stats.json from docs/cache.json + docs/history.json.

Pure Python standard library only (runs cleanly on GitHub Actions free tier).
Used both manually and by the weekly auto-retrain GitHub Actions workflow.
"""
from __future__ import annotations

import json
import math
import re
import sys
import types
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
CACHE_PATH = DOCS / "cache.json"
HISTORY_PATH = DOCS / "history.json"
TIME_OUT = ROOT / "time_standards.json"
PED_OUT = ROOT / "pedigree_stats.json"
JST = timezone(timedelta(hours=9))

# Allow importing pure helpers from bot.py even when requests/bs4 are absent
for _m in ("requests", "bs4"):
    if _m not in sys.modules:
        _mod = types.ModuleType(_m)
        if _m == "requests":
            _mod.Session = lambda: types.SimpleNamespace(headers={})
        else:
            _mod.BeautifulSoup = object
        sys.modules[_m] = _mod
sys.path.insert(0, str(ROOT))
import bot  # noqa: E402


def _median(vals):
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def _mad_sigma(vals, med):
    if len(vals) < 5 or med is None:
        return None
    abs_dev = [abs(v - med) for v in vals]
    mad = _median(abs_dev)
    if mad and mad > 0.05:
        return round(1.4826 * mad, 3)
    mu = sum(vals) / len(vals)
    sd = math.sqrt(sum((v - mu) ** 2 for v in vals) / len(vals))
    return round(sd, 3) if sd > 0.05 else None


def _norm_sire_name(name):
    if not name or not isinstance(name, str):
        return None
    s = re.sub(r"\s*[(（][^()（）]{1,4}[)）]\s*$", "", name.strip()).strip()
    return s or None


def build_time_standards(cache, now_iso, max_date=None):
    hf_cache = cache.get("horse_form_cache") or {}
    cell_times = defaultdict(list)         # venue|surf|dist -> [sec]
    cell_going = defaultdict(lambda: defaultdict(list))  # venue|surf|dist -> group -> [sec]
    sd_times = defaultdict(list)           # surf|dist -> [sec]
    band_paces = defaultdict(list)         # venue|surf|band -> [sec per 100m]
    last3f_by_vs = defaultdict(list)       # venue|surf -> [last3f]
    seen_races = set()
    seen_runs = set()
    total_runs = 0

    for hid, entry in hf_cache.items():
        if not isinstance(entry, dict):
            continue
        form = entry.get("form") or {}
        if not form.get("available"):
            continue
        for r in form.get("recent_results") or []:
            dt = r.get("date_iso") or r.get("date") or ""
            if max_date and (not dt or dt >= max_date):
                continue
            venue = bot.normalize_past_venue(r.get("course_text"))
            surf = bot._norm_surface(r.get("surface_text")) or bot.restore_surface_from_row(
                r.get("row"), r.get("distance_m"))
            dist = r.get("distance_m")
            own = bot.parse_race_time(r.get("time_text"))
            if not venue or surf not in ("芝", "ダート") or not dist or own is None:
                continue
            dist = int(dist)
            if dist < 800 or dist > 3600 or own < 40.0 or own > 260.0:
                continue
            run_key = (hid, dt, venue, dist)
            if run_key in seen_runs:
                continue
            seen_runs.add(run_key)
            total_runs += 1
            seen_races.add((dt, venue, surf, dist))

            ck = f"{venue}|{surf}|{dist}"
            cell_times[ck].append(own)
            sd_times[f"{surf}|{dist}"].append(own)
            band = int(round(dist / 100.0)) * 100
            band_paces[f"{venue}|{surf}|{band}"].append(own / (dist / 100.0))

            gg = bot.going_group(r.get("going_text"))
            if gg:
                cell_going[ck][gg].append(own)

            l3 = r.get("last3f")
            if isinstance(l3, (int, float)) and 31.0 <= l3 <= 50.0:
                last3f_by_vs[f"{venue}|{surf}"].append(float(l3))

    cells = {}
    sigma_by_sb = defaultdict(list)
    all_sigmas = []
    for ck, vals in cell_times.items():
        if len(vals) < 10:
            continue
        med = round(_median(vals), 2)
        sig = _mad_sigma(vals, med)
        cells[ck] = {"median": med, "sigma": sig, "n": len(vals)}
        if sig and len(vals) >= 20:
            _v, surf, dist_s = ck.split("|")
            band = int(round(int(dist_s) / 100.0)) * 100
            sigma_by_sb[f"{surf}|{band}"].append(sig)
            all_sigmas.append(sig)

    surface_distance = {}
    for sdk, vals in sd_times.items():
        if len(vals) < 20:
            continue
        med = round(_median(vals), 2)
        sig = _mad_sigma(vals, med)
        surface_distance[sdk] = {"median": med, "sigma": sig, "n": len(vals)}

    band_pace = {}
    for bk, vals in band_paces.items():
        if len(vals) < 15:
            continue
        band_pace[bk] = {"pace": round(_median(vals), 3), "n": len(vals)}

    # Going offsets per (venue|surf) compared against firm median within identical (venue|surf|dist)
    vs_diffs = defaultdict(lambda: defaultdict(list))
    vs_firm_n = defaultdict(int)
    for ck, gmap in cell_going.items():
        f_vals = gmap.get("firm") or []
        if len(f_vals) < 10:
            continue
        f_med = _median(f_vals)
        v, surf, _d = ck.split("|")
        vs = f"{v}|{surf}"
        vs_firm_n[vs] += len(f_vals)
        for grp in ("yielding", "soft", "heavy"):
            g_vals = gmap.get(grp) or []
            if len(g_vals) >= 5:
                for gv in g_vals:
                    vs_diffs[vs][grp].append(gv - f_med)

    going_offsets = {}
    for vs, gmap in vs_diffs.items():
        entry = {"n_firm": vs_firm_n[vs]}
        has_any = False
        for grp in ("yielding", "soft", "heavy"):
            diffs = gmap.get(grp) or []
            if len(diffs) >= 10:
                entry[grp] = round(_median(diffs), 2)
                entry[f"n_{grp}"] = len(diffs)
                has_any = True
        if has_any:
            going_offsets[vs] = entry

    sigma_pool = {k: round(_median(v), 3) for k, v in sigma_by_sb.items() if v}
    if all_sigmas:
        sigma_pool["all"] = round(_median(all_sigmas), 3)

    last3f_medians = {
        k: round(_median(v), 2) for k, v in last3f_by_vs.items() if len(v) >= 20
    }

    return {
        "built_at": now_iso,
        "version": 2,
        "source": "horse_form_cache 過去走から自前再構築（v36週次自動更新対応）",
        "source_runs": total_runs,
        "source_races": len(seen_races),
        "cells": cells,
        "band_pace": band_pace,
        "surface_distance": surface_distance,
        "going_offsets": going_offsets,
        "sigma_pool": sigma_pool,
        "last3f_medians": last3f_medians,
        "l2_excluded": ["芝|短", "芝|マイル", "芝|中", "芝|長"],
    }


def build_pedigree_stats(cache, history, now_iso):
    hf_cache = cache.get("horse_form_cache") or {}
    ped_cache = cache.get("pedigree_cache") or {}
    snaps = (history or {}).get("snapshots") or {}

    # Build master horse_id -> (sire, damsire) from pedigree_cache + horse_form_cache + history
    ped_map = {}
    for hid, entry in ped_cache.items():
        if not isinstance(entry, dict):
            continue
        p = entry.get("pedigree") or entry
        if p.get("available") or p.get("sire"):
            s = _norm_sire_name(p.get("sire"))
            ds = _norm_sire_name(p.get("damsire"))
            if s or ds:
                ped_map[str(hid)] = (s, ds)
    for hid, entry in hf_cache.items():
        if str(hid) in ped_map or not isinstance(entry, dict):
            continue
        f = entry.get("form") or {}
        s = _norm_sire_name(f.get("sire"))
        ds = _norm_sire_name(f.get("damsire"))
        if s or ds:
            ped_map[str(hid)] = (s, ds)
    for snap in snaps.values():
        fp = snap.get("frozen_prediction") or {}
        for h in fp.get("all_horses") or fp.get("top5") or []:
            hid = h.get("horse_id")
            if not hid or str(hid) in ped_map:
                continue
            s = _norm_sire_name(h.get("sire"))
            ds = _norm_sire_name(h.get("damsire"))
            if s or ds:
                ped_map[str(hid)] = (s, ds)

    sires = defaultdict(lambda: defaultdict(lambda: [0, 0, 0]))
    damsires = defaultdict(lambda: defaultdict(lambda: [0, 0, 0]))
    base_cnt = defaultdict(lambda: [0, 0, 0])
    seen_runs = set()
    total_runs = 0
    joined_runs = 0
    resolved_hids = set()

    def _add_run(hid, dt, venue, surf, dist, fin):
        nonlocal total_runs, joined_runs
        if surf not in ("芝", "ダート") or not isinstance(fin, int) or fin <= 0:
            return
        rkey = (str(hid), str(dt or ""), str(venue or ""), int(dist or 0))
        if rkey in seen_runs:
            return
        seen_runs.add(rkey)
        total_runs += 1
        win = 1 if fin == 1 else 0
        top3 = 1 if fin <= 3 else 0
        band = bot.distance_band_label(dist) if dist else None
        keys = ["all", surf]
        if band:
            keys.append(f"{surf}|{band}")
        for k in keys:
            b = base_cnt[k]
            b[0] += 1; b[1] += win; b[2] += top3
        ped = ped_map.get(str(hid))
        if not ped:
            return
        joined_runs += 1
        resolved_hids.add(str(hid))
        s, ds = ped
        if s:
            for k in keys:
                c = sires[s][k]
                c[0] += 1; c[1] += win; c[2] += top3
        if ds:
            for k in keys:
                c = damsires[ds][k]
                c[0] += 1; c[1] += win; c[2] += top3

    # 1) All past runs in horse_form_cache
    for hid, entry in hf_cache.items():
        if not isinstance(entry, dict):
            continue
        form = entry.get("form") or {}
        if not form.get("available"):
            continue
        for r in form.get("recent_results") or []:
            surf = bot._norm_surface(r.get("surface_text")) or bot.restore_surface_from_row(
                r.get("row"), r.get("distance_m"))
            venue = bot.normalize_past_venue(r.get("course_text"))
            _add_run(hid, r.get("date_iso") or r.get("date"), venue, surf, r.get("distance_m"), r.get("finish"))

    # 2) All settled races in history.json (adds huge fresh 2026-11..2027-01 sample!)
    for snap in snaps.values():
        if not snap.get("settlement_complete"):
            continue
        fin_list = snap.get("result_finishes") or []
        if len(fin_list) < 3:
            continue
        surf = bot._norm_surface(snap.get("surface"))
        dist = snap.get("distance_m")
        dt = snap.get("date")
        venue = snap.get("course")
        fin_pos = {int(hno): idx + 1 for idx, hno in enumerate(fin_list) if isinstance(hno, int)}
        for h in ((snap.get("frozen_prediction") or {}).get("all_horses") or []):
            hid = h.get("horse_id")
            hno = h.get("horse_no")
            if hid and hno in fin_pos:
                _add_run(hid, dt, venue, surf, dist, fin_pos[hno])

    def _pack(mp, min_all=5):
        out = {}
        for name, cmap in mp.items():
            if cmap["all"][0] < min_all:
                continue
            out[name] = {
                k: {"starts": v[0], "wins": v[1], "top3": v[2]}
                for k, v in cmap.items() if v[0] >= 2
            }
        return out

    baselines = {
        k: {
            "starts": v[0],
            "top3_rate": round(v[2] / v[0], 4),
            "win_rate": round(v[1] / v[0], 4),
        }
        for k, v in base_cnt.items() if v[0] > 0
    }

    return {
        "built_at": now_iso,
        "source": "horse_form_cache + history.json × pedigree_cache（v36自前再構築）",
        "source_runs": total_runs,
        "joined_runs": joined_runs,
        "resolved_horses": len(resolved_hids),
        "form_horses": len(hf_cache),
        "pedigree_horses": len(ped_map),
        "sires": _pack(sires, min_all=5),
        "damsires": _pack(damsires, min_all=5),
        "baselines": baselines,
    }


def main():
    now_iso = datetime.now(JST).isoformat()
    cache = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    history = json.loads(HISTORY_PATH.read_text(encoding="utf-8")) if HISTORY_PATH.exists() else {}

    ts = build_time_standards(cache, now_iso)
    ps = build_pedigree_stats(cache, history, now_iso)

    TIME_OUT.write_text(json.dumps(ts, ensure_ascii=False, indent=2), encoding="utf-8")
    PED_OUT.write_text(json.dumps(ps, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] time_standards.json: runs={ts['source_runs']}, races={ts['source_races']}, "
          f"cells={len(ts['cells'])}, going_offsets={len(ts['going_offsets'])}, last3f={len(ts['last3f_medians'])}")
    print(f"[OK] pedigree_stats.json: source_runs={ps['source_runs']}, joined_runs={ps['joined_runs']}, "
          f"resolved_horses={ps['resolved_horses']}, sires={len(ps['sires'])}, damsires={len(ps['damsires'])}")


if __name__ == "__main__":
    main()
