# Wake phrase "<name>, <command>" (an optional greeting before the name) for dictate.py (used only on AC power and while listening is on).
# Silero VAD (onnxruntime, CPU, ~0.2 ms per 32 ms chunk) gates the audio; each finished speech
# segment goes to the already loaded Whisper on the NPU, and only text that starts with the wake
# phrase is acted on. Other speech is transcribed locally, never logged or stored.
# The name alone -> beep, the next phrase within 6 s is the command. The same window is opened by
# dictate.py after every answer (Alice-style follow-up): speech that STARTS inside it is a command.
import os, re, time, wave, queue, threading, collections
import numpy as np
import onnxruntime as ort

import voice_settings

GREETING = r"(?:привет\w*|эй|окей|ok|okay|хей|hey|hi|hello)"
# Whisper: Гима, Гимма, Джемма; over music also Гемба, Генба, Гимба, Гембат, Генбасс, Емма (heard on the Claw 2026-11-03)
GEMMA = (r"(?:г|дж|дэ)[еэиы][мн]+б?[аеуыи][тс]*|[еэ]мм[аеуыи]|гам+[аеу]|(?:g|j|dj)[eiy]m+a")
_wake = {"key": None, "re": None}


def wake_re():
    """'[привет/hey,] <name>, <command>' at the start of a phrase. The name and the spellings Whisper produces
    for it come from the settings (assistant_name + wake_names, later filled by the name trainer)."""
    names = [voice_settings.get("assistant_name") or ""] + list(voice_settings.get("wake_names") or [])
    key_list = []
    for n in names:
        low = n.lower().strip()
        if low and low not in key_list:
            key_list.append(low)
    if any(n in key_list for n in ("сэйсо", "сейсо", "sayso")):
        for v in ("sayso", "say so", "seiso", "say-so", "сэйсо"):
            if v not in key_list:
                key_list.append(v)
    key = tuple(key_list)
    if key != _wake["key"]:
        # е, э and ё count as one letter: Whisper writes the same "Сэйса" as "Сейса" from one try to the next
        alts = [re.escape(n.replace("ё", "е").replace("э", "е")).replace("\\ ", "[\\s-]*").replace("\\-", "[\\s-]*")
                .replace("е", "[еэё]") for n in key]
        if "гемма" in key:
            alts.append(GEMMA)
        _wake["re"] = re.compile(r"^\W*(?:" + GREETING + r"\W+)?(?:" + "|".join(alts or ["мурмур"]) + r")\b\W*(.*)$",
                                 re.I | re.S)
        _wake["key"] = key
    return _wake["re"]


CHUNK, RATE = 512, 16000                 # Silero v5 at 16 kHz: 512 samples + 64 samples of context
ON, OFF = 0.5, 0.35                      # speech starts above ON, ends after END_CHUNKS below OFF
END_CHUNKS, MIN_CHUNKS, MAX_CHUNKS = 14, 12, 470   # 0.45 s silence (was 0.6), 0.4 s min, 15 s max
# a follow-up phrase is sent 0.6 s after its end: speech that goes on by then is the same reply ("..., эпизод 4.
# Кто такой Люк Скайуокер?" ran as two commands at once and both answers talked over each other, 2026-11-08)
MERGE_CHUNKS = 38  # 1.2 s: room to breathe mid-reply (0.6 s cut replies in two, 2 s felt slow; user 2026-11-08)
QUICK_STOP = re.compile(
    r"\W*(?:стоп|хватит|отмена|отмени|достаточно|замолчи|молчи|stop|cancel|enough|shut up|quiet|be quiet)\W*", re.I)
FOLLOW_MAX_CHUNKS = 940  # 30 s: a phrase to the assistant in a follow-up window (chat) can be long
FOLLOW_UP_SEC = 6
# Noise vs speech. Silero gives a voice 0.9+, steady noise (an open window, a fan) hovers around 0.3-0.6 and kept
# a segment (and the follow-up window waiting for it) open up to 15 s. So a phrase starts only on several confident
# chunks and ends once no confident chunk came for HOLD_CHUNKS, even if the noise stays above OFF.
CONF = 0.7
START_CONF = 3          # of the last 5 chunks (0.16 s)
HOLD_CHUNKS = 25        # 0.8 s without a confident chunk = the phrase is over, the rest is noise
DEBUG_VAD = False       # True: log VAD levels every 0.5 s while the listener is active (tuning CONF)
BARGE_WIN, BARGE_STEP = 50, 16           # while the voice talks: transcribe the last 1.6 s every 0.5 s


class WakeListener:
    def __init__(self, model_path, transcribe, on_command, active, beep, log, on_barge=None, on_stop=None):
        so = ort.SessionOptions()
        so.intra_op_num_threads = so.inter_op_num_threads = 1
        self.sess = ort.InferenceSession(model_path, so, providers=["CPUExecutionProvider"])
        self.transcribe, self.on_command, self.active, self.beep, self.log = transcribe, on_command, active, beep, log
        self.q = queue.Queue(maxsize=400)
        self.awaiting_until = 0.0
        self.prefix = None  # (audio, time): what was said while the key was still down for a tap / short hold
        self.on_barge, self.barge, self._barge_busy = on_barge, False, False
        self.on_stop = on_stop  # a stop word inside a follow-up phrase that noise keeps from ending
        self.recent = collections.deque(maxlen=BARGE_WIN)  # (chunk, vad prob) for barge-in
        self._since = 0
        threading.Thread(target=self._loop, daemon=True).start()

    def feed(self, block):
        """Called from the audio callback: must never block."""
        try:
            self.q.put_nowait(block)
        except queue.Full:
            pass

    def _reset(self):
        self.state = np.zeros((2, 1, 128), np.float32)
        self.ctx = np.zeros(64, np.float32)
        self.buf = np.zeros(0, np.float32)
        self.speech, self.seg, self.silence = False, [], 0
        self.follow = False  # did the current speech start inside a follow-up window?
        self.pre = collections.deque(maxlen=10)  # 0.32 s before the speech onset
        self.hist = collections.deque(maxlen=5)  # last probabilities before a phrase starts
        self.since_conf = 0
        self.dbg = []
        self.pending, self.pending_wait = None, 0  # a follow-up phrase waiting for its continuation

    def _prob(self, chunk):
        x = np.concatenate([self.ctx, chunk])[None]
        out, self.state = self.sess.run(None, {"input": x, "state": self.state, "sr": np.array(RATE, np.int64)})
        self.ctx = chunk[-64:]
        return float(out[0][0])

    def _loop(self):
        self._reset()
        was_active = False
        while True:
            block = self.q.get()
            if not self.active():
                if was_active:
                    self._flush()  # (the key pressed for dictation: the waiting phrase still counts)
                    self._reset()
                was_active = False
                continue
            was_active = True
            self.buf = np.concatenate([self.buf, block])
            while len(self.buf) >= CHUNK:
                chunk, self.buf = self.buf[:CHUNK], self.buf[CHUNK:]
                p = self._prob(chunk)
                self._barge_tick(chunk, p)
                self._debug(p)
                if self.speech:
                    self.seg.append(chunk)
                    self.silence = self.silence + 1 if p < OFF else 0
                    self.since_conf = 0 if p >= CONF else self.since_conf + 1
                    noise = self.since_conf >= HOLD_CHUNKS
                    limit = FOLLOW_MAX_CHUNKS if self.follow else MAX_CHUNKS
                    if self.silence >= END_CHUNKS or noise or len(self.seg) >= limit:
                        if DEBUG_VAD or voice_settings.get("debug_wake"):
                            self.log(f"[wake-debug] segment end: {len(self.seg) * CHUNK / RATE:.1f} s, "
                                     f"{'max length' if len(self.seg) >= limit else 'noise only' if noise and self.silence < END_CHUNKS else 'silence'}")
                        tail = max(self.silence, self.since_conf - 6 if noise else 0)  # the noise tail is cut off
                        if len(self.seg) - tail >= MIN_CHUNKS:
                            chunks = self.seg[:len(self.seg) - tail] if noise else self.seg
                            if self.follow:
                                self.pending, self.pending_wait = chunks, MERGE_CHUNKS
                                if len(chunks) * CHUNK / RATE < 1.5:  # short: maybe "стоп", which must not wait 2 s
                                    threading.Thread(target=self._quick_stop, args=(chunks,), daemon=True).start()
                            else:
                                self._dispatch(chunks, False)
                        self.speech, self.seg, self.silence = False, [], 0
                else:
                    self.pre.append(chunk)
                    self.hist.append(p)
                    if p > ON and sum(q >= CONF for q in self.hist) >= START_CONF:
                        self.since_conf = 0
                        if self.pending is not None:  # the reply goes on after a pause: one phrase
                            self.speech, self.seg, self.silence = True, self.pending + list(self.pre), 0
                            self.follow, self.pending = True, None
                        else:
                            self.speech, self.seg, self.silence = True, list(self.pre), 0
                            self.follow = time.time() < self.awaiting_until
                            if self.follow and self.prefix is not None:
                                if time.time() - self.prefix[1] < 8:  # "Рас-" said with the key down + "-скажи ..."
                                    self.seg = [self.prefix[0]] + self.seg
                                self.prefix = None
                    elif self.pending is not None:
                        self.pending_wait -= 1  # (also 0 from _quick_stop)
                        if self.pending_wait <= 0:
                            self._flush()

    def _quick_stop(self, chunks):
        try:
            if QUICK_STOP.fullmatch(self.transcribe(np.concatenate(chunks)) or "") and self.pending is chunks:
                self.pending_wait = 0  # the loop sends it with its next chunk
        except Exception:
            pass

    def _dispatch(self, chunks, follow):
        threading.Thread(target=self._handle, args=(np.concatenate(chunks), follow), daemon=True).start()

    def _flush(self):
        if self.pending is not None:
            pending, self.pending = self.pending, None
            self._dispatch(pending, True)

    def _debug(self, p):
        if not DEBUG_VAD:
            return
        self.dbg.append(p)
        if len(self.dbg) >= 16:
            d, self.dbg = self.dbg, []
            self.log(f"[vad] max {max(d):.2f} mean {sum(d) / len(d):.2f} conf {sum(q >= CONF for q in d)}/16 "
                     f"{'speech' if self.speech else '-'}{' follow' if self.follow and self.speech else ''}")

    def _barge_tick(self, chunk, p):
        """VAD segments do not end while the voice plays (it is speech too), so a "стоп" said over it
        is caught by a rolling window instead of waiting for 0.6 s of silence."""
        # also inside a follow-up phrase: background noise can keep the VAD from ever hearing the pause after "стоп"
        stop_only = not self.barge and self.follow and self.speech and self.on_stop is not None
        if not ((self.barge and self.on_barge) or stop_only):
            self.recent.clear()
            self._since = 0
            return
        self.recent.append((chunk, p))
        self._since += 1
        if self._since < BARGE_STEP or self._barge_busy or len(self.recent) < 20:
            return
        self._since = 0
        peak = max(q for _, q in self.recent)
        if peak < ON:
            if voice_settings.get("debug_barge"):
                self.log(f"[barge-debug] quiet window, vad {peak:.2f}")
            return  # nobody talks (or the voice is too quiet to reach the mic)
        audio = np.concatenate([c for c, _ in self.recent])
        self._barge_busy = True

        def run():
            try:
                started = time.time()
                text = self.transcribe(audio)
                self._barge_debug(audio, peak, time.time() - started, text)
                if text and stop_only and self.follow and self.speech and self.on_stop(text):
                    self.recent.clear()
                    self.speech, self.seg, self.silence = False, [], 0
                elif text and self.barge and self.on_barge(text):
                    self.barge = False
                    self.recent.clear()
                    self.speech, self.seg, self.silence = False, [], 0  # drop the voice+"стоп" segment
            finally:
                self._barge_busy = False
        threading.Thread(target=run, daemon=True).start()

    def _barge_debug(self, audio, peak, took, text):
        """Setting debug_barge (off by default, this records the mic): what each barge-in window held, to tell echo
        from a logic fault. Text to the log, the audio to <user dir>\\barge_debug, at most 300 windows per run."""
        if not voice_settings.get("debug_barge"):
            return
        self._debug_n = getattr(self, "_debug_n", 0) + 1
        rms = float(np.sqrt(np.mean(audio ** 2)))
        self.log(f"[barge-debug] #{self._debug_n} vad {peak:.2f} rms {rms:.3f} whisper {took:.2f}s text {text!r}")
        if self._debug_n > 300:
            return
        try:
            folder = os.path.join(voice_settings.USER_DIR, "barge_debug")
            os.makedirs(folder, exist_ok=True)
            with wave.open(os.path.join(folder, f"{time.strftime('%Y%m%d-%H%M%S')}-{self._debug_n}.wav"), "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
                w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
        except OSError as e:
            self.log(f"[barge-debug] not saved: {e!r}")

    def _handle(self, audio, follow=False):
        text = self.transcribe(audio)
        if voice_settings.get("debug_wake"):  # off by default: this logs what is said near the mic
            rms = float(np.sqrt(np.mean(audio ** 2)))
            self._wake_n = getattr(self, "_wake_n", 0) + 1
            self.log(f"[wake-debug] {time.strftime('%H:%M:%S')} #{self._wake_n} {len(audio) / RATE:.1f} s, rms {rms:.3f}, "
                     f"follow {follow}: {text!r}")
            if voice_settings.get("debug_wake_audio") and self._wake_n <= 200:  # and records it: diagnostics only
                try:
                    folder = os.path.join(voice_settings.USER_DIR, "wake_debug")
                    os.makedirs(folder, exist_ok=True)
                    with wave.open(os.path.join(folder, f"{time.strftime('%H%M%S')}-{self._wake_n}.wav"), "wb") as w:
                        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
                        w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
                except OSError as e:
                    self.log(f"[wake-debug] not saved: {e!r}")
        if not text:
            return
        if follow:  # follow-up: after the bare name or after an answer
            self.awaiting_until = 0
            W = wake_re()
            text = W.sub(lambda m: m.group(1), text) if W.match(text) else text  # "Гемма, а завтра?" too
            if not text.strip(" .,!?"):  # just the name again: keep waiting for the command
                self.beep()
                self.awaiting_until = time.time() + FOLLOW_UP_SEC
                return
            self.log(f"[wake] command: {text}")
            self.on_command(text)
            return
        m = wake_re().match(text.strip())
        if not m:
            return
        cmd = m.group(1).lstrip(" .,!?").rstrip()  # keep the final "?"/"!": "напиши … как дела?" types it
        self.beep()
        if cmd:
            self.log(f"[wake] {text}")
            self.on_command(cmd)
        else:
            self.log("[wake] listening for a command")
            self.awaiting_until = time.time() + FOLLOW_UP_SEC
