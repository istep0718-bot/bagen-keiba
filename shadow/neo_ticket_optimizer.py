"""NEO_TICKET_OPTIMIZER_V1 (2026-12-18 Gemini協議・オーナー指示)
元祖(bagen-keiba)のみの独立シャドウ。neo馬玄・馬玄新聞には取り入れない。
現行A(2層制+トリガミ対策レイヤー)を基準に固定し、B警告/C払戻下限/D配分最適化を
同一レース集合でペア比較する。予測順位・軸・スコアは固定。
推定オッズは予測時点の単勝オッズからHarville近似(HARVILLE_EST)。
安全ヘアカット: 中央0.85/地方0.80(Harville時)。採用判断はフォワード300R以上、
前後半再現・Top3除外・最大DD悪化なしを満たす方式のみ候補。
"""
import itertools, math

def est_odds(ranked, typ, hs):
    odds={h.get("horse_no"):h.get("odds") for h in ranked if h.get("odds")}
    prob={n:1.0/o for n,o in odds.items() if o and o>1}
    tot=sum(prob.values())
    if tot<=0: return 999.0
    prob={n:v/tot for n,v in prob.items()}
    ps=[prob.get(n,0.01) for n in hs]
    if typ=="place":
        return max(1.0,1.0/max(0.05,min(0.95,ps[0]*2.2)))
    if typ=="trio":
        pr=sum(p[0]*p[1]/max(1e-9,1-p[0])*p[2]/max(1e-9,1-p[0]-p[1]) for p in itertools.permutations(ps))
        return 1.0/pr if pr>0 else 999.0
    if typ=="trifecta":
        pr=ps[0]*ps[1]/max(1e-9,1-ps[0])*ps[2]/max(1e-9,1-ps[0]-ps[1])
        return 1.0/pr if pr>0 else 999.0
    return 999.0

def variants(ranked, lines, kind="地方"):
    """lines: [(typ,hs,stake)] = A。B/C/Dを返す。"""
    gamma=0.85 if kind=="中央" else 0.80
    cand=[(t,hs,st,est_odds(ranked,t,hs)*gamma) for t,hs,st in lines]
    total=sum(st for _,_,st,_ in cand)
    # B: 警告のみ
    alerts=[{"type":t,"horses":hs,"severity":"HARD" if st*o<total else "SAFE",
             "payout_eff":round(st*o)} for t,hs,st,o in cand]
    # C: 払戻下限1.00、EV最低の元割れ目を削除、必須券種は残す、解消不可ならSKIP
    c=list(cand)
    while True:
        tot=sum(st for _,_,st,_ in c)
        bad=[x for x in c if x[2]*x[3]<tot and sum(1 for y in c if y[0]==x[0])>1]
        if not bad: break
        c.remove(min(bad,key=lambda x:x[3]))
        if len(c)<2: break
    c_lines=[(t,hs,st) for t,hs,st,_ in c] if len(c)>=2 else []
    # D: 予算=A総額、100円Greedyで最低払戻最大化+EVチルト(1点上限45%)
    budget=total; stakes=[100]*len(cand); remain=budget-sum(stakes)
    while remain>=100:
        cand_i=[i for i in range(len(cand)) if stakes[i]+100<=budget*0.45+100]
        if not cand_i: break
        i=min(cand_i,key=lambda i:stakes[i]*cand[i][3])
        stakes[i]+=100; remain-=100
    d_lines=[(cand[i][0],cand[i][1],stakes[i]) for i in range(len(cand))]
    return {"A":lines,"B_alerts":alerts,"C":c_lines,"D":d_lines,
            "odds_source":"HARVILLE_EST","haircut_gamma":gamma}

def metrics(rows):
    """rows: [(stake,payout)] 見送りは(0,0)。指標一式を返す。"""
    stake=sum(r[0] for r in rows); pay=sum(r[1] for r in rows)
    hits=[r for r in rows if r[1]>0]
    trig=[r for r in hits if r[1]<r[0]]
    bal=peak=dd=0
    for s,p in rows:
        bal+=p-s; peak=max(peak,bal); dd=min(dd,bal-peak)
    return {"stake":stake,"payout":pay,"roi_pct":round(pay/stake*100,1) if stake else None,
            "hit_rate_pct":round(len(hits)/len(rows)*100,1) if rows else None,
            "trigami_rate_pct":round(len(trig)/len(hits)*100,1) if hits else None,
            "avg_hit_payout":round(sum(r[1] for r in hits)/len(hits)) if hits else 0,
            "plus_rate_pct":round(sum(1 for s,p in rows if p>s)/len(rows)*100,1) if rows else None,
            "avg_stake":round(stake/len(rows)) if rows else 0,"max_dd":dd}


# --- 2026-12-20修正版（状態ベースEV・A1200/B900・見送りフラグ） ---
PAYOUT_FACTOR = {"trio": 0.75, "trifecta": 0.725}  # approx. after takeout


def market_probs(ranked):
    odds = {h["horse_no"]: h["odds"] for h in ranked if h.get("odds")}
    raw = {n: 1.0 / o for n, o in odds.items() if o and o > 1}
    tot = sum(raw.values())
    return {n: v / tot for n, v in raw.items()} if tot > 0 else {}


def model_probs(ranked, temperature=6.51):
    vals = [(h["horse_no"], float(h.get("score", 0.0))) for h in ranked]
    if not vals:
        return {}
    mx = max(v for _, v in vals)
    ex = {n: math.exp((v - mx) / temperature) for n, v in vals}
    tot = sum(ex.values())
    return {n: v / tot for n, v in ex.items()}


def _harville(prob, order):
    a, b, c = (prob.get(n, 0.0) for n in order)
    if a <= 0 or b <= 0 or c <= 0:
        return 0.0
    return a * b / max(1e-9, 1 - a) * c / max(1e-9, 1 - a - b)


def est_payout_odds(mkt, typ, hs, haircut):
    if typ == "trio":
        pr = sum(_harville(mkt, p) for p in itertools.permutations(hs))
    elif typ == "trifecta":
        pr = _harville(mkt, tuple(hs))
    else:
        return 999.0
    if pr <= 0:
        return 999.0
    return PAYOUT_FACTOR[typ] / pr * haircut


def state_metrics(ranked, lines, kind="地方"):
    """lines: [(typ, hs, stake)] with typ in trio/trifecta.
    Returns dict with ev_yen, expected_roi_pct, hit_rate_pct,
    hit_profit_avg, min_profit, trigami_prob_pct (conditional on hit)."""
    haircut = 0.90 if kind == "地方" else 0.85
    mkt = market_probs(ranked)
    mdl = model_probs(ranked) or mkt
    horses = [h["horse_no"] for h in ranked]
    total = sum(st for _, _, st in lines)
    payouts = [(typ, tuple(hs), st * est_payout_odds(mkt, typ, hs, haircut))
               for typ, hs, st in lines]
    ev = -float(total)
    hit_p = hit_profit = trig_p = 0.0
    min_profit = None
    for order in itertools.permutations(horses, 3):
        p = _harville(mdl, order)
        if p <= 0:
            continue
        w = 0.0
        for typ, hs, pay in payouts:
            if typ == "trio" and set(hs) == set(order):
                w += pay
            elif typ == "trifecta" and hs == order:
                w += pay
        ev += p * w
        if w > 0:
            hit_p += p
            hit_profit += p * (w - total)
            if w < total:
                trig_p += p
            min_profit = w - total if min_profit is None else min(min_profit, w - total)
    return {
        "stake": total,
        "ev_yen": round(ev),
        "expected_roi_pct": round((ev + total) / total * 100, 1) if total else None,
        "hit_rate_pct": round(hit_p * 100, 1),
        "hit_profit_avg": round(hit_profit / hit_p) if hit_p else 0,
        "min_profit": round(min_profit) if min_profit is not None else None,
        "trigami_prob_pct": round(trig_p / hit_p * 100, 1) if hit_p else 0.0,
    }


def floor_tilt_fixed(ranked, lines, kind="地方", tier="B", budget=None):
    """Drop place, prune below-floor lines (keep >=1 trio and >=1 trifecta),
    tilt surplus to the best model-EV line (cap 45%), then state metrics.
    Skip gate: expected ROI < 102% (local) / 115% (central), or conditional
    trigami probability > 10%."""
    haircut = 0.90 if kind == "地方" else 0.85
    floor = 1.2 if tier == "A" else 1.3
    if budget is None:
        budget = 1200 if tier == "A" else 900
    mkt = market_probs(ranked)
    cand = [(t, list(hs), st, est_payout_odds(mkt, t, hs, haircut))
            for t, hs, st in lines if t in ("trio", "trifecta")]
    if not cand:
        return [], None, "no_lines"
    # Floor is state-based, not line-based: a cheap main trio pays together
    # with the trifecta in the same state, so line-by-line pruning would
    # delete the main line. Greedy maximin: add 100 to the line that most
    # raises the minimum payout over hit states, until the floor is met.
    horses = [h["horse_no"] for h in ranked]
    hit_states = []
    for order in itertools.permutations(horses, 3):
        paying = [i for i, (t, hs, _, _) in enumerate(cand)
                  if (t == "trio" and set(hs) == set(order))
                  or (t == "trifecta" and tuple(hs) == order)]
        if paying:
            hit_states.append(paying)
    stakes = [100] * len(cand)
    def min_payout(st):
        return min(sum(st[i] * cand[i][3] for i in paying) for paying in hit_states)
    while sum(stakes) + 100 <= budget and min_payout(stakes) < budget * floor:
        best_i, best_v = None, None
        for i in range(len(cand)):
            trial = list(stakes); trial[i] += 100
            v = min_payout(trial)
            if best_v is None or v > best_v:
                best_i, best_v = i, v
        stakes[best_i] += 100
    # tilt the rest to the best model-EV line, capped at 45% of budget
    mdl = model_probs(ranked) or mkt
    def line_ev(i):
        typ, hs, _, odds = cand[i]
        if typ == "trio":
            pr = sum(_harville(mdl, p) for p in itertools.permutations(hs))
        else:
            pr = _harville(mdl, tuple(hs))
        return pr * odds
    order = sorted(range(len(cand)), key=line_ev, reverse=True)
    while sum(stakes) + 100 <= budget:
        placed = False
        for i in order:
            if stakes[i] + 100 <= budget * 0.45 + 100:
                stakes[i] += 100
                placed = True
                break
        if not placed:
            break
    out = [(cand[i][0], cand[i][1], stakes[i]) for i in range(len(cand))]
    metrics = state_metrics(ranked, out, kind)
    roi_gate = 102.0 if kind == "地方" else 115.0
    skip = None
    if metrics["expected_roi_pct"] is None or metrics["expected_roi_pct"] < roi_gate:
        skip = "ev_below_gate"
    elif metrics["trigami_prob_pct"] > 10:
        skip = "trigami_prob_over_10"
    return out, metrics, skip


def floor_tilt(ranked, lines, kind="地方", tier="B"):
    """互換ラッパー: 旧戻り値 (lines, ev, hit_avg, min_profit, trig_pct, skip)。
    中身は状態ベース修正版。見送りでも lines は記録用に返す。"""
    out, m, skip = floor_tilt_fixed(ranked, lines, kind=kind, tier=tier)
    if not m:
        return out, 0, 0, 0, 0, skip
    return out, m["ev_yen"], m["hit_profit_avg"], m["min_profit"], m["trigami_prob_pct"], skip
