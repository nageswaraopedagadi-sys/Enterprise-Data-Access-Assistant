// voice.js -- microphone + spoken answers for the Enterprise Data Access Assistant chat page.
//
// Loaded AFTER app.js. It does not edit app.js; it adds the mic button's
// behaviour and wraps two existing global functions:
//   - submitText(text)   to know whether a question came from the mic
//   - renderResult(res)  to read the answer aloud when it did
//
// Flow:  click mic -> speak -> (auto-stops when you go quiet)
//        -> audio POSTed to /api/voice/transcribe (transcribed locally on the server)
//        -> if the question contains an ID, it is read back and held for a few
//           seconds so a misheard number can be cancelled or edited
//        -> sent through the normal chat path -> answer shown AND spoken
//
// Nothing here talks to any outside service. Spoken answers use the browser's
// own text-to-speech.
(function () {
  'use strict';

  const ID_RE = /\b(CW|WS|SR|AW|PO)\s?-?\d{4,}\b/i;
  const ID_SPELL_RE = /\b(CW|WS|SR|AW|PO)(\d{4,})\b/gi;
  const CONFIRM_SECONDS = 6;        // time to cancel/edit a question that contains an ID
  const SILENCE_MS = 1500;          // quiet this long after speaking = done
  const MAX_RECORD_MS = 15000;
  const CALIBRATE_MS = 400;         // measure room noise before listening for speech
  const PENDING_REPLY_TTL_MS = 6 * 60 * 1000;
  const SPEAK_PREF_KEY = 'ERP_speak_answers';

  const micBtn = document.getElementById('mic-btn');
  const statusEl = document.getElementById('voice-status');
  const speakToggle = document.getElementById('speak-toggle');
  if (!micBtn || !statusEl) return;   // page without the voice controls

  let state = 'idle';               // idle | recording | transcribing | confirming
  let recorder = null, stream = null, audioCtx = null, levelTimer = null, maxTimer = null;
  let chunks = [];
  let confirmTimer = null;
  let awaitingVoiceReply = false, awaitingSince = 0, sendingFromVoice = false;

  // ---------- small helpers ----------

  function setStatus(message, opts) {
    opts = opts || {};
    statusEl.textContent = '';
    if (!message && !(opts.buttons && opts.buttons.length)) {
      statusEl.style.display = 'none';
      return;
    }
    statusEl.style.display = 'flex';
    statusEl.className = 'voice-status' + (opts.kind ? ' ' + opts.kind : '');
    const text = document.createElement('span');
    text.className = 'voice-status-text';
    text.textContent = message;
    statusEl.appendChild(text);
    (opts.buttons || []).forEach((b) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = b.label;
      btn.onclick = b.onClick;
      statusEl.appendChild(btn);
    });
  }

  function setState(next) {
    state = next;
    micBtn.classList.toggle('recording', next === 'recording');
    micBtn.disabled = next === 'transcribing';
  }

  function speakEnabled() {
    return !speakToggle || speakToggle.checked;
  }

  function spellIds(text) {
    // "CW48213" -> "C W 4 8 2 1 3" so the voice reads it digit by digit
    return text.replace(ID_SPELL_RE, (m, prefix, digits) =>
      prefix.split('').join(' ') + ' ' + digits.split('').join(' '));
  }

  function speak(text) {
    if (!text || !('speechSynthesis' in window)) return;
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(text);
    utter.lang = 'en-US';
    const voices = window.speechSynthesis.getVoices();
    const preferred = voices.find((v) => v.lang === 'en-US' && v.localService) ||
                      voices.find((v) => (v.lang || '').startsWith('en'));
    if (preferred) utter.voice = preferred;
    window.speechSynthesis.speak(utter);
  }

  function stopSpeaking() {
    if ('speechSynthesis' in window) window.speechSynthesis.cancel();
  }

  // ---------- recording ----------

  function pickMimeType() {
    const options = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4'];
    if (!window.MediaRecorder) return '';
    return options.find((t) => MediaRecorder.isTypeSupported(t)) || '';
  }

  async function startRecording() {
    cancelConfirm();
    stopSpeaking();   // never record the assistant's own voice
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
      setStatus('This browser can’t record audio here. Use Chrome, Edge or Safari on http://localhost.', { kind: 'error' });
      return;
    }
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (e) {
      setStatus('Microphone blocked. Allow it for this site in the browser’s address bar and try again.', { kind: 'error' });
      return;
    }

    chunks = [];
    const mime = pickMimeType();
    recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    recorder.ondataavailable = (ev) => { if (ev.data && ev.data.size) chunks.push(ev.data); };
    recorder.onstop = onRecordingStopped;
    recorder.start();
    setState('recording');
    setStatus('Listening… speak your question, then pause. (Click the mic again to stop.)', { kind: 'listening' });
    watchForSilence();
    maxTimer = setTimeout(stopRecording, MAX_RECORD_MS);
  }

  function watchForSilence() {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;   // no auto-stop; the user clicks the mic to finish
    audioCtx = new AudioCtx();
    const source = audioCtx.createMediaStreamSource(stream);
    const analyser = audioCtx.createAnalyser();
    analyser.fftSize = 1024;
    source.connect(analyser);
    const buf = new Float32Array(analyser.fftSize);

    const startedAt = Date.now();
    let noiseSamples = [], threshold = null, heardSpeech = false, quietSince = null;

    levelTimer = setInterval(() => {
      analyser.getFloatTimeDomainData(buf);
      let sum = 0;
      for (let i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
      const level = Math.sqrt(sum / buf.length);

      if (threshold === null) {
        noiseSamples.push(level);
        if (Date.now() - startedAt >= CALIBRATE_MS) {
          const avg = noiseSamples.reduce((a, b) => a + b, 0) / noiseSamples.length;
          // speech must be clearly above room noise; the cap keeps a person who starts
          // talking during calibration from being mistaken for background noise
          threshold = Math.min(0.06, Math.max(0.015, 3 * avg));
        }
        return;
      }
      if (level > threshold) {
        heardSpeech = true;
        quietSince = null;
      } else if (heardSpeech) {
        if (quietSince === null) quietSince = Date.now();
        if (Date.now() - quietSince >= SILENCE_MS) stopRecording();
      }
    }, 100);
  }

  function cleanupRecordingResources() {
    clearInterval(levelTimer); levelTimer = null;
    clearTimeout(maxTimer); maxTimer = null;
    if (audioCtx) { try { audioCtx.close(); } catch (e) { /* ignore */ } audioCtx = null; }
    if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; }
  }

  function stopRecording() {
    if (state !== 'recording' || !recorder) return;
    if (recorder.state !== 'inactive') recorder.stop();   // triggers onRecordingStopped
  }

  async function onRecordingStopped() {
    cleanupRecordingResources();
    const type = (recorder && recorder.mimeType) || 'audio/webm';
    const blob = new Blob(chunks, { type });
    chunks = [];
    if (!blob.size) {
      setState('idle');
      setStatus('I didn’t hear anything. Try again, a little closer to the mic.', { kind: 'error' });
      return;
    }
    setState('transcribing');
    setStatus('Transcribing… (the first time can take a minute while the speech model loads)', { kind: 'busy' });

    // Convert to plain 16 kHz mono WAV here in the browser so the server never
    // needs an audio-decoding library. If the browser can't, send the original.
    let upload = blob;
    try { upload = await toWav16k(blob); } catch (e) { upload = blob; }

    let data;
    try {
      const resp = await fetch('/api/voice/transcribe', {
        method: 'POST',
        headers: { 'Content-Type': upload.type || 'application/octet-stream' },
        body: upload,
      });
      if (resp.status === 401) {
        setState('idle');
        setStatus('Please sign in first.', { kind: 'error' });
        return;
      }
      data = await resp.json();
    } catch (e) {
      setState('idle');
      setStatus('Could not reach the server to transcribe that.', { kind: 'error' });
      return;
    }
    setState('idle');
    if (data.status !== 'ok') {
      setStatus(data.message || 'Transcription failed.', { kind: 'error' });
      return;
    }
    handleTranscript((data.text || '').trim());
  }

  // ---------- recording -> WAV ----------

  async function toWav16k(blob) {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    const Offline = window.OfflineAudioContext || window.webkitOfflineAudioContext;
    if (!AudioCtx || !Offline) throw new Error('no WebAudio');
    const ctx = new AudioCtx();
    try {
      const decoded = await ctx.decodeAudioData(await blob.arrayBuffer());
      const rate = 16000;
      const offline = new Offline(1, Math.max(1, Math.ceil(decoded.duration * rate)), rate);
      const src = offline.createBufferSource();
      src.buffer = decoded;
      src.connect(offline.destination);   // mixes down to mono
      src.start();
      const rendered = await offline.startRendering();
      return encodeWav(rendered.getChannelData(0), rate);
    } finally {
      try { ctx.close(); } catch (e) { /* ignore */ }
    }
  }

  function encodeWav(samples, rate) {
    const buffer = new ArrayBuffer(44 + samples.length * 2);
    const view = new DataView(buffer);
    const writeStr = (off, str) => { for (let i = 0; i < str.length; i++) view.setUint8(off + i, str.charCodeAt(i)); };
    writeStr(0, 'RIFF');
    view.setUint32(4, 36 + samples.length * 2, true);
    writeStr(8, 'WAVE');
    writeStr(12, 'fmt ');
    view.setUint32(16, 16, true);            // fmt chunk size
    view.setUint16(20, 1, true);             // PCM
    view.setUint16(22, 1, true);             // mono
    view.setUint32(24, rate, true);
    view.setUint32(28, rate * 2, true);      // byte rate
    view.setUint16(32, 2, true);             // block align
    view.setUint16(34, 16, true);            // bits per sample
    writeStr(36, 'data');
    view.setUint32(40, samples.length * 2, true);
    for (let i = 0; i < samples.length; i++) {
      const v = Math.max(-1, Math.min(1, samples[i]));
      view.setInt16(44 + i * 2, v < 0 ? v * 0x8000 : v * 0x7fff, true);
    }
    return new Blob([buffer], { type: 'audio/wav' });
  }

  // ---------- transcript -> send ----------

  function handleTranscript(text) {
    if (!text) {
      setStatus('I couldn’t make out any words. Try again.', { kind: 'error' });
      return;
    }
    if (ID_RE.test(text)) {
      confirmThenSend(text);
    } else {
      sendVoiceQuestion(text);
    }
  }

  function cancelConfirm() {
    if (confirmTimer) { clearInterval(confirmTimer); confirmTimer = null; }
    if (state === 'confirming') setState('idle');
  }

  function confirmThenSend(text) {
    // Misheard digits are the most likely failure, so read the ID back and
    // give a few seconds to cancel or edit before anything is looked up.
    setState('confirming');
    if (speakEnabled()) speak('I heard: ' + spellIds(text));
    let remaining = CONFIRM_SECONDS;

    const render = () => setStatus(`Heard: “${text}” — sending in ${remaining}s`, {
      kind: 'confirm',
      buttons: [
        { label: 'Send now', onClick: () => { cancelConfirm(); stopSpeaking(); sendVoiceQuestion(text); } },
        { label: 'Edit', onClick: () => { cancelConfirm(); stopSpeaking(); editInInput(text); } },
        { label: 'Cancel', onClick: () => { cancelConfirm(); stopSpeaking(); setStatus(''); } },
      ],
    });
    render();
    confirmTimer = setInterval(() => {
      remaining -= 1;
      if (remaining <= 0) {
        cancelConfirm();
        stopSpeaking();
        sendVoiceQuestion(text);
      } else {
        render();
      }
    }, 1000);
  }

  function editInInput(text) {
    const input = document.getElementById('chat-input');
    input.value = text;
    input.focus();
    setStatus('Fix the text, then press Enter.', { kind: 'listening' });
  }

  function sendVoiceQuestion(text) {
    setStatus('');
    awaitingVoiceReply = true;
    awaitingSince = Date.now();
    sendingFromVoice = true;
    try {
      submitText(text);
    } finally {
      sendingFromVoice = false;
    }
  }

  // ---------- wrap existing globals from app.js ----------

  const originalSubmitText = window.submitText;
  window.submitText = function (text) {
    // A question typed or clicked normally must not trigger speech.
    if (!sendingFromVoice) awaitingVoiceReply = false;
    return originalSubmitText.apply(this, arguments);
  };

  const originalRenderResult = window.renderResult;
  window.renderResult = function (result) {
    const out = originalRenderResult.apply(this, arguments);
    try { maybeSpeak(result); } catch (e) { /* never let speech break rendering */ }
    return out;
  };

  async function maybeSpeak(result) {
    if (!awaitingVoiceReply) return;
    if (Date.now() - awaitingSince > PENDING_REPLY_TTL_MS) { awaitingVoiceReply = false; return; }
    if (!speakEnabled()) { if (!result || result.type !== 'pending') awaitingVoiceReply = false; return; }

    if (result && result.type === 'pending') {
      // slow ERP job: say so now; the final answer will be spoken when it arrives
      speak(result.text || 'Working on it.');
      return;
    }
    awaitingVoiceReply = false;
    try {
      const resp = await fetch('/api/voice/speak', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ result }),
      });
      const data = await resp.json();
      if (data.status === 'ok' && data.text) speak(data.text);
    } catch (e) { /* silent: the answer is already on screen */ }
  }

  // ---------- controls ----------

  micBtn.addEventListener('click', () => {
    if (state === 'recording') stopRecording();
    else if (state === 'idle' || state === 'confirming') startRecording();
  });

  if (speakToggle) {
    try {
      const saved = localStorage.getItem(SPEAK_PREF_KEY);
      if (saved !== null) speakToggle.checked = saved === '1';
    } catch (e) { /* storage unavailable: keep default */ }
    speakToggle.addEventListener('change', () => {
      if (!speakToggle.checked) stopSpeaking();
      try { localStorage.setItem(SPEAK_PREF_KEY, speakToggle.checked ? '1' : '0'); } catch (e) { /* ignore */ }
    });
  }

  // Warm up the server's speech model so the first question isn't slow, and
  // tell the user clearly if voice isn't installed.
  async function checkVoiceStatus() {
    let info;
    try {
      info = await (await fetch('/api/voice/status')).json();
    } catch (e) { return; }
    if (!info.available) {
      micBtn.disabled = true;
      micBtn.title = 'Voice is not installed on this server';
      setStatus('Voice isn’t set up yet. In the project folder run: pip install -r voice/requirements.txt, then restart the server.', { kind: 'error' });
      return;
    }
    if (!info.ready && !info.error) {
      setStatus('Loading the speech model… the mic works once this finishes (first run downloads it).', { kind: 'busy' });
      const poll = setInterval(async () => {
        try {
          const next = await (await fetch('/api/voice/status')).json();
          if (next.ready || next.error) {
            clearInterval(poll);
            if (state === 'idle') setStatus(next.error ? 'Speech model failed to load: ' + next.error : '', next.error ? { kind: 'error' } : {});
          }
        } catch (e) { clearInterval(poll); }
      }, 3000);
    }
  }
  checkVoiceStatus();
})();
