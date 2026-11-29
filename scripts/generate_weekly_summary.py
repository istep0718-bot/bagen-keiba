#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BAGEN docs/weekly_summary.json 生成スクリプト (品質監査 2026-11-29 で新設)

docs/history.json の snapshots から、精算済みレースだけを集計して
docs/weekly_summary.json を書き出す。未精算レースは絶対に混入させない。

集計フィルタは本番 calculate_stats の公式集計と同一:
  settlement_complete = true かつ bet_eligible != false
(2026-11-28 に公式 stats と 1 円単位で一致することを確認済みの再現フィルタ)

使い方:
  python generate_weekly_summary.py [--history docs/history.json]
                                    [--out docs/weekly_summary.json]
                                    [--trio-failure trio_failure_summary.json]

- 予想ロジックには一切関与しない読み取り専用集計。
- 3連複敗因は独立分析の結果 JSON (任意) を参照して埋め込む。
  無い場合は null とし、推測で埋めない。
"""
import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))


def official(snap):
    return snap.get("settlement_complete") is True and snap.get("bet_eligible") is not False


def block(stake, ret, races, hits):
    return {
        "races": races,
        "hit_races": hits,
        "hit_rate_pct": round(100 * hits / races, 1) if races else None,
        "stake_yen": stake,
        "return_yen": ret,
        "profit_yen": ret - stake,
        "roi_pct": round(100 * ret / stake, 1) if stake else None,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--history", default="docs/history.json")
    ap.add_argument("--out", default="docs/weekly_summary.json")
    ap.add_argument("--trio-failure", default=None,
                    help="3連複敗因の集計 JSON (by_primary を含む)。無ければ null")
    args = ap.parse_args()

    hist = json.loads(Path(args.history).read_text(encoding="utf-8"))
    snaps = hist.get("snapshots", {})
    stats = hist.get("stats", {})

    settled = [s for s in snaps.values() if official(s)]
    unsettled_excluded = len(snaps) - len(settled)

    dates = sorted(s.get("date") for s in settled if s.get("date"))
    stake = ret = hits = 0
    races_without_lines = 0
    by_type = defaultdict(lambda: [0, 0, 0, 0])     # stake, return, lines, hit lines
    by_kind = defaultdict(lambda: [0, 0, 0, 0])     # stake, return, races, hit races
    by_grade = defaultdict(lambda: [0, 0, 0, 0])
    ana = [0, 0, 0, 0]                              # パターンB (穴候補を含む買い目)
    for s in settled:
        lines = s.get("settled_lines") or []
        # レース単位の金額はレースレベルの cost / all_bet_return を正とする。
        # settled_lines があるレースでは両者が一致することを監査で確認済み。
        # 旧形式の59レースはライン明細が無く、レースレベルのみで集計する。
        if not lines:
            races_without_lines += 1
        r_stake = s.get("cost") or sum(l.get("stake_yen", 0) for l in lines)
        r_ret = s.get("all_bet_return")
        if r_ret is None:
            r_ret = sum(l.get("return_yen", 0) for l in lines)
        r_hit = r_ret > 0
        stake += r_stake
        ret += r_ret
        hits += 1 if r_hit else 0
        for l in lines:
            b = by_type[l.get("type", "unknown")]
            b[0] += l.get("stake_yen", 0)
            b[1] += l.get("return_yen", 0)
            b[2] += 1
            b[3] += 1 if l.get("hit") else 0
        for table, key in ((by_kind, s.get("kind") or "不明"),
                           (by_grade, s.get("race_grade") or "不明")):
            b = table[key]
            b[0] += r_stake
            b[1] += r_ret
            b[2] += 1
            b[3] += 1 if r_hit else 0
        if s.get("pattern_type") == "B":
            ana[0] += r_stake
            ana[1] += r_ret
            ana[2] += 1
            ana[3] += 1 if r_hit else 0

    def type_block(v):
        d = block(v[0], v[1], v[2], v[3])
        d["lines"] = v[2]
        d["hit_lines"] = v[3]
        d.pop("races")
        d.pop("hit_races")
        return d

    # shadow 進捗: stats 内の前方標本数と判定だけを転記する (再計算しない)
    shadow_progress = {}
    for ph in ("phase1_experiments", "phase2_experiments",
               "phase3_experiments", "phase4_experiments"):
        node = stats.get(ph) or {}
        exps = {}
        src = node.get("experiments") or {
            k: node[k] for k in ("axis_stability", "core_reserve", "central_turf")
            if isinstance(node.get(k), dict)}
        for eid, e in src.items():
            ev = e.get("evaluation_forward") or {}
            if isinstance(ev, dict):
                exps[eid] = {
                    "forward_races": ev.get("sample_races_forward"),
                    "forward_days": ev.get("measurement_days_forward"),
                    "verdict": ev.get("verdict"),
                }
            else:
                exps[eid] = {"forward_races": None, "forward_days": None,
                             "verdict": str(ev)}
        shadow_progress[ph] = {
            "framework": node.get("framework"),
            "forward_start": node.get("forward_start_date") or node.get("experiment_start"),
            "experiments": exps,
        }
    hs = (stats.get("hybrid_selection") or {}).get("main", {}).get("hybrid")
    if hs:
        shadow_progress["hybrid_selection"] = {
            "races": hs.get("races"), "roi_pct": hs.get("roi_pct"),
            "max_dd_yen": hs.get("max_dd_yen")}
    ad = (stats.get("alloc_d") or {}).get("main")
    if ad:
        shadow_progress["alloc_d"] = {
            "races": ad.get("races"), "roi_pct": ad.get("shadow_roi_pct"),
            "start_date": (stats.get("alloc_d") or {}).get("start_date")}

    trio_failure = None
    if args.trio_failure:
        tf = json.loads(Path(args.trio_failure).read_text(encoding="utf-8"))
        trio_failure = {
            "source": "独立分析 (BAGEN 品質監査 2026-11-29)",
            "miss_races_classified": tf.get("miss_races_classified"),
            "by_primary": tf.get("by_primary"),
            "population_totals": tf.get("population_totals"),
        }

    engines = Counter(s.get("engine_version") for s in settled
                      if s.get("engine_version"))
    out = {
        "schema": "bagen_weekly_summary_v1",
        "generated_at": datetime.now(JST).isoformat(),
        "source_history_updated_at": hist.get("updated_at"),
        "engine_version": engines.most_common(1)[0][0] if engines else None,
        "period": {"from": dates[0] if dates else None,
                   "to": dates[-1] if dates else None},
        "settled_races": len(settled),
        "unsettled_excluded_races": unsettled_excluded,
        "totals": block(stake, ret, len(settled), hits),
        "by_bet_type": {k: type_block(v) for k, v in sorted(by_type.items())},
        "by_kind": {k: block(v[0], v[1], v[2], v[3]) for k, v in sorted(by_kind.items())},
        "by_grade": {k: block(v[0], v[1], v[2], v[3]) for k, v in sorted(by_grade.items())},
        "ana_pattern_b": block(ana[0], ana[1], ana[2], ana[3]),
        "oana_dream_frame": stats.get("dream_frame"),
        "trio_failure": trio_failure,
        "shadow_progress": shadow_progress,
        "races_without_line_detail": races_without_lines,
        "note": ("精算済み (settlement_complete=true かつ bet_eligible!=false) のみ。"
                 "未精算レースは混入させていない。レース単位の金額はレースレベルの"
                 " cost / all_bet_return を正とし、公式 stats の all_bet 集計と"
                 "一致する。券種別は settled_lines があるレースのみが対象で、"
                 "旧形式のレース (races_without_line_detail 件) はライン明細が"
                 "無いため含まない。穴・大穴別: 穴=パターンB"
                 "(穴候補を含む買い目) のレース単位成績、大穴=夢枠 (dream_frame)"
                 " の stats 転記。"),
    }
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1),
                              encoding="utf-8")
    print(f"weekly_summary written: {args.out} "
          f"(settled={len(settled)}, excluded={unsettled_excluded}, "
          f"roi={out['totals']['roi_pct']})")


if __name__ == "__main__":
    main()
