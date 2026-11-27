"""
backend/core/voice_stt.py
--------------------------
Local speech-to-text for the web app's microphone button.

Audio recorded in the browser is POSTed to /api/voice/transcribe, decoded
and transcribed HERE, on the same machine that runs the Enterprise Data Access Assistant server,
with faster-whisper. No audio is sent to any outside service. (The model
files themselves are downloaded once from Hugging Face on first use.)

Why a server-side model instead of the browser's built-in speech API:
Chrome's built-in recognition sends audio to Google's servers, which is a
poor fit for a procurement application with client data.

Accuracy note: long ID numbers are the hardest thing for speech-to-text.
Two mitigations live here: an initial prompt that shows the model what
ERP IDs look like, and normalize_spoken_ids() to glue spelled-out IDs
back together. The browser ALSO reads the ID back and waits a few seconds
before sending, because no model is perfect on digit strings.
"""
import io
import logging
import os
import threading
import wave

logger = logging.getLogger("edaa")

MODEL_NAME = os.environ.get("EDAA_VOICE_MODEL", "small.en")
MAX_AUDIO_BYTES = 8 * 1024 * 1024

# Shows the model the vocabulary and ID shapes it should expect.
INITIAL_PROMPT = (
    "ERP procurement questions. Contract workspace CW48213. Sourcing project WS5780609956. "
    "Requisition AW824148. Sourcing request SR1234567. Purchase order PO1234567. "
    "Status, owner, supplier, expiration date, line items, approver."
)

_model = None
_state = {"loading": False, "error": None}
_lock = threading.Lock()


def _normalize(text: str) -> str:
    """Rejoin spelled-out IDs ("C W 4 8 2 1 3" -> "CW48213"). Reuses the
    tested helper from the voice/ package; falls back to the raw text if
    that package isn't importable."""
    try:
        from voice.listen import normalize_spoken_ids
        return normalize_spoken_ids(text)
    except Exception:
        return text


def is_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:
        return False


def status() -> dict:
    return {
        "available": is_available(),
        "ready": _model is not None,
        "loading": _state["loading"],
        "error": _state["error"],
        "model": MODEL_NAME,
    }


def _load_model():
    global _model
    with _lock:
        if _model is not None:
            return _model
        _state["loading"], _state["error"] = True, None
        try:
            from faster_whisper import WhisperModel
            logger.info(f"[voice] Loading speech model {MODEL_NAME!r} (first run downloads it)...")
            _model = WhisperModel(MODEL_NAME, device="cpu", compute_type="int8")
            logger.info("[voice] Speech model ready.")
        except Exception as e:
            _state["error"] = str(e)
            logger.exception("[voice] Could not load speech model")
            raise
        finally:
            _state["loading"] = False
        return _model


def warm_up():
    """Start loading the model in the background so the first spoken
    question isn't slow. Safe to call repeatedly."""
    if _model is not None or _state["loading"] or not is_available():
        return
    threading.Thread(target=lambda: _safe(_load_model), daemon=True).start()


def _safe(fn):
    try:
        fn()
    except Exception:
        pass


TARGET_RATE = 16000


def _is_wav(data: bytes) -> bool:
    return data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def _decode_wav(data: bytes):
    """Plain 16-bit PCM WAV -> mono float32 at 16 kHz, using only the standard
    library and numpy. This is the path the web page uses: the browser converts
    its recording to WAV first, so no audio-decoding library is involved and a
    PyAV/faster-whisper version mismatch can't break voice."""
    import numpy as np
    with wave.open(io.BytesIO(data), "rb") as w:
        channels, width, rate, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        if width != 2:
            raise ValueError(f"Unsupported WAV sample width ({width * 8}-bit); expected 16-bit.")
        raw = w.readframes(frames)
    audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    if rate != TARGET_RATE and len(audio):
        n_out = int(round(len(audio) * TARGET_RATE / rate))
        audio = np.interp(np.linspace(0, len(audio) - 1, n_out), np.arange(len(audio)), audio).astype(np.float32)
    return audio


def _decode_with_av(data: bytes):
    """Fallback for non-WAV uploads (e.g. webm/opus or mp4). Written against the
    minimal, long-stable parts of PyAV on purpose: faster-whisper's own decoder
    passes an `open(..., metadata_errors=...)` argument that newer PyAV releases
    reject ("open() got an unexpected keyword argument 'metadata_errors'")."""
    import av
    import numpy as np
    container = av.open(io.BytesIO(data), mode="r")
    try:
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="s16", layout="mono", rate=TARGET_RATE)
        parts = []

        def _collect(frames):
            if frames is None:
                return
            if not isinstance(frames, (list, tuple)):
                frames = [frames]
            for fr in frames:
                parts.append(fr.to_ndarray().reshape(-1))

        for frame in container.decode(stream):
            _collect(resampler.resample(frame))
        _collect(resampler.resample(None))   # flush
    finally:
        container.close()
    if not parts:
        raise ValueError("No audio found in the recording.")
    return np.concatenate(parts).astype(np.float32) / 32768.0


def decode_audio(data: bytes):
    return _decode_wav(data) if _is_wav(data) else _decode_with_av(data)


def transcribe_bytes(audio_bytes: bytes) -> dict:
    """Returns {"status": "ok", "text": ..., "raw": ...} or
    {"status": "error", "message": ...}."""
    if not is_available():
        return {"status": "error",
                "message": "Speech-to-text isn't installed. In the project folder run: "
                           "pip install -r voice/requirements.txt  -- then restart the server."}
    if not audio_bytes:
        return {"status": "error", "message": "No audio was received."}
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        return {"status": "error", "message": "That recording is too long. Try a shorter question."}
    try:
        audio = decode_audio(audio_bytes)
    except Exception as e:
        logger.exception("[voice] Could not decode the uploaded audio")
        return {"status": "error", "message": f"Couldn't read that audio: {e}"}
    if len(audio) < TARGET_RATE * 0.3:
        return {"status": "error", "message": "That was too short to hear. Try again."}
    try:
        model = _load_model()
        with _lock:   # one transcription at a time on the shared model
            segments, _info = model.transcribe(
                audio, language="en", beam_size=5,
                initial_prompt=INITIAL_PROMPT, vad_filter=True, condition_on_previous_text=False,
            )
            raw = " ".join(s.text.strip() for s in segments).strip()
    except Exception as e:
        logger.exception("[voice] Transcription failed")
        return {"status": "error", "message": f"Couldn't transcribe that audio: {e}"}
    return {"status": "ok", "raw": raw, "text": _normalize(raw)}
