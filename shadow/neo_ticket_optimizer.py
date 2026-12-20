"""NEO_TICKET_OPTIMIZER_V1 (2026-12-18 Gemini協議・オーナー指示)
元祖(bagen-keiba)のみの独立シャドウ。neo馬玄・馬玄新聞には取り入れない。
現行A(2層制+トリガミ対策レイヤー)を基準に固定し、B警告/C払戻下限/D配分最適化を
同一レース集合でペア比較する。予測順位・軸・スコアは固定。
推定オッズは予測時点の単勝オッズからHarville近似(HARVILLE_EST)。
安全ヘアカット: 中央0.85/地方0.80(Harville時)。採用判断はフォワード300R以上、
前後半再現・Top3除外・最大DD悪化なしを満たす方式のみ候補。
"""
import itertools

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

def floor_tilt(ranked, lines, kind="地方", tier="B"):
    """Gemini協議2026-12-20: A型複勝廃止、フロア確保+本線傾斜、EV表示。
    A型フロア1.2倍/B型1.3倍、ヘアカット地方0.90/中央0.85。
    戻り: lines, ev_yen, hit_profit_avg, min_profit, trigami_prob_pct, skip理由"""
    h=0.90 if kind=="地方" else 0.85
    floor=1.2 if tier=="A" else 1.3
    cand=[(t,hs,st,est_odds(ranked,t,hs)*h) for t,hs,st in lines if t!="place"]
    if not cand: return [],0,0,0,0,"no_lines"
    total=sum(st for _,_,st,_ in cand)
    # フロア未達の安い目を削る(必須券種は残す)
    while True:
        bad=[x for x in cand if x[2]*x[3]<total*floor and sum(1 for y in cand if y[0]==x[0])>1]
        if not bad: break
        cand.remove(min(bad,key=lambda x:x[3])); total=sum(st for _,_,st,_ in cand)
    # 本線傾斜: 余りをEV最高目へ(予算は元の総額上限)
    budget=sum(st for _,_,st in lines if _!="place") or total
    stakes=[st for _,_,st,_ in cand]
    while sum(stakes)+100<=budget:
        i=max(range(len(cand)),key=lambda i:cand[i][3])
        stakes[i]+=100
    out=[(cand[i][0],cand[i][1],stakes[i]) for i in range(len(cand))]
    S=sum(stakes)
    # 状態ベース簡易EV: 各目の的中確率=1/推定オッズ(控除前近似)
    ev=-S; hit_p=0; hit_profit=0; trig_p=0; min_profit=None
    for i,(t,hs,st,o) in enumerate(cand):
        p=1.0/max(o,1.01); w=stakes[i]*o
        ev+=p*w; hit_p+=p; hit_profit+=p*(w-S)
        if w<S: trig_p+=p
        min_profit=w-S if min_profit is None else min(min_profit,w-S)
    hit_avg=hit_profit/hit_p if hit_p else 0
    trig_pct=trig_p/hit_p*100 if hit_p else 0
    skip=None
    if ev<0: skip="ev_negative"
    if trig_pct>10: skip="trigami_prob_over_10"
    return out,round(ev),round(hit_avg),round(min_profit or 0),round(trig_pct,1),skip
