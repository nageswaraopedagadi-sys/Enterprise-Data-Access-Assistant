import io, contextlib, json, re, difflib
with contextlib.redirect_stdout(io.StringIO()):
    import nlu_eval3 as e
def score(q):
    qn = re.sub(r'[^a-z0-9 ]', '', q.lower()); best = (0, None)
    for l in e.LABELS:
        ln = re.sub(r'[^a-z0-9 ]', '', re.sub(r'\(.*?\)', '', l.lower())); toks = set(ln.split())
        sc = max(difflib.SequenceMatcher(None, qn, ln).ratio(), len(toks & set(qn.split())) / len(toks))
        if sc > best[0]: best = (sc, l)
    return best
sets = {'91': [(q, g) for q, g in e.DEV + e.HELD], '984': [(q, g) for k, q, g in json.load(open('nlu_label_derived.json'))]}
out = {}
for nm, T in sets.items():
    sc = [(score(q), g, q) for q, g in T]
    # matcher: answers = concrete field
    mp = [e.matcher_pred(q) for q, g in T]
    ans = [(p, g) for p, (q, g) in zip(mp, T) if p not in (None, e.AMB)]
    wrong = sum(not e.correct(p, g) for p, g in ans)
    out[nm] = {'n': len(T), 'matcher': {'coverage': round(100 * len(ans) / len(T), 1), 'wrong_of_answered': wrong, 'answered': len(ans)}, 'fuzzy': []}
    for t in (0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95, 1.0):
        a = [(s[1], g) for s, g, q in sc if s[0] >= t]
        w = sum(not e.correct(l, g) for l, g in a)
        out[nm]['fuzzy'].append({'thr': t, 'coverage': round(100 * len(a) / len(T), 1), 'wrong': w, 'answered': len(a)})
json.dump(out, open('riskcov.json', 'w'), indent=1)
print(json.dumps(out, indent=1))
