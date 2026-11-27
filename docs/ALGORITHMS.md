# Algorithms and design notes

This page summarizes the three mechanisms in the reference implementation. The accompanying paper
gives the full evaluation; the numbers below come from the scripts in [`research/`](../research/).
Simulation parameters are assumed, not measured on a production system.

## 1. Decoupled background-job execution (`backend/main.py`)

Problem: the backend answers some questions only through asynchronous jobs (submit, poll, resolve) and
limits submissions to a handful per hour, while a chat user expects an immediate reply.

Approach:
1. The chat layer acknowledges the question immediately and returns control to the user.
2. A background worker submits the job, polls it, and inserts the answer into the conversation when ready.
3. Submissions are spaced (minimum gap between submits) and failures are retried a bounded number of times
   with a cooldown. A waiting-time hint from the backend (for example Retry-After) is used when available.

Whether a given platform returns such a hint was not tested, so the simulation also covers the no-hint case.

## 2. Waiting strategies compared in simulation (`research/sim_eval4.py`, `sim_sens.py`)

Strategies: legacy synchronous, no spacing, hint-driven retry (exact / rounded), no-hint exponential backoff,
and a spaced-submission policy. Backends modelled: fixed-spacing, sliding-window and burst token-bucket quotas.

Reported in the paper (3 users, fixed-spacing backend, assumed parameters): tuned spaced policy and
hint-driven retry answer about 97-98% of queries within the patience window, tuned no-hint backoff about 93%,
and uncoordinated retry about 59%. All strategies stay below a closed-form capacity bound that the best ones
approach as load grows.

## 3. Deterministic query understanding (`backend/core/matcher.py`)

A word-tokenized, typo-tolerant matcher resolves a question to a record field, and asks a clarifying question
when two or more fields match equally well. Design intent: never silently return the wrong field.

Evaluation (`research/nlu_eval5.py`, `nlu_riskcov.py`): on 984 label-derived queries the matcher returned no
wrong field but declined about half; on 91 assistant-written queries it was not more accurate than a fuzzy
baseline. This is a safety-for-coverage trade-off, not an accuracy win.

An optional LLM fallback (question text and field list only, never records) is described in the paper as an
extension point and analysed, not measured; `research/nlu_llm_eval.py` is a harness for measuring it. No LLM is
integrated in this code.

## Other documents in this folder
Functional specification, process flow, solution design and roadmap (`.docx`).
