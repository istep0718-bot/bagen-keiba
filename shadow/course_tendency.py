"""場別1〜3着傾向 Phase1（2026-12-15 Gemini協議仕様）。
場×芝ダ×(距離帯|脚質|相対枠) の人気調整済み残差を集計し、前半/後半符号一致+後半|残差|>=3%+各n>=30 を validated とする。
表示・検証専用。本番34.23には接続しない。"""
import json, urllib.request, collections, datetime, pathlib
req=urllib.request.Request("https://istep0718-bot.github.io/bagen-keiba/history.json",headers={"User-Agent":"Mozilla/5.0"})
h=json.load(urllib.request.urlopen(req,timeout=60))
races=sorted([s for s in h['snapshots'].values() if s.get('settlement_complete') and s.get('result_finishes')],
             key=lambda s:(s['date'],s.get('course') or '',s.get('race_no') or 0))
mid=len(races)//2
rows=[]
for i,s in enumerate(races):
    hs=(s.get('frozen_prediction') or {}).get('all_horses') or []
    n=len(hs)
    for x in hs:
        fin=s['result_finishes'].index(x['horse_no'])+1 if x['horse_no'] in s['result_finishes'] else 99
        d=s.get('distance_m') or 0
        style=x.get('running_style')
        rows.append(dict(half=0 if i<mid else 1,kind=s.get('kind'),course=s.get('course'),surface=s.get('surface'),
            dist='短距離' if d<=1400 else 'マイル' if d<=1800 else '中長距離',
            style='逃げ・先行' if style in('逃げ','先行') else style if style in('差し','追込') else '不明',
            frame='内枠' if x['horse_no']<=n/3 else '中枠' if x['horse_no']<=2*n/3 else '外枠',
            pop=x.get('popularity'),top3=1 if fin<=3 else 0))
# 人気基準（カテゴリ別）
cat=lambda r:'中央芝' if r['kind']=='中央' and r['surface']=='芝' else '中央ダ' if r['kind']=='中央' else '地方'
base=collections.defaultdict(list)
for r in rows:
    if r['pop']: base[(cat(r),min(r['pop'],13))].append(r['top3'])
E={k:sum(v)/len(v) for k,v in base.items()}
rows=[r for r in rows if r['pop']]
for r in rows: r['resid']=r['top3']-E.get((cat(r),min(r['pop'] or 13,13)),0.2)
out=[]
for axis in ['dist','style','frame']:
    cells=collections.defaultdict(list)
    for r in rows: cells[(r['course'],r['surface'],r[axis])].append(r)
    for (course,surface,val),g in cells.items():
        g1=[r for r in g if r['half']==0]; g2=[r for r in g if r['half']==1]
        lift=sum(r['resid'] for r in g)/len(g)
        l1=sum(r['resid'] for r in g1)/len(g1) if g1 else 0
        l2=sum(r['resid'] for r in g2)/len(g2) if g2 else 0
        validated=len(g1)>=30 and len(g2)>=30 and (l1>0)==(l2>0) and abs(l2)>=0.03
        out.append(dict(track_name=course,surface=surface,axis_type=axis,axis_value=val,
            sample_n_total=len(g),sample_n_first_half=len(g1),sample_n_second_half=len(g2),
            raw_top3_rate=round(sum(r['top3'] for r in g)/len(g),4),
            residual_lift=round(lift,4),smoothed_residual_lift=round(lift*len(g)/(len(g)+30),4),
            first_half_lift=round(l1,4),second_half_lift=round(l2,4),is_validated=validated,
            badge_label=f"{course}{surface}・{val} {'好走' if lift>0 else '不振'}傾向 ({lift*100:+.1f}%)"))
out.sort(key=lambda x:-abs(x['smoothed_residual_lift']))
doc=dict(generated_at=datetime.datetime.now().astimezone().isoformat(),source_races_count=len(races),
         smoothing_m=30,track_biases=out)
p=pathlib.Path(__file__).parent/'track_bias.json'; p.write_text(json.dumps(doc,ensure_ascii=False,indent=1))
v=[x for x in out if x['is_validated']]
print(f"races={len(races)} cells={len(out)} validated={len(v)}")
for x in v: print(x['badge_label'],f"n={x['sample_n_total']} 前半{x['first_half_lift']*100:+.1f}% 後半{x['second_half_lift']*100:+.1f}%")
