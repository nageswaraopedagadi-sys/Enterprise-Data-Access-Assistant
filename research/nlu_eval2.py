"""Held-out set (written after the matcher was frozen; matcher not modified) + fuzzy baseline."""
import difflib, re
import nlu_eval as n
from backend.core import matcher
HELD = [
 ("tell me the contract's status","Contract Status"),("owner of this contract?","Owner"),
 ("how much is the contract amount","Contract Amount"),("when is the effective date","Effective Date"),
 ("what is the expiration date of the contract","Expiration Date"),("show gl account","GL Account"),
 ("which cost center is used","Cost Center"),("give me the spend type","Spend Type"),
 ("who approves finance","Finance Approver"),("agreement type please","Agreement Type"),
 ("date of the agreement","Agreement Date"),("how is it paid, mode of payment","Mode of Payment"),
 ("material group?","Material Group"),("what is the contract group","Contract Group"),
 ("vendor contact","Vendor contact details"),("what is the base language","Base Language"),
 ("is it prepaid engagement","Is this a Prepaid Engagement?"),("notice period","Notice Period(in days)"),
 ("email notification","Email Notification"),("what version is it","Version"),
 ("combined spend","Combined Spend"),("what's the contract clasification","Contract Classification"),
 ("what's the expiraton date","Expiration Date"),("whats the vender contact","Vendor contact details"),
 ("what's the budjet confirmation","Budget Confirmation"),
 ("what is the term","__AMBIGUOUS__"),("what's the group","__AMBIGUOUS__"),
 ("who is the CEO","__NONE__"),("what is the delivery date","__NONE__"),("what's the tax rate","__NONE__"),
]
def norm(s): return re.sub(r'[^a-z0-9 ]','',s.lower().replace('_',' '))
LABELS=[l for l,_ in n.CW_FIELDS]
def baseline(q):
    qn=norm(q); best=(0,None)
    for l in LABELS:
        ln=norm(l); r=difflib.SequenceMatcher(None,qn,ln).ratio()
        toks=set(ln.split()); ov=len(toks&set(qn.split()))/len(toks)
        s=max(r, ov)
        if s>best[0]: best=(s,l)
    return best[1] if best[0]>=0.6 else None
def matcher_pred(q):
    c=matcher.extract_candidates(q,n.RECORD); r=matcher.find_field(n.RECORD,c) if c else None
    if r is None: return None
    return '__AMBIGUOUS__' if r[0]=='__AMBIGUOUS__' else r[0]
def same(a,b):
    if a==b: return True
    if a in(None,'__AMBIGUOUS__') or b in(None,'__AMBIGUOUS__'): return False
    return norm(a).replace(' ','')[:8]==norm(b).replace(' ','')[:8] or norm(a)==norm(b)
def score(tests,pred):
    c=0;bad=[]
    for q,e in tests:
        e2=None if e=='__NONE__' or e is None else e
        p=pred(q)
        if (e2 is None and p is None) or (e2=='__AMBIGUOUS__' and p=='__AMBIGUOUS__') or (e2 not in(None,'__AMBIGUOUS__') and p is not None and same(p,e2)): c+=1
        else: bad.append((q,e,p))
    return c,len(tests),bad
for name,T in (("dev (61)",n.TESTS),("held-out (30)",HELD)):
    for pn,pf in (("matcher",matcher_pred),("fuzzy baseline",baseline)):
        c,N,bad=score(T,pf); print(f"{name:14s} {pn:15s} {c}/{N} = {c/N:.1%}")
c,N,bad=score(HELD,matcher_pred)
for b in bad: print("  HELD MISS",b)
