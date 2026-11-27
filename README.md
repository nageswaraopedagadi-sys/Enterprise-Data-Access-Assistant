# Enterprise Data Access Assistant

A framework for putting a **conversational interface in front of any ERP or enterprise
system that exposes its data through APIs** -- including APIs that are asynchronous and
rate-limited, where a question may take minutes to answer.

Ask a plain-English question ("what's the status of CW48213?", "spend with Acme in 2026?"),
and the assistant works out what you mean, calls the backend in the right way and at the right
time, and returns the answer in the conversation.

> **Status:** reference implementation / starting point. It is a read-only,
> single-credential prototype. The connector code in this repository targets
> placeholder endpoints (`https://erp.example.com/...`) and a generic response shape:
> you must adapt the connectors to your own system before it will return real data.
> There is no per-user authorization beyond the example access policy.

## Architecture

```
frontend/            server-rendered pages + vanilla JS chat UI (no build step)
backend/
  main.py            orchestration: routing, sessions, sync vs background-job path
  config.py          environment-based configuration (EDAA_* variables)
  core/              auth (local / SSO), access policy, session storage,
                     deterministic natural-language matching engine (matcher.py)
  clients/example_erp/  connector layer: one module per backend capability
voice/               optional voice-interface layer (separate from the web app)
```

Key ideas:

1. **Connector layer.** The chat logic, matching engine and job handling never call a backend
   directly; they call a connector. Supporting another ERP means writing connectors for it.
2. **Decoupled execution.** Slow or rate-limited operations run as background jobs: the user gets
   an immediate acknowledgement, a worker submits and polls the job under a retry/cooldown policy,
   and the answer is inserted into the conversation when ready.
3. **Deterministic query understanding.** Questions are resolved to fields by a word-tokenized,
   typo-tolerant matching engine, with a disambiguation prompt when a question is ambiguous.
4. **LLM extension point (not implemented).** The architecture leaves room for an optional LLM
   adapter for open-ended phrasing. No LLM is integrated in this code.

## Try it in 30 seconds (demo mode, fake data, no ERP needed)

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
EDAA_DEMO_MODE=1 uvicorn backend.main:app --port 8000
```

Open http://localhost:8000 and ask, for example: `CW10001`, `what is the status of CW10002`, `who is the owner of CW10003`, `CWs created by Jane Doe in June 2026`, `contracts about logistics`. Only contract lookups are mocked; the other modules need a real connector.

## Running it

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # fill in YOUR system's credentials
uvicorn backend.main:app --reload --port 8000
```

Then open http://localhost:8000. Never commit your `.env` file.

## Making it work with your system

- Set the endpoint URLs and credentials for your system (see `backend/config.py` and `.env.example`).
- Adapt `backend/clients/example_erp/*` to your API's request and response shapes; start from `mock_connector.py` and see [`docs/CONNECTOR_GUIDE.md`](docs/CONNECTOR_GUIDE.md).
- Replace the example field lists in `backend/main.py` with your own record fields.
- Replace the example group names in `backend/core/access_policy.py` and decide whether to enable
  enforcement.

## Limitations

- Conversation state is in memory and is lost on restart.
- One shared credential per connector; no per-user authorization or audit logging.
- Retry and timeout constants are hand-tuned for one platform and should be recalibrated for yours.
- Not a production system.


## Documentation and research

- [`docs/ALGORITHMS.md`](docs/ALGORITHMS.md) - the matching, job-execution and waiting-strategy algorithms.
- [`docs/CONNECTOR_GUIDE.md`](docs/CONNECTOR_GUIDE.md) - how to support another ERP.
- [`docs/`](docs/) - functional specification, process flow, solution design and roadmap.
- [`research/`](research/) - simulation and evaluation scripts and query sets behind the accompanying paper.

## Provenance

This is a sanitized public release of a prototype first developed privately in 2026. Earlier development
history is kept in a private repository; the history here starts at the public release. No client data,
credentials or vendor-specific endpoints are included.

## License and citation

MIT License (see [`LICENSE`](LICENSE)). To cite, see [`CITATION.cff`](CITATION.cff).
