"""
voice/listen.py
----------------
Push-to-talk voice loop for the ERP assistant, running on your computer.

    press Enter  ->  speak your question  ->  it stops when you go quiet
    -> transcribed LOCALLY (faster-whisper, nothing leaves your machine)
    -> sent to your running Enterprise Data Access Assistant app via voice.client
    -> the answer is printed and spoken aloud (macOS `say`)

NOT included yet: spoken passphrase and speaker verification. Until those
exist, anyone at this computer can ask questions, so only run it on data you
are comfortable exposing to whoever is in the room.

Setup (once, inside the project's venv):
    pip install -r voice/requirements.txt

Run (with the Enterprise Data Access Assistant app already running):
    python -m voice.listen

macOS will ask Terminal for microphone permission the first time. Allow it.
"""
import argparse
import os
import queue
import re
import subprocess
import sys
import time

from voice.client import VoiceClient
from voice.formatter import to_speech

SAMPLE_RATE = 16000
BLOCK_SECONDS = 0.1
SILENCE_SECONDS_TO_STOP = 1.3   # quiet this long after speaking = done
MAX_RECORD_SECONDS = 15
MIN_SPEECH_SECONDS = 0.3
NOISE_CALIBRATION_SECONDS = 0.4
WHISPER_MODEL = "base.en"       # small, English-only; downloads once (~150 MB)

# ordinals first so "the third one" picks 3, not the word "one"
_WORD_NUMBERS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "one": 1, "two": 2, "three": 3, "four": 4}


def pick_option(utterance: str, options: list):
    """If the last answer asked 'which one?', map what the user said
    ('option 2', 'two', 'the second one', '2') to that option's text.
    Returns the option text, or None if it doesn't look like a pick."""
    if not options:
        return None
    t = utterance.lower().strip().rstrip(".!?")
    m = re.search(r"\b(?:option\s*)?(\d)\b", t)
    n = int(m.group(1)) if m else None
    if n is None:
        for word, val in _WORD_NUMBERS.items():
            if re.search(rf"\b{word}\b", t):
                n = val
                break
    if n is not None and 1 <= n <= len(options):
        return options[n - 1]
    return None


# "C W 4 8 2 1 3", "CW 48213", "cw-48213" -> "CW48213".
# Only the ID prefixes the ERP app recognises (CW, WS, SR, AW, PO), so
# ordinary words like "at 1 2 3 4" are never glued together.
_SPOKEN_ID_RE = re.compile(
    r"\b(C[\s.]?W|W[\s.]?S|S[\s.]?R|A[\s.]?W|P[\s.]?O)[\s.\-]?(\d(?:[\s.\-]?\d){3,})(?!\d)",
    re.IGNORECASE,
)


def normalize_spoken_ids(text: str) -> str:
    """Speech-to-text splits IDs unpredictably. Rejoin prefix + 4 or more
    digits into the compact form the ERP app expects."""
    def _join(m):
        return re.sub(r"[\s.]", "", m.group(1)).upper() + re.sub(r"\D", "", m.group(2))
    return _SPOKEN_ID_RE.sub(_join, text)


def speak(text: str, enabled: bool = True):
    """Read text aloud with the macOS built-in voice."""
    if not enabled or not text:
        return
    try:
        subprocess.run(["say", text], check=False)
    except FileNotFoundError:
        print("(text-to-speech needs macOS 'say'; showing text only)", file=sys.stderr)


def record_utterance():
    """Record from the default microphone until you stop talking.
    Returns a float32 numpy array at 16 kHz, or None if nothing was heard."""
    import numpy as np
    import sounddevice as sd

    blocks: "queue.Queue" = queue.Queue()

    def callback(indata, frames, time_info, status):
        blocks.put(indata.copy()[:, 0])

    block_size = int(SAMPLE_RATE * BLOCK_SECONDS)
    chunks, speech_started, silent_blocks = [], False, 0
    noise_levels = []
    threshold = None
    deadline = time.time() + MAX_RECORD_SECONDS + NOISE_CALIBRATION_SECONDS
    silence_blocks_needed = int(SILENCE_SECONDS_TO_STOP / BLOCK_SECONDS)

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                        blocksize=block_size, callback=callback):
        while time.time() < deadline:
            try:
                block = blocks.get(timeout=1)
            except queue.Empty:
                break
            level = float(np.sqrt(np.mean(block ** 2)))
            if threshold is None:
                noise_levels.append(level)
                if len(noise_levels) * BLOCK_SECONDS >= NOISE_CALIBRATION_SECONDS:
                    # speech must be clearly louder than the room's background
                    # capped so speech during calibration isn't mistaken for room noise
                    threshold = min(0.06, max(0.01, 3.0 * float(np.mean(noise_levels))))
                continue
            if level > threshold:
                speech_started = True
                silent_blocks = 0
                chunks.append(block)
            elif speech_started:
                chunks.append(block)
                silent_blocks += 1
                if silent_blocks >= silence_blocks_needed:
                    break

    if not speech_started:
        return None
    audio = np.concatenate(chunks)
    if len(audio) / SAMPLE_RATE < MIN_SPEECH_SECONDS:
        return None
    return audio


_model = None


def transcribe(audio) -> str:
    """Local speech-to-text. The model downloads on first use only."""
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        print("(loading speech model, first time can take a minute...)", file=sys.stderr)
        _model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
    segments, _ = _model.transcribe(audio, language="en", beam_size=1, vad_filter=True)
    return " ".join(s.text.strip() for s in segments).strip()


def main():
    parser = argparse.ArgumentParser(description="Push-to-talk voice loop for the ERP assistant.")
    parser.add_argument("--url", default=os.environ.get("EDAA_URL", "http://localhost:8000"))
    parser.add_argument("--no-speak", action="store_true", help="Print answers only; don't read them aloud")
    args = parser.parse_args()

    client = VoiceClient(args.url)
    client.login_if_configured()
    last_options = []

    print("ERP voice assistant. Press Enter, then speak. Type 'q' + Enter to quit.")
    print("Example: \"What is the status of C W 4 8 2 1 3?\"")
    while True:
        try:
            cmd = input("\n[Enter to talk] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if cmd in ("q", "quit", "exit"):
            break

        print("Listening...")
        audio = record_utterance()
        if audio is None:
            print("I didn't hear anything. Try again, a little closer to the mic.")
            continue

        heard = transcribe(audio)
        if not heard:
            print("I couldn't make out any words. Try again.")
            continue
        print(f"You said: {heard}")

        question = pick_option(heard, last_options) or normalize_spoken_ids(heard)
        if question != heard:
            print(f"(choosing: {question})")

        result = client.ask_raw(question)
        last_options = result.get("options", []) if result.get("type") == "disambiguation" else []
        reply = to_speech(result)
        print(f"Answer: {reply}")
        speak(reply, enabled=not args.no_speak)


if __name__ == "__main__":
    main()
