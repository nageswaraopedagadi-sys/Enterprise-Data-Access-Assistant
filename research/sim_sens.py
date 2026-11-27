"""One-at-a-time parameter sensitivity of the strategy comparison (fixed-spacing backend, 3 users).
Tuned settings are the ones selected in sim_eval4 (not re-tuned per scenario)."""
import json, sim_eval4 as S
T = json.load(open('sim4.json'))['tune']
b, nh = T['best'], T['nh_best']
base_exec = S.exec_time
def scen(name, **kw):
    ex = kw.pop('exec', 1.0)
    S.exec_time = (lambda r, f=ex: base_exec(r) * f)
    old = S.with_params(**kw)
    out = {}
    try:
        out['nosp'] = S.run(3, 'nosp', reps=150)['ans']
        out['retryafter'] = S.run(3, 'retryafter', reps=150)['ans']
        o2 = S.with_params(NH_B=float(nh['B']), NH_CAP=float(nh['CAP']), NH_F=nh['F'])
        out['nh_tuned'] = S.run(3, 'ra_none', reps=150)['ans']; S.P.update(o2)
        out['spaced'] = S.run_cfg(3, 'fixed', b['C'], b['N'], b['m'], reps=150)['ans']
    finally:
        S.P.update(old); S.exec_time = base_exec
    return name, out
R = [scen('Base (p_ext 10%, W 30 min, exec x1, 2 q/h)'),
     scen('No external rejections', P_EXT=0.0), scen('External rejections 25%', P_EXT=0.25),
     scen('Patience W = 15 min', PATIENCE=900.0), scen('Patience W = 60 min', PATIENCE=3600.0),
     scen('Execution time x0.5', exec=0.5), scen('Execution time x2', exec=2.0),
     scen('Arrival rate 1.5 q/h', LAM_H=1.5), scen('Arrival rate 3 q/h', LAM_H=3.0)]
json.dump(R, open('sens.json', 'w'))
for n, o in R:
    print(f"{n:48s}", *[f"{k}={v[0]*100:5.1f}+-{v[1]*100:3.1f}" for k, v in o.items()])
