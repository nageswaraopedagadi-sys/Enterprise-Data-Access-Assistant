"""Measured LLM comparison for the NLU layer (run this yourself; needs an API key).

  pip install anthropic
  export ANTHROPIC_API_KEY=sk-ant-...
  python3 nlu_llm_eval.py --dry            # print one prompt and the cost estimate, no calls
  python3 nlu_llm_eval.py                  # 91 queries x LLM-only, plus hybrid on escalated ones
  python3 nlu_llm_eval.py --derived 150    # also a random 150-query sample of the label-derived set

Reads nlu_inputs.json (queries, gold labels, matcher and fuzzy-baseline predictions).
Writes nlu_llm_results.json. Same scorer as the paper: a prediction is correct if the
field matches the gold label after normalisation, if a gold-ambiguous query is flagged
ambiguous, or if a gold out-of-vocabulary query returns NONE."""
import argparse, json, os, random, re, sys, time
MODEL = "claude-haiku-4-5-20251001"            # same model id as the companion app
IN_RATE, OUT_RATE = 1.0, 5.0                  # USD per million tokens (published rate; verify)
PROMPT = """You map a user's question about ONE enterprise contract record to a field of that record.
Fields: {fields}
Rules: answer with JSON only. If exactly one field fits, {{"field": "<exact field name>"}}.
If the question fits two or more fields equally (e.g. it names only part of a field name), {{"field": "AMBIGUOUS"}}.
If no field fits, {{"field": "NONE"}}.
Question: {q}"""
def norm(s):
    s = s.lower(); s = re.sub(r'\(.*?\)', '', s); s = re.sub(r'^is this an? ', '', s)
    s = re.sub(r'[^a-z0-9 ]', '', s); s = re.sub(r'\b(allow|of)\b', '', s); s = re.sub(r's\b', '', s)
    return re.sub(r'\s+', '', s)
def correct(p, g):
    if g is None: return p is None
    if g == "__AMBIGUOUS__": return p == "__AMBIGUOUS__"
    return p not in (None, "__AMBIGUOUS__") and norm(p) == norm(g)
def ask(client, labels, q):
    t0 = time.perf_counter()
    r = client.messages.create(model=MODEL, max_tokens=40, temperature=0,
        messages=[{"role": "user", "content": PROMPT.format(fields="; ".join(labels), q=q)}])
    dt = time.perf_counter() - t0
    raw = r.content[0].text.strip()
    try: f = json.loads(raw[raw.index("{"):raw.rindex("}") + 1]).get("field")
    except Exception: f = None
    p = None if f in (None, "NONE") else ("__AMBIGUOUS__" if f == "AMBIGUOUS" else f)
    return p, dt, (r.usage.input_tokens * IN_RATE + r.usage.output_tokens * OUT_RATE) / 1e6
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--dry", action="store_true"); ap.add_argument("--derived", type=int, default=0)
    a = ap.parse_args()
    D = json.load(open("nlu_inputs.json")); labels = D["labels"]
    items = [dict(x, set="91") for x in D["set91"]]
    if a.derived: items += [dict(x, set="derived") for x in random.Random(3).sample(D["label_derived"], a.derived)]
    for x in items:
        x["gold"] = None if x["gold"] in (None, "null") else x["gold"]
    if a.dry:
        print(PROMPT.format(fields="; ".join(labels), q=items[0]["q"])); n = len(items)
        print(f"\n~{n} calls, est. cost ${n * (300 * IN_RATE + 20 * OUT_RATE) / 1e6:.4f}"); return
    import anthropic
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    tot_cost = 0.0; lat = []
    for x in items:
        p, dt, c = ask(client, labels, x["q"]); x["llm"] = p; tot_cost += c; lat.append(dt)
        # hybrid: matcher answer if it returned a concrete field, else the LLM's
        m = x["matcher"]; x["hybrid"] = m if m not in (None, "__AMBIGUOUS__") else p
    out = {"model": MODEL, "cost_usd": round(tot_cost, 5), "mean_latency_s": round(sum(lat) / len(lat), 3), "sets": {}}
    for s in ("91", "derived"):
        S = [x for x in items if x["set"] == s]
        if not S: continue
        out["sets"][s] = {"n": len(S), **{k: round(100 * sum(correct(x[k], x["gold"]) for x in S) / len(S), 1)
                          for k in ("matcher", "baseline", "llm", "hybrid")},
                          "escalated": sum(x["matcher"] in (None, "__AMBIGUOUS__") for x in S)}
    json.dump({"summary": out, "items": items}, open("nlu_llm_results.json", "w"), indent=1)
    print(json.dumps(out, indent=1))
main()
