#!/usr/bin/env python3
"""SHD_CHU_TURF_MKT_3F10 / SHD_CHU_TURF_TIME_WIN 前方評価。
history.json の凍結スナップショットから計算。本番成績とは完全分離。定義変更禁止。"""
import json, itertools, urllib.request, collections
URL = "https://istep0718-bot.github.io/bagen-keiba/history.json"
START = "2026-12-14"
def main():
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    h = json.load(urllib.request.urlopen(req, timeout=60))
    rows = [s for s in h["snapshots"].values()
            if s.get("kind") == "中央" and s.get("surface") == "芝"
            and s.get("settlement_complete") and s.get("result_finishes")
            and (s.get("date") or "") >= START]
    rows.sort(key=lambda s: (s["date"], s.get("post_time") or ""))
    n = hit = stake = ret = 0
    tn = thit = tstake = tret = 0
    by_course = collections.defaultdict(lambda: [0, 0, 0])
    for s in rows:
        fp = s.get("frozen_prediction") or {}
        ah = [x for x in (fp.get("all_horses") or []) if x.get("popularity")]
        by_pop = sorted(ah, key=lambda x: (x["popularity"], x["horse_no"]))
        if len(by_pop) >= 6:
            p = [x["horse_no"] for x in by_pop[:6]]
            combos = [tuple(sorted((p[0],) + c)) for c in itertools.combinations(p[1:], 2)]
            n += 1; stake += 1000
            c = by_course[s.get("course")]; c[0] += 1; c[1] += 1000
            if tuple(sorted(s["result_finishes"][:3])) in combos:
                hit += 1; ret += s.get("trio_payout") or 0; c[2] += s.get("trio_payout") or 0
        top5 = [x for x in (fp.get("top5") or []) if x.get("time_index_best") is not None]
        if top5:
            pick = max(top5, key=lambda x: x["time_index_best"])
            odds = next((x.get("odds") for x in ah if x["horse_no"] == pick["horse_no"]), None)
            tn += 1; tstake += 100
            if s["result_finishes"][0] == pick["horse_no"] and odds:
                thit += 1; tret += odds * 100
    print(f"SHD_CHU_TURF_MKT_3F10 forward>={START}: n={n} hit={hit} ROI={ret/stake*100:.1f}%" if stake else "no forward races yet")
    for k, (cn, cs, cr) in sorted(by_course.items()):
        print(f"  {k}: n={cn} ROI={cr/cs*100:.1f}%")
    print(f"SHD_CHU_TURF_TIME_WIN forward>={START}: n={tn} hit={thit} ROI={tret/tstake*100:.1f}%" if tstake else "time-win: no races")
if __name__ == "__main__":
    main()
