# Research artifacts

Scripts and data used to produce the results in the accompanying paper
("Conversational Access to Asynchronous, Rate-Limited Enterprise APIs: An Experience Report
on Decoupled Execution and Deterministic Query Understanding").

- `sim_eval4.py`, `sim_sens.py` - queueing simulation of waiting strategies and the sensitivity scenarios (parameters are assumed, not measured).
- `nlu_eval.py`, `nlu_eval2.py`, `nlu_eval3.py` - field schema, fuzzy baseline and the 91-query evaluation (imported by the scripts below; they use `backend/core/matcher.py`).
- `nlu_eval5.py`, `nlu_riskcov.py` - deterministic matcher vs fuzzy baseline evaluation and risk-coverage analysis.
- `nlu_llm_eval.py` - optional harness for measuring an LLM fallback (requires your own `ANTHROPIC_API_KEY`; not run for the paper).
- `*.json` - query sets and result files. All queries are synthetic or assistant-written; no real records.

Run each script with `python3 <script>`; see the header comments in each file.

## Running
Python 3.10+, no third-party packages. From this folder: `python3 sim_eval4.py`, `python3 nlu_eval5.py`, `python3 nlu_riskcov.py`. The NLU scripts import `../backend/core/matcher.py`, so keep the folder layout of the repository.
