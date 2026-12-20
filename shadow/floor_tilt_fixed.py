"""Corrected Floor-and-Tilt shadow calculator (draft, 2026-12-20).

Fixes vs shadow/neo_ticket_optimizer.py floor_tilt (commit 54495fc):
1. EV was identically 0: p was set to 1/estimated_odds, so p*payout == stake
   for every line and the ev_negative skip could never fire.
2. Overlapping trio+trifecta hits were double-counted as independent lines.
   Here every ordered top-3 state is enumerated once (Harville), and all
   lines paying in that state are summed.
3. A-type budget accidentally stayed 1500 (the place stake leaked into the
   budget through a reused `_` variable). Budget is explicit here:
   A=1200, B=900 by default, per the Gemini design.
4. Tilt target was "highest odds" (the longest shot), not the main line.
   Here surplus goes to the highest model-EV line, capped at 45% of budget.

Probability source matters: if model probabilities equal market-implied
probabilities, EV is negative by roughly the takeout for every race and an
EV>=0 gate skips everything. The gate is only meaningful with model
probabilities that differ from the market (e.g. score softmax, T=6.51 as
already used in bot.py), while payout odds come from the market side
(Harville on win odds x payout factor x haircut).
"""
import itertools
import math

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


def floor_tilt(ranked, lines, kind="地方", tier="B", budget=None):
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
