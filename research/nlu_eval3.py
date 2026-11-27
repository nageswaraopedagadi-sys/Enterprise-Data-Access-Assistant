"""Unified NLU evaluation: one scorer for matcher and baseline, relabelled gold,
decision-level precision/recall, exact paired test. Matcher code is unmodified."""
import io, contextlib, re, json, math
with contextlib.redirect_stdout(io.StringIO()):
    import nlu_eval as n
    import nlu_eval2 as m2
from backend.core import matcher

AMB, NONE = '__AMBIGUOUS__', None
DEV = list(n.TESTS)
HELD = [(q, (NONE if e == '__NONE__' else e)) for q, e in m2.HELD]
# gold corrections (bare "status" matches two fields; "term" matches only one)
RELABEL = {"what's the status": AMB, 'CW48213 status': AMB, 'what is the term': 'Contract Term Type'}
DEV = [(q, RELABEL.get(q, e)) for q, e in DEV]
HELD = [(q, RELABEL.get(q, e)) for q, e in HELD]
changed = [q for q in RELABEL]


def norm(s):
    s = s.lower()
    s = re.sub(r'\(.*?\)', '', s)
    s = re.sub(r'^is this an? ', '', s)
    s = re.sub(r'[^a-z0-9 ]', '', s)
    s = re.sub(r'\b(allow|of)\b', '', s)
    s = re.sub(r's\b', '', s)          # crude plural strip
    return re.sub(r'\s+', '', s)


def matcher_pred(q):
    c = matcher.extract_candidates(q, n.RECORD)
    r = matcher.find_field(n.RECORD, c) if c else None
    if r is None:
        return NONE
    return AMB if r[0] == AMB else r[0]


LABELS = [l for l, _ in n.CW_FIELDS]


def baseline_pred(q):
    import difflib
    qn = re.sub(r'[^a-z0-9 ]', '', q.lower())
    best = (0, None)
    for l in LABELS:
        ln = re.sub(r'[^a-z0-9 ]', '', re.sub(r'\(.*?\)', '', l.lower()))
        toks = set(ln.split())
        sc = max(difflib.SequenceMatcher(None, qn, ln).ratio(), len(toks & set(qn.split())) / len(toks))
        if sc > best[0]:
            best = (sc, l)
    return best[1] if best[0] >= 0.6 else NONE


def correct(p, e):
    if e is NONE:
        return p is NONE
    if e == AMB:
        return p == AMB
    return p not in (NONE, AMB) and norm(p) == norm(e)


def run(T, pf):
    preds = [pf(q) for q, _ in T]
    return preds, [correct(p, e) for p, (_, e) in zip(preds, T)]


def binom_two_sided(b, c):
    n_ = b + c
    if n_ == 0:
        return 1.0
    k = min(b, c)
    p = sum(math.comb(n_, i) for i in range(0, k + 1)) / 2 ** n_
    return min(1.0, 2 * p)


R = {}
for name, T in (('dev', DEV), ('held', HELD), ('all', DEV + HELD)):
    pm, cm = run(T, matcher_pred)
    pb, cb = run(T, baseline_pred)
    b = sum(1 for x, y in zip(cm, cb) if x and not y)      # matcher right, baseline wrong
    c = sum(1 for x, y in zip(cm, cb) if y and not x)
    R[name] = dict(n=len(T), matcher=sum(cm), baseline=sum(cb), only_matcher=b, only_baseline=c, p=binom_two_sided(b, c))
    print(name, R[name], f"matcher {sum(cm)/len(T):.1%} baseline {sum(cb)/len(T):.1%}")
    if name == 'all':
        golds = [e for _, e in T]
        amb_g = sum(1 for e in golds if e == AMB)
        amb_p = sum(1 for p in pm if p == AMB)
        amb_tp = sum(1 for p, e in zip(pm, golds) if p == AMB and e == AMB)
        rej_g = sum(1 for e in golds if e is NONE)
        rej_p = sum(1 for p in pm if p is NONE)
        rej_tp = sum(1 for p, e in zip(pm, golds) if p is NONE and e is NONE)
        R['decisions'] = dict(amb_gold=amb_g, amb_pred=amb_p, amb_tp=amb_tp, rej_gold=rej_g, rej_pred=rej_p, rej_tp=rej_tp)
        print('disambiguate: gold', amb_g, 'flagged', amb_p, 'TP', amb_tp)
        print('reject: gold', rej_g, 'predicted', rej_p, 'TP', rej_tp)
    # per-category on dev
    if name == 'dev':
        cats = [('direct', range(0, 40)), ('typo', range(40, 50)), ('inline-ID', range(50, 53)),
                ('single-word', [53, 56]), ('ambiguous', [54, 55]), ('OOV', range(57, 61))]
        # indices: 53 'what's the status'(relabelled amb), see below
for i in (52, 53, 54, 55, 56, 57):
    print(i, DEV[i])
json.dump(R, open('nlu3.json', 'w'))
print('relabelled:', changed)

print("---- dev misses (matcher)")
pm, cm = run(DEV, matcher_pred)
for (q, e), p, c in zip(DEV, pm, cm):
    if not c: print(repr(q), '| gold', e, '| got', p)
print("---- held misses")
pm, cm = run(HELD, matcher_pred)
for (q, e), p, c in zip(HELD, pm, cm):
    if not c: print(repr(q), '| gold', e, '| got', p)
