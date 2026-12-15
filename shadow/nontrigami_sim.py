"""当たってもマイナス対策シミュレーション（2026-12-15 Gemini仕様）。
確定済み買い目ラインを再配分し、的中時マイナス率・ROI・最大DDを比較。シャドウ専用。"""
import json,urllib.request
req=urllib.request.Request("https://istep0718-bot.github.io/bagen-keiba/history.json",headers={"User-Agent":"Mozilla/5.0"})
h=json.load(urllib.request.urlopen(req,timeout=60))
races=sorted([s for s in h['snapshots'].values() if s.get('settlement_complete') and s.get('settled_lines')],
             key=lambda s:(s['date'],s.get('course') or '',s.get('race_no') or 0))
def evaluate(name,transform):
    cost=ret=hit=minus=0; cum=peak=dd=0
    for s in races:
        lines=transform([dict(l) for l in s['settled_lines']])
        if not lines: continue
        c=sum(l['stake_yen'] for l in lines); r=sum(l['return_yen'] for l in lines)
        cost+=c; ret+=r; cum+=r-c; peak=max(peak,cum); dd=min(dd,cum-peak)
        if r>0:
            hit+=1
            if r<c: minus+=1
    print(f"{name}: ROI{ret/cost*100:.1f}% 的中{hit}R 的中時マイナス{minus/hit*100:.1f}% 最大DD{dd:,}円")
def keep(types):
    def f(lines):
        ls=[l for l in lines if l['type'] in types]
        total=sum(l['stake_yen'] for l in lines); sub=sum(l['stake_yen'] for l in ls)
        if not ls or not sub: return ls
        for l in ls:
            l['return_yen']=l['return_yen']*total/sub; l['stake_yen']=l['stake_yen']*total/sub
        return ls
    return f
def limit_trio_tri(lines):
    seen={}; out=[]
    for l in lines:
        if l['type'] in ('trio','trifecta'):
            seen[l['type']]=seen.get(l['type'],0)+1
            if seen[l['type']]>2: continue
        out.append(l)
    total=sum(l['stake_yen'] for l in lines); sub=sum(l['stake_yen'] for l in out)
    for l in out: l['return_yen']*=total/sub; l['stake_yen']*=total/sub
    return out
evaluate("現行",lambda l:l)
evaluate("ワイド除外し再配分",keep({'win','quinella','trio','trifecta'}))
evaluate("単勝+3連複+3連単のみ",keep({'win','trio','trifecta'}))
evaluate("馬連+3連複+3連単のみ",keep({'quinella','trio','trifecta'}))
evaluate("3連複・3連単各2点まで",limit_trio_tri)
evaluate("単勝のみ",keep({'win'}))
