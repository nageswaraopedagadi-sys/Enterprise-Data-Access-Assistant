"""
voice/client.py
----------------
Text test client for the Enterprise Data Access Assistant app. Sends a question to the running
app's POST /api/message, waits for slow background jobs, and prints both
the spoken-style answer and (optionally) the raw JSON.

This is the "brain" half of the voice assistant: speech-to-text will feed
text into ask(), and text-to-speech will read back what ask() returns.

READ-ONLY by design: it only ever calls /api/message and the poll endpoint.

Usage (from the project root, with the Enterprise Data Access Assistant app already running):
    python -m voice.client                      # interactive prompt
    python -m voice.client "status of CW48213"  # one-shot
    python -m voice.client --raw "CW48213 details"
    python -m voice.client --url http://localhost:8000

If the app is running with credential login enabled, set VOICE_USER and
VOICE_PASSWORD in your environment (never hard-code them).
"""
import argparse
import os
import sys
import time

import requests

from voice.formatter import to_speech

DEFAULT_URL = "http://localhost:8000"
POLL_INTERVAL_SECONDS = 3
MAX_WAIT_SECONDS = 300  # slow ERP scans can take minutes


class VoiceClient:
    def __init__(self, base_url: str = DEFAULT_URL, timeout: int = 60):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        # A Session keeps the app's cookie, so follow-up questions
        # ("who's the supplier?") stay in the same conversation.
        self.http = requests.Session()

    def login_if_configured(self):
        user = os.environ.get("VOICE_USER")
        password = os.environ.get("VOICE_PASSWORD")
        if not (user and password):
            return
        r = self.http.post(f"{self.base_url}/api/login",
                           json={"username": user, "password": password}, timeout=self.timeout)
        data = r.json()
        if data.get("status") != "ok":
            raise RuntimeError(f"Login failed: {data.get('message', 'unknown error')}")

    def ask_raw(self, text: str) -> dict:
        """Send one message and return the app's raw JSON result, waiting
        for background jobs to finish."""
        try:
            r = self.http.post(f"{self.base_url}/api/message", json={"text": text}, timeout=self.timeout)
        except requests.RequestException as e:
            return {"type": "text", "text": f"I couldn't reach the ERP app: {e}"}
        try:
            result = r.json()
        except ValueError:
            return {"type": "text", "text": f"The app returned something unexpected (HTTP {r.status_code})."}

        if result.get("type") == "pending" and result.get("job_id"):
            return self._wait_for_job(result)
        return result

    def _wait_for_job(self, pending: dict) -> dict:
        job_id = pending["job_id"]
        print(f"(working: {pending.get('text', 'waiting on ERP')})", file=sys.stderr)
        deadline = time.time() + MAX_WAIT_SECONDS
        while time.time() < deadline:
            time.sleep(POLL_INTERVAL_SECONDS)
            try:
                r = self.http.get(f"{self.base_url}/api/req_scan/poll",
                                  params={"job_id": job_id}, timeout=self.timeout)
                data = r.json()
            except (requests.RequestException, ValueError) as e:
                return {"type": "text", "text": f"I lost contact with the app while waiting: {e}"}
            status = data.get("status")
            if status == "running":
                continue
            if status == "ok":
                return data.get("result") or {"type": "text", "text": "The job finished with no result."}
            return {"type": "text", "text": data.get("message", "The background job failed.")}
        return {"type": "text", "text": "That is taking too long. Try again in a few minutes."}

    def ask(self, text: str) -> str:
        """Question in, speakable answer out. This is what the voice layer calls."""
        return to_speech(self.ask_raw(text))


def main():
    parser = argparse.ArgumentParser(description="Text test client for the ERP voice assistant.")
    parser.add_argument("question", nargs="*", help="Question to ask (omit for interactive mode)")
    parser.add_argument("--url", default=os.environ.get("EDAA_URL", DEFAULT_URL))
    parser.add_argument("--raw", action="store_true", help="Also print the raw JSON result")
    args = parser.parse_args()

    client = VoiceClient(args.url)
    client.login_if_configured()

    def run(question: str):
        result = client.ask_raw(question)
        if args.raw:
            import json
            print(json.dumps(result, indent=2, default=str))
        print("SPOKEN:", to_speech(result))

    if args.question:
        run(" ".join(args.question))
        return

    print("ERP voice test client. Type a question, or 'quit' to exit.")
    while True:
        try:
            q = input("\nYou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if q.lower() in ("quit", "exit", "q"):
            break
        if q:
            run(q)


if __name__ == "__main__":
    main()
