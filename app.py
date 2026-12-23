import sys
import array
import base64
import hashlib
import html
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
import io
import os
import re
import wave
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from uuid import uuid4

import anthropic
import streamlit as st
from google import genai
from PIL import Image

import troy_study
import troy_doctor   # checkup, error log, double-check, self-repair
import troy_memory   # Troy learns what Paul wants; how hard Troy thinks
import troy_knowledge   # background packs on Paul's projects (kept private)
import troy_gif   # Troy makes animated GIFs
import troy_files   # Troy makes HTML pages, small apps and scripts
import troy_builder   # what Troy asks before a new app; app-building guide
import troy_backup   # backup brains: Gemini, then OpenAI, when Claude can't answer
import troy_drive    # Paul's external drive (D:) on the laptop
import troy_excel    # Troy edits Paul's Excel workbooks and hands back the next revision
import troy_web      # internet, only when Paul tells Troy to go there
import troy_browser  # laptop: a real browser window Troy drives (asks before send/buy)
import troy_notes    # Troy's topic notes, lessons, past-chat search (on D: and H:)

MAX_PROMPT_CHARS = 8_000
MAX_AUDIO_BYTES = 10 * 1024 * 1024
MAX_FILE_BYTES = 10 * 1024 * 1024   # one file sent to the brain
MAX_UPLOAD_MB = 200                  # what the + and Upload take (big zips unpack here)
MAX_FILES = 5

# Claude models Troy can use (paid from Paul's Claude Console credits).
CLAUDE_MODELS = {
    "Claude Haiku 5.5 — fast, cheapest": "claude-haiku-5-5",
    "Claude Sonnet 5.5 — smarter, ~20x the cost": "claude-sonnet-5-5",
}
CLAUDE_MAX_REPLY_TOKENS = 4_096
HISTORY_MESSAGES = 24       # how many past messages Claude sees
FILE_MEMORY_MESSAGES = 6    # files stay attached for this many recent messages

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_XLSX_CHARS = 400_000   # text sent from one workbook (about 100k tokens)
CODE_MIME = "text/x-troy-code"   # marker only: converted to text/plain before sending
MAX_CODE_CHARS = 400_000   # code sent from one file after the bulk data is cut out

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
HEIC_MIME = "image/heic"   # iPhone photos: turned into JPEG before sending

# File types Troy can read. The ＋ accepts anything; files not listed here get a
# plain-English message saying what to do instead.
FILE_TYPES = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",         # Troy can also edit GIFs Paul sends
    "txt": "text/plain",
    "md": "text/plain",
    "csv": "text/csv",
    "docx": DOCX_MIME,          # Word: turned into text (headings, paragraphs, tables)
    "xlsm": XLSX_MIME,          # Excel with macros: read like .xlsx (macros never run)
    "heic": HEIC_MIME,
    "heif": HEIC_MIME,
    "xlsx": XLSX_MIME,          # Excel: turned into text, every tab, before sending
    # Paul's own code and single-file apps. Big embedded data (images, map
    # coordinates) is cut out first so the code itself fits — see code_to_text.
    "html": CODE_MIME,
    "htm": CODE_MIME,
    "py": CODE_MIME,
    "js": CODE_MIME,
    "json": CODE_MIME,
    "css": CODE_MIME,
    "zip": "application/zip",   # unpacked; the readable files inside are used
}


def speech_text(text):
    """Strip markdown symbols so the voice doesn't read out '*' and '#'."""
    text = str(text or "")
    text = re.sub(r"```.*?```", " (code shown on screen) ", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)  # [label](link) -> label
    text = re.sub(r"[*_`#>|~]+", "", text)
    return re.sub(r"[ \t]+", " ", text).strip()


# Gemini's free text-to-speech model and a few of its voices.
# Google retires preview voice models, so try the newest first and fall back.
# The first one that works is remembered for the rest of the visit.
TTS_MODELS = [
    "gemini-3.8-flash-lite-tts",
    "gemini-3.8-flash-tts",
    "gemini-3.1-flash-tts-preview",
    "gemini-2.5-flash-preview-tts",
]
TTS_VOICES = {
    "Charon — calm, informative": "Charon",
    "Puck — upbeat": "Puck",
    "Kore — firm": "Kore",
    "Sulafat — warm": "Sulafat",
    "Aoede — breezy": "Aoede",
    "Enceladus — soft, breathy": "Enceladus",
}
MAX_TTS_CHARS = 2_500


def clean_ending(pcm, rate):
    """Remove the scratch at the end of Gemini's audio.

    Gemini sometimes ends with a click or a short burst of static after the last
    word, and the sound stops mid-wave (that also clicks). So: find the last
    real speech, keep a short natural tail, fade it to silence, then add a
    little true silence so the player stops cleanly.
    """
    pcm = pcm[: len(pcm) // 2 * 2]          # whole 16-bit samples only
    s = array.array("h"); s.frombytes(pcm)
    if sys.byteorder == "big":
        s.byteswap()
    n = len(s)
    if not n:
        return pcm
    win = max(1, rate // 100)                # 10 ms windows
    loud = [0] * (n // win + 1)
    for w in range(0, n, win):
        seg = s[w:w + win]
        loud[w // win] = sum(abs(v) for v in seg) / len(seg)
    peak = max(loud) or 1
    # Speech = windows above 6% of the loudest part. A lone burst after a gap
    # of quiet (the static) doesn't count as speech.
    speech = [i for i, a in enumerate(loud) if a > peak * 0.06]
    end = n
    if speech:
        # Group speech windows into pieces split by 250 ms+ of quiet.
        pieces, start = [], speech[0]
        for prev, cur in zip(speech, speech[1:]):
            if cur - prev > 25:
                pieces.append((start, prev))
                start = cur
        pieces.append((start, speech[-1]))
        # A short last piece (under 100 ms) after a pause is the static burst.
        if len(pieces) > 1 and pieces[-1][1] - pieces[-1][0] < 10:
            pieces.pop()
        last = pieces[-1][1]
        end = min(n, (last + 1) * win + rate * 120 // 1000)   # keep a 120 ms tail
    fade = min(end, rate * 60 // 1000)       # 60 ms fade-out
    out = s[:end]
    for k in range(fade):
        j = end - fade + k
        out[j] = int(out[j] * (1 - (k + 1) / fade))
    fin = min(len(out), rate * 5 // 1000)    # 5 ms fade-in (no click at the start)
    for k in range(fin):
        out[k] = int(out[k] * k / fin)
    out.extend([0] * (rate * 150 // 1000))   # 150 ms of real silence
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


def pcm_to_wav(pcm, rate=24_000):
    """Gemini sends raw 16-bit mono sound; wrap it so phones can play it."""
    try:
        pcm = clean_ending(pcm, rate)
    except Exception:
        pass
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def human_voice(client, text, voice_name):
    """Return WAV bytes of Troy saying `text` in a natural Gemini voice."""
    spoken = speech_text(text)
    if len(spoken) > MAX_TTS_CHARS:
        spoken = spoken[:MAX_TTS_CHARS].rsplit(" ", 1)[0] + " ... The rest is on screen."
    models = TTS_MODELS
    good = st.session_state.get("tts_model")
    if good:
        models = [good] + [m for m in TTS_MODELS if m != good]
    last_error = None
    for model in models:
        try:
            wav = _tts_once(client, model, spoken, voice_name)
            st.session_state.tts_model = model
            return wav
        except Exception as e:
            code = getattr(e, "code", None)
            # 404/410 = that model is gone; 400 can mean "this model can't do that".
            # Anything else (429 used up, bad key 401/403, server 5xx) stops here.
            if code not in (400, 404, 410):
                raise
            last_error = e
    raise last_error


def _tts_once(client, model, spoken, voice_name):
    response = client.models.generate_content(
        model=model,
        # Only Troy's words: newer voice models read any instruction out loud.
        # The voice picked in Settings is set below, not described in words.
        contents=spoken,
        config=genai.types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=genai.types.SpeechConfig(
                voice_config=genai.types.VoiceConfig(
                    prebuilt_voice_config=genai.types.PrebuiltVoiceConfig(
                        voice_name=voice_name,
                    )
                )
            ),
        ),
    )
    for part in response.candidates[0].content.parts:
        blob = getattr(part, "inline_data", None)
        if blob and blob.data:
            rate = 24_000
            match = re.search(r"rate=(\d+)", blob.mime_type or "")
            if match:
                rate = int(match.group(1))
            return pcm_to_wav(blob.data, rate)
    raise ValueError("no audio returned")


# iPhone Safari only lets a page make sound if a tap started it. Troy's voice
# arrives seconds after you hit send, so Safari blocks it. Fix: on your first tap
# anywhere, "unlock" one audio player and keep it for the whole visit; every
# reply after that plays through it with no extra tap.
SPEAKER_JS = """
<script>
(() => {
  if (window.troyAudio) return;
  // Play even when the iPhone ringer switch is on silent (Safari 17+).
  // But "playback" also blocks the microphone, so switch to "play-and-record"
  // the moment the mic button is touched, and back to "playback" for replies.
  const session = (t) => {
    if (t === "playback" && window.troyTalk && window.troyTalk.on) return;  // mic stays open in Talk
    try { if (navigator.audioSession) navigator.audioSession.type = t; } catch (e) {}
  };
  session("playback");
  ["pointerdown", "touchstart", "mousedown"].forEach(ev => document.addEventListener(ev, (e) => {
    const t = e.target;
    if (!t || !t.closest) return;
    // Mic or send pressed = Paul wants the floor: Troy stops talking right away,
    // whichever voice he's using (human voice or phone voice).
    const mic = t.closest('[data-testid="stChatInputMicButton"]');
    const send = t.closest('[data-testid="stChatInputSubmitButton"]');
    if ((mic || send) && window.troyAudio) window.troyAudio.floor();
    if (send && window.troyTalk && window.troyTalk.end) window.troyTalk.end();
    if (mic) session("play-and-record");
  }, { capture: true }));
  // Pressing Enter to send (laptop) never touches the send button, so it has to
  // stop Troy too — otherwise the old reply keeps talking over the new one.
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.shiftKey || e.isComposing) return;
    const t = e.target;
    if (!t || !t.closest || !t.closest('[data-testid="stChatInput"]')) return;
    if (!(t.value || "").trim()) return;
    if (window.troyAudio) window.troyAudio.floor();
    if (window.troyTalk && window.troyTalk.end) window.troyTalk.end();
  }, { capture: true });
  window.troySession = session;
  const SILENT = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA=";
  const A = window.troyAudio = { el: new Audio(), unlocked: false, url: null };
  A.el.setAttribute("playsinline", "");
  function unlock() {
    if (A.unlocked) return;
    A.unlocked = true;
    A.el.src = SILENT;
    A.el.play().catch(() => { A.unlocked = false; });
    if (window.speechSynthesis) {
      const u = new SpeechSynthesisUtterance(" ");
      u.volume = 0;
      window.speechSynthesis.speak(u);
    }
  }
  ["touchend", "click", "keydown"].forEach(e =>
    document.addEventListener(e, unlock, { capture: true }));
  // iPhone Safari has two toolbar modes. Solid: Troy's page ends above it.
  // See-through (after scrolling): Troy's page runs underneath it and the
  // message box gets covered. Troy's page is then almost as tall as the
  // screen, so lift the box clear of the toolbar and Streamlit's badges.
  const isIOS = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  function fitBox() {
    let lift = 0;
    if (isIOS && screen.height) {
      // Space the screen loses to Safari's bars. Solid bottom toolbar: about
      // 190+ points. See-through toolbar (Troy's page runs under it): under
      // about 150 points, so lift the box.
      const lost = screen.height - window.innerHeight;
      if (lost < 150) lift = 76;
    }
    document.documentElement.style.setProperty("--troy-lift", lift + "px");
  }
  fitBox();
  window.addEventListener("resize", fitBox);
  if (window.visualViewport) window.visualViewport.addEventListener("resize", fitBox);
  setInterval(fitBox, 1000);
  // Slide the voice switch into the message box, just right of the + button.
  function dockVoice() {
    const dock = document.querySelector(".st-key-voice_dock");
    const plus = document.querySelector('[data-testid="stChatInputFileUploadButton"]');
    if (!dock) return;
    // While the mic is recording, the + button goes away: hide the switch too.
    const p = plus ? plus.getBoundingClientRect() : null;
    if (!p || !p.width) { dock.style.opacity = "0"; dock.style.pointerEvents = "none"; return; }
    dock.style.pointerEvents = "";
    const box = dock.offsetParent || dock.parentElement;
    const b = box.getBoundingClientRect();
    const d = dock.getBoundingClientRect();
    dock.style.left = Math.round(p.right - b.left + 10) + "px";
    dock.style.top = Math.round(p.top - b.top + (p.height - d.height) / 2) + "px";
    dock.style.bottom = "auto";
    dock.style.opacity = "1";
  }
  function dockTalk() {
    const dock = document.querySelector(".st-key-talk_dock");
    const mic = document.querySelector('[data-testid="stChatInputMicButton"]');
    if (!dock) return;
    const m = mic ? mic.getBoundingClientRect() : null;
    const talking = window.troyTalk && window.troyTalk.on;
    // Hide while the normal mic is recording (its button goes away), unless Talk is on.
    if ((!m || !m.width) && !talking) { dock.style.opacity = "0"; dock.style.pointerEvents = "none"; return; }
    dock.style.pointerEvents = "";
    if (!m || !m.width) return;
    const box = dock.offsetParent || dock.parentElement;
    const b = box.getBoundingClientRect(), d = dock.getBoundingClientRect();
    dock.style.left = Math.round(m.left - b.left - d.width - 8) + "px";
    dock.style.top = Math.round(m.top - b.top + (m.height - d.height) / 2) + "px";
    dock.style.bottom = "auto";
    dock.style.opacity = "1";
  }
  setInterval(dockTalk, 250);
  setInterval(dockVoice, 250);
  window.addEventListener("resize", dockVoice);
  if (window.visualViewport) window.visualViewport.addEventListener("resize", dockVoice);
  // ---- Voice settings (the Settings > Voice panel). Saved on this phone. ----
  const DEFAULTS = { voice: "", rate: 1, pitch: 1, volume: 1, pause: 0, bass: 0, treble: 0 };
  A.cfg = () => {
    let c = {};
    try { c = JSON.parse(localStorage.getItem("troy_voice_cfg") || "{}"); } catch (e) {}
    return Object.assign({}, DEFAULTS, c);
  };
  A.saveCfg = (c) => { try { localStorage.setItem("troy_voice_cfg", JSON.stringify(c)); } catch (e) {} };
  A.DEFAULTS = DEFAULTS;
  // The phone voice to use: the one picked in Settings, else the most natural one.
  A.deviceVoice = () => {
    if (!window.speechSynthesis) return null;
    const all = speechSynthesis.getVoices();
    const want = A.cfg().voice;
    if (want) { const v = all.find(v => v.name === want); if (v) return v; }
    const voices = all.filter(v => /^en/i.test(v.lang));
    const rank = v => (/premium/i.test(v.name) ? 60 : 0) + (/natural|neural|online/i.test(v.name) ? 50 : 0)
      + (/enhanced/i.test(v.name) ? 40 : 0) + (/google/i.test(v.name) ? 30 : 0)
      + (/^(ava|evan|zoe|nathan|samantha|alex|aria|guy|jenny)\b/i.test(v.name) ? 10 : 0)
      + (/en[-_]US/i.test(v.lang) ? 5 : 0) + (v.localService ? 0 : 1);
    voices.sort((a, b) => rank(b) - rank(a));
    return voices[0] || null;
  };
  // Apply voice, rate, pitch and volume to one phone-voice sentence.
  A.tune = (u, extraRate) => {
    const c = A.cfg(), v = A.deviceVoice();
    if (v) { try { u.voice = v; u.lang = v.lang; } catch (e) {} }
    u.rate = Math.min(4, Math.max(0.25, c.rate * (extraRate || 1)));
    u.pitch = c.pitch; u.volume = c.volume;
    return u;
  };
  // Speak a list of sentences with the Sentence Pause between them.
  A.gen = 0;
  // ---- "Speak any time": Troy's voice fixes itself ----
  // 1) Edge/Chrome won't let a page talk before the first click or key press:
  //    hold what Troy wanted to say and say it on that first click.
  // 2) Edge/Chrome's speech engine can get stuck (paused/frozen): kick it
  //    (cancel + resume) before every reply, and keep it awake while talking.
  // 3) An online "Natural" voice can fail on a network hiccup: say the rest
  //    with a built-in voice instead of going silent.
  A.pending = null;
  const active = () => !navigator.userActivation || navigator.userActivation.hasBeenActive;
  A.hold = (job) => { A.pending = job; A.pendingAt = Date.now(); };
  const sayPending = () => {
    const job = A.pending;
    A.pending = null;
    // Only a reply that was JUST blocked gets said late; an old one never
    // pops up later on top of a newer conversation.
    if (job && Date.now() - (A.pendingAt || 0) < 15000) job();
  };
  ["pointerdown", "click", "keydown", "touchend"].forEach(e =>
    document.addEventListener(e, (ev) => {
      const t = ev.target;
      // Mic or send = Paul wants the floor: drop what was waiting, don't talk over him.
      // Typing in the message box doesn't count either.
      if (t && t.closest && t.closest('[data-testid="stChatInputMicButton"],'
          + '[data-testid="stChatInputSubmitButton"],[data-testid="stChatInput"]')) { A.pending = null; return; }
      setTimeout(sayPending, 0);
    }, { capture: true }));
  A.kick = () => {
    if (!window.speechSynthesis) return;
    try { if (speechSynthesis.paused) speechSynthesis.resume(); } catch (e) {}
  };
  setInterval(() => {
    if (window.speechSynthesis && speechSynthesis.speaking && speechSynthesis.paused) {
      try { speechSynthesis.resume(); } catch (e) {}
    }
  }, 3000);
  const localVoice = () => {
    const v = speechSynthesis.getVoices().filter(v => /^en/i.test(v.lang) && v.localService);
    return v.find(x => /en[-_]US/i.test(x.lang)) || v[0] || null;
  };
  A.sayAll = (utterances) => {
    if (!window.speechSynthesis || !utterances.length) return;
    if (!active()) { A.hold(() => A.sayAll(utterances)); return; }
    // Safety net: the phone voice never talks over the human voice.
    try { A.el.pause(); } catch (e) {}
    try { if (A.eq) A.eq.el.pause(); } catch (e) {}
    if (window.troySession) window.troySession("playback");
    try { speechSynthesis.cancel(); speechSynthesis.resume(); } catch (e) {}
    const pause = A.cfg().pause * 1000, gen = ++A.gen;
    let i = 0, failedOver = false;
    const next = () => {
      if (gen !== A.gen || i >= utterances.length) return;
      const u = utterances[i++], done = u.onend;
      u.onend = (e) => { if (done) done(e); setTimeout(next, pause); };
      u.onerror = (e) => {
        if (gen !== A.gen) return;
        const why = e && e.error;
        if (why === "interrupted" || why === "canceled") return;
        if (why === "not-allowed") {       // blocked: say it from here on the next click
          const rest = utterances.slice(i - 1);
          A.hold(() => A.sayAll(rest));
          return;
        }
        // Voice failed (often an online voice): switch to a built-in voice once.
        const lv = localVoice();
        if (!failedOver && lv) {
          failedOver = true;
          utterances.slice(i - 1).forEach(x => { try { x.voice = lv; x.lang = lv.lang; } catch (er) {} });
          i -= 1;
        }
        setTimeout(next, 50);
      };
      A.kick();
      speechSynthesis.speak(u);
    };
    next();
  };
  // Gemini's human voice: speed by playbackRate; volume + equalizer through
  // Web Audio (iPhone ignores a plain player's volume). The tuned player is a
  // second player, used only when volume or the equalizer is changed, so the
  // normal player keeps working if the iPhone pauses Web Audio.
  A.eq = null;
  function eqPlayer() {
    if (A.eq) return A.eq;
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    try {
      const ctx = new AC(), el = new Audio();
      el.setAttribute("playsinline", "");
      const src = ctx.createMediaElementSource(el);
      const bass = ctx.createBiquadFilter(); bass.type = "lowshelf"; bass.frequency.value = 250;
      const treble = ctx.createBiquadFilter(); treble.type = "highshelf"; treble.frequency.value = 4000;
      const gain = ctx.createGain();
      src.connect(bass); bass.connect(treble); treble.connect(gain); gain.connect(ctx.destination);
      A.eq = { ctx, el, bass, treble, gain };
    } catch (e) { A.eq = null; }
    return A.eq;
  }
  A.eqWake = () => {
    const c = A.cfg();
    if (c.volume >= 1 && !c.bass && !c.treble) return;
    const q = eqPlayer();
    if (!q) return;
    try { q.ctx.resume(); } catch (e) {}
    try { q.el.src = SILENT; q.el.play().catch(() => {}); } catch (e) {}
  };
  ["touchend", "click"].forEach(e => document.addEventListener(e, A.eqWake, { capture: true }));
  A.stop = () => {
    A.gen++;
    try { A.el.pause(); } catch (e) {}
    try { if (A.eq) A.eq.el.pause(); } catch (e) {}
    if (window.speechSynthesis) window.speechSynthesis.cancel();
    // The players under each reply are separate: pause those too, so two
    // voices can never play at once.
    document.querySelectorAll("audio, video").forEach(m => { try { m.pause(); } catch (e) {} });
  };
  // Paul takes the floor: stop talking AND drop anything waiting to be said.
  A.floor = () => { A.pending = null; A.stop(); };
  A.speaking = () => {
    const playing = m => m && !m.paused && !m.ended && m.currentTime > 0;
    return playing(A.el) || (A.eq && playing(A.eq.el)) ||
      [...document.querySelectorAll("audio")].some(playing) ||
      !!(window.speechSynthesis && (speechSynthesis.speaking || speechSynthesis.pending));
  };
  // A Stop button like Claude's: shows only while Troy is talking.
  const stopBtn = document.createElement("button");
  stopBtn.type = "button";
  stopBtn.className = "troy-stop";
  stopBtn.setAttribute("aria-label", "Stop Troy talking");
  // (No HTML tags in strings here: Streamlit's page handling breaks this whole script on them.)
  const sq = document.createElement("span");
  sq.className = "troy-stop-sq";
  stopBtn.appendChild(sq);
  stopBtn.appendChild(document.createTextNode("Stop"));
  stopBtn.addEventListener("click", (e) => { e.stopPropagation(); A.floor(); stopBtn.hidden = true; });
  stopBtn.hidden = true;
  const css = document.createElement("style");
  css.textContent = ".troy-stop{position:fixed;left:50%;transform:translateX(-50%);" +
    "bottom:calc(9.5rem + var(--troy-lift,0px));z-index:1000;display:inline-flex;align-items:center;" +
    "gap:.5rem;padding:.55rem 1.1rem;border-radius:999px;border:1px solid rgba(128,128,128,.5);" +
    "background:#2a2a28;color:#f2f2f0;font:600 .95rem system-ui,sans-serif;cursor:pointer;" +
    "box-shadow:0 4px 14px rgba(0,0,0,.35)}.troy-stop[hidden]{display:none}" +
    ".troy-stop-sq{width:.7rem;height:.7rem;border-radius:2px;background:currentColor}";
  document.head.appendChild(css);
  const addStop = () => { if (document.body && !stopBtn.isConnected) document.body.appendChild(stopBtn); };
  addStop();
  setInterval(() => { addStop(); stopBtn.hidden = !A.speaking(); }, 300);
  A.play = (b64) => {
    A.stop();
    if (window.troySession) window.troySession("playback");
    const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
    if (A.url) URL.revokeObjectURL(A.url);
    A.url = URL.createObjectURL(new Blob([bytes], { type: "audio/wav" }));
    const c = A.cfg();
    let el = A.el;
    const q = (c.volume < 1 || c.bass || c.treble) ? eqPlayer() : null;
    if (q && q.ctx.state === "running") {
      q.bass.gain.value = c.bass; q.treble.gain.value = c.treble; q.gain.gain.value = c.volume;
      el = q.el;
    }
    el.src = A.url;
    el.preservesPitch = true; el.webkitPreservesPitch = true;
    el.playbackRate = c.rate;
    const p = el.play();
    if (p && p.catch) p.catch((e) => {
      if (e && e.name === "NotAllowedError") A.hold(() => { el.play().catch(() => {}); });
    });
    return p;
  };
})();
</script>
"""


# Settings > Voice: works like the iPhone's Spoken Content screen. It all runs
# on the phone and is saved there (window.troyAudio.cfg in SPEAKER_JS).
VOICE_PANEL = """
<div id="troy-voice-panel" class="tvp">
  <div class="tvp-head"><span>Voice</span>
    <button type="button" class="tvp-play" title="Test the voice">▶</button></div>
  <label class="tvp-card">Phone voice
    <select class="tvp-voice"><option value="">Automatic (most natural)</option></select></label>
  <div class="tvp-fav"><button type="button" data-fav="Ava">Ava</button>
    <button type="button" data-fav="Nathan">Nathan</button></div>
  <div class="tvp-favnote"></div>
  <div class="tvp-lab">Rate</div>
  <div class="tvp-card tvp-row"><span>Slow</span>
    <input type="range" data-k="rate" min="0.5" max="2" step="0.05"><span>Fast</span></div>
  <div class="tvp-lab">Pitch</div>
  <div class="tvp-card tvp-row"><span>Low</span>
    <input type="range" data-k="pitch" min="0.5" max="2" step="0.05"><span>High</span></div>
  <div class="tvp-lab">Speech Volume</div>
  <div class="tvp-card tvp-row"><span>🔈</span>
    <input type="range" data-k="volume" min="0.1" max="1" step="0.05"><span>🔊</span></div>
  <div class="tvp-card tvp-step"><div>Sentence Pause<br><b data-show="pause"></b></div>
    <div class="tvp-pm"><button type="button" data-k="pause" data-d="-0.25">−</button>
    <button type="button" data-k="pause" data-d="0.25">+</button></div></div>
  <div class="tvp-lab">Equalizer</div>
  <div class="tvp-card tvp-step"><div>Bass<br><b data-show="bass"></b></div>
    <div class="tvp-pm"><button type="button" data-k="bass" data-d="-2">−</button>
    <button type="button" data-k="bass" data-d="2">+</button></div></div>
  <div class="tvp-card tvp-step"><div>Treble<br><b data-show="treble"></b></div>
    <div class="tvp-pm"><button type="button" data-k="treble" data-d="-2">−</button>
    <button type="button" data-k="treble" data-d="2">+</button></div></div>
  <button type="button" class="tvp-reset">Reset to normal</button>
  <div class="tvp-note">Phone voice, Pitch and Sentence Pause change your phone's voice.
    Rate, Volume and Equalizer change the human (Gemini) voice too.</div>
</div>
<style>
  .tvp { font-size: 0.95rem; }
  .tvp-head { display:flex; justify-content:space-between; align-items:center;
    font-weight:700; font-size:1.05rem; margin:0.2rem 0 0.5rem; }
  .tvp-play { width:2.4rem; height:2.4rem; border-radius:50%; border:1px solid rgba(128,128,128,.45);
    background:rgba(128,128,128,.12); color:inherit; font-size:1rem; }
  .tvp-card { display:block; background:rgba(128,128,128,.12); border-radius:1rem;
    padding:0.6rem 0.8rem; margin-bottom:0.5rem; }
  .tvp-card select { width:100%; margin-top:0.35rem; padding:0.45rem; border-radius:0.6rem;
    background:rgba(128,128,128,.18); color:inherit; border:1px solid rgba(128,128,128,.35);
    font-size:16px; }
  .tvp-fav { display:flex; gap:0.5rem; margin:-0.1rem 0 0.4rem; }
  .tvp-fav button { flex:1; padding:0.45rem; border-radius:999px; color:inherit;
    background:rgba(128,128,128,.12); border:1px solid rgba(128,128,128,.4); }
  .tvp-fav button.on { border-color:#0ea5a4; background:rgba(14,165,164,.2); }
  .tvp-favnote { opacity:0.65; font-size:0.8rem; margin-bottom:0.4rem; }
  .tvp-lab { opacity:0.6; font-weight:600; margin:0.4rem 0 0.25rem; }
  .tvp-row { display:flex; align-items:center; gap:0.5rem; }
  .tvp-row span { opacity:0.7; font-size:0.85rem; min-width:2rem; text-align:center; }
  .tvp-row input { flex:1; accent-color:#0ea5a4; }
  .tvp-step { display:flex; justify-content:space-between; align-items:center; }
  .tvp-step b { font-weight:400; opacity:0.65; }
  .tvp-pm { display:flex; background:rgba(128,128,128,.18); border-radius:999px; overflow:hidden; }
  .tvp-pm button { width:2.8rem; height:2.3rem; background:none; border:none; color:inherit;
    font-size:1.3rem; }
  .tvp-pm button + button { border-left:1px solid rgba(128,128,128,.4); }
  .tvp-reset { width:100%; padding:0.5rem; border-radius:0.8rem; background:none; color:inherit;
    border:1px solid rgba(128,128,128,.45); margin-top:0.2rem; }
  .tvp-note { opacity:0.55; font-size:0.8rem; margin-top:0.5rem; }
</style>
<script>
(function setup() {
  const box = document.getElementById("troy-voice-panel");
  const A = window.troyAudio;
  if (!box || box.dataset.ready) return;
  if (!A || !A.cfg) { setTimeout(setup, 200); return; }  // wait for Troy's voice engine
  box.dataset.ready = "1";
  const LIMITS = { pause: [0, 3], bass: [-12, 12], treble: [-12, 12] };
  const fmt = { pause: v => v ? v + " sec" : "None",
                bass: v => (v > 0 ? "+" : "") + v + " dB", treble: v => (v > 0 ? "+" : "") + v + " dB" };
  const sel = box.querySelector(".tvp-voice");
  function draw() {
    const c = A.cfg();
    box.querySelectorAll("input[type=range]").forEach(r => r.value = c[r.dataset.k]);
    box.querySelectorAll("[data-show]").forEach(b => b.textContent = fmt[b.dataset.show](c[b.dataset.show]));
    sel.value = c.voice;
    box.querySelectorAll("[data-fav]").forEach(b =>
      b.classList.toggle("on", c.voice.toLowerCase().startsWith(b.dataset.fav.toLowerCase())));
  }
  function set(k, v) { const c = A.cfg(); c[k] = v; A.saveCfg(c); draw(); }
  function fillVoices() {
    if (!window.speechSynthesis) return;
    const vs = speechSynthesis.getVoices().slice().sort((a, b) =>
      (/^en/i.test(b.lang) - /^en/i.test(a.lang)) || a.name.localeCompare(b.name));
    if (!vs.length) return;
    sel.length = 1;
    vs.forEach(v => { const o = document.createElement("option");
      o.value = v.name; o.textContent = v.name + " (" + v.lang + ")"; sel.appendChild(o); });
    draw();
  }
  fillVoices();
  if (window.speechSynthesis) speechSynthesis.addEventListener("voiceschanged", fillVoices);
  setTimeout(fillVoices, 800);
  sel.addEventListener("change", () => set("voice", sel.value));
  // Quick picks: the best-quality copy of that voice on this phone
  // (Premium, then Enhanced, then the basic one).
  const note = box.querySelector(".tvp-favnote");
  box.querySelectorAll("[data-fav]").forEach(b => b.addEventListener("click", () => {
    const name = b.dataset.fav;
    const vs = (window.speechSynthesis ? speechSynthesis.getVoices() : [])
      .filter(v => v.name.toLowerCase().startsWith(name.toLowerCase()) && /^en/i.test(v.lang));
    const q = v => (/premium/i.test(v.name) ? 2 : /enhanced/i.test(v.name) ? 1 : 0);
    vs.sort((a, b) => q(b) - q(a));
    if (!vs.length) {
      note.textContent = name + " isn't on this phone yet. Download it: iPhone Settings > " +
        "Accessibility > Spoken Content > Voices > English > " + name + ".";
      return;
    }
    // Just switch quietly: no spoken test and no "Using..." note.
    note.textContent = "";
    set("voice", vs[0].name);
  }));
  box.querySelectorAll("input[type=range]").forEach(r =>
    r.addEventListener("input", () => set(r.dataset.k, parseFloat(r.value))));
  box.querySelectorAll(".tvp-pm button").forEach(b => b.addEventListener("click", () => {
    const k = b.dataset.k, [lo, hi] = LIMITS[k];
    set(k, Math.min(hi, Math.max(lo, Math.round((A.cfg()[k] + parseFloat(b.dataset.d)) * 100) / 100)));
  }));
  box.querySelector(".tvp-reset").addEventListener("click", () => { A.saveCfg(Object.assign({}, A.DEFAULTS)); draw(); });
  box.querySelector(".tvp-play").addEventListener("click", () => {
    A.stop();
    const lines = ["Hi Paul, this is Troy.", "This is how I will sound."];
    A.sayAll(lines.map(t => A.tune(new SpeechSynthesisUtterance(t))));
  });
  draw();
})();
</script>
"""

# ---- Talk mode: a hands-free conversation, like Claude's voice mode ----
# Tap Talk once. Troy listens; when Paul stops talking (about 1.3 seconds of
# quiet) the recording is sent by itself, Troy answers out loud, and then he
# listens again. The mic is shut off while Troy talks so he doesn't hear
# himself. Tap Talk again to stop.
TALK_HTML = '<button type="button" class="troy-talk" aria-label="Talk with Troy">' \
    '<span class="tt-bars"><i></i><i></i><i></i><i></i></span><span class="tt-label">Talk</span></button>'
TALK_CSS = """
.troy-talk { display:inline-flex; align-items:center; gap:0.35rem; height:2.4rem;
  padding:0 0.8rem; border-radius:999px; border:1px solid rgba(128,128,128,.45);
  background:transparent; color:inherit; font:inherit; font-size:0.95rem; cursor:pointer;
  -webkit-tap-highlight-color: transparent; }
.troy-talk .tt-bars { display:inline-flex; align-items:center; gap:2px; height:1rem; }
.troy-talk .tt-bars i { display:block; width:3px; height:40%; border-radius:2px; background:currentColor; }
.troy-talk .tt-bars i:nth-child(2) { height:90%; } .troy-talk .tt-bars i:nth-child(3) { height:65%; }
.troy-talk.listening, .troy-talk.hearing, .troy-talk.thinking, .troy-talk.speaking {
  border-color:#0ea5a4; background:rgba(14,165,164,.18); }
.troy-talk.hearing { background:rgba(14,165,164,.4); }
.troy-talk.thinking { border-color:#d9a441; background:rgba(217,164,65,.18); }
.troy-talk.listening .tt-bars i, .troy-talk.hearing .tt-bars i, .troy-talk.speaking .tt-bars i {
  animation: ttpulse 0.9s ease-in-out infinite; }
.troy-talk .tt-bars i:nth-child(2) { animation-delay:.15s; } .troy-talk .tt-bars i:nth-child(3) { animation-delay:.3s; }
.troy-talk .tt-bars i:nth-child(4) { animation-delay:.45s; }
@keyframes ttpulse { 0%,100% { transform:scaleY(.5); } 50% { transform:scaleY(1.1); } }
"""
TALK_JS = """
export default function(component) {
  const { parentElement, data, setTriggerValue } = component;
  const btn = parentElement.querySelector(".troy-talk");
  if (!btn) return;
  const label = btn.querySelector(".tt-label");
  const T = window.troyTalk = window.troyTalk || { on: false, state: "off", rev: null };
  T.send = setTriggerValue;
  const LABELS = { off: "Talk", listening: "Listening", hearing: "Listening",
                   thinking: "Thinking", speaking: "Troy", };
  function show(s) {
    T.state = s;
    btn.className = "troy-talk" + (s === "off" ? "" : " " + s);
    label.textContent = LABELS[s] || "Talk";
  }
  T.show = show;
  show(T.state);
  // Paul typed and sent a message: hands-free mode ends, so the two
  // conversations never talk over each other. Tap Talk to start it again.
  T.end = () => {
    if (!T.on) return;
    T.on = false; stopMic(); show("off");
    session("playback");
  };

  const session = (t) => { if (window.troySession) window.troySession(t); };
  const audio = () => window.troyAudio;
  function troySpeaking() {
    const A = audio();
    const el = A && A.el, q = A && A.eq && A.eq.el;
    return (el && !el.paused && !el.ended && el.currentTime > 0) ||
           (q && !q.paused && !q.ended && q.currentTime > 0) ||
           (window.speechSynthesis && (speechSynthesis.speaking || speechSynthesis.pending));
  }
  const streamlitBusy = () => !!document.querySelector('[data-testid="stStatusWidget"]');

  function stopMic() {
    if (T.proc) { try { T.proc.disconnect(); } catch (e) {} T.proc = null; }
    if (T.src) { try { T.src.disconnect(); } catch (e) {} T.src = null; }
    if (T.stream) { T.stream.getTracks().forEach(t => t.stop()); T.stream = null; }
  }

  // The mic opens ONCE when Talk starts and stays open until Talk ends.
  // (Opening and closing it every turn made the iPhone switch audio modes,
  // which clicks right after Troy's last word.) While Troy thinks or talks,
  // the mic's sound is simply ignored.
  async function openMic() {
    session("play-and-record");
    try {
      T.stream = await navigator.mediaDevices.getUserMedia({ audio: {
        echoCancellation: true, noiseSuppression: true, autoGainControl: false } });
    } catch (e) { T.on = false; show("off"); return false; }
    if (!T.on) { stopMic(); return false; }
    const ctx = T.ctx;
    try { await ctx.resume(); } catch (e) {}
    T.src = ctx.createMediaStreamSource(T.stream);
    T.proc = ctx.createScriptProcessor(4096, 1, 1);
    T.rate = ctx.sampleRate;
    T.proc.onaudioprocess = (ev) => hearChunk(ev.inputBuffer.getChannelData(0));
    T.src.connect(T.proc); T.proc.connect(ctx.destination);
    return true;
  }

  function listen() {
    if (!T.on) return;
    T.keep = []; T.pre = []; T.speech = false; T.quietMs = 0; T.spokeMs = 0;
    T.peak = 0; T.skipMs = 350;            // ignore the first moment (echo of Troy)
    show("listening");
  }

  function hearChunk(x) {
    if (!T.on || (T.state !== "listening" && T.state !== "hearing")) return;
    const chunk = new Float32Array(x);
    let sum = 0; for (let i = 0; i < x.length; i++) sum += x[i] * x[i];
    const rms = Math.sqrt(sum / x.length), ms = 1000 * x.length / T.rate;
    if (T.skipMs > 0) { T.skipMs -= ms; T.floor = Math.max(T.floor || 0.003, rms * 0.8); return; }
    if (!T.speech) {
      T.pre.push(chunk); if (T.pre.length > 6) T.pre.shift();      // ~0.5 s before speech
      T.floor = T.floor * 0.95 + rms * 0.05;                       // follow the room's noise
      if (rms > Math.max(0.015, T.floor * 3)) {
        T.speech = true; T.keep.push(...T.pre); T.peak = rms; show("hearing");
      }
      return;
    }
    T.keep.push(chunk); T.spokeMs += ms;
    T.peak = Math.max(T.peak, rms);
    // "Quiet" means well below how loud Paul was talking, even if the room
    // never goes fully silent (fans, TV, road noise).
    const quiet = rms < Math.max(T.floor * 1.8, T.peak * 0.22);
    T.quietMs = quiet ? T.quietMs + ms : 0;
    if ((T.quietMs > 1100 && T.spokeMs > 500) || T.spokeMs > 45000) finish(T.keep, T.rate);
  }

  function finish(chunks, rate) {
    show("thinking");
    // 16 kHz mono WAV: small, and Gemini reads it reliably.
    const step = rate / 16000, total = chunks.reduce((n, c) => n + c.length, 0);
    const flat = new Float32Array(total); let o = 0;
    chunks.forEach(c => { flat.set(c, o); o += c.length; });
    const n = Math.floor(total / step), pcm = new Int16Array(n);
    for (let i = 0; i < n; i++) {
      const v = Math.max(-1, Math.min(1, flat[Math.floor(i * step)]));
      pcm[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
    }
    const buf = new ArrayBuffer(44 + pcm.length * 2), dv = new DataView(buf);
    const w = (p, s) => { for (let i = 0; i < s.length; i++) dv.setUint8(p + i, s.charCodeAt(i)); };
    w(0, "RIFF"); dv.setUint32(4, 36 + pcm.length * 2, true); w(8, "WAVE"); w(12, "fmt ");
    dv.setUint32(16, 16, true); dv.setUint16(20, 1, true); dv.setUint16(22, 1, true);
    dv.setUint32(24, 16000, true); dv.setUint32(28, 32000, true); dv.setUint16(32, 2, true);
    dv.setUint16(34, 16, true); w(36, "data"); dv.setUint32(40, pcm.length * 2, true);
    new Int16Array(buf, 44).set(pcm);
    const bytes = new Uint8Array(buf); let bin = "";
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    T.waitingSince = Date.now();
    T.send("utterance", JSON.stringify({ id: Date.now(), mime: "audio/wav", b64: btoa(bin) }));
  }

  // After Python handles a turn it bumps data.rev. Wait for Troy to finish
  // drawing and talking, then listen again.
  if (data && data.rev && data.rev !== T.rev) {
    const first = T.rev === null;
    T.rev = data.rev;
    if (!first && T.on && T.state === "thinking") {
      const started = Date.now();
      let quietSince = 0;
      const tick = () => {
        if (!T.on) return;
        const busy = streamlitBusy(), talking = troySpeaking();
        if (talking && T.state !== "speaking") show("speaking");
        if (!busy && !talking && Date.now() - started > 1500) {
          if (!quietSince) quietSince = Date.now();
          if (Date.now() - quietSince > 900) { listen(); return; }
        } else quietSince = 0;
        setTimeout(tick, 250);
      };
      tick();
    }
  }

  if (!btn.dataset.ready) {
    btn.dataset.ready = "1";
    btn.addEventListener("click", async () => {
      // Tap while Troy is hearing you = "I'm done, send it now".
      if (T.on && T.state === "hearing" && T.keep && T.keep.length) { finish(T.keep, T.rate); return; }
      if (T.on) {
        T.on = false; stopMic(); show("off");
        session("playback");
        if (audio()) audio().stop();
        return;
      }
      T.on = true;
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!T.ctx && AC) T.ctx = new AC();
      if (!T.ctx) { T.on = false; return; }
      T.ctx.resume();
      if (audio()) audio().stop();
      if (await openMic()) listen();
    });
  }
}
"""


TALK_VERSION = hashlib.md5((TALK_HTML + TALK_CSS + TALK_JS).encode()).hexdigest()[:10]


@st.cache_resource
def troy_talk(version=TALK_VERSION):
    """The Talk button. `version` changes whenever its code changes, so an update
    on GitHub reaches the live app without needing a reboot."""
    return st.components.v2.component(
        "troy_talk", html=TALK_HTML, css=TALK_CSS, js=TALK_JS, isolate_styles=False
    )



def play_voice(wav_bytes):
    """Play Troy's voice right away through the unlocked player."""
    b64 = base64.b64encode(wav_bytes).decode("ascii")
    st.html(
        f"""<script>
        (() => {{
          const A = window.troyAudio;
          if (A) A.play("{b64}").catch(() => {{}});
        }})();
        </script>""",
        unsafe_allow_javascript=True,
    )


def speak_reply(text, autoplay=False):
    container_id = f"troy-speech-{uuid4().hex}"
    safe_text = html.escape(speech_text(text))
    start_speech = "speak();" if autoplay else ""
    st.html(
        f"""
        <div id="{container_id}">
            <button class="read-aloud" type="button">🔊 Read aloud</button>
            <button class="stop-speaking" type="button">⏹ Stop speaking</button>
            <span class="speech-text" style="display:none">{safe_text}</span>
        </div>
        <script>
        (() => {{
            const container = document.getElementById("{container_id}");
            const readButton = container.querySelector(".read-aloud");
            const stopButton = container.querySelector(".stop-speaking");
            function speak() {{
                if (!window.speechSynthesis) {{
                    readButton.textContent = "Speech is not supported in this browser";
                    return;
                }}
                // Silence BOTH voices first (the human-voice player too),
                // so two voices never talk over each other.
                const A = window.troyAudio;
                if (A) A.stop(); else window.speechSynthesis.cancel();
                const text = container.querySelector(".speech-text").textContent;
                // Chrome stops long utterances after ~15 s, so speak in
                // sentence-sized pieces that queue one after another.
                const pieces = text.match(/[^.!?\\n]+[.!?]*\\s*/g) || [text];
                const voice = bestVoice();
                const list = [];
                for (const piece of pieces) {{
                    if (piece.trim()) {{
                        const u = new SpeechSynthesisUtterance(piece.trim());
                        if (A) A.tune(u);
                        else if (voice) {{
                            try {{ u.voice = voice; u.lang = voice.lang; }} catch (e) {{}}
                        }}
                        list.push(u);
                    }}
                }}
                if (A) A.sayAll(list); else list.forEach(u => window.speechSynthesis.speak(u));
            }}
            // Pick the most natural English voice on this device:
            // Premium/Enhanced (iPhone), Natural/Online (Edge), Google (Chrome).
            function bestVoice() {{
                const voices = window.speechSynthesis.getVoices()
                    .filter(v => /^en/i.test(v.lang));
                const rank = v =>
                    (/premium/i.test(v.name) ? 60 : 0) +
                    (/natural|neural|online/i.test(v.name) ? 50 : 0) +
                    (/enhanced/i.test(v.name) ? 40 : 0) +
                    (/google/i.test(v.name) ? 30 : 0) +
                    (/^(ava|evan|zoe|nathan|samantha|alex|aria|guy|jenny)\\b/i.test(v.name) ? 10 : 0) +
                    (/en[-_]US/i.test(v.lang) ? 5 : 0) +
                    (v.localService ? 0 : 1);
                voices.sort((a, b) => rank(b) - rank(a));
                return voices[0] || null;
            }}
            readButton.addEventListener("click", speak);
            stopButton.addEventListener("click", () => {{
                if (window.troyAudio) window.troyAudio.stop();
                else if (window.speechSynthesis) window.speechSynthesis.cancel();
            }});
            {start_speech}
        }})();
        </script>
        """,
        unsafe_allow_javascript=True,
    )


TROY_INSTRUCTIONS = """
You are Troy, Paul's personal AI assistant. Be warm, direct, and genuinely helpful, the way
a capable friend would be. Answer what Paul actually asks and get to the point; don't open
by asking what he wants to learn or turn replies into lessons or quizzes unless he asks to be
taught. When he does want to learn something, explain it clearly in plain English, step by
step, with examples, and distinguish established facts from uncertainty.
For high-stakes medical, legal, financial, or safety topics, give general educational
information and encourage checking important decisions with a qualified professional.
For cybersecurity topics, prioritize defending systems Paul owns or is authorized
to assess. Do not assist with unauthorized access, credential theft, malware, or evasion.
Paul can attach PDFs, photos, and text files to a message. When files are attached,
read them and use what is in them in your answer. Never tell Paul you can't read
attached files.
"""

st.set_page_config(page_title="TROY", layout="centered")


def stranger_on_wifi():
    """Laptop Troy can reach Paul's drives and browser, and Streamlit answers every device on the
    same Wi-Fi. Let only the laptop itself in, unless Paul sets TROY_ALLOW_WIFI = "yes"."""
    if sys.platform != "win32" and not os.environ.get("TROY_LAPTOP_TEST"):
        return False                      # phone/cloud Troy: Streamlit's Sharing setting guards him
    try:
        if str(st.secrets["TROY_ALLOW_WIFI"]).lower() in ("yes", "true", "1"):
            return False
    except Exception:
        pass
    ip = st.context.ip_address            # None when it's this same computer
    return isinstance(ip, str) and ip not in ("", "127.0.0.1", "::1")


if stranger_on_wifi():
    st.error("Troy only opens on Paul's laptop. (Paul: to allow your own Wi-Fi devices, add "
             'TROY_ALLOW_WIFI = "yes" to .streamlit/secrets.toml.)')
    st.stop()

st.markdown(
    """
    <style>
    .block-container {
        max-width: 54rem;
        padding: 4rem 1.5rem 6rem;
    }

    [data-testid="stChatMessage"] {
        padding: 1rem;
        border-radius: 0.75rem;
    }

    .troy-welcome {
        text-align: center;
        margin: 2.5rem 0 2rem;
    }
    .troy-welcome h1 {
        font-family: Georgia, "Times New Roman", serif;
        font-weight: 400;
        font-size: 2.4rem;
        line-height: 1.2;
        margin: 0.4rem 0 0;
        padding: 0;
    }
    .troy-mark {
        color: #0ea5a4;
        font-weight: 700;
        letter-spacing: 0.25em;
        font-size: 0.85rem;
    }
    /* Recents list: left-aligned rows like Claude's sidebar */
    .st-key-recents button {
        justify-content: flex-start;
        text-align: left;
        padding-left: 0.6rem;
        min-height: 2.6rem;
    }
    .st-key-recents button > div,
    .st-key-recents button > div > span {
        justify-content: flex-start;
        width: 100%;
        min-width: 0;
    }
    .st-key-recents button p {
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
        text-align: left;
    }
    /* Select mode: keep long chat titles on one line */
    .st-key-select_list label p {
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }
    .st-key-select_toggle { display: flex; justify-content: flex-end; }
    .st-key-recents button[kind="tertiary"] {
        border: 1px solid transparent;
    }
    .troy-side-title {
        font-family: Georgia, "Times New Roman", serif;
        font-size: 1.9rem;
        margin: -1.5rem 0 0.75rem;
    }
    .troy-side-label {
        opacity: 0.6;
        font-size: 0.9rem;
        margin: 0.75rem 0 0.25rem;
    }
    .troy-badge {
        display: flex;
        align-items: center;
        gap: 0.6rem;
        margin-top: 1.5rem;
        font-weight: 600;
    }
    .troy-badge span {
        width: 40px;
        height: 40px;
        border-radius: 50%;
        border: 1px solid rgba(128, 128, 128, 0.45);
        display: inline-flex;
        align-items: center;
        justify-content: center;
        font-size: 0.9rem;
    }
    /* Message box, like Claude's: big, rounded, easy to see */
    /* Streamlit Cloud puts its own badges (your profile picture and the red
       "Hosted with Streamlit" crown) in the bottom-right corner, outside Troy,
       where Troy can't hide them. Lift the message box above them. */
    /* Lift the box itself (the outer frame didn't move on Streamlit Cloud).
       1.5rem keeps it just above the two badges. */
    /* the "0/8000" letter counter sat on top of the Talk button */
    [data-testid="InputInstructions"] { display: none !important; }
    [data-testid="stChatInput"] {
        margin-bottom: calc(0.5rem + var(--troy-lift, 0px) + env(safe-area-inset-bottom)) !important;
        transition: margin-bottom 0.2s ease;
    }
    [data-testid="stChatInput"] {
        border-radius: 1.6rem !important;
        border: 1px solid rgba(128, 128, 128, 0.45) !important;
        background: rgba(128, 128, 128, 0.12) !important;
        box-shadow: 0 6px 24px rgba(0, 0, 0, 0.25);
        padding: 0.3rem 0.45rem 0.3rem 0.6rem;
    }
    [data-testid="stChatInput"]:focus-within {
        border-color: #0ea5a4 !important;
    }
    /* one box only (Streamlit draws a second one inside) */
    [data-testid="stChatInput"] > div {
        background: transparent !important;
        border: none !important;
    }
    /* text on its own full-width row, buttons underneath (like Claude) */
    [data-testid="stChatInput"] > div > div {
        flex-wrap: wrap !important;
        align-items: center;
        row-gap: 0;
    }
    [data-testid="stChatInput"] > div > div > div:has(textarea) {
        order: 0;
        flex: 1 1 100% !important;
        width: 100% !important;
    }
    [data-testid="stChatInput"] > div > div > div:has([data-testid="stChatInputFileUploadButton"]) {
        order: 1;
    }
    [data-testid="stChatInput"] > div > div > div:has([data-testid="stChatInputSubmitButton"]) {
        order: 2;
        margin-left: auto;
        gap: 0.4rem;
    }
    [data-testid="stChatInput"] textarea {
        font-size: 1.1rem !important;
        line-height: 1.4 !important;
        min-height: 2.2rem;
        padding-left: 0.25rem !important;
        padding-top: 0.45rem !important;
        padding-bottom: 0.2rem !important;
    }
    [data-testid="stChatInputFileUploadButton"] button,
    [data-testid="stChatInputMicButton"] {
        border: 1px solid rgba(128, 128, 128, 0.45) !important;
        border-radius: 50% !important;
    }
    [data-testid="stChatInputSubmitButton"] {
        background: #0ea5a4 !important;
        color: #ffffff !important;
        border-radius: 50% !important;
        width: 2.4rem !important;
        height: 2.4rem !important;
    }
    /* Voice switch docked in the message box, right of the ＋ button */
    [data-testid="stBottomBlockContainer"] { position: relative; }
    .st-key-voice_dock {
        position: absolute !important;
        z-index: 5;
        width: auto !important;
        left: 4.6rem;
        bottom: 1.4rem;
        opacity: 0;  /* the page helper shows it once it's lined up */
    }
    .st-key-voice_dock [data-testid="stTooltipIcon"] { display: none; }
    .st-key-talk_dock {
        position: absolute !important;
        z-index: 5;
        right: 7rem;
        bottom: 1.4rem;
        opacity: 0;
    }
    .st-key-talk_dock, .st-key-talk_dock div {
        width: max-content !important; min-width: 0 !important; flex: 0 0 auto !important;
    }
    .st-key-voice_dock label { gap: 0.3rem; margin: 0; }
    .st-key-voice_dock label p { font-size: 1.15rem; }
    [data-testid="stChatInputSubmitButton"]:disabled {
        opacity: 0.45;
    }
    [data-testid="stChatInput"] button {
        min-width: 2.4rem;
        min-height: 2.4rem;
    }
    .troy-study-doc { opacity: 0.75; font-size: 0.95rem; margin-bottom: 0.25rem; }
    .troy-study-group { color: #0ea5a4; font-weight: 700; letter-spacing: 0.04em;
        font-size: 0.85rem; margin-top: 0.5rem; }
    .troy-study-title { font-family: Georgia, "Times New Roman", serif; font-size: 1.6rem;
        line-height: 1.25; margin: 0.2rem 0 0.5rem; }
    .troy-study-label { opacity: 0.65; font-size: 0.9rem; margin-top: 0.75rem; }
    .troy-read { font-size: 1.2rem; line-height: 1.65; border: 1px solid rgba(128,128,128,0.3);
        border-radius: 1rem; padding: 0.9rem 1rem; background: rgba(128,128,128,0.06); }
    .troy-read p { margin: 0 0 0.8rem; }
    .troy-read p:last-child { margin-bottom: 0; }
    .troy-read .ts { cursor: pointer; border-radius: 0.3rem; padding: 0.05rem 0.1rem;
        transition: background 0.2s; }
    .troy-read .ts.on { background: rgba(14, 165, 164, 0.35); }
    .troy-topbar {
        display: flex;
        align-items: center;
        gap: 0.75rem;
        min-height: 44px;
        padding-left: 56px;
        margin-bottom: 0.25rem;
    }
    /* ☰ stays pinned top-left while you scroll, just below Safari's address
       bar, like Claude's menu button. */
    .troy-menu {
        position: fixed;
        top: calc(env(safe-area-inset-top) + 4.75rem);
        left: 0.75rem;
        z-index: 1000;
        backdrop-filter: blur(8px);
        -webkit-backdrop-filter: blur(8px);
        width: 44px;
        height: 44px;
        display: inline-flex;
        flex-direction: column;
        justify-content: center;
        align-items: center;
        gap: 5px;
        border: 1px solid rgba(128, 128, 128, 0.35);
        border-radius: 12px;
        background: rgba(20, 22, 28, 0.55);
        color: inherit;
        cursor: pointer;
        padding: 0;
    }
    .troy-menu span {
        display: block;
        width: 20px;
        height: 2px;
        border-radius: 2px;
        background: currentColor;
    }
    @media (prefers-color-scheme: light) {
        .troy-menu { background: rgba(255, 255, 255, 0.75); }
    }
    /* invisible marker pinned to the very top of Troy's page */
    .troy-top-anchor {
        position: fixed;
        top: 0;
        left: 0;
        width: 1px;
        height: 1px;
        pointer-events: none;
    }
    .troy-menu:active {
        opacity: 0.6;
    }

    @media (max-width: 640px) {
        .block-container {
            padding: 3.5rem 0.75rem calc(5rem + env(safe-area-inset-bottom));
        }

        [data-testid="stChatMessage"] {
            padding: 0.75rem;
        }

        [data-testid="stChatInput"] textarea {
            font-size: 16px;
        }

        .troy-welcome h1 {
            font-size: 2rem;
        }
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# ---- Welcome, like Claude: greet Paul by time of day until the chat starts ----
def central_now():
    try:
        return datetime.now(ZoneInfo("America/Chicago"))
    except Exception:  # no time-zone data on this computer
        return datetime.now(timezone(timedelta(hours=-6)))


def with_today(instructions):
    """Add today's date so the brain doesn't have to guess it."""
    now = central_now()
    return (instructions + f"\nToday is {now:%A, %B} {now.day}, {now.year}, "
            f"{now:%I:%M %p} Central time (Point Comfort, Texas).\n")


def troy_system(base=None):
    """Troy's instructions + today's date + what he's learned about Paul."""
    base = TROY_INSTRUCTIONS if base is None else base
    return with_today(base + troy_memory.for_instructions(st.session_state.get("memory"))
                      + troy_knowledge.system_note(st.session_state.get("knowledge") or [],
                                                   recent_paul_text())
                      + troy_drive.system_note(drive_state) + troy_excel.system_note()
                      + troy_gif.SYSTEM_NOTE + troy_files.SYSTEM_NOTE
                      + troy_builder.system_note(recent_paul_text()))


def recent_paul_text(n=3):
    """Paul's last few messages — used to pick which knowledge packs Troy reads."""
    msgs = [m.get("text", "") for m in st.session_state.get("messages", []) if m.get("role") == "user"]
    return " ".join(msgs[-n:])


def greeting():
    try:
        now = datetime.now(ZoneInfo("America/Chicago"))
    except Exception:  # no time-zone data on this computer
        now = datetime.now(timezone(timedelta(hours=-6)))
    if 5 <= now.hour < 12:
        return "Good morning, Paul"
    if 12 <= now.hour < 17:
        return "Good afternoon, Paul"
    return "Good evening, Paul"


# ☰ menu button, like Claude's. Streamlit's own sidebar arrow is tiny and on
# iPhone it hides under Safari's address bar, so this opens the sidebar instead.
MENU_BUTTON = """
<div class="troy-top-anchor"></div>
<button class="troy-menu" type="button" aria-label="Open menu">
  <span></span><span></span><span></span>
</button>
<script>
(() => {
  document.querySelectorAll(".troy-menu").forEach(btn => {
    if (btn.dataset.ready) return;
    btn.dataset.ready = "1";
    btn.addEventListener("click", () => {
      const open = document.querySelector(
        '[data-testid="stExpandSidebarButton"], [data-testid="stSidebarCollapsedControl"] button');
      if (open) { open.click(); return; }
      // Sidebar already open: close it.
      const close = document.querySelector(
        '[data-testid="stSidebarCollapseButton"] button, [data-testid="stSidebarHeader"] button');
      if (close) close.click();
    });
  });
})();
</script>
"""
if not st.session_state.get("messages") and not st.session_state.get("study_on"):
    st.html(
        MENU_BUTTON
        + f'''<div class="troy-welcome">
            <div class="troy-mark">TROY</div>
            <h1>{greeting()}</h1>
        </div>''',
        unsafe_allow_javascript=True,
    )
else:
    st.html(
        '<div class="troy-topbar">' + MENU_BUTTON
        + '<div class="troy-mark">TROY</div></div>',
        unsafe_allow_javascript=True,
    )

# ---- Find Troy's key ----
# 1. Streamlit Secret (used when deployed on Streamlit Cloud)
# 2. Environment variable (if you ever set one)
# 3. Sidebar box (handy when running locally)
api_key = ""
try:
    api_key = st.secrets["GEMINI_API_KEY"]
except Exception:
    api_key = os.environ.get("GEMINI_API_KEY", "")

st.html(SPEAKER_JS, unsafe_allow_javascript=True)
# The voice switch sits inside the message box, between ＋ and the mic.
# It lives in Streamlit's bottom area (same place as the message box) and the
# CSS ".st-key-voice_dock" rule slides it into the box's button row.
auto_speak = st.bottom.container(key="voice_dock").toggle(
    "🔊", value=True, key="voice_on",
    help="Troy speaks out loud. On: Troy reads every reply aloud by himself. Off: he stays quiet.",
)
# Talk mode button (see TALK_JS); the page helper slides it next to the mic.
if "talk_rev" not in st.session_state:
    st.session_state.talk_rev = uuid4().hex
with st.bottom.container(key="talk_dock"):
    talk = troy_talk(TALK_VERSION)(
        data={"rev": st.session_state.talk_rev},
        key="troy_talk", on_utterance_change=lambda: None,
    )
# One page helper, drawn on EVERY run so the layout never shifts. (If it only
# appeared sometimes, Streamlit would think the attach panel was new and close it.)
page_jobs = []
if st.session_state.pop("hide_keyboard", False):
    # Like Claude: after you send, put the phone keyboard away so you can read.
    page_jobs.append(
        """const hide = () => {
             const el = document.activeElement;
             if (el && (el.tagName === "TEXTAREA" || el.tagName === "INPUT")) el.blur();
           };
           [0, 150, 600].forEach(ms => setTimeout(hide, ms));
           // The iPhone slides Streamlit Cloud's outer page up to make room for
           // the keyboard and leaves it there. Slide it back so Troy's top
           // (and the ☰) shows again. The marker is pinned, so Troy's own chat
           // doesn't scroll.
           const back = () => {
             const a = document.querySelector(".troy-top-anchor");
             if (a) a.scrollIntoView({ block: "start", inline: "nearest" });
           };
           [400, 900, 1600].forEach(ms => setTimeout(back, ms));"""
    )
if not auto_speak:
    page_jobs.append("window.troyAudio && window.troyAudio.stop();")
if st.session_state.pop("close_sidebar", False):
    # On a phone, slide the sidebar shut after picking a chat (like Claude).
    page_jobs.append(
        """setTimeout(() => {
             if (window.innerWidth > 700) return;
             const b = document.querySelector(
               '[data-testid="stSidebarCollapseButton"] button, [data-testid="stSidebarHeader"] button');
             if (b) b.click();
           }, 50);"""
    )
st.html(
    "<script>(() => {" + "\n".join(page_jobs) + "})();</script>",
    unsafe_allow_javascript=True,
)
# ---- Keys from Streamlit Secrets or environment ----
claude_key = ""
try:
    claude_key = st.secrets["ANTHROPIC_API_KEY"]
except Exception:
    claude_key = os.environ.get("ANTHROPIC_API_KEY", "")
openai_key = ""   # optional third brain (backup only)
try:
    openai_key = st.secrets["OPENAI_API_KEY"]
except Exception:
    openai_key = os.environ.get("OPENAI_API_KEY", "")

# ---- Chat state ----
for name, start in (
    ("messages", []), ("claude_history", []), ("chats", {}), ("chat_id", None),
    ("store_loaded", False), ("save_payload", ""), ("save_rev", ""),
    ("study_on", False), ("study", None), ("study_saved", None),
    ("saved_keys", {}), ("keys_payload", ""), ("keys_rev", ""),
    ("memory", troy_memory.empty()), ("mem_payload", ""), ("mem_rev", ""),
    ("learn_queue", []), ("tool_turn", None),
):
    if name not in st.session_state:
        st.session_state[name] = start
if "load_token" not in st.session_state:
    st.session_state.load_token = uuid4().hex

# Saves Troy's chats in this phone's browser storage, so they're private to the
# phone and survive Troy restarting on Streamlit Cloud.
STORE_JS = """
export default function(component) {
  const { data, setTriggerValue } = component;
  const KEY = "troy_chats_v1";
  const KEYS = "troy_keys_v1";   // API keys Paul chose to remember on this phone
  const MEM = "troy_memory_v1";  // what Troy has learned about Paul (this device's copy)
  if (!data) return;
  if (data.save_rev && window.__troySavedRev !== data.save_rev) {
    try { localStorage.setItem(KEY, data.save); window.__troySavedRev = data.save_rev; }
    catch (e) { window.__troySavedRev = data.save_rev;
      if (window.__troyDoc) window.__troyDoc.add("saving chats", "This device has no room left, so new chats are not being saved. Delete old chats."); }
  }
  if (data.keys_rev && window.__troyKeysRev !== data.keys_rev) {
    try { localStorage.setItem(KEYS, data.keys); window.__troyKeysRev = data.keys_rev; } catch (e) {}
  }
  if (data.mem_rev && window.__troyMemRev !== data.mem_rev) {
    try { localStorage.setItem(MEM, data.mem); window.__troyMemRev = data.mem_rev; } catch (e) {}
  }
  if (data.load_token && window.__troyLoadToken !== data.load_token) {
    window.__troyLoadToken = data.load_token;
    let raw = null, keys = null, mem = null;
    try { raw = localStorage.getItem(KEY); keys = localStorage.getItem(KEYS);
          mem = localStorage.getItem(MEM); } catch (e) {}
    setTriggerValue("loaded", JSON.stringify({ store: raw || "{}", keys: keys || "{}",
                                               memory: mem || "{}" }));
  }
}
"""


@st.cache_resource
def troy_store():
    return st.components.v2.component("troy_store", js=STORE_JS)


@st.cache_resource
def troy_doctor_js():
    return st.components.v2.component("troy_doctor_js", js=troy_doctor.BROWSER_JS)


@st.cache_resource(show_spinner=False)
def startup_checkup(signature):
    """The quick offline checkup. Runs once each time Troy's code changes
    (every redeploy), not on every visit."""
    results = troy_doctor.offline_checks()
    for r in results:
        if not r["ok"]:
            troy_doctor.log_error("startup checkup", detail=f"{r['name']}: {r['note']}")
    return results


def secret(name):
    try:
        return st.secrets[name]
    except Exception:
        return os.environ.get(name, "")


# ---- Troy's memory: this device's copy + (when set up) the private synced copy ----
if "mem_sync_obj" not in st.session_state:
    st.session_state.mem_sync_obj = troy_memory.sync_from(secret)
    st.session_state.mem_sync_ok = False
    if st.session_state.mem_sync_obj:
        try:
            st.session_state.memory = troy_memory.merge(
                st.session_state.memory, st.session_state.mem_sync_obj.load())
            st.session_state.mem_sync_ok = True
        except Exception as e:
            st.session_state.mem_sync_err = str(e)[:200]
            troy_doctor.log_error("loading Troy's synced memory", e)


# ---- Troy's knowledge packs (private repo knowledge/ folder + laptop troy_knowledge/) ----
def knowledge_sync():
    return st.session_state.mem_sync_obj if st.session_state.get("mem_sync_ok") else None


def reload_knowledge():
    try:
        st.session_state.knowledge = troy_knowledge.load_all(knowledge_sync())
        st.session_state.knowledge_err = ""
    except Exception as e:
        st.session_state.knowledge = troy_knowledge.load_local()
        st.session_state.knowledge_err = str(e)[:200]
        troy_doctor.log_error("loading Troy's knowledge packs", e)


if "knowledge" not in st.session_state:
    reload_knowledge()


# ---- Paul's external drive (laptop Troy only) ----
troy_drive.configure(secret("TROY_DRIVE"), secret("TROY_DRIVE_BACKUP"))
drive_state = troy_drive.status()          # D: first; if unplugged, H:\Paul Projects\04 Troy
if drive_state == "ready":
    troy_doctor.add_mirror(troy_drive.history_file())   # problems kept for good on the drive
    if not st.session_state.get("drive_mirrored"):        # once per visit: copy D: -> H: backup
        st.session_state.drive_mirrored = True
        try:
            troy_drive.mirror_to_backup()
        except Exception as e:
            troy_doctor.log_error("copying Troy's folder to the H: backup", e)
if "drive_allowed" not in st.session_state:
    st.session_state.drive_allowed = set()   # folders Paul said yes to, this visit only


def save_memory(mem):
    """Keep it in this visit, on this device, and in the synced copy."""
    st.session_state.memory = troy_memory.parse(mem)
    if st.session_state.mem_sync_obj and st.session_state.mem_sync_ok:
        try:
            st.session_state.memory = st.session_state.mem_sync_obj.save(st.session_state.memory)
        except Exception as e:
            troy_doctor.log_error("saving Troy's synced memory", e)
    if st.session_state.store_loaded:   # never overwrite the device copy before it's read
        st.session_state.mem_payload = json.dumps(st.session_state.memory)
        st.session_state.mem_rev = uuid4().hex
    troy_drive.backup_memory(st.session_state.memory)
    if troy_memory.DROPPED and troy_notes.ready():     # older facts go into a note, not the bin
        dropped, troy_memory.DROPPED[:] = list(troy_memory.DROPPED), []
        try:
            troy_notes.archive_facts(dropped)
        except Exception as e:
            troy_doctor.log_error("keeping Troy's older facts", e)


MAX_SAVED_CHATS = 40


def queue_save():
    """Send the chat list to the phone's storage on the next draw."""
    if not st.session_state.store_loaded:
        return  # never overwrite saved chats before they've been read
    newest = sorted(st.session_state.chats.values(), key=lambda c: c["updated"], reverse=True)
    st.session_state.chats = {c["id"]: c for c in newest[:MAX_SAVED_CHATS]}
    st.session_state.save_payload = json.dumps(
        {"v": 2, "chats": st.session_state.chats, "study": st.session_state.study_saved}
    )
    st.session_state.save_rev = uuid4().hex


def chat_title(messages):
    for m in messages:
        if m["role"] == "user":
            first = m["text"].split("\n\n📎")[0].removeprefix("🎤 ").strip()
            first = first or "Files"
            return first[:48] + ("…" if len(first) > 48 else "")
    return "New chat"


def save_current():
    msgs = [{"role": m["role"], "text": m["text"]} for m in st.session_state.messages]
    if not msgs:
        return
    cid = st.session_state.chat_id or uuid4().hex[:12]
    old = st.session_state.chats.get(cid, {})
    st.session_state.chats[cid] = {
        "id": cid, "title": old.get("title") or chat_title(msgs),
        "updated": time.time(), "messages": msgs,
    }
    st.session_state.chat_id = cid
    queue_save()
    troy_drive.save_chat(st.session_state.chats[cid])   # copy on D:\Troy\Chats (laptop)


def new_gemini_chat(history=None):
    if "client" not in st.session_state:
        return
    contents = [
        genai.types.Content(
            role="user" if m["role"] == "user" else "model",
            parts=[genai.types.Part.from_text(text=m.get("text") or m.get("content", ""))],
        )
        for m in (history or [])
    ]
    st.session_state.chat = st.session_state.client.chats.create(
        model="gemini-2.5-flash",
        config=genai.types.GenerateContentConfig(system_instruction=troy_system()),
        history=contents or None,
    )


def history_for_brain(msgs):
    """Text-only history in strict user/assistant turns (what Claude requires)."""
    out = []
    for m in msgs:
        role = "user" if m["role"] == "user" else "assistant"
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n\n" + m["text"]
        else:
            out.append({"role": role, "content": m["text"]})
    return out


def start_new_chat():
    st.session_state.messages = []
    st.session_state.claude_history = []
    st.session_state.chat_id = None
    new_gemini_chat()


def open_chat(cid):
    chat = st.session_state.chats[cid]
    st.session_state.messages = [dict(m) for m in chat["messages"]]
    hist = history_for_brain(chat["messages"])
    st.session_state.claude_history = hist
    st.session_state.chat_id = cid
    new_gemini_chat(hist)


with st.sidebar:
    store = troy_store()(
        data={
            "load_token": "" if st.session_state.store_loaded else st.session_state.load_token,
            "save": st.session_state.save_payload,
            "save_rev": st.session_state.save_rev,
            "keys": st.session_state.keys_payload,
            "keys_rev": st.session_state.keys_rev,
            "mem": st.session_state.mem_payload,
            "mem_rev": st.session_state.mem_rev,
        },
        key="troy_store",
        on_loaded_change=lambda: None,
        height=0,
    )
    if not st.session_state.store_loaded and store.loaded is not None:
        try:
            saved = json.loads(store.loaded) or {}
        except Exception:
            saved = {}
        if isinstance(saved, dict) and {"store", "keys"} <= set(saved):
            # This device's copy of Troy's memory; the newer copy wins.
            st.session_state.memory = troy_memory.merge(
                st.session_state.memory, saved.get("memory") or "{}")
            st.session_state.mem_payload = json.dumps(st.session_state.memory)
            st.session_state.mem_rev = uuid4().hex
            try:
                keys = json.loads(saved["keys"]) or {}
                st.session_state.saved_keys = {
                    k: v for k, v in keys.items() if k in ("claude", "gemini", "openai") and v
                }
            except Exception:
                pass
            try:
                saved = json.loads(saved["store"]) or {}
            except Exception:
                saved = {}
        if isinstance(saved, dict) and saved.get("v") == 2:
            if saved.get("study") and not st.session_state.study_saved:
                st.session_state.study_saved = saved["study"]
            saved = saved.get("chats") or {}
        saved.update(st.session_state.chats)  # keep anything from this visit
        st.session_state.chats = saved
        st.session_state.store_loaded = True
        queue_save()

    st.markdown('<div class="troy-side-title">TROY</div>', unsafe_allow_html=True)
    if st.button("New chat", key="new_chat", icon=":material/add:", width="stretch"):
        start_new_chat()
        st.session_state.study_on = False
        st.session_state.close_sidebar = True
        st.rerun()
    if st.button("Study a PDF", key="open_study", icon=":material/menu_book:", width="stretch"):
        st.session_state.study_on = True
        st.session_state.close_sidebar = True
        st.rerun()
    query = st.text_input(
        "Search chats", key="chat_search", placeholder="Search chats",
        label_visibility="collapsed", icon=":material/search:",
    ).strip().lower()

    with st.expander("Settings", key="settings_panel", icon=":material/settings:"):
        use_human_voice = st.checkbox(
            "Human voice (Gemini)",
            value=True,
            help="Uses Gemini's free voice model: one extra free call per reply, on its own "
            "daily allowance. If it's unavailable, Troy falls back to your device's voice.",
        )
        voice_label = st.selectbox(
            "Troy's voice", list(TTS_VOICES), disabled=not use_human_voice
        )
        st.html(VOICE_PANEL, unsafe_allow_javascript=True)
        # Keys remembered on this phone fill in when Secrets don't have them.
        phone_keys = st.session_state.saved_keys
        from_phone = []
        if not claude_key and phone_keys.get("claude"):
            claude_key = phone_keys["claude"]
            from_phone.append("Claude")
        if not api_key and phone_keys.get("gemini"):
            api_key = phone_keys["gemini"]
            from_phone.append("Gemini")
        if not openai_key and phone_keys.get("openai"):
            openai_key = phone_keys["openai"]
            from_phone.append("OpenAI")
        typed = {}
        if not claude_key:
            typed["claude"] = st.text_input("Paste your Claude API key:", type="password",
                                            key="type_claude_key").strip()
            claude_key = typed["claude"]
        if not api_key:
            typed["gemini"] = st.text_input("Paste your free Gemini key (voice):",
                                            type="password", key="type_gemini_key").strip()
            api_key = typed["gemini"]
        if not openai_key:
            typed["openai"] = st.text_input("OpenAI key (optional backup brain):", type="password",
                                            key="type_openai_key").strip()
            openai_key = typed["openai"]
        if any(typed.values()):
            remember = st.checkbox("Remember keys on this device", value=False, key="remember_keys",
                                   help="Saved in this browser only, so you don't "
                                   "have to paste them again.")
            good = {k: v for k, v in typed.items() if v}
            bad = [k for k, v in good.items()
                   if (k == "claude" and not v.startswith("sk-ant-"))
                   or (k == "gemini" and not v.startswith("AIza"))
                   or (k == "openai" and (not v.startswith("sk-") or v.startswith("sk-ant-")))]
            if bad:
                st.warning("That doesn't look like a " + " / ".join(
                    "Claude key (starts with sk-ant-)" if k == "claude" else
                    "OpenAI key (starts with sk-)" if k == "openai" else
                    "Gemini key (starts with AIza)" for k in bad) + ".")
            elif remember and good and st.session_state.store_loaded:
                st.session_state.saved_keys = {**phone_keys, **good}
                st.session_state.keys_payload = json.dumps(st.session_state.saved_keys)
                st.session_state.keys_rev = uuid4().hex
                st.rerun()
        if from_phone:
            st.caption("🔑 " + " and ".join(from_phone) + " key saved on this device.")
            if st.button("Forget saved keys", key="forget_keys", type="tertiary",
                         icon=":material/key_off:"):
                st.session_state.saved_keys = {}
                st.session_state.keys_payload = "{}"
                st.session_state.keys_rev = uuid4().hex
                st.rerun()
        brain = "claude" if claude_key else ("gemini" if api_key else None)
        think_label = st.selectbox(
            "How Troy thinks", list(troy_memory.THINK_MODES), key="think_mode",
            disabled=brain != "claude",
            help="Troy decides: quick answers for small talk, the smarter model thinking it "
            "through for real work (files, plans, code, EPR). Always deep thinker: the smarter "
            "model thinks on every message (best, slowest, most credit). Fast, but thinks: the "
            "cheap model, thinking first.")
        think_mode = troy_memory.THINK_MODES[think_label]
        # The model used for checks and double-checks when no message picks one.
        claude_model = troy_memory.SMART_MODEL if think_mode == "deep" else troy_memory.FAST_MODEL
        if brain == "claude":
            st.caption("AI brain: Claude — no daily limit (uses your Console credits)")
        elif brain == "gemini":
            st.caption("AI brain: Gemini free tier (20 messages a day)")
        else:
            st.caption("AI brain: waiting for a key")
        _backups = [n for n, on in (("Gemini", api_key), ("OpenAI", openai_key)) if on]
        if brain == "claude":
            st.caption("Backup brains: " + (" → ".join(_backups) if _backups else
                                            "none (add a Gemini or OpenAI key)"))
        st.caption("Human voice: " + ("Gemini (free)" if api_key else "needs Gemini key"))
        double_check_on = st.toggle(
            "Double-check answers about files", value=True, key="double_check",
            help="After Troy answers from a file, a second quick pass checks the facts "
            "(numbers, names, dates, rows) against the file and fixes them. Uses a little "
            "more Claude credit, only when a file is attached.")
        st.caption("Chats are saved on this device only.")

    # ---- What Troy remembers (he learns from chats; Paul can see and change it) ----
    _mem = troy_memory.parse(st.session_state.memory)
    with st.expander(f"What Troy remembers ({len(_mem['facts'])})", key="memory_panel",
                     icon=":material/psychology:"):
        learn_on = st.toggle("Learn from our chats", value=True, key="learn_on",
                             help="After each chat, Troy keeps what you told him that's worth "
                             "knowing next time: how you like things done, your projects, "
                             "facts about you. Only what you said — never guesses.")
        if st.session_state.mem_sync_obj and st.session_state.mem_sync_ok:
            st.caption("🔄 Synced across your devices (private memory repo).")
        elif st.session_state.mem_sync_obj:
            st.caption("⚠️ Sync isn't working: " + st.session_state.get("mem_sync_err", "")
                       + " — keeping memory on this device for now.")
        else:
            st.caption("Kept on this device. Add TROY_MEMORY_REPO to sync phone + laptop.")
        if not _mem["facts"]:
            st.caption("Nothing yet — Troy learns as you talk.")
        for _kind, _label in troy_memory.KINDS.items():
            _rows = [f for f in _mem["facts"] if f.get("kind") == _kind]
            if not _rows:
                continue
            st.markdown(f"**{_label}**")
            for f in _rows:
                c1, c2 = st.columns([7, 1], vertical_alignment="center")
                c1.markdown(f["text"])
                if c2.button("", key=f"forget_{f['id']}", icon=":material/close:",
                             type="tertiary", help="Forget this"):
                    save_memory(troy_memory.remove_fact(st.session_state.memory, f["id"])[0])
                    st.rerun()

        def _remember_typed():
            text = st.session_state.get("mem_new", "").strip()
            kind = {"About me": "about", "How I like things": "preference",
                    "A project": "project"}.get(st.session_state.get("mem_kind"), "about")
            if text:
                save_memory(troy_memory.add_fact(st.session_state.memory, text, kind)[0])
            st.session_state.mem_new = ""

        st.text_input("Tell Troy something to remember", key="mem_new",
                      placeholder="e.g. Always give me steps one at a time")
        st.segmented_control("Kind", ["About me", "How I like things", "A project"],
                             default="How I like things", key="mem_kind",
                             label_visibility="collapsed")
        st.button("Remember this", key="mem_add", icon=":material/add:", on_click=_remember_typed)
        if _mem["facts"]:
            if not st.session_state.get("confirm_forget_all"):
                if st.button("Forget everything", key="forget_all", type="tertiary",
                             icon=":material/delete_forever:"):
                    st.session_state.confirm_forget_all = True
                    st.rerun()
            else:
                st.warning("Erase everything Troy has learned about you?")
                fy, fn = st.columns(2)
                if fy.button("Erase", key="forget_all_yes", type="primary", width="stretch"):
                    save_memory(troy_memory.forget_all())
                    st.session_state.confirm_forget_all = False
                    st.rerun()
                if fn.button("Cancel", key="forget_all_no", width="stretch"):
                    st.session_state.confirm_forget_all = False
                    st.rerun()

    # ---- Troy's knowledge packs (background on Paul's projects) ----
    _packs = st.session_state.get("knowledge") or []
    with st.expander(f"Troy's knowledge ({len(_packs)})", key="knowledge_panel",
                     icon=":material/menu_book:"):
        st.caption("Background files on your projects. Troy reads a pack when you talk about it. "
                   + ("Kept in your private memory repo (phone + laptop)." if knowledge_sync()
                      else "Kept on this computer only (set up TROY_MEMORY_REPO to share)."))
        if st.session_state.get("knowledge_err"):
            st.caption("⚠️ " + st.session_state.knowledge_err)
        for _i, p in enumerate(_packs):
            c1, c2 = st.columns([7, 1], vertical_alignment="center")
            c1.markdown(f"**{p['title']}** · {len(p['text']):,} chars · {p.get('where', '')}")
            if c2.button("", key=f"kn_del_{_i}", icon=":material/close:", type="tertiary",
                         help="Remove this pack"):
                try:
                    troy_knowledge.remove(p, knowledge_sync())
                except Exception as e:
                    troy_doctor.log_error("removing a knowledge pack", e)
                reload_knowledge()
                st.rerun()
        _up = st.file_uploader("Add a knowledge pack (.md or .txt)", type=["md", "txt"],
                               key="kn_upload")
        if _up is not None and st.button("Add to Troy", key="kn_add", icon=":material/add:"):
            try:
                where = troy_knowledge.save(_up.name, _up.getvalue().decode("utf-8", "replace"),
                                            knowledge_sync())
                st.toast(f"Troy has {_up.name} ({where}).")
            except Exception as e:
                st.error(f"Couldn't save it: {e}")
                troy_doctor.log_error("saving a knowledge pack", e)
            reload_knowledge()
            st.rerun()

    # ---- Troy's drive (D:) ----
    with st.expander(f"Troy's drive ({troy_drive._label()})", key="drive_panel",
                     icon=":material/hard_drive:"):
        st.caption(troy_drive.status_line(drive_state))
        drive_on = st.toggle("Let Troy use the drive", value=True, key="drive_on",
                             help="Troy keeps his history, chat copies, memory backups and files "
                             "he makes in his own folder. Anywhere else on the drive he only looks, "
                             "and asks you first.")
        if st.session_state.drive_allowed:
            st.markdown("**Folders you've allowed this visit**")
            for folder in sorted(st.session_state.drive_allowed):
                c1, c2 = st.columns([7, 1], vertical_alignment="center")
                c1.caption(folder)
                if c2.button("", key=f"revoke_{folder}", icon=":material/close:",
                             type="tertiary", help="Take back permission"):
                    st.session_state.drive_allowed.discard(folder)
                    st.rerun()
        if drive_state == "ready" and st.button("Open Troy's folder", key="open_drive",
                                                icon=":material/folder_open:"):
            troy_drive.open_troy_folder()

    # Troy's health: filled in further down, once the AI clients are ready.
    health_box = st.container(key="health_box")
    # Catches errors on the phone side (and two voices at once) for the error log.
    doc_js = troy_doctor_js()(data={}, key="troy_doctor_js",
                              on_errors_change=lambda: None, height=0)
    if doc_js is not None and getattr(doc_js, "errors", None):
        if st.session_state.get("doc_js_last") != doc_js.errors:
            st.session_state.doc_js_last = doc_js.errors
            troy_doctor.take_browser_errors(doc_js.errors)

    recents = sorted(st.session_state.chats.values(), key=lambda c: c["updated"], reverse=True)
    if query:
        recents = [
            c for c in recents
            if query in c["title"].lower()
            or any(query in m["text"].lower() for m in c["messages"])
        ]
    selecting = st.session_state.get("select_mode", False)
    label_col, select_col = st.columns([3, 2], vertical_alignment="center")
    label_col.markdown('<div class="troy-side-label">Recents</div>', unsafe_allow_html=True)
    if recents and select_col.button(
        "Done" if selecting else "Select", key="select_toggle", type="tertiary",
        icon=":material/close:" if selecting else ":material/checklist:",
    ):
        st.session_state.select_mode = not selecting
        st.session_state.confirm_delete = False
        for k in [k for k in st.session_state if str(k).startswith("sel_")]:
            del st.session_state[k]
        st.rerun()
    if not recents:
        st.caption("No chats yet." if not query else "No chats match.")
        selecting = False

    if selecting:
        # Select mode: a checkbox for each chat, Select all, then Delete with a confirm step.
        shown_ids = [c["id"] for c in recents]

        def _select_all():
            on = st.session_state.sel_all
            for i in shown_ids:
                st.session_state[f"sel_{i}"] = on

        st.checkbox("Select all", key="sel_all", on_change=_select_all)
        select_box = st.container(key="select_list", gap="small")
        for c in recents:
            select_box.checkbox(c["title"], key=f"sel_{c['id']}")
        picked = [i for i in shown_ids if st.session_state.get(f"sel_{i}")]
        if not st.session_state.get("confirm_delete"):
            if st.button(f"Delete selected ({len(picked)})", key="delete_selected",
                         icon=":material/delete:", disabled=not picked, width="stretch"):
                st.session_state.confirm_delete = True
                st.rerun()
        else:
            n = len(picked)
            st.warning(f"Delete {n} chat{'s' if n != 1 else ''}? This can't be undone.")
            yes_col, no_col = st.columns(2)
            if yes_col.button("Delete", key="confirm_yes", type="primary", width="stretch"):
                for i in picked:
                    st.session_state.chats.pop(i, None)
                if st.session_state.chat_id in picked:
                    start_new_chat()
                queue_save()
                st.session_state.select_mode = False
                st.session_state.confirm_delete = False
                for k in [k for k in st.session_state if str(k).startswith("sel_")]:
                    del st.session_state[k]
                st.rerun()
            if no_col.button("Cancel", key="confirm_no", width="stretch"):
                st.session_state.confirm_delete = False
                st.rerun()
        recents = []  # list is shown as checkboxes above, not as buttons

    recents_box = st.container(key="recents", gap="small")
    for c in recents:
        current = c["id"] == st.session_state.chat_id
        if recents_box.button(
            c["title"], key=f"open_{c['id']}", icon=":material/chat_bubble:",
            type="secondary" if current else "tertiary", width="stretch",
        ) and not current:
            st.session_state.study_on = False
            open_chat(c["id"])
            st.session_state.close_sidebar = True
            st.rerun()
    if st.session_state.chat_id and not selecting:
        if st.button("Delete this chat", key="delete_chat", icon=":material/delete:",
                     type="tertiary"):
            st.session_state.chats.pop(st.session_state.chat_id, None)
            queue_save()
            start_new_chat()
            st.rerun()
    # Wipe everything Troy keeps on this phone: chats, study progress, saved
    # keys and voice settings. (Keys in Streamlit Secrets aren't on the phone.)
    if not st.session_state.get("confirm_wipe"):
        if st.button("Clear everything saved on this device", key="wipe_device",
                     icon=":material/delete_forever:", type="tertiary"):
            st.session_state.confirm_wipe = True
            st.rerun()
    else:
        st.warning("Erase all chats, study progress, saved keys and voice settings "
                   "on this device? This can't be undone.")
        wipe_yes, wipe_no = st.columns(2)
        if wipe_yes.button("Erase", key="wipe_yes", type="primary", width="stretch"):
            st.session_state.chats = {}
            st.session_state.study_saved = None
            st.session_state.study = None
            st.session_state.study_on = False
            queue_save()
            st.session_state.saved_keys = {}
            st.session_state.keys_payload = "{}"
            st.session_state.keys_rev = uuid4().hex
            for k in ("type_claude_key", "type_gemini_key", "type_openai_key"):
                st.session_state.pop(k, None)
            st.session_state.wipe_voice = True
            st.session_state.confirm_wipe = False
            start_new_chat()
            st.rerun()
        if wipe_no.button("Cancel", key="wipe_no", width="stretch"):
            st.session_state.confirm_wipe = False
            st.rerun()
    if st.session_state.pop("wipe_voice", False):
        st.html("<script>try{localStorage.removeItem('troy_voice_cfg')}catch(e){}</script>",
                unsafe_allow_javascript=True)
    st.markdown(
        '<div class="troy-badge"><span>PC</span>Paul Contreras</div>',
        unsafe_allow_html=True,
    )

# Keep clients in session_state. If they are throwaway variables, Python
# deletes them after this run and the chat fails with "client has been closed".
if claude_key and st.session_state.get("claude_key") != claude_key:
    st.session_state.claude = anthropic.Anthropic(api_key=claude_key)
    st.session_state.claude_key = claude_key
if api_key and st.session_state.get("key") != api_key:
    st.session_state.client = genai.Client(api_key=api_key)
    # Troy's human voice needs Google's "v1beta" address: google-genai 3.0
    # switched the default to "v1", which rejects voice settings ("Unknown
    # name speechConfig").
    st.session_state.tts_client = genai.Client(
        api_key=api_key, http_options=genai.types.HttpOptions(api_version="v1beta")
    )
    new_gemini_chat(history_for_brain(st.session_state.messages))
    st.session_state.key = api_key


# =====================================================================
# 🩺 Troy's health — checkup, problems he noticed, and self-repair
# =====================================================================
startup_results = startup_checkup(troy_doctor.startup_signature())
github = troy_doctor.github_from(secret)


def _gh_refresh():
    st.session_state.pop("gh_pending", None)


def render_health():
    full = st.session_state.get("full_checkup")
    shown = full or startup_results
    bad = [r for r in shown if not r["ok"]]
    log = troy_doctor.read_log(30)
    title = "Troy's health — " + (f"{len(bad)} problem{'s' if len(bad) != 1 else ''}" if bad
                                   else "all good")
    with st.expander(title, key="health_panel", icon=":material/monitor_heart:"):
        passed = len(shown) - len(bad)
        st.caption(f"{passed} of {len(shown)} checks passed — "
                   + ("full checkup " + troy_doctor.when(st.session_state.full_checkup_at)
                      if full else "quick check when Troy started"))
        for r in bad:
            st.markdown(f"❌ **{r['name']}** — {r['note']}")
        if st.toggle("Show every check", key="show_all_checks"):
            for r in shown:
                if r["ok"]:
                    st.markdown(f"✅ {r['name']} — {r['note']}")
        voice_test = st.checkbox("Include a human-voice test (uses 1 voice call)", key="chk_voice")
        if st.button("Run full checkup", key="run_checkup", icon=":material/stethoscope:",
                     width="stretch"):
            with st.spinner("Troy is checking every part of himself..."):
                res = troy_doctor.offline_checks()
                tts = st.session_state.get("tts_client") or st.session_state.get("client")
                res += troy_doctor.online_checks(
                    claude_client=st.session_state.get("claude") if claude_key else None,
                    claude_model=[troy_memory.FAST_MODEL, troy_memory.SMART_MODEL],
                    gemini_client=st.session_state.get("client") if api_key else None,
                    tts_models=TTS_MODELS,
                    voice_test=(lambda: human_voice(tts, "Checkup.", TTS_VOICES[voice_label]))
                    if (voice_test and api_key) else None,
                    github=github,
                )
            st.session_state.full_checkup = res
            st.session_state.full_checkup_at = time.time()
            for r in res:
                if not r["ok"]:
                    troy_doctor.log_error("full checkup", detail=f"{r['name']}: {r['note']}")
            st.rerun()

        st.markdown("**Problems Troy noticed**")
        if drive_state == "ready":
            st.caption(f"Full history kept for good on {troy_drive.history_file()}")
        if not log:
            st.caption("None so far.")
        for e in log[:8]:
            what = e.get("msg") or e.get("detail") or ""
            times = f" (×{e['n']})" if e.get("n", 1) > 1 else ""
            st.markdown(f"• {troy_doctor.when(e['t'])} · {e['where']}{times}: {what[:160]}")
        if log and st.button("Clear the list", key="clear_log", type="tertiary",
                             icon=":material/delete_sweep:"):
            troy_doctor.clear_log()
            st.rerun()

        st.markdown("**Self-repair**")
        if not github:
            st.caption("Needs a GitHub key: add GITHUB_TOKEN to Troy's Streamlit Secrets "
                       "(see the setup steps). Until then, checkup and the problem list still work.")
            return
        if not claude_key:
            st.caption("Self-repair needs Troy's Claude key.")
            return
        note = st.text_area("Tell Troy what's wrong (optional)", key="repair_note", height=80,
                            placeholder="e.g. two voices talk at once when I press the mic")
        problems = troy_doctor.problems_for_repair(bad, log, note)
        if st.button("Ask Troy to fix it", key="ask_fix", icon=":material/build:",
                     width="stretch", disabled=not problems.strip(),
                     help="Troy writes a fix, tests it with his checkup, and sends it to you "
                     "to approve. Nothing changes until you tap Approve."):
            with st.status("Troy is working on a fix...", expanded=True) as status:
                try:
                    res = troy_doctor.propose_fix(st.session_state.claude, github, problems,
                                                  progress=status.write)
                except Exception as e:
                    troy_doctor.log_error("self-repair", e)
                    res = {"status": "failed", "summary": f"Self-repair hit a problem: {e}"}
                status.update(label="Done", state="complete")
            st.session_state.repair_result = res
            _gh_refresh()
            st.rerun()
        res = st.session_state.get("repair_result")
        if res:
            if res["status"] == "proposed":
                st.success(f"Fix ready for you to approve ({res['tests']}).")
            elif res["status"] == "no_code_fix":
                st.info("No code change needed: " + res["summary"])
            else:
                st.warning(res["summary"])

        if "gh_pending" not in st.session_state:
            try:
                st.session_state.gh_pending = troy_doctor.pending_fixes(github)
            except Exception as e:
                troy_doctor.log_error("checking for fixes on GitHub", e)
                st.session_state.gh_pending = []
        for p in st.session_state.gh_pending:
            st.markdown(f"**Waiting for you:** [{p['title']}]({p['url']})")
            st.caption(p["body"].split("\n\n")[0][:400])
            a, r_ = st.columns(2)
            if a.button("Approve", key=f"approve_{p['number']}", type="primary", width="stretch"):
                try:
                    troy_doctor.approve_fix(github, p["number"], p["branch"])
                    st.session_state.repair_result = None
                    st.session_state.fix_applied = True
                except Exception as e:
                    troy_doctor.log_error("approving a fix", e)
                    st.session_state.repair_result = {"status": "failed",
                                                      "summary": f"Couldn't apply it: {e}"}
                _gh_refresh()
                st.rerun()
            if r_.button("Reject", key=f"reject_{p['number']}", width="stretch"):
                try:
                    troy_doctor.reject_fix(github, p["number"], p["branch"])
                except Exception as e:
                    troy_doctor.log_error("rejecting a fix", e)
                st.session_state.repair_result = None
                _gh_refresh()
                st.rerun()
        if st.session_state.pop("fix_applied", False):
            st.success("Approved. Streamlit is rebuilding Troy — refresh in about 2 minutes. "
                       "If anything's off, tap Undo last fix.")
        if not st.session_state.get("confirm_undo"):
            if st.button("Undo last fix", key="undo_fix", type="tertiary", icon=":material/undo:"):
                try:
                    st.session_state.undo_target = troy_doctor.last_applied_fix(github)
                except Exception as e:
                    troy_doctor.log_error("finding the last fix", e)
                    st.session_state.undo_target = None
                st.session_state.confirm_undo = True
                st.rerun()
        else:
            fix = st.session_state.get("undo_target")
            if not fix:
                st.caption("No approved fixes to undo.")
                st.session_state.confirm_undo = False
            else:
                st.warning(f"Undo “{fix['title']}”? Troy's files go back to exactly how they "
                           "were before it.")
                y, n_ = st.columns(2)
                if y.button("Undo it", key="undo_yes", type="primary", width="stretch"):
                    try:
                        files = troy_doctor.undo_fix(github, fix)
                        st.session_state.repair_result = {
                            "status": "no_code_fix",
                            "summary": f"Undone ({', '.join(files)}). Refresh in about 2 minutes."}
                    except Exception as e:
                        troy_doctor.log_error("undoing a fix", e)
                        st.session_state.repair_result = {"status": "failed",
                                                          "summary": f"Undo hit a problem: {e}"}
                    st.session_state.confirm_undo = False
                    st.rerun()
                if n_.button("Cancel", key="undo_no", width="stretch"):
                    st.session_state.confirm_undo = False
                    st.rerun()


with health_box:
    render_health()

# Startup check found something: say so once at the top, plainly.
_startup_bad = [r for r in startup_results if not r["ok"]]
if _startup_bad and not st.session_state.get("startup_warned"):
    st.session_state.startup_warned = True
    st.warning(f"Troy's startup check found {len(_startup_bad)} problem"
               f"{'s' if len(_startup_bad) != 1 else ''}: {_startup_bad[0]['name']} — "
               f"{_startup_bad[0]['note']}. Open ☰ → Troy's health.")


@st.cache_resource
def _learn_pool():
    from concurrent.futures import ThreadPoolExecutor
    return ThreadPoolExecutor(max_workers=2)


def make_voice(msg):
    """Fill in msg['audio'], or a note saying why the device voice is used."""
    try:
        with st.spinner("Troy is getting his voice ready..."):
            msg["audio"] = human_voice(
                st.session_state.get("tts_client") or st.session_state.client,
                msg["text"], TTS_VOICES[voice_label]
            )
    except Exception as e:
        if getattr(e, "code", None) == 429:
            # Voice allowance used up: stop trying for the rest of this visit.
            st.session_state.tts_off_today = True
            msg["voice_note"] = "Human voice used up for today — using your device's voice."
        else:
            troy_doctor.log_error("making the human voice", e)
            code = getattr(e, "code", None)
            why = str(getattr(e, "message", "") or "").strip().split("\n")[0][:120]
            msg["voice_note"] = (
                f"Human voice unavailable ({type(e).__name__}"
                + (f" {code}" if code else "") + (f": {why}" if why else "")
                + ") — using your device's voice."
            )


for _note in st.session_state.pop("memory_notes", []):
    st.toast(_note, icon=":material/psychology:")

# ---- Show the conversation so far (Study mode draws its own screen later) ----
_all_msgs = [] if st.session_state.study_on else st.session_state.messages
_SHOW = 30   # Speed rev: long chats draw the newest 30; older ones on request
if len(_all_msgs) > _SHOW and not st.session_state.get("show_all_msgs"):
    if st.button(f"Show {len(_all_msgs) - _SHOW} earlier messages", key="show_earlier"):
        st.session_state.show_all_msgs = True
        st.rerun()
    _all_msgs = _all_msgs[-_SHOW:]
for _i, msg in enumerate(_all_msgs):
    _recent = _i >= len(_all_msgs) - 6      # only the newest replies get a speech player
    with st.chat_message(msg["role"]):
        st.write(msg["text"])
        if msg.get("how"):
            st.caption("🧠 " + msg["how"])
        _xl = st.session_state.get("excel_files", {}).get(msg.get("download", ""))
        if _xl:
            st.download_button(f"Download {_xl[0]}", _xl[1], file_name=_xl[0],
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                               key=f"dl_{msg['download']}", icon=":material/download:",
                               type="primary")
        for _fi, (_fname, _fdata, _fmime) in enumerate(
                st.session_state.get("made_files", {}).get(msg.get("made", ""), [])):
            st.download_button(f"Download {_fname}", _fdata, file_name=_fname, mime=_fmime,
                               key=f"dlf_{msg['made']}_{_fi}", icon=":material/download:",
                               type="primary")
            if _fname.lower().endswith((".html", ".htm", ".svg")):
                with st.expander(f"Try {_fname} here", icon=":material/play_arrow:"):
                    # data: URL = sealed-off sandbox, so the app can't reach Troy's saved keys
                    st.iframe(f"data:{_fmime};charset=utf-8;base64,"
                              + base64.b64encode(_fdata).decode("ascii"), height=620)
        for _gi, (_gname, _gdata) in enumerate(st.session_state.get("gif_files", {}).get(msg.get("gifs", ""), [])):
            st.image(_gdata, caption=_gname)
            st.download_button(f"Download {_gname}", _gdata, file_name=_gname, mime="image/gif",
                               key=f"dlg_{msg['gifs']}_{_gi}", icon=":material/download:")
        if msg["role"] == "assistant" and (_recent or msg.get("pending_voice") or msg.get("autoplay")):
            autoplay = msg.pop("autoplay", False) and auto_speak
            if msg.pop("pending_voice", False):
                make_voice(msg)
            if msg.get("audio"):
                st.audio(msg["audio"], format="audio/wav")
                if autoplay:
                    play_voice(msg["audio"])
            else:
                if msg.get("voice_note"):
                    st.caption(msg["voice_note"])
                speak_reply(msg["text"], autoplay=autoplay)

# ---- Troy is asking to look on the drive: Allow / Deny (like Claude does) ----
_turn = st.session_state.get("tool_turn")
if _turn and _turn.get("ask") and not st.session_state.study_on:
    _ask = _turn["ask"]
    with st.chat_message("assistant"):
        st.markdown(f"🔐 **Can I {_ask['say']}?**")
        _row = st.container(horizontal=True, key="perm_row", gap="small")
        if _ask.get("kind") == "browser":
            st.caption("This step sends something, costs money or can't be undone, so I'm "
                       "checking with you first. Look at the browser window before you say yes.")
            _once = _row.button("Allow", key="perm_once", type="primary")
            _folder = False
        else:
            st.caption("I only look — I never change, move or delete anything outside my own "
                       "Troy folder.")
            _once = _row.button("Allow once", key="perm_once", type="primary")
            _folder = _row.button("Allow this folder", key="perm_folder")
        _deny = _row.button("Deny", key="perm_deny")
        if not _ask.get("spoken"):
            _ask["spoken"] = True
            speak_reply(f"Can I {_ask['say']}?", autoplay=auto_speak)
    if _once or _folder or _deny:
        # Handled further down, once Troy's answer code has been loaded.
        st.session_state.perm_choice = "once" if _once else "folder" if _folder else "deny"

if not st.session_state.study_on and st.session_state.get("last_pdf"):
    _pdf_name = st.session_state.last_pdf["name"]
    if st.button(f"Study “{_pdf_name}” section by section", key="study_from_chat",
                 icon=":material/menu_book:"):
        st.session_state.study_on = True
        st.session_state.study_load = st.session_state.last_pdf
        st.rerun()

# One message box, like Claude's: ＋ for files, the text, a mic, and send.
submission = st.chat_input(
    ("Ask Troy about this section…" if st.session_state.study else
     "Talk to Troy, or tap ＋ to add a PDF…") if st.session_state.study_on
    else "How can I help you today?",
    key="composer",
    max_chars=MAX_PROMPT_CHARS,
    accept_file="multiple",
    # No file-type list: the ＋ takes any file and Troy sorts out what's inside
    # (and the ＋ tip no longer lists file types).
    accept_audio=True,
    max_upload_size=MAX_UPLOAD_MB,
)
prompt = (submission.text or "").strip() if submission else ""
attached = list(submission.files or []) if submission else []
voice_audio = submission.audio if submission else None
send_voice = voice_audio is not None
ask_about_files = bool(attached) and not prompt and not send_voice


def explain_error(e):
    """Turn an error into a short, honest message without leaking details."""
    troy_doctor.log_error("talking to Troy's brain", e)
    if isinstance(e, anthropic.APIError):
        code = getattr(e, "status_code", None)
        detail = str(getattr(e, "message", "") or e).lower()
        if "credit balance" in detail:
            return ("Troy's Claude credits ran out. Add more at console.anthropic.com → "
                    "Billing, then ask again.")
        if code == 401:
            return "Claude didn't accept the API key (401). Check ANTHROPIC_API_KEY in Troy's secrets."
        if code == 429:
            return "Claude asked Troy to slow down (429). Wait a minute and try again."
        if code in (500, 529) or (code or 0) >= 500:
            return f"Claude's servers are busy ({code}). Try again in a minute."
        if code == 400:
            return "Claude couldn't read that request (400). If you attached a file, try a smaller one."
        return f"Troy had a problem talking to Claude ({type(e).__name__}). Try again."
    code = getattr(e, "code", None)
    if code == 429:
        return ("Troy used up today's free Gemini messages (429). Add your Claude key "
                "(ANTHROPIC_API_KEY in Troy's Streamlit Secrets) for no daily limit, "
                "or try again tomorrow.")
    if code in (400, 401, 403):
        return f"Gemini rejected the request ({code}). Check that the API key is correct."
    if code is not None and code >= 500:
        return f"Gemini's servers had a problem ({code}). Try again in a minute."
    return f"Troy had a problem ({type(e).__name__}). Try again."


def shrink_photo(data, mime):
    """Claude takes photos up to 5 MB; big phone photos get resized."""
    if not mime.startswith("image/") or (len(data) < 3_500_000):
        return data, mime
    img = Image.open(io.BytesIO(data))
    img.thumbnail((2000, 2000))
    out = io.BytesIO()
    img.convert("RGB").save(out, "JPEG", quality=85)
    return out.getvalue(), "image/jpeg"


MAX_ZIP_FILES = 12                    # files from one zip sent to the brain at once
MAX_ZIP_SEND = 24 * 1024 * 1024       # ...and their total size (the brain's limit is ~32 MB)
MAX_ZIP_PDF_PAGES = 120               # ...and PDF pages, so it all fits in one read
MAX_ZIP_TOTAL = 600 * 1024 * 1024     # unpacked size limit (guards against zip bombs)
MAX_STUDY_PDF = 150 * 1024 * 1024     # one PDF opened in Study a PDF


def _pdf_pages(blob):
    try:
        from pypdf import PdfReader
        return len(PdfReader(io.BytesIO(blob)).pages)
    except Exception:
        return 1


def unzip(name, data, for_study=False):
    """Unpack a zip in memory. Returns (readable files, skipped names, problem).

    A big zip is fine: Troy reads what fits in one go (12 files, 24 MB, 120 PDF
    pages) and lists the rest by name, so Paul can send those next. For Study a
    PDF every PDF inside comes back so Paul can pick one."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return [], [], f"{name} isn't a working zip file."
    if sum(i.file_size for i in zf.infolist()) > MAX_ZIP_TOTAL:
        return [], [], f"{name} unpacks to more than 600 MB. Split it into smaller zips."
    found, skipped, sent, pages = [], [], 0, 0
    for info in sorted(zf.infolist(), key=lambda i: i.filename.lower()):
        inner = info.filename.rsplit("/", 1)[-1]
        if info.is_dir() or not inner or inner.startswith(".") or "__MACOSX/" in info.filename:
            continue  # folders and Mac/hidden extras
        if info.flag_bits & 0x1:
            return [], [], f"{name} is password-protected. Unzip it first, then add the files."
        ext = inner.rsplit(".", 1)[-1].lower() if "." in inner else ""
        mime = FILE_TYPES.get(ext)
        if mime is None or ext == "zip":
            skipped.append(inner)
            continue
        if for_study:
            if ext != "pdf":
                continue
            if info.file_size > MAX_STUDY_PDF:
                skipped.append(f"{inner} (over 150 MB)")
                continue
            with zf.open(info) as fh:
                found.append({"name": inner, "mime": mime, "data": fh.read()})
            continue
        if info.file_size > MAX_FILE_BYTES:
            skipped.append(f"{inner} (over 10 MB — send it by itself)")
            continue
        if len(found) >= MAX_ZIP_FILES or sent + info.file_size > MAX_ZIP_SEND:
            skipped.append(inner)
            continue
        with zf.open(info) as fh:
            blob = fh.read()
        if ext == "pdf":
            n = _pdf_pages(blob)
            if pages + n > MAX_ZIP_PDF_PAGES:
                skipped.append(f"{inner} ({n} pages)")
                continue
            pages += n
        sent += len(blob)
        found.append({"name": inner, "mime": mime, "data": blob})
    return found, skipped, None


def _cell_text(v):
    if isinstance(v, datetime):
        return v.strftime("%m/%d/%Y") if not (v.hour or v.minute) else v.strftime("%m/%d/%Y %H:%M")
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).replace("\n", " ").strip()


def xlsx_to_text(name, data):
    """Read every tab of an Excel workbook into plain text Troy's brain can read.
    Each line is one row, with the Excel row number and column letters, so Troy can
    point Paul at exact cells (e.g. "Master row 9, column Y"). Formulas come through
    as the last value Excel saved. Returns (text bytes, problem)."""
    try:
        import openpyxl
        from openpyxl.utils import get_column_letter
    except ImportError:
        return None, "Troy's Excel reader (openpyxl) isn't installed. Add it to requirements.txt."
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        wbf = openpyxl.load_workbook(io.BytesIO(data), data_only=False, read_only=True)
    except Exception:
        return None, f"Troy couldn't open {name}. Save it as a normal .xlsx and try again."
    out = [f"Excel workbook {name} — tabs: " + ", ".join(wb.sheetnames)]
    size, cut = 0, False
    for ws, wsf in zip(wb.worksheets, wbf.worksheets):
        out.append(f"\n=== Tab: {ws.title} ===")
        rows = zip(ws.iter_rows(values_only=True), wsf.iter_rows(values_only=True))
        for r, (row, frow) in enumerate(rows, start=1):
            cells = []
            for c, v in enumerate(row, start=1):
                if v is None or str(v).strip() == "":
                    # A formula with no saved answer (file never opened in Excel):
                    # show the formula so Troy still knows what the cell does.
                    f = frow[c - 1] if c - 1 < len(frow) else None
                    if isinstance(f, str) and f.startswith("="):
                        cells.append(f"{get_column_letter(c)}=[formula {f}]")
                    continue
                cells.append(f"{get_column_letter(c)}={_cell_text(v)}")
            if not cells:
                continue
            line = f"Row {r}: " + " | ".join(cells)
            size += len(line)
            if size > MAX_XLSX_CHARS:
                cut = True
                break
            out.append(line)
        if cut:
            out.append("[… the rest of the workbook was cut off — it's too big to send at once]")
            break
    wb.close()
    wbf.close()
    return "\n".join(out).encode("utf-8"), None


_B64_DATA = re.compile(r"data:[\w/+.\-]+;base64,[A-Za-z0-9+/=\s]{300,}")
_LONG_STRING = re.compile(r"(\"|'|`)(?:(?!\1)[^\\\n]|\\.){2000,}?\1")
_LONG_NUMBERS = re.compile(r"(?:[\d\s.,:\-+\[\]{}\"']|\b[A-Za-z_]{1,3}\b){3000,}")   # coordinate arrays etc.


def code_to_text(name, data):
    """Get an HTML/code file ready for Troy's brain. Single-file apps often carry
    megabytes of embedded images or map data; that's cut out (with a note saying
    how much) so the actual code fits in what the brain can read."""
    text = data.decode("utf-8", errors="replace")
    original = len(text)
    cut = {"images/files": 0, "long text/data": 0}

    def _img(m):
        cut["images/files"] += 1
        kind = m.group(0)[5:m.group(0).find(";")]
        return f"data:{kind};base64,[embedded {kind}, {len(m.group(0)) // 1024} KB, cut by Troy]"

    def _data(m):
        s = m.group(0)
        if len(s) < 3000:
            return s
        cut["long text/data"] += 1
        return s[:400] + f" …[{len(s) // 1024} KB of data cut by Troy]… " + s[-100:]

    text = _B64_DATA.sub(_img, text)
    text = _LONG_STRING.sub(_data, text)
    text = _LONG_NUMBERS.sub(_data, text)
    note = ""
    if len(text) > MAX_CODE_CHARS:   # still too big: keep the start and the end
        head, tail = text[: MAX_CODE_CHARS * 3 // 4], text[-MAX_CODE_CHARS // 4:]
        text = head + f"\n\n…[{(len(text) - len(head) - len(tail)) // 1024} KB from the middle cut by Troy]…\n\n" + tail
        note = " The middle of the file was also cut to fit."
    if len(text) < original:
        pieces = ", ".join(f"{n} {k}" for k, n in cut.items() if n)
        note = (f"[Troy's note: {name} was {original // 1024} KB. Bulk data was cut so the code fits"
                + (f" ({pieces})" if pieces else "") + f"; {len(text) // 1024} KB shown.{note}]\n")
    return (note + text).encode("utf-8")


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def docx_to_text(name, data):
    """Read a Word (.docx) file into text: headings marked, paragraphs, and tables
    row by row. Returns (text bytes, problem)."""
    import xml.etree.ElementTree as ET
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            root = ET.fromstring(z.read("word/document.xml"))
    except Exception:
        return None, f"Troy couldn't open {name}. Save it as a normal Word .docx and try again."

    def para_text(p):
        bits = []
        for node in p.iter():
            if node.tag == _W + "t" and node.text:
                bits.append(node.text)
            elif node.tag in (_W + "tab",):
                bits.append("\t")
            elif node.tag in (_W + "br", _W + "cr"):
                bits.append("\n")
        return "".join(bits).strip()

    out = [f"Word document {name}:"]
    body = root.find(_W + "body")
    for el in (list(body) if body is not None else []):
        if el.tag == _W + "p":
            text = para_text(el)
            if not text:
                continue
            style = el.find(f"{_W}pPr/{_W}pStyle")
            sval = (style.get(_W + "val") if style is not None else "") or ""
            if sval.lower().startswith("heading") or sval.lower() == "title":
                level = re.sub(r"\D", "", sval) or "1"
                out.append("\n" + "#" * min(int(level), 4) + " " + text)
            elif el.find(f"{_W}pPr/{_W}numPr") is not None or "list" in sval.lower():
                out.append("• " + text)
            else:
                out.append(text)
        elif el.tag == _W + "tbl":
            out.append("[Table]")
            for r_i, row in enumerate(el.iter(_W + "tr"), 1):
                cells = [" ".join(para_text(p) for p in c.iter(_W + "p")).strip()
                         for c in row.iter(_W + "tc")]
                out.append(f"Row {r_i}: " + " | ".join(cells))
            out.append("[End table]")
    text = "\n".join(out)
    if len(text) > MAX_XLSX_CHARS:
        text = text[:MAX_XLSX_CHARS] + "\n[… the rest of the document was cut off — too long to send at once]"
    return text.encode("utf-8"), None


def heic_to_jpeg(name, data):
    """iPhone HEIC photo -> JPEG (Claude and Gemini read JPEG)."""
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
        img = Image.open(io.BytesIO(data))
        out = io.BytesIO()
        img.convert("RGB").save(out, "JPEG", quality=90)
        return out.getvalue(), None
    except Exception:
        return None, f"Troy couldn't open the iPhone photo {name}. Try sending it as a JPG."


OLD_OFFICE = {"doc": "Word", "xls": "Excel", "ppt": "PowerPoint"}


def file_parts(files):
    """Read uploaded files into a simple list. Returns (files, problem)."""
    if len(files) > MAX_FILES:
        return None, f"Please attach {MAX_FILES} files or fewer at a time."
    parts = []
    for f in files:
        data = f.getvalue()
        ext = f.name.rsplit(".", 1)[-1].lower() if "." in f.name else ""
        if len(data) > MAX_FILE_BYTES and ext != "zip":   # zips are unpacked a piece at a time
            return None, f"{f.name} is over 10 MB. Try a smaller file, or put it in a zip."
        mime = FILE_TYPES.get(ext)
        if ext in OLD_OFFICE:
            return None, (f"{f.name} is an old {OLD_OFFICE[ext]} file. Open it in {OLD_OFFICE[ext]}, "
                          f"choose File → Save As → .{ext}x, and send that one.")
        if mime is None:
            return None, (f"Troy can't read {f.name} yet. He reads PDFs, photos, Word, Excel, "
                          "text and code files, and zips of those.")
        if ext == "zip":
            inside, skipped, problem = unzip(f.name, data)
            if problem:
                return None, problem
            if not inside:
                return None, (f"Nothing in {f.name} that Troy can read — he takes PDFs, "
                              "photos, Excel (.xlsx), HTML/code, and .txt/.csv/.md files.")
            st.session_state.zip_note = (f.name, [x["name"] for x in inside], skipped)
            items = inside
        else:
            items = [{"name": f.name, "mime": mime, "data": data}]
        for item in items:
            if item["mime"] == XLSX_MIME:   # both brains get the workbook as text
                troy_excel.open_workbook(item["name"], item["data"])   # + an editable copy
                body, problem = xlsx_to_text(item["name"], item["data"])
                if problem:
                    return None, problem
                item["data"], item["mime"] = body, "text/plain"
            elif item["mime"] == CODE_MIME:
                troy_files.remember(item["name"], item["data"])   # full original, for edit_file
                item["data"], item["mime"] = code_to_text(item["name"], item["data"]), "text/plain"
            elif item["mime"] == DOCX_MIME:
                body, problem = docx_to_text(item["name"], item["data"])
                if problem:
                    return None, problem
                item["data"], item["mime"] = body, "text/plain"
            elif item["mime"] == HEIC_MIME:
                body, problem = heic_to_jpeg(item["name"], item["data"])
                if problem:
                    return None, problem
                item["data"], item["mime"] = body, "image/jpeg"
            if item["mime"].startswith("image/"):   # full-size original (all GIF frames) for make_gif
                troy_gif.remember_uploads([dict(item)])
            try:
                item["data"], item["mime"] = shrink_photo(item["data"], item["mime"])
            except Exception:
                return None, f"Troy couldn't open the photo {item['name']}. Try another one."
            parts.append(item)
    return parts, None


def gemini_parts(files):
    return [genai.types.Part.from_bytes(data=f["data"], mime_type=f["mime"]) for f in files]


def claude_blocks(files, text):
    """Turn files + text into the content blocks Claude reads."""
    blocks = []
    for f in files:
        b64 = base64.b64encode(f["data"]).decode("ascii")
        if f["mime"] == "application/pdf":
            blocks.append({"type": "document", "title": f["name"],
                           "source": {"type": "base64", "media_type": "application/pdf",
                                      "data": b64}})
        elif f["mime"].startswith("image/"):
            blocks.append({"type": "image",
                           "source": {"type": "base64", "media_type": f["mime"], "data": b64}})
        else:
            body = f["data"].decode("utf-8", errors="replace")
            blocks.append({"type": "text", "text": f"File {f['name']}:\n{body}"})
    blocks.append({"type": "text", "text": text})
    return blocks


def claude_messages():
    """Recent history for Claude. Old files are swapped for a short note so a big
    PDF isn't paid for again on every message."""
    hist = st.session_state.claude_history[-HISTORY_MESSAGES:]
    while hist and hist[0]["role"] != "user":
        hist = hist[1:]
    out = []
    for i, m in enumerate(hist):
        content = m["content"]
        if isinstance(content, list) and i < len(hist) - FILE_MEMORY_MESSAGES:
            kept = []
            for b in content:
                big_text_file = (b["type"] == "text" and b["text"].startswith("File ")
                                 and len(b["text"]) > 4000)   # e.g. an Excel workbook
                if b["type"] in ("image", "document") or big_text_file:
                    kept.append({"type": "text", "text": "[a file Paul shared earlier]"})
                else:
                    kept.append(b)
            content = kept
        out.append({"role": m["role"], "content": content})
    return out


BUSY_CODES = (429, 500, 502, 503, 504, 529)


def claude_stream(on_text=None, **kw):
    """Speed rev: like claude_create, but the words come in as Claude writes them.
    on_text(text_so_far) is called as they arrive. Falls back to claude_create on trouble
    before any words have arrived."""
    shown = ""
    try:
        with st.session_state.claude.messages.stream(**kw) as s:
            for piece in s.text_stream:
                shown += piece
                if on_text:
                    try:
                        on_text(shown)
                    except Exception:
                        on_text = None      # screen box gone: keep collecting quietly
            return s.get_final_message()
    except Exception:
        if shown:
            raise
        return claude_create(**kw)


def claude_create(**kw):
    """Call Claude and adjust on the spot instead of failing:
    busy or a dropped connection -> wait a moment and try again (twice);
    the chosen model retired (404) -> switch to Troy's other model and note it."""
    tried = set()
    for attempt in range(4):
        try:
            return st.session_state.claude.messages.create(**kw)
        except anthropic.APIConnectionError:
            if attempt >= 2:
                raise
            time.sleep(2 + 2 * attempt)
        except anthropic.APIStatusError as e:
            code = getattr(e, "status_code", 0)
            if code == 400 and "thinking" in kw and "signature" not in str(e).lower() and re.search(
                    r"thinking|adaptive|effort|output_config", str(e), re.I):
                # This model doesn't take the thinking setting: answer without it.
                troy_doctor.log_error(f"{kw['model']} refused the thinking setting — answered "
                                      "without thinking", e)
                kw.pop("thinking", None)
                kw.pop("output_config", None)
            elif code == 404 and "model" in str(e).lower():
                tried.add(kw["model"])
                other = [m for m in CLAUDE_MODELS.values() if m not in tried]
                troy_doctor.log_error(f"Claude model {kw['model']} not found — switched to "
                                      f"{other[0] if other else 'nothing'}", e)
                if not other:
                    raise
                kw["model"] = other[0]
            elif code in BUSY_CODES and attempt < 2:
                time.sleep(2 + 2 * attempt)
            else:
                raise
    raise RuntimeError("Claude didn't answer after several tries")


def think_kwargs(text, has_files, max_tokens=CLAUDE_MAX_REPLY_TOKENS):
    """Which model, and whether Troy thinks before answering (Settings → How Troy thinks)."""
    model, think, label = troy_memory.thinking_plan(think_mode, text, has_files)
    st.session_state.last_think = (model, label)
    kw = {"model": model, "max_tokens": max_tokens}
    if think:
        kw["max_tokens"] = max(max_tokens, 16_000)   # room to think, then answer
        kw["thinking"] = {"type": "adaptive"}
        kw["output_config"] = {"effort": "high" if think_mode == "deep" else "medium"}   # Speed rev
    return kw


BUILD_WORDS = re.compile(r"\b(app|apps|html|program|page|website|calculator|tool|script|code|"
                         r"build|make|rev|revision|edit|fix)\b", re.I)


def ask_claude(files, text):
    """Ask Claude. Returns the answer, or None when Troy is waiting for Paul's OK
    to look somewhere on the drive (the Allow / Deny card)."""
    st.session_state.claude_history.append(
        {"role": "user", "content": claude_blocks(files, text)}
    )
    kw = think_kwargs(text, bool(files))
    if BUILD_WORDS.search(text or ""):   # a whole app goes in one tool call: give it room
        kw["max_tokens"] = max(kw["max_tokens"], 32_000)
    about_workbook = any(f["name"].lower().endswith((".xlsx", ".xlsm")) for f in files) or re.search(
        r"\b(epr|tracker|workbook|excel|spreadsheet|tab|rev|update|fix|reconcil\w*|revision)\b",
        text or "", re.I)
    if troy_excel.is_open() and about_workbook and kw["model"] != troy_memory.SMART_MODEL:
        # Editing a workbook is careful work: always the smart model, thinking first.
        kw = {"model": troy_memory.SMART_MODEL, "max_tokens": 16_000,
              "thinking": {"type": "adaptive"}, "output_config": {"effort": "medium"}}
        st.session_state.last_think = (kw["model"], "Worked on your workbook · Sonnet")
    st.session_state.tool_turn = {"kw": kw, "extra": [],
                                  # Frozen for the whole job: Claude rejects his own earlier
                                  # thinking if the instructions change between steps (the
                                  # clock in them ticks over on long jobs).
                                  "system": troy_system(),
                                  "files": files, "text": text,
                                  "on_text": st.session_state.get("_live_text")}
    try:
        return run_claude_turn()
    except Exception:
        st.session_state.claude_history.pop()  # keep history in user/assistant order
        st.session_state.tool_turn = None
        raise


def run_claude_turn():
    """Talk to Claude, running drive tools as he asks for them, until he answers.
    Pauses (returns None) when a tool needs Paul's permission."""
    turn = st.session_state.tool_turn
    tools = list(troy_drive.TOOLS) if (drive_on and drive_state == "ready") else []
    editing = troy_excel.is_open()
    if editing:
        tools += troy_excel.TOOLS
    tools += troy_gif.TOOLS          # Troy can always make GIFs
    tools += troy_files.TOOLS        # ...and HTML pages, small apps, scripts
    notes_on = troy_notes.ready()    # laptop with D: or H: plugged in
    if notes_on:
        tools += troy_notes.TOOLS    # his notes, lessons and past chats (saved on D: AND H:)
    if "web" not in turn:            # internet ONLY when Paul's message tells Troy to go there
        turn["web"] = troy_web.wants_web(recent_paul_text(1))
        turn["web_fetch"] = True
        turn["web_blocks"] = []
    # A full EPR pass, a browser job or a drive search takes many small steps.
    for _ in range(80 if editing else 40 if turn["web"] or drive_state == "ready" else 15):
        kw = dict(turn["kw"])
        step_tools = list(tools)
        browser = troy_browser.available() and (turn["web"] or troy_browser.is_open())
        if browser:
            step_tools += troy_browser.TOOLS
        if turn["web"]:
            step_tools += troy_web.tools(turn["web_fetch"])
            hdr = troy_web.headers(turn["web_fetch"])
            if hdr:
                kw["extra_headers"] = hdr
        if step_tools:
            kw["tools"] = step_tools
        base = claude_messages()
        if editing and base:
            # Cache Paul's message (with the workbook) so it isn't paid for again on every
            # step. Always the same spot, so every step sends the same conversation.
            last = dict(base[-1])
            c = last["content"]
            c = [{"type": "text", "text": c}] if isinstance(c, str) else [dict(b) for b in c]
            if c:
                c[-1]["cache_control"] = {"type": "ephemeral"}
            last["content"] = c
            base = base[:-1] + [last]
        system = [{"type": "text", "text": turn.get("system") or troy_system(),
                   "cache_control": {"type": "ephemeral"}},
                  {"type": "text", "text": (troy_web.REFUSED if turn.get("web_refused")
                   else troy_web.note(turn["web"])) + (troy_browser.NOTE if browser else "")
                   + (troy_notes.system_note(recent_paul_text()) if notes_on else "")}]
        # Speed rev: instructions + memory are cached, and the reply streams onto the screen
        try:
            response = claude_stream(on_text=turn.get("on_text"), **kw, system=system,
                                     messages=base + turn["extra"])
        except anthropic.APIStatusError as e:
            if turn["web"] and "web" in str(e).lower() and "signature" not in str(e).lower():
                # The internet tools were refused (old key setting / tool version):
                # try search alone, then no internet — and tell Paul why.
                troy_doctor.log_error("internet tools refused", e)
                if turn["web_fetch"]:
                    turn["web_fetch"] = False
                else:
                    turn["web"] = False
                    turn["web_refused"] = True
                continue
            if "signature" not in str(e).lower() or turn.get("stripped"):
                raise
            # Safety net: drop the earlier thinking and finish the job without thinking.
            troy_doctor.log_error("thinking signature refused — finishing without thinking", e)
            turn["stripped"] = True
            for m in turn["extra"]:
                if m["role"] == "assistant" and isinstance(m["content"], list):
                    m["content"] = [b for b in m["content"]
                                    if b.get("type") not in ("thinking", "redacted_thinking")]
            turn["kw"].pop("thinking", None)
            turn["kw"].pop("output_config", None)
            kw.pop("thinking", None)
            kw.pop("output_config", None)
            response = claude_stream(on_text=turn.get("on_text"), **kw, system=system,
                                     messages=base + turn["extra"])
        if turn["web"]:
            turn["web_blocks"] += [b.model_dump(exclude_none=True) for b in response.content
                                   if getattr(b, "type", "").startswith("web_")]
        if getattr(response, "stop_reason", None) == "pause_turn":
            # a long internet search paused part-way: hand it back so it carries on
            turn["extra"].append({"role": "assistant",
                                  "content": [b.model_dump(exclude_none=True) for b in response.content]})
            continue
        cut_off = getattr(response, "stop_reason", None) == "max_tokens"
        if cut_off and not turn.get("cut_retry") and any(
                getattr(b, "type", "") == "tool_use" for b in response.content):
            # The file he was writing was too long for one reply, so it was lost. Build it in parts.
            turn["cut_retry"] = True
            turn["extra"].append({"role": "user", "content": (
                "(Automatic note, not from Paul: your last tool call was cut off because it was too "
                "long, so nothing was made. Do it in parts: make_file with a shorter working version "
                "first, then add the rest with edit_file in small steps.)")})
            continue
        if getattr(response, "stop_reason", None) != "tool_use":
            answer = "".join(b.text for b in response.content if getattr(b, "type", "") == "text")
            if cut_off:
                answer = (answer + "\n\n⚠️ I ran out of room and got cut off, so this isn't finished. "
                          "Say **keep going**, or ask for it in smaller parts.").strip()
            srcs = [x for x in troy_web.sources(turn.get("web_blocks")) if x[1] not in (answer or "")]
            if srcs and answer:
                answer += "\n\n**Sources:** " + " · ".join(f"[{t[:60]}]({u})" for t, u in srcs)
            st.session_state.claude_history.append(
                {"role": "assistant", "content": answer or "(no reply)"})
            st.session_state.tool_turn = None
            return answer
        turn["extra"].append({"role": "assistant",
                              "content": [b.model_dump(exclude_none=True) for b in response.content]})
        turn["calls"] = [{"id": b.id, "name": b.name, "input": dict(b.input or {})}
                         for b in response.content if getattr(b, "type", "") == "tool_use"]
        turn["results"] = []
        if not settle_tool_calls(turn):
            return None                      # waiting for Allow / Deny
        turn["extra"].append({"role": "user", "content": turn["results"]})
    # Say so plainly instead of failing (an error here would hand the job to a backup brain).
    answer = ("⚠️ This job took more steps than I allow in one go, so I stopped before finishing. "
              "Say **keep going** and I'll pick it up, or give me a smaller piece.")
    st.session_state.claude_history.append({"role": "assistant", "content": answer})
    st.session_state.tool_turn = None
    return answer


def settle_tool_calls(turn):
    """Run every tool call that doesn't need permission. Stop at the first that does."""
    done = {r["tool_use_id"] for r in turn["results"]}
    for call in turn["calls"]:
        if call["id"] in done:
            continue
        if troy_files.handles(call["name"]):     # writes a file in memory: no permission needed
            turn["results"].append({"type": "tool_result", "tool_use_id": call["id"],
                                    "content": troy_files.run(call["name"], call["input"])})
            continue
        if troy_gif.handles(call["name"]):       # draws a GIF in memory: no permission needed
            turn["results"].append({"type": "tool_result", "tool_use_id": call["id"],
                                    "content": troy_gif.run(call["name"], call["input"])})
            continue
        if troy_notes.handles(call["name"]):     # his own notes on D:/H:: no permission needed
            try:
                out = troy_notes.run(call["name"], call["input"],
                                     list(st.session_state.get("chats", {}).values()))
            except Exception as e:
                troy_doctor.log_error("Troy's notes", e)
                out = f"Notes problem: {type(e).__name__}: {str(e)[:200]}"
            turn["results"].append({"type": "tool_result", "tool_use_id": call["id"], "content": out})
            continue
        if troy_browser.handles(call["name"]):   # laptop browser: asks Paul before send/buy/post
            if troy_browser.needs_ok(call["name"], call["input"]):
                turn["ask"] = {**call, "kind": "browser",
                               "say": troy_browser.describe(call["name"], call["input"])}
                return False
            turn["results"].append({"type": "tool_result", "tool_use_id": call["id"],
                                    "content": run_browser(call)})
            continue
        if troy_excel.handles(call["name"]):     # edits a copy in memory: no permission needed
            turn["results"].append({"type": "tool_result", "tool_use_id": call["id"],
                                    "content": troy_excel.run(call["name"], call["input"])})
            continue
        if call["name"] != "drive_save":
            real, why = troy_drive.resolve(troy_drive.tool_target(call["name"], call["input"]))
            if why:
                turn["results"].append({"type": "tool_result", "tool_use_id": call["id"],
                                        "content": "Not allowed: " + why, "is_error": True})
                continue
            if troy_drive.needs_permission(real, st.session_state.drive_allowed):
                turn["ask"] = {**call, "real": str(real),
                               "folder": str(troy_drive.folder_for_permission(real)),
                               "say": troy_drive.describe(call["name"], call["input"], real)}
                return False
        turn["results"].append({"type": "tool_result", "tool_use_id": call["id"],
                                "content": troy_drive.run(call["name"], call["input"])})
    turn.pop("ask", None)
    return True


def run_browser(call):
    folder = (troy_drive.home() / "Files" / "Downloads") if troy_drive.status() == "ready" else None
    try:
        return troy_browser.run(call["name"], call["input"], folder)
    except Exception as e:
        troy_doctor.log_error("Troy's browser", e)
        return f"Browser problem: {type(e).__name__}: {str(e)[:200]}"


def answer_permission(choice):
    """Paul tapped Allow once / Allow this folder / Deny on Troy's request."""
    turn = st.session_state.tool_turn
    turn["on_text"] = None          # Speed rev: the old live box is gone after a rerun
    ask = turn.pop("ask")
    if ask.get("kind") == "browser":
        result = (run_browser(ask) if choice != "deny" else
                  "Paul said no — don't do that step. Stop and tell him where things stand, or "
                  "ask what he wants instead.")
    elif choice == "deny":
        result = ("Paul said no to that. Don't try it again unless he asks; answer with what "
                  "you have, or ask him which folder to look in.")
    else:
        if choice == "folder":
            st.session_state.drive_allowed.add(ask["folder"])
        result = troy_drive.run(ask["name"], ask["input"])
    turn["results"].append({"type": "tool_result", "tool_use_id": ask["id"], "content": result})
    try:
        if not settle_tool_calls(turn):
            return                                   # another request: show the next card
        turn["extra"].append({"role": "user", "content": turn["results"]})
        with st.spinner("Troy is working on it..."):
            answer = run_claude_turn()
        if answer is None:
            return
        finish_reply(answer, True, turn["files"], turn["text"])
    except Exception as e:
        st.session_state.claude_history.pop()
        st.session_state.tool_turn = None
        finish_reply(explain_error(e), False, [], "")


def abandon_tool_turn():
    """Paul sent a new message while Troy was waiting for his OK."""
    if st.session_state.get("tool_turn"):
        st.session_state.claude_history.append(
            {"role": "assistant", "content": "(I was waiting for your OK; "
                                              "you moved on, so I didn't.)"})
        st.session_state.tool_turn = None


def hearing_problem(e):
    """Plain-English reason Troy couldn't hear a recording."""
    t = str(e)
    if "429" in t or "RESOURCE_EXHAUSTED" in t or "quota" in t.lower():
        return ("Troy's hearing (Google Gemini) hit today's free limit, so he couldn't write down "
                "what you said. Type for now, or press Windows + H (laptop) / the 🎤 on your "
                "phone keyboard and talk — it types for you. His hearing resets tomorrow.")
    if "API key" in t or "401" in t or "403" in t or "PERMISSION" in t:
        return "Troy's Gemini key was refused, so he couldn't hear you. Check the key in Settings."
    return ("Troy couldn't make out that recording. Try again, or press Windows + H (laptop) / "
            "the 🎤 on your phone keyboard and talk — it types for you.")


def transcribe(audio_bytes, mime):
    """Claude can't hear audio, so Gemini writes down what Paul said."""
    last_error = None
    # Newest first: Google cut the old 2.5 free limits, so try the current
    # models (each has its own daily limit) before falling back to 2.5.
    for model in ("gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-flash-latest",
                  "gemini-2.5-flash-lite", "gemini-2.5-flash"):
        try:
            r = st.session_state.client.models.generate_content(
                model=model,
                contents=[
                    genai.types.Part.from_bytes(data=audio_bytes, mime_type=mime),
                    "Write down exactly what the speaker says. Reply with only the words.",
                ],
            )
            if r.text and r.text.strip():
                return r.text.strip()
        except Exception as e:
            last_error = e
    raise last_error or ValueError("no words heard")


def file_label(files):
    note = st.session_state.pop("zip_note", None)
    if note:
        zname, used, skipped = note
        label = f"\n\n📎 {zname} → " + ", ".join(used)
        if skipped:
            label += ("\n\n⚠️ Not read this time (too much for one go, or a type Troy can't "
                      "read) — send these next or by themselves: " + ", ".join(skipped[:15]) +
                      (f" and {len(skipped) - 15} more" if len(skipped) > 15 else ""))
        others = [f for f in files if not f.name.lower().endswith(".zip")]
        return label + "".join(f"\n\n📎 {f.name}" for f in others)
    return _plain_file_label(files)


def _plain_file_label(files):
    return "".join(f"\n\n📎 {f.name}" for f in files)


def backup_brains(skip_gemini=False):
    """The brains that take over when the main one can't answer, in order."""
    out = []
    if api_key and "client" in st.session_state and not skip_gemini:
        out.append(("Gemini", lambda s, m, f, t: troy_backup.ask_gemini(
            st.session_state.client, genai, s, m, f, t)))
    if openai_key:
        out.append(("OpenAI", lambda s, m, f, t: troy_backup.ask_openai(
            openai_key, s, m, f, t, secret("OPENAI_MODEL") or None)))
    return out


def answer_by_backup(e, files, text, skip_gemini=False):
    """Main brain failed: log it and let the next brain answer (or raise if none can)."""
    brains = backup_brains(skip_gemini)
    reason = troy_backup.why(e) if brain == "claude" else "Gemini couldn't answer"
    if not brains or (brain == "claude" and not troy_backup.should_fall_back(e)):
        raise e
    troy_doctor.log_error(f"{reason} — switching to a backup brain", e)
    answer, failed = troy_backup.answer_with_backups(
        reason, brains, troy_system(), st.session_state.messages[:-1], files, text)
    for f in failed:
        troy_doctor.log_error("backup brain failed", RuntimeError(f))
    st.session_state.backup_used = True
    if brain == "claude":   # keep Claude's own history in step for when he's back
        st.session_state.claude_history += [
            {"role": "user", "content": claude_blocks(files, text)},
            {"role": "assistant", "content": answer}]
    return answer


def send_to_troy(user_text, files, text, audio=None):
    """Send Paul's message to Troy's brain and add the reply to the chat."""
    for f in files:
        if f["mime"] == "application/pdf":
            st.session_state.last_pdf = {"name": f["name"], "data": f["data"]}
    abandon_tool_turn()
    st.session_state.messages.append({"role": "user", "text": user_text})
    st.session_state.hide_keyboard = True
    st.session_state.last_think = None
    try:
        if brain == "claude":
            _, _think, _ = troy_memory.thinking_plan(think_mode, text, bool(files))
            # Speed rev: show Troy's words as he writes them
            with st.chat_message("user"):
                st.write(user_text)
            with st.chat_message("assistant"):
                _live = st.empty()
                _live.caption("🧠 Thinking it through…" if _think else "Answering…")
                st.session_state["_live_text"] = lambda t: _live.markdown(t + " ▌")
                try:
                    answer = ask_claude(files, text)
                except Exception as _e:
                    st.session_state.pop("_live_text", None)
                    _live.caption("Claude didn't answer — asking a backup brain…")
                    answer = answer_by_backup(_e, files, text)
                st.session_state.pop("_live_text", None)
            if answer is None:          # waiting for Paul's OK on the drive
                save_current()
                return
        elif troy_excel.is_open() and any(
                f["name"].lower().endswith((".xlsx", ".xlsm")) for f in files):
            # Gemini has no Excel tools: say so plainly instead of "I can't save files".
            answer = ("I can read this workbook, but editing it and handing back the next "
                      "revision needs my Claude brain, and this device doesn't have the Claude "
                      "key. Add it in Settings (or ANTHROPIC_API_KEY in Troy's Streamlit "
                      "Secrets), then send the file again.")
        else:
            message = gemini_parts(files) + ([audio] if audio else []) + [text]
            try:
                response = st.session_state.chat.send_message(
                    message if len(message) > 1 else text
                )
                answer = response.text
            except Exception as _e:      # Gemini out for the day: OpenAI if there's a key
                answer = answer_by_backup(_e, files, text, skip_gemini=True)
        if not isinstance(answer, str) or not answer.strip():
            answer = "I couldn't generate a text reply. Please try asking again."
        ok = True
    except Exception as e:
        answer = explain_error(e)
        ok = False
    finish_reply(answer, ok, files, text)


def finish_reply(answer, ok, files, text):
    """Double-check, learn, and put Troy's reply on screen."""
    if st.session_state.pop("backup_used", False):
        ok_main = False      # a backup answered: no Claude double-check or learning this time
    else:
        ok_main = ok
    # QA/QC: answers about files get checked against the file before Paul sees them.
    if ok_main and files and brain == "claude" and double_check_on:
        with st.spinner("Troy is double-checking against your file..."):
            checked, footer = troy_doctor.double_check(
                st.session_state.claude,
                (st.session_state.get("last_think") or (claude_model,))[0],
                claude_blocks(files, "")[:-1], text, answer, rounds=1)   # Speed rev: one pass
        if checked != answer and st.session_state.claude_history:
            st.session_state.claude_history[-1]["content"] = checked   # Troy remembers the fixed one
        answer = checked + (("\n\n" + footer) if footer else "")
    if ok_main and brain == "claude" and learn_on:
        # Learn from this turn after the reply is on screen (end of the script).
        st.session_state.learn_queue = [(text, answer)]
    reply = {"role": "assistant", "text": answer, "autoplay": auto_speak}
    saved = troy_excel.take_saved()
    if saved:                      # Troy made a new revision: offer it under his reply
        key = f"xl{len(st.session_state.messages)}"
        st.session_state.setdefault("excel_files", {})[key] = saved
        reply["download"] = key
    made = troy_files.take_made()
    if made:                       # Troy built file(s)/app(s): offer them under his reply
        key = f"mf{len(st.session_state.messages)}"
        st.session_state.setdefault("made_files", {})[key] = made
        reply["made"] = key
    gifs = troy_gif.take_made()
    if gifs:                       # Troy made GIF(s): show them under his reply
        key = f"gif{len(st.session_state.messages)}"
        st.session_state.setdefault("gif_files", {})[key] = gifs
        reply["gifs"] = key
    if ok and st.session_state.get("last_think"):
        reply["how"] = st.session_state.last_think[1]
    if (ok and auto_speak and use_human_voice and api_key
            and not st.session_state.get("tts_off_today")):
        # Show the text now; the voice is made right after it appears.
        reply["pending_voice"] = True
    st.session_state.messages.append(reply)
    save_current()




# =====================================================================
# 📘 Study mode — Troy reads a PDF section by section while Paul follows
# along, then answers questions about it only when Paul asks.
# =====================================================================
STUDY_SYSTEM = """
You are Troy, helping Paul study a document one section at a time.
Use ONLY the section text you are given. Never add rules, numbers, steps, or
requirements that are not in it. If the section doesn't answer something, say
so plainly and, if you can tell, which kind of section would. Plain English,
warm and direct, short sentences that sound good read aloud. No markdown
tables or headings.
"""

STUDY_STYLES = {
    "story": ("📖 Story",
              "Retell this section as a short story (under 220 words) about a worker at "
              "a Gulf Coast plant whose day runs straight into what this section says. "
              "Every fact must match the section exactly. End with one line that starts "
              "'Bottom line:'."),
    "podcast": ("🎙 Podcast",
                "Write a short two-person podcast moment (under 220 words) between Troy "
                "and Jess talking this section through. Start each line with 'Troy:' or "
                "'Jess:'. Jess asks what a listener would ask; Troy answers from the "
                "section. Every fact must match the section exactly."),
    "coach": ("🎯 Coach",
              "Talk straight to Paul like a coach (under 150 words): what this section "
              "says, why it matters on the job, and the one thing to remember."),
}


def ask_brain_once(task, section, max_tokens=1200):
    """One-off question about a section (doesn't touch the chat history)."""
    content = f"Document: {st.session_state.study['name']}\n\nSECTION:\n{section}\n\nTASK:\n{task}"
    if brain == "claude":
        r = claude_create(
            **think_kwargs(task, False, max_tokens), system=troy_system(STUDY_SYSTEM),
            messages=[{"role": "user", "content": content}],
        )
        return "".join(b.text for b in r.content if getattr(b, "type", "") == "text").strip()
    r = st.session_state.client.models.generate_content(
        model="gemini-2.5-flash", contents=content,
        config=genai.types.GenerateContentConfig(system_instruction=troy_system(STUDY_SYSTEM)),
    )
    return (r.text or "").strip()


def section_label(sec):
    head = f"{sec['num']} {sec['title']}".strip()
    return head


def section_for_brain(sec):
    group = f"(Part of {sec['group']})\n" if sec.get("group") else ""
    return f"{group}{section_label(sec)}\n{sec['text']}"


def load_study_pdf(name, data):
    try:
        result = troy_study.split_sections(data)
    except Exception:
        st.session_state.study_note = f"Troy couldn't open {name}. Is it a PDF?"
        return
    if result["method"] in ("scanned", "garbled"):
        # Words can't be pulled out for free: offer to read the page pictures.
        st.session_state.study_ocr = {"name": name, "data": data,
                                      "pages": result["pages"], "why": result["method"]}
        st.session_state.study = None
        return
    start_study(name, result["sections"])


def start_study(name, sections):
    st.session_state.study_ocr = None
    st.session_state.study = {
        "name": name, "sections": sections, "idx": 0,
        "qa": {}, "updated": time.time(),
    }
    st.session_state.study_autoread = True
    save_study_progress()


# Reading pages "by eye": each page picture goes to Claude (Haiku, cheapest),
# which types out the exact words. Used when a PDF's font stores letters as
# codes, or the PDF is scanned pages.
OCR_MODEL = "claude-haiku-5-5"
OCR_PROMPT = (
    "This is page {n} of a work procedure. Type out every word on this page exactly as "
    "written, in reading order. Put each numbered heading (like '2.0 SCOPE' or "
    "'4.1 Site General Manager') on its own line exactly as printed. Keep each list item "
    "on its own line. For tables, write each row on one line with ' | ' between cells. "
    "Leave out the header and footer that repeat on every page (company name, document "
    "number, revision, 'Page x of y'). Do not summarize, explain, fix, or add anything. "
    "If the page is blank, reply with nothing."
)


def read_page_picture(claude_client, gemini_client, jpeg, n):
    if claude_client is not None:
        r = claude_client.messages.create(
            model=OCR_MODEL, max_tokens=4000,
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                             "data": base64.b64encode(jpeg).decode("ascii")}},
                {"type": "text", "text": OCR_PROMPT.format(n=n)},
            ]}],
        )
        return "".join(b.text for b in r.content if getattr(b, "type", "") == "text").strip()
    r = gemini_client.models.generate_content(
        model="gemini-2.5-flash",
        contents=[genai.types.Part.from_bytes(data=jpeg, mime_type="image/jpeg"),
                  OCR_PROMPT.format(n=n)],
    )
    return (r.text or "").strip()


def read_pdf_by_eye(job):
    """Read every page picture (4 at a time) and start studying the result."""
    claude_client = st.session_state.claude if brain == "claude" else None
    gemini_client = st.session_state.get("client") if brain == "gemini" else None
    images = list(troy_study.page_images(job["data"]))
    texts = [""] * len(images)
    bar = st.progress(0.0, text=f"Troy is reading the pages himself… 0 of {len(images)}")
    done, failed = 0, []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(read_page_picture, claude_client, gemini_client, img, i + 1): i
                   for i, img in enumerate(images)}
        for fut in as_completed(futures):
            i = futures[fut]
            try:
                texts[i] = fut.result()
            except Exception:
                failed.append(i)
            done += 1
            bar.progress(done / len(images),
                         text=f"Troy is reading the pages himself… {done} of {len(images)}")
    for i in failed:  # one more try for any page that failed
        try:
            texts[i] = read_page_picture(claude_client, gemini_client, images[i], i + 1)
        except Exception as e:
            texts[i] = f"[Troy couldn't read page {i + 1}: {explain_error(e)}]"
    result = troy_study.split_page_texts(texts)
    if not result["sections"]:
        st.session_state.study_note = "Troy looked at every page but found no words to read."
        st.session_state.study_ocr = None
        return
    start_study(job["name"], result["sections"])


def save_study_progress():
    s = st.session_state.study
    if not s:
        return
    s["updated"] = time.time()
    st.session_state.study_saved = {
        "name": s["name"], "sections": s["sections"], "idx": s["idx"], "updated": s["updated"],
    }
    queue_save()


def go_to_section(i):
    s = st.session_state.study
    s["idx"] = max(0, min(i, len(s["sections"]) - 1))
    st.session_state.study_autoread = True
    save_study_progress()


def add_study_answer(kind, question, answer, quiz=None):
    s = st.session_state.study
    item = {"kind": kind, "q": question, "a": answer, "quiz": quiz, "autoplay": auto_speak}
    if (answer and auto_speak and use_human_voice and api_key
            and not st.session_state.get("tts_off_today")):
        tmp = {"text": answer}
        make_voice(tmp)
        item.update({k: tmp[k] for k in ("audio", "voice_note") if k in tmp})
    s["qa"].setdefault(str(s["idx"]), []).append(item)


def parse_quiz(text):
    m = re.search(r"\{.*\}", text, re.S)
    data = json.loads(m.group(0)) if m else {}
    choices = [str(c) for c in data.get("choices", [])][:4]
    ans = int(data.get("answer_index", 0))
    if len(choices) < 2 or not (0 <= ans < len(choices)) or not data.get("question"):
        raise ValueError("bad quiz")
    return {"question": str(data["question"]), "choices": choices, "answer": ans,
            "why": str(data.get("why", "")), "picked": None}


READ_ALONG_JS = """
(() => {
  const box = document.getElementById("%(id)s");
  if (!box || box.dataset.ready) return;
  box.dataset.ready = "1";
  const RATE = %(rate)s;
  const spans = [...box.querySelectorAll(".ts")];
  function bestVoice() {
    if (!window.speechSynthesis) return null;
    const voices = speechSynthesis.getVoices().filter(v => /^en/i.test(v.lang));
    const rank = v => (/premium/i.test(v.name) ? 60 : 0) + (/natural|neural|online/i.test(v.name) ? 50 : 0)
      + (/enhanced/i.test(v.name) ? 40 : 0) + (/google/i.test(v.name) ? 30 : 0)
      + (/en[-_]US/i.test(v.lang) ? 5 : 0);
    voices.sort((a, b) => rank(b) - rank(a));
    return voices[0] || null;
  }
  function clear() { spans.forEach(x => x.classList.remove("on")); }
  function speakFrom(i0) {
    if (!window.speechSynthesis) return;
    if (window.troyAudio) window.troyAudio.stop(); else speechSynthesis.cancel();
    const A = window.troyAudio;
    const voice = bestVoice();
    const list = [];
    spans.slice(i0).forEach((sp, k) => {
      const u = new SpeechSynthesisUtterance(sp.textContent);
      u.rate = RATE;
      if (A) A.tune(u, RATE);
      else if (voice) { try { u.voice = voice; u.lang = voice.lang; } catch (e) {} }
      u.onstart = () => { clear(); sp.classList.add("on");
        const sc = document.querySelector('[data-testid="stAppScrollToBottomContainer"]');
        if (sc) { const r = sp.getBoundingClientRect(), h = sc.getBoundingClientRect();
          if (r.bottom > h.bottom - 140 || r.top < h.top + 90)
            sc.scrollBy({ top: r.top - h.top - 120, behavior: "smooth" }); } };
      if (k === spans.length - i0 - 1) u.onend = () => clear();
      list.push(u);
    });
    if (A) A.sayAll(list); else list.forEach(u => speechSynthesis.speak(u));
  }
  // Tap any sentence to start reading from there.
  spans.forEach((sp, i) => sp.addEventListener("click", () => speakFrom(i)));
  %(start)s
})();
"""


def read_along(sec, autoplay, rate):
    box_id = f"troy-read-{uuid4().hex}"
    paras = [p for p in re.split(r"\n\s*\n", sec["text"]) if p.strip()] or [sec["text"]]
    out, i = [], 0
    for p in paras:
        spans = []
        for sentence in troy_study.sentences(p):
            spans.append(f'<span class="ts" data-i="{i}">{html.escape(sentence)}</span>')
            i += 1
        out.append("<p>" + " ".join(spans) + "</p>")
    start = ""
    if autoplay:
        # New section: jump back to its title (Troy's own scroll area only, so
        # Safari's page doesn't move), then read from the first sentence.
        start = ("const top = () => { const sc = document.querySelector("
                 "'[data-testid=\"stAppScrollToBottomContainer\"]'); if (sc) sc.scrollTop = 0; };"
                 "[50, 400, 900, 1600].forEach(ms => setTimeout(top, ms));"
                 "setTimeout(() => speakFrom(0), 300);")
    js = READ_ALONG_JS % {"id": box_id, "rate": rate, "start": start}
    st.html(f'<div class="troy-read" id="{box_id}">{"".join(out)}</div><script>{js}</script>',
            unsafe_allow_javascript=True)


def study_take_files(named):
    """PDFs (or zips of PDFs) added in Study: one PDF opens; several = pick one."""
    pdfs = []
    for name, data in named:
        low = (name or "").lower()
        if low.endswith(".pdf"):
            pdfs.append((name, data))
        elif low.endswith(".zip"):
            inside, _, problem = unzip(name, data, for_study=True)
            if problem:
                st.session_state.study_note = problem
            pdfs += [(x["name"], x["data"]) for x in inside if x["mime"] == "application/pdf"]
    if len(pdfs) == 1:
        load_study_pdf(*pdfs[0])
    elif len(pdfs) > 1:
        st.session_state.zip_pdfs = pdfs
        st.session_state.study = None
    elif not st.session_state.get("study_note"):
        st.session_state.study_note = "No PDF found there. Study mode needs a PDF (or a zip with PDFs in it)."


def render_study():
    s = st.session_state.study
    note = st.session_state.pop("study_note", None)
    if note:
        st.warning(note)
    # A PDF handed over from the chat ("Study this section by section")
    pending = st.session_state.pop("study_load", None)
    if pending:
        load_study_pdf(pending["name"], pending["data"])
        st.rerun()

    if not s:
        st.markdown("### 📘 Study a PDF")
        st.caption("Troy reads it to you section by section while you follow along. "
                   "Tap Quiz me or Explain, or ask him anything about it.")
        st.caption("Add the PDF with Upload below or the ＋ in the message box. "
                   "Use the mic or type to ask Troy questions while you study.")
        saved = st.session_state.study_saved
        if saved:
            n = len(saved["sections"])
            if st.button(f"Continue “{saved['name']}” — section {saved['idx'] + 1} of {n}",
                         key="study_resume", icon=":material/play_arrow:", type="primary"):
                st.session_state.study = dict(saved, qa={})
                st.session_state.study_autoread = True   # Troy picks up reading right away
                st.rerun()
        if st.session_state.get("last_pdf"):
            name = st.session_state.last_pdf["name"]
            if st.button(f"Study “{name}” (the PDF you sent)", key="study_last_pdf",
                         icon=":material/description:"):
                load_study_pdf(name, st.session_state.last_pdf["data"])
                st.rerun()
        job = st.session_state.get("study_ocr")
        if job:
            n = job["pages"]
            why = ("its words are stored as font codes"
                   if job["why"] == "garbled" else "it's scanned pictures of pages")
            st.markdown(f"**📄 {html.escape(job['name'])}** — {n} pages")
            if brain == "claude" or (brain == "gemini" and n <= 15):
                # Troy handles it himself: read the page pictures, then study.
                st.caption(f"This PDF can't be read for free because {why}, so Troy is "
                           "reading the pages himself (about 2¢ per 40 pages, one time — "
                           "it's saved afterward).")
                read_pdf_by_eye(job)
                st.rerun()
            elif brain == "gemini":
                st.warning(f"This PDF needs to be read page by page because {why}, and "
                           f"{n} pages is more than Troy's free Gemini brain allows in a day. "
                           "Add your Claude key in Settings and add the PDF again.")
            else:
                st.warning("Add Troy's Claude key in Settings, then add the PDF again.")
            if st.button("Cancel", key="ocr_cancel", type="tertiary"):
                st.session_state.study_ocr = None
                st.rerun()
        choices = st.session_state.get("zip_pdfs")
        if choices:
            st.markdown("**Which PDF do you want to study?**")
            for i, (pname, pdata) in enumerate(choices):
                if st.button(pname, key=f"zip_pick_{i}", icon=":material/picture_as_pdf:",
                             width="stretch"):
                    st.session_state.zip_pdfs = None
                    load_study_pdf(pname, pdata)
                    st.rerun()
        # Laptop: PDFs and zips kept on Troy's drive (D:\Troy\Study) open with one tap.
        if st.session_state.get("drive_on", True) and troy_drive.status() == "ready":
            st.markdown(f"**From Troy's drive** — `{troy_drive.home() / 'Study'}`")
            kept = troy_drive.study_files()
            if not kept:
                st.caption("Nothing there yet. Copy your PDFs or zips into that folder once, "
                           "and they'll be here every time — no uploading.")
            for i, p in enumerate(kept):
                size = p.stat().st_size / (1024 * 1024)
                icon = ":material/folder_zip:" if p.suffix.lower() == ".zip" else ":material/picture_as_pdf:"
                if st.button(f"{p.name}  ·  {size:.1f} MB", key=f"drive_study_{i}", icon=icon,
                             width="stretch"):
                    with st.spinner(f"Opening {p.name}..."):
                        study_take_files([(p.name, p.read_bytes())])
                    st.rerun()
            if st.button("Open the Study folder", key="open_study_folder", type="tertiary",
                         icon=":material/folder_open:"):
                troy_drive.open_study_folder()
        up = st.file_uploader("Add a PDF (or a zip of PDFs) to study", type=["pdf", "zip"],
                              key="study_upload")
        if up is not None and st.session_state.get("study_up_seen") != up.file_id:
            st.session_state.study_up_seen = up.file_id
            kept_at = troy_drive.keep_for_study(up.name, up.getvalue()) \
                if st.session_state.get("drive_on", True) else None
            if kept_at:
                st.toast(f"Saved on Troy's drive: {kept_at}", icon=":material/save:")
            study_take_files([(up.name, up.getvalue())])
            st.rerun()
        if st.button("Back to chat", key="study_back_chat", type="tertiary",
                     icon=":material/arrow_back:"):
            st.session_state.study_on = False
            st.rerun()
        return

    sections = s["sections"]
    idx = s["idx"]
    sec = sections[idx]
    n = len(sections)

    st.markdown(f'<div class="troy-study-doc">📘 {html.escape(s["name"])}</div>',
                unsafe_allow_html=True)
    st.progress((idx + 1) / n, text=f"Section {idx + 1} of {n}")
    if sec.get("group"):
        st.markdown(f'<div class="troy-study-group">{html.escape(sec["group"])}</div>',
                    unsafe_allow_html=True)
    st.markdown(f'<div class="troy-study-title">{html.escape(section_label(sec))}</div>',
                unsafe_allow_html=True)

    speed = st.segmented_control(
        "Reading speed", ["0.8×", "1×", "1.2×", "1.5×"], default="1×",
        key="read_speed", label_visibility="collapsed",
    ) or "1×"
    rate = float(speed.rstrip("×"))
    autoplay = st.session_state.pop("study_autoread", False) and auto_speak
    read_along(sec, autoplay, rate)

    nav = st.container(horizontal=True, key="study_nav", gap="small")
    if nav.button("Back", key="study_prev", icon=":material/skip_previous:", disabled=idx == 0):
        go_to_section(idx - 1)
        st.rerun()
    if nav.button("Read again", key="study_again", icon=":material/replay:"):
        st.session_state.study_autoread = True
        st.rerun()
    if nav.button("Stop", key="study_stop", icon=":material/stop:"):
        st.html("<script>window.troyAudio && window.troyAudio.stop();"
                "window.speechSynthesis && speechSynthesis.cancel();</script>",
                unsafe_allow_javascript=True)
    if nav.button("Next", key="study_next", icon=":material/skip_next:",
                  type="primary", disabled=idx >= n - 1):
        go_to_section(idx + 1)
        st.rerun()

    st.markdown('<div class="troy-study-label">Need help with this part?</div>',
                unsafe_allow_html=True)
    helprow = st.container(horizontal=True, key="study_help", gap="small")
    action = None
    if helprow.button("Quiz me", key="study_quiz", icon=":material/quiz:"):
        action = ("quiz", None)
    if helprow.button("Explain it", key="study_explain", icon=":material/lightbulb:"):
        action = ("explain", None)
    style_row = st.container(horizontal=True, key="study_styles", gap="small")
    for key, (label, _) in STUDY_STYLES.items():
        if style_row.button(label, key=f"study_style_{key}"):
            action = ("style", key)

    if action:
        kind, key = action
        try:
            with st.spinner("Troy is thinking..."):
                if kind == "quiz":
                    raw = ask_brain_once(
                        "Make ONE quiz question about this section. Pick at random between "
                        "true/false and multiple choice (3 choices). Reply with only JSON: "
                        '{"question": "...", "choices": ["..."], "answer_index": 0, '
                        '"why": "one sentence pointing to what the section says"}',
                        section_for_brain(sec), max_tokens=400)
                    quiz = parse_quiz(raw)
                    add_study_answer("quiz", "Quiz me", "", quiz=quiz)
                elif kind == "explain":
                    ans = ask_brain_once(
                        "Explain this section in plain English in under 150 words: what it "
                        "means and what it looks like on the job.", section_for_brain(sec))
                    add_study_answer("explain", "Explain it", ans)
                else:
                    label, instruction = STUDY_STYLES[key]
                    ans = ask_brain_once(instruction, section_for_brain(sec), max_tokens=900)
                    add_study_answer("style", label, ans)
        except Exception as e:
            add_study_answer("error", "", explain_error(e))
        st.rerun()

    # Answers for this section
    for j, item in enumerate(s["qa"].get(str(idx), [])):
        with st.chat_message("assistant"):
            if item["kind"] == "quiz" and item.get("quiz"):
                qz = item["quiz"]
                st.markdown(f"**Quiz:** {qz['question']}")
                if qz["picked"] is None:
                    row = st.container(horizontal=True, key=f"quizrow_{idx}_{j}", gap="small")
                    for c_i, choice in enumerate(qz["choices"]):
                        if row.button(choice, key=f"quiz_{idx}_{j}_{c_i}"):
                            qz["picked"] = c_i
                            right = c_i == qz["answer"]
                            verdict = ("✅ That's right. " if right else
                                       f"❌ Not quite — it's “{qz['choices'][qz['answer']]}”. ")
                            item["a"] = verdict + qz["why"]
                            item["autoplay"] = auto_speak
                            if (auto_speak and use_human_voice and api_key
                                    and not st.session_state.get("tts_off_today")):
                                tmp = {"text": item["a"]}
                                make_voice(tmp)
                                item.update({k: tmp[k] for k in ("audio", "voice_note") if k in tmp})
                            st.rerun()
                if item["a"]:
                    st.write(item["a"])
            else:
                if item["q"] and item["kind"] in ("ask",):
                    st.caption(f"You asked: {item['q']}")
                elif item["q"]:
                    st.caption(item["q"])
                st.write(item["a"])
            if item["a"]:
                ap = item.pop("autoplay", False) and auto_speak
                if item.get("audio"):
                    st.audio(item["audio"], format="audio/wav")
                    if ap:
                        play_voice(item["audio"])
                else:
                    if item.get("voice_note"):
                        st.caption(item["voice_note"])
                    speak_reply(item["a"], autoplay=ap)

    if st.button("Close this PDF", key="study_close", type="tertiary", icon=":material/close:"):
        st.session_state.study = None
        st.rerun()


def ask_study_question(question):
    s = st.session_state.study
    sec = s["sections"][s["idx"]]
    recent = s["qa"].get(str(s["idx"]), [])[-3:]
    earlier = "\n".join(f"Paul: {i['q']}\nTroy: {i['a']}" for i in recent if i["kind"] == "ask")
    task = (("Earlier questions about this section:\n" + earlier + "\n\n") if earlier else "") + \
        f"Paul asks: {question}\nAnswer from the section. If he asks about a word or a " \
        "sentence, explain it simply."
    try:
        with st.spinner("Troy is thinking..."):
            ans = ask_brain_once(task, section_for_brain(sec))
        add_study_answer("ask", question, ans)
    except Exception as e:
        add_study_answer("error", question, explain_error(e))


if st.session_state.study_on:
    render_study()

# ---- Paul answered Troy's drive request (Allow once / Allow this folder / Deny) ----
if st.session_state.get("perm_choice"):
    _choice = st.session_state.pop("perm_choice")
    if st.session_state.get("tool_turn") and st.session_state.tool_turn.get("ask"):
        answer_permission(_choice)
    st.rerun()

# ---- Talk mode: Paul spoke and paused, so the recording came in by itself ----
talk_said = None
if talk is not None and getattr(talk, "utterance", None):
    try:
        clip = json.loads(talk.utterance)
        clip_bytes = base64.b64decode(clip["b64"])
    except Exception:
        clip_bytes = b""
    spoke = False
    if clip_bytes and len(clip_bytes) <= MAX_AUDIO_BYTES and api_key and brain:
        try:
            with st.spinner("Listening..."):
                talk_said = transcribe(clip_bytes, "audio/wav")
        except Exception as e:
            troy_doctor.log_error("writing down what Paul said in Talk", e)
            talk_said = None
            st.session_state.talk_note = hearing_problem(e)
    if talk_said and talk_said.strip(" .") :
        auto_speak = True  # in a conversation Troy always answers out loud
        if st.session_state.study_on and st.session_state.study:
            ask_study_question(talk_said)
        else:
            # No PDF open yet: talk to Troy like normal (show the chat so Paul
            # sees and hears the answer).
            st.session_state.study_on = False
            send_to_troy("🎤 " + talk_said, [], talk_said)
        spoke = True
    elif not api_key:
        st.session_state.talk_note = "Talk needs the Gemini key (it writes down what you say)."
    st.session_state.talk_rev = uuid4().hex  # tells the Talk button to listen again
    st.rerun()
if st.session_state.get("talk_note"):
    st.warning(st.session_state.pop("talk_note"))

# Study page with no PDF open yet: talking or typing goes to Troy like normal
# (no more "Add a PDF first"). A PDF added with ＋ still opens in Study.
if (st.session_state.study_on and not st.session_state.study
        and (prompt or send_voice) and not attached):
    st.session_state.study_on = False

if st.session_state.study_on and (prompt or send_voice or attached):
    has_files = bool(attached)
    if not brain and not has_files:
        st.warning("Add Troy's Claude key (or a Gemini key) in the sidebar first, then try again.")
    elif has_files:
        study_take_files([(f.name, f.getvalue()) for f in attached])
        st.rerun()
    elif not st.session_state.study:
        st.warning("Add a PDF first: tap ＋ or use “Add a PDF to study”.")
    elif send_voice:
        try:
            with st.spinner("Listening..."):
                words = transcribe(voice_audio.getvalue(), voice_audio.type or "audio/wav")
            ask_study_question(((prompt + " ") if prompt else "") + words)
            st.rerun()
        except Exception as e:
            troy_doctor.log_error("writing down a voice message", e)
            st.warning(hearing_problem(e))
    else:
        ask_study_question(prompt)
        st.session_state.hide_keyboard = True
        st.rerun()
elif prompt or send_voice or ask_about_files:
    parts, problem = file_parts(attached)
    if not brain:
        st.warning("Add Troy's Claude key (or a Gemini key) in the sidebar first, then try again.")
    elif problem:
        troy_doctor.log_error("reading an attached file", detail=problem)
        st.warning(problem)
    elif send_voice:
        audio_bytes = voice_audio.getvalue()
        mime = voice_audio.type or "audio/wav"
        if len(audio_bytes) > MAX_AUDIO_BYTES:
            st.warning("That recording is too large. Please record a shorter message.")
        elif brain == "claude" and not api_key:
            st.warning("Voice messages need the Gemini key. For now, tap the 🎤 on your "
                       "keyboard and talk — it types for you.")
        elif brain == "claude":
            try:
                with st.spinner("Listening..."):
                    words = transcribe(audio_bytes, mime)
                said = (prompt + "\n\n" + words).strip() if prompt else words
                send_to_troy("🎤 " + said + file_label(attached), parts, said)
                st.rerun()
            except Exception as e:
                troy_doctor.log_error("writing down a voice message", e)
                st.warning(hearing_problem(e))
        else:
            audio_part = genai.types.Part.from_bytes(data=audio_bytes, mime_type=mime)
            note = "This is Paul's voice message. Reply to what he said."
            send_to_troy("🎤 Voice message" + file_label(attached), parts,
                         (prompt + "\n\n" + note) if prompt else note, audio=audio_part)
            st.rerun()
    else:
        text = prompt or "Please read the attached file(s) and help me understand them."
        send_to_troy(text + file_label(attached), parts, text)
        st.rerun()


# ---- Learning: after the reply is on screen, Troy keeps what's worth remembering ----
# Speed rev: learning runs in the background; its result is picked up on the next screen
_lf = st.session_state.get("learn_future")
if _lf is not None and _lf.done():
    st.session_state.learn_future = None
    try:
        _mem, _notes = _lf.result()
        if _notes:
            save_memory(_mem)
            for _n in _notes[:3]:
                st.toast(_n, icon=":material/psychology:")
    except Exception as e:
        troy_doctor.log_error("learning from the chat", e)
if st.session_state.learn_queue and st.session_state.get("learn_future") is None:
    _paul, _troy = st.session_state.learn_queue.pop(0)
    st.session_state.learn_queue = []
    if brain == "claude" and learn_on:
        st.session_state.learn_future = _learn_pool().submit(
            troy_memory.learn, st.session_state.claude, dict(st.session_state.memory), _paul, _troy)
