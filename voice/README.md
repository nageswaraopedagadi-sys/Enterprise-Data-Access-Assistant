# voice/ — brain for the Enterprise Data Access Assistant voice interface

A separate layer that sits beside the Enterprise Data Access Assistant web app. It does **not** modify
`backend/` or `frontend/`. It calls the running app's existing
`POST /api/message` endpoint and turns screen-oriented results into short
sentences suitable for reading aloud.

```
voice/
  formatter.py        panel/table JSON -> speakable sentences (pure functions)
  client.py           text client: sends questions, waits for slow jobs
  listen.py           push-to-talk voice loop (mic -> local speech-to-text -> app -> spoken answer)
  requirements.txt    extra packages for listen.py
  test_listen.py      tests for ID/option handling (no microphone needed)
  test_formatter.py   19 tests using fake payloads (no backend, no network)
```

## Try it

1. Start the web app as usual (`uvicorn backend.main:app --port 8000`).
2. From the project root:

```bash
python -m voice.client                       # interactive
python -m voice.client "status of CW48213"   # one question
python -m voice.client --raw "CW48213 details"   # also show raw JSON
```

Run the tests (no app needed):

```bash
python -m unittest voice.test_formatter -v
```

If the app runs with credential login, set `VOICE_USER` and `VOICE_PASSWORD`
as environment variables. Never put credentials in code.

## Talk to it

```bash
pip install -r voice/requirements.txt     # once
python -m voice.listen                    # app must be running
```

Press Enter, speak, stop talking. Speech is transcribed locally on your
machine. No passphrase or speaker check yet.

## In the web app (mic button)

The chat page has a microphone button and a "Speak answers" switch. Click the
mic, speak, and pause; the audio is transcribed on the server machine by
`backend/core/voice_stt.py`. If the question contains an ID (CW, WS, SR, AW,
PO + digits) it is read back and held for 6 seconds, with Send now / Edit /
Cancel, so a misheard number can be caught before anything is looked up.
Answers are shown as before and also read aloud.

Files added: `backend/core/voice_stt.py`, `frontend/static/voice.js`.
Small edits: three `/api/voice/*` routes in `backend/main.py`, the mic
controls in `chat.html`, and styles at the end of `style.css`.
Originals are in `backups/2026-10-01_pre-voice/`.

The web app uses the `small.en` speech model (about 480 MB, downloaded on first
use) because it hears digits better than the terminal version's `base.en`.
Set the voice-model environment variable (the application's common prefix plus `_VOICE_MODEL`) set to `base.en` to use the smaller one.

## What is verified, and what is not

- Verified: the formatter against fake payloads shaped like the real response
  types in `backend/main.py`; the client's cookie handling, background-job
  polling and unreachable-app handling against a stand-in server.
- **Not verified:** behaviour against real backend data. Real rows may use field
  labels the formatter does not prioritise. Run `--raw` on a few real records
  and adjust `PRIORITY_LABELS` in `formatter.py` to match.
- `listen.py` microphone recording and speech-to-text have **not** been run on a real mic yet (only the text helpers are tested). Expect to tune `SILENCE_SECONDS_TO_STOP` and the noise threshold.
- `tasks_panel` and the task/document rows are only counted, because their row
  shape was not inspected in detail.

## Next

1. Tune the spoken summaries on real records.
2. Voice loop on your computer: speech-to-text -> the voice client's `ask()` ->
   text-to-speech.
3. Spoken passphrase + speaker verification, mapped to a backend user ID, with
   `access_policy.ENFORCEMENT_ENABLED` turned back on and tested.
4. Only then, hardware.
