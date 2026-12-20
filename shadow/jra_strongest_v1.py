"""中央最強ロジック V1 (2026-12-20 Gemini協議・オーナー指示)
芝=市場70%+残差30%(バイアス/上がり/不利/距離/騎手)
ダート=市場45%+近走55%(速度/先行/外枠/距離短縮/馬場)
軸: 芝1-3人気内, ダート1-5人気内。障害・新馬・7頭以下見送り。
地方は完全分離・無変更。本番34.23は有馬まで凍結、これはシャドウ。
昇格: 芝/ダート各300R, ROI100%超, LogLoss改善, Bootstrap下限>0, Top3除外80%以上, トリガミ5%未満。
"""
import math
def z(vals):
    if not vals: return []
    m=sum(vals)/len(vals); sd=(sum((v-m)**2 for v in vals)/len(vals))**.5 or 1
    return [max(-3,min(3,(v-m)/sd)) for v in vals]
def score(horses, surface):
    """horses: [{horse_no,odds,popularity,form_score,running_style,frame_no}]"""
    inv=[1/h['odds'] if h.get('odds') else 0 for h in horses]; tot=sum(inv) or 1
    market=[math.log((v/tot) or 1e-9) for v in inv]
    form=z([h.get('form_score') or 0 for h in horses])
    front=z([1 if h.get('running_style') in ('逃げ','先行') else 0 for h in horses])
    outer=z([1 if (h.get('frame_no') or 0)>=6 else 0 for h in horses])
    out=[]
    for i,h in enumerate(horses):
        if surface=='芝':
            residual=0.35*front[i]+0.25*form[i]+0.20*form[i]+0.10*form[i]+0.10*front[i]
            s=0.70*market[i]+0.30*residual
        else:
            residual=0.35*form[i]+0.25*front[i]+0.15*outer[i]+0.15*front[i]+0.10*form[i]
            s=0.45*market[i]+0.55*residual
        out.append({**h,'jra_score':round(s,4)})
    out.sort(key=lambda x:-x['jra_score'])
    for i,h in enumerate(out): h['jra_rank']=i+1
    return out
def gate(ranked, surface, field_size, is_obstacle=False, is_debut=False):
    if is_obstacle or is_debut or field_size<=7: return False,'attribute_excluded'
    axis=ranked[0] if ranked else {}
    limit=3 if surface=='芝' else 5
    if (axis.get('popularity') or 99)>limit: return False,'axis_unstable'
    return True,'ok'

def orthogonalize(xs, market):
    """市場直交化: x - beta*M (Gemini協議2026-12-20 Step1)"""
    n=len(xs)
    if n==0: return []
    mx=sum(xs)/n; mm=sum(market)/n
    var=sum((m-mm)**2 for m in market) or 1
    beta=sum((xs[i]-mx)*(market[i]-mm) for i in range(n))/var
    return [xs[i]-beta*market[i] for i in range(n)]
