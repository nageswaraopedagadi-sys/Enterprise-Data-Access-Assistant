"""Simulation v3: event-driven; three backend quota semantics; Retry-After baseline;
margin ablation; abandonment and p95 reported. All parameters are ASSUMPTIONS."""
import heapq, random, statistics as st, math, json, collections

P = dict(RATE=8, WIN=3600.0, MIN_INT=450.0, BURST=4, NMAX=3, C=600.0, TAU=900.0,
         LEGACY_TO=150.0, NH_B=60.0, NH_CAP=600.0, NH_F=2.0, PATIENCE=1800.0, P_EXT=0.10, LAM_H=2.0, DUR=4 * 3600.0)


def exec_time(r):
    return r.triangular(150, 540, 330)


def arrivals(r, U):
    a = []
    for _ in range(U):
        t = 0.0
        while True:
            t += r.expovariate(P['LAM_H'] / 3600.0)
            if t > P['DUR']:
                break
            a.append(t)
    return sorted(a)


class Backend:
    """kind: fixed (>=450 s since last), sliding (<=8 per trailing hour), burst (token bucket, cap BURST)."""

    def __init__(s, r, kind, p_ext):
        s.r, s.kind, s.p_ext = r, kind, p_ext
        s.last = -1e9
        s.acc = collections.deque()
        s.tok, s.tt = float(P['BURST']), 0.0

    def try_submit(s, t):
        """returns (accepted, retry_after_seconds)"""
        if s.kind == 'fixed':
            ok = t - s.last >= P['MIN_INT']
            ra = max(0.0, s.last + P['MIN_INT'] - t)
        elif s.kind == 'sliding':
            while s.acc and s.acc[0] <= t - P['WIN']:
                s.acc.popleft()
            ok = len(s.acc) < P['RATE']
            ra = 0.0 if ok else s.acc[0] + P['WIN'] - t
        else:
            s.tok = min(P['BURST'], s.tok + (t - s.tt) / P['MIN_INT'])
            s.tt = t
            ok = s.tok >= 1.0
            ra = 0.0 if ok else (1.0 - s.tok) * P['MIN_INT']
        if ok and s.r.random() < s.p_ext:
            return False, P['MIN_INT']          # external consumer took the slot
        if ok:
            if s.kind == 'fixed':
                s.last = t
            elif s.kind == 'sliding':
                s.acc.append(t)
            else:
                s.tok -= 1.0
        return ok, ra


def finish(res, a, t_sub, r, limit):
    e = exec_time(r)
    if e > limit:
        res.append(('timeout', None, None))
    else:
        res.append(('ok', t_sub + e - a, t_sub - a))


def heap_strategy(r, arr, bk, mode):
    """Independent clients (no coordination). mode: legacy | nosp | retryafter."""
    res = []
    ev = [(a, i, 0) for i, a in enumerate(arr)]
    heapq.heapify(ev)
    out = {}
    while ev:
        t, i, n = heapq.heappop(ev)
        a = arr[i]
        ok, ra = bk.try_submit(t)
        if ok:
            e = exec_time(r)
            if mode == 'legacy':
                out[i] = ('ok', t + e - a, t - a) if t + e - a <= P['LEGACY_TO'] else ('timeout', None, None)
            else:
                out[i] = ('ok', t + e - a, t - a) if e <= P['TAU'] else ('timeout', None, None)
            continue
        if mode in ('legacy', 'nosp'):
            if n + 1 >= 20:
                out[i] = ('quota', None, None)
            else:
                heapq.heappush(ev, (t + 1.0, i, n + 1))
        else:  # waiting strategies: exact hint, minute-rounded hint, or no hint
            if mode == 'retryafter':
                w = max(ra, 1.0)
            elif mode == 'ra_round':
                w = max(60.0, math.ceil(ra / 60.0) * 60.0)
            else:  # ra_none: independent exponential backoff, no server hint
                w = min(P['NH_CAP'], P['NH_B'] * P['NH_F'] ** n)
            tn = t + w
            if tn - a > P['PATIENCE']:
                out[i] = ('abandoned', None, None)
            else:
                heapq.heappush(ev, (tn, i, n + 1))
    return [out[i] for i in range(len(arr))]


def scheduled(r, arr, bk, mode, m):
    """Single FIFO worker with head-of-line retry; tau applies to execution only."""
    sp = P['MIN_INT'] * (1 + m)
    res, nxt, rej = [], 0.0, []
    clock = 0.0
    for a in arr:
        t = max(a, nxt, clock)
        tries, ok = 0, False
        while True:
            if t - a > P['PATIENCE']:
                break
            ok, _ = bk.try_submit(t)
            rej.append(0 if ok else 1)
            if ok:
                break
            tries += 1
            if tries > P['NMAX']:
                break
            if mode == 'fixed':
                t += P['C']
            elif mode == 'backoff':
                t += min(P['C'], 60 * 2 ** tries)
            else:
                w = rej[-5:]
                t += sp * (1 + 2 * sum(w) / len(w))
        clock = t
        if not ok:
            res.append(('abandoned' if t - a > P['PATIENCE'] else 'retries', None, None))
            continue
        nxt = t + sp
        finish(res, a, t, r, P['TAU'])
    return res


def strat(name, r, arr, kind, p_ext, m=0.15):
    bk = Backend(r, kind, p_ext)
    if name in ('legacy', 'nosp', 'retryafter', 'ra_round', 'ra_none'):
        return heap_strategy(r, arr, bk, name)
    return scheduled(r, arr, bk, name, m)


def mean_ci(x):
    x = [v for v in x if v == v]
    if not x:
        return (float('nan'), 0.0)
    m = st.mean(x)
    h = 1.96 * st.stdev(x) / math.sqrt(len(x)) if len(x) > 1 else 0.0
    return (m, h)


def run(U, name, kind='fixed', p_ext=None, m=0.15, reps=300, seed=7):
    p_ext = P['P_EXT'] if p_ext is None else p_ext
    S, A, T, Q, P95, TH, TO = [], [], [], [], [], [], []
    for k in range(reps):
        r = random.Random(seed * 1000003 + k)
        arr = arrivals(r, U)
        if not arr:
            continue
        res = strat(name, r, arr, kind, p_ext, m)
        ok = [x for x in res if x[0] == 'ok']
        S.append(len(ok) / len(res))
        A.append(sum(1 for x in res if x[0] in ('abandoned', 'retries', 'quota')) / len(res))
        TO.append(sum(1 for x in res if x[0] == 'timeout') / len(res))
        TH.append(len(ok) / (P['DUR'] / 3600.0))
        if ok:
            T.append(st.mean(x[1] for x in ok) / 60)
            Q.append(st.mean(x[2] for x in ok) / 60)
        if len(ok) >= 5:
            P95.append(sorted(x[1] for x in ok)[int(.95 * len(ok))] / 60)
    return dict(tout=mean_ci(TO), ans=mean_ci(S), aband=mean_ci(A), tta=mean_ci(T), qw=mean_ci(Q), p95=mean_ci(P95), thr=mean_ci(TH))


STRATS = ['legacy', 'nosp', 'retryafter', 'ra_round', 'ra_none', 'fixed', 'backoff', 'adaptive']


def with_params(**kw):
    old = {k: P[k] for k in kw}
    P.update(kw)
    return old


def run_cfg(U, name, C, N, m, kind='fixed', seed=7, reps=300):
    old = with_params(C=C, NMAX=N)
    try:
        return run(U, name, kind=kind, m=m, seed=seed, reps=reps)
    finally:
        P.update(old)


if __name__ == '__main__':
    out = {'main': {}, 'backend': {}, 'tune': {}, 'sweep': {}}
    # tuning on seed 1, U=3 (selection set); evaluation on seed 7
    grid = []
    for C in (30, 60, 120, 300, 600):
        for N in (3, 6, 12):
            for m in (0.0, 0.15):
                r = run_cfg(3, 'fixed', C, N, m, seed=1, reps=150)
                grid.append((r['ans'][0], C, N, m))
    grid.sort(reverse=True)
    best = grid[0]
    BC, BN, BM = best[1], best[2], best[3]
    best15 = [g for g in grid if g[3] == 0.15][0]
    out['tune']['best'] = dict(C=BC, N=BN, m=BM, sel=best[0])
    out['tune']['best_m015'] = dict(C=best15[1], N=best15[2], m=0.15, sel=best15[0])
    for tag, (C, N, m) in {'orig': (600, 3, 0.15), 'best': (BC, BN, BM), 'best_m015': (best15[1], best15[2], 0.15)}.items():
        for U in (3, 20):
            out['tune'][f'{tag}|{U}'] = run_cfg(U, 'fixed', C, N, m)
    ng = []
    for B in (15, 30, 60, 120, 240):
        for CAP in (120, 300, 600):
            for F in (2.0, 3.0):
                old = with_params(NH_B=float(B), NH_CAP=float(CAP), NH_F=F)
                r = run(3, 'ra_none', seed=1, reps=150)
                P.update(old)
                ng.append((r['ans'][0], B, CAP, F))
    ng.sort(reverse=True)
    NB, NC, NF = ng[0][1], ng[0][2], ng[0][3]
    out['tune']['nh_best'] = dict(B=NB, CAP=NC, F=NF, sel=ng[0][0])
    print('NH best', ng[:3])
    def get(U, s_, kind):
        if s_ == 'nh_tuned':
            old = with_params(NH_B=float(NB), NH_CAP=float(NC), NH_F=NF)
            try:
                return run(U, 'ra_none', kind=kind)
            finally:
                P.update(old)
        if s_ == 'tuned':
            return run_cfg(U, 'fixed', BC, BN, BM, kind=kind)
        if s_ == 'tuned15':
            return run_cfg(U, 'fixed', best15[1], best15[2], 0.15, kind=kind)
        return run(U, s_, kind=kind)
    for U in (1, 3, 10):
        for s_ in STRATS + ['tuned', 'tuned15', 'nh_tuned']:
            out['main'][f'{U}|{s_}'] = get(U, s_, 'fixed')
    for kind in ('fixed', 'sliding', 'burst'):
        for U in (3, 10):
            for s_ in ('nosp', 'retryafter', 'ra_round', 'ra_none', 'nh_tuned', 'fixed', 'tuned', 'tuned15'):
                out['backend'][f'{kind}|{U}|{s_}'] = get(U, s_, kind)
    for kind in ('fixed', 'sliding', 'burst'):
        out['sweep'][kind] = {}
        for s_ in ('nosp', 'retryafter', 'nh_tuned', 'fixed', 'tuned'):
            out['sweep'][kind][s_] = {U: get(U, s_, kind)['ans'] for U in (1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20)}
    json.dump(out, open('sim4.json', 'w'))
    f = lambda d: f"ans={d['ans'][0]*100:5.1f}±{d['ans'][1]*100:3.1f} ab={d['aband'][0]*100:4.1f} to={d['tout'][0]*100:4.1f} tta={d['tta'][0]:5.1f} p95={d['p95'][0]:5.1f}"
    print('BEST', out['tune']['best'], 'BEST m=.15', out['tune']['best_m015'])
    print('grid top5', grid[:5])
    for k, d in out['main'].items():
        print('main', k, f(d))
    for k, d in out['backend'].items():
        print('bk', k, f(d))
    for k, d in out['tune'].items():
        if '|' in k: print('tune', k, f(d))
