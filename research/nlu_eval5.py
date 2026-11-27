"""Label-derived mechanical robustness set + bootstrap CIs + hybrid sensitivity.
No hand-written queries: every query is generated from the on-screen field label by
fixed templates and seeded surface perturbations; gold = the label by construction."""
import io, contextlib, random, re, json, math
with contextlib.redirect_stdout(io.StringIO()):
    import nlu_eval3 as e
LABELS = e.LABELS
# fields whose label is a strict word-subset of another label are inherently ambiguous: gold = that label OR ambiguity flag accepted
def toks(l): return set(re.sub(r'[^a-z0-9 ]','',re.sub(r'\(.*?\)','',l.lower())).split())
amb_ok = {l: any(toks(l) < toks(o) or (toks(l)==toks(o) and l!=o) for o in LABELS if o!=l) for l in LABELS}
TEMPL = ["what is the {x}", "show me the {x}", "{x}", "can you tell me the {x} of this contract",
         "I need the {x} please", "give me {x} for this record"]
KB = {c: n for n, c in enumerate("qwertyuiop")}
NEIGH = {'a':'sqwz','b':'vghn','c':'xdfv','d':'serfcx','e':'wsdr','f':'drtgvc','g':'ftyhbv','h':'gyujnb','i':'ujko','j':'huikmn','k':'jiolm','l':'kop','m':'njk','n':'bhjm','o':'iklp','p':'ol','q':'wa','r':'edft','s':'awedxz','t':'rfgy','u':'yhji','v':'cfgb','w':'qase','x':'zsdc','y':'tghu','z':'asx'}
def typo(s, rng):
    ws = s.split(); idx = [i for i,w in enumerate(ws) if len(w)>=5 and w.isalpha()]
    if not idx: return None
    i = rng.choice(idx); w = ws[i]; p = rng.randrange(1,len(w)-1); kind = rng.choice(['sub','swap','drop'])
    if kind=='sub' and w[p].lower() in NEIGH: w = w[:p]+rng.choice(NEIGH[w[p].lower()])+w[p+1:]
    elif kind=='swap': w = w[:p]+w[p+1]+w[p]+w[p+2:]
    else: w = w[:p]+w[p+1:]
    ws[i] = w; return ' '.join(ws)
def reorder(s, rng):
    ws = s.split()
    return ' '.join(reversed(ws)) if len(ws)>1 else None
def build(seed=11):
    rng = random.Random(seed); out = []
    for l in LABELS:
        base = re.sub(r'\s+',' ',re.sub(r'\(.*?\)','',l)).strip().lower()
        if not base: continue
        for t in TEMPL:
            q0 = t.format(x=base)
            out.append(('clean', q0, l))
            for kind, fn in (('typo', typo), ('upper', lambda s,r: s.upper()), ('noise', lambda s,r: 'um ' + s + ' thanks')):
                q = fn(base if kind=='typo' else q0, rng)
                if q is not None: out.append((kind, t.format(x=q) if kind=='typo' else q, l))
    return out
S = build()
def ok(pred, gold):
    if pred not in (None, e.AMB) and e.norm(pred)==e.norm(gold): return 'correct'
    if pred == e.AMB: return 'amb'
    return 'wrong' if pred is not None else 'none'
rows = []
for kind, q, g in S:
    pm, pb = e.matcher_pred(q), e.baseline_pred(q)
    rows.append((kind, g, ok(pm,g), ok(pb,g)))
rng = random.Random(5)
def cluster_boot(sel, idx, B=2000):
    by = {}
    for r in sel: by.setdefault(r[1], []).append(r[idx]=='correct')
    fs = list(by); res = []
    for _ in range(B):
        tot = n = 0
        for f in (rng.choice(fs) for _ in fs): tot += sum(by[f]); n += len(by[f])
        res.append(tot/n)
    res.sort(); return res[int(.025*B)], res[int(.975*B)]
out = {'N': len(S), 'fields': len(set(r[1] for r in rows)), 'by_kind': {}}
for kind in ['all','clean','typo','upper','noise']:
    sel = [r for r in rows if kind=='all' or r[0]==kind]
    d = {}
    for name, idx in (('matcher',2),('baseline',3)):
        a = sum(r[idx]=='correct' for r in sel)/len(sel); lo, hi = cluster_boot(sel, idx)
        d[name] = (round(100*a,1), round(100*lo,1), round(100*hi,1))
        d[name+'_amb'] = round(100*sum(r[idx]=='amb' for r in sel)/len(sel),1)
        d[name+'_none'] = round(100*sum(r[idx]=='none' for r in sel)/len(sel),1)
        d[name+'_wrong'] = round(100*sum(r[idx]=='wrong' for r in sel)/len(sel),1)
    d['n'] = len(sel); out['by_kind'][kind] = d
# per-field: fields the matcher never resolves from its own label
byf = {}
for r in rows: byf.setdefault(r[1], []).append(r[2]=='correct')
out['matcher_zero_fields'] = sorted(f for f,v in byf.items() if sum(v)==0)
out['n_zero'] = len(out['matcher_zero_fields'])
bf = {}
for r in rows: bf.setdefault(r[1], []).append(r[3]=='correct')
out['baseline_zero'] = sum(1 for v in bf.values() if sum(v)==0)
# paired bootstrap on 91-query set
pairs = []
for q, g in e.DEV + e.HELD:
    pairs.append((e.correct(e.matcher_pred(q), g), e.correct(e.baseline_pred(q), g)))
diffs = []
for _ in range(5000):
    s = [rng.choice(pairs) for _ in pairs]
    diffs.append(sum(a for a,_ in s)/len(s) - sum(b for _,b in s)/len(s))
diffs.sort(); out['paired91_diff_ci'] = [round(100*diffs[125],1), round(100*diffs[4875],1)]
def wil(k,n,z=1.96):
    p=k/n; den=1+z*z/n; c=(p+z*z/(2*n))/den; h=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/den; return round(100*(c-h),1), round(100*(c+h),1)
out['m91_ci']=wil(73,91); out['b91_ci']=wil(80,91)
# hybrid sensitivity on 91 pooled
T = e.DEV + e.HELD; conc_ok = conc_bad = esc = 0
for q,g in T:
    p = e.matcher_pred(q)
    if p not in (None, e.AMB):
        conc_ok += e.correct(p,g); conc_bad += (not e.correct(p,g))
    else: esc += 1
out['hybrid'] = {'confident_correct': conc_ok, 'confident_wrong': conc_bad, 'escalated': esc,
   'ceiling': round(100*(conc_ok+esc)/len(T),1),
   'by_p': {str(p): round(100*(conc_ok+p*esc)/len(T),1) for p in (0.5,0.7,0.8,0.9,1.0)}}
# escalated queries that matcher already got right (None/AMB correct)
out['esc_matcher_right'] = sum(1 for q,g in T if e.matcher_pred(q) in (None,e.AMB) and e.correct(e.matcher_pred(q), g))
json.dump(out, open('nlu5.json','w'), indent=1, default=list)
print(json.dumps(out, indent=1, default=list)[:3500])
json.dump([(q,g) for q,g in e.DEV+e.HELD], open('nlu_queries91.json','w'), indent=0)
json.dump([(k,q,g) for k,q,g in S], open('nlu_label_derived.json','w'), indent=0)
