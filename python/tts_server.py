# Silero TTS for SaySo: a separate process in its own venv (<app>\tts\.venv: torch + silero), so torch never
# enters the dictation stack. Started by gemma_agent.ensure_tts() while the Silero voice is loaded
# (voice_state.txt = on), stopped by "выгрузи голосовую модель" / the Settings button.
# HTTP on 127.0.0.1:47345:
#   GET  /health          -> {"ready": bool, "device": "cpu"|"cuda", "speakers": [...]}
#   POST /synth {text, speaker, rate (-5..5), volume (0..100), path} -> {"path": path, "sec": audio seconds}
# Silero does not read digits: numbers, times and "%" are spelled out here (num2words).
import json, os, re, sys, threading, time, wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TTS_DIR = os.path.join(HERE, "tts")
MODELS = os.path.join(TTS_DIR, "models")
PORT = 47345
RATE = 24000
STATE = {"ready": False, "device": "cpu", "error": ""}
LOCK = threading.Lock()  # one synthesis at a time: the model is not thread safe, and the CPU is the limit anyway


def log(msg):
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


# ---------------------------------------------------------------- text: numbers to words
def _words(n, gender="m"):
    from num2words import num2words
    w = num2words(int(n), lang="ru")
    if gender == "f":  # "одна / две минуты", "одна тысяча" is fine either way
        w = re.sub(r"\bодин$", "одна", w)
        w = re.sub(r"\bдва$", "две", w)
    return w


def _time(h, m):
    if m == "00":
        return f"{_words(h)} ровно"
    return f"{_words(h)} {'ноль ' if m.startswith('0') else ''}{_words(m)}"


def normalize(text):
    t = re.sub(r"\b(\d{1,2}):(\d{2})\b", lambda m: _time(m.group(1), m.group(2)), text)  # 05:15 -> пять пятнадцать
    t = re.sub(r"(\d+)\s*%", lambda m: f"{m.group(1)} процентов", t)
    # 1,5 / 1.5 -> "одна целая пять"
    t = re.sub(r"\b(\d+)[.,](\d+)\b", lambda m: f"{_words(m.group(1), 'f')} целых {_words(m.group(2), 'f')}", t)
    t = re.sub(r"\b\d+\b", lambda m: _words(m.group(0)), t)
    t = t.replace("TDP", "ти ди пи").replace("Wi-Fi", "вай фай").replace("Bluetooth", "блютус")
    return t


# ---------------------------------------------------------------- model
MODEL = {}


def load(device):
    import torch
    torch.set_num_threads(max(1, min(4, (os.cpu_count() or 4) // 2)))
    os.makedirs(MODELS, exist_ok=True)
    os.chdir(MODELS)  # silero_tts() downloads models.yml and the model package into the working folder
    from silero import silero_tts
    t0 = time.time()
    model, _ = silero_tts(language="ru", speaker="v5_ru")
    dev = "cuda" if device in ("cuda", "auto") and torch.cuda.is_available() else "cpu"
    model.to(torch.device(dev))
    MODEL["m"] = model
    STATE["device"] = dev
    log(f"model loaded on {dev} in {time.time() - t0:.1f}s, speakers {model.speakers}")
    t0 = time.time()
    model.apply_tts(text="Проверка голоса.", speaker="xenia", sample_rate=RATE)  # warm-up: the first call is slow
    log(f"warmed up in {time.time() - t0:.1f}s")
    STATE["ready"] = True


RATES = {-5: "x-slow", -4: "x-slow", -3: "slow", -2: "slow", -1: "medium", 0: "medium", 1: "medium",
         2: "fast", 3: "fast", 4: "x-fast", 5: "x-fast"}


def synth(text, speaker, rate, volume, path):
    import numpy as np
    from xml.sax.saxutils import escape
    model = MODEL["m"]
    if speaker not in model.speakers:
        speaker = "xenia"
    clean = normalize(text)
    prosody = RATES.get(max(-5, min(5, int(rate))), "medium")
    with LOCK:
        if prosody == "medium":
            audio = model.apply_tts(text=clean, speaker=speaker, sample_rate=RATE, put_accent=True, put_yo=True)
        else:
            audio = model.apply_tts(ssml_text=f'<speak><prosody rate="{prosody}">{escape(clean)}</prosody></speak>',
                                    speaker=speaker, sample_rate=RATE, put_accent=True, put_yo=True)
    a = audio.cpu().numpy()
    a = a * (0.95 / max(float(np.abs(a).max()), 1e-3))  # Silero comes out ~3-6 dB quieter than the Windows voices
    pcm = (a * 32767 * max(0, min(100, int(volume))) / 100).clip(-32768, 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    return len(pcm) / RATE


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            m = MODEL.get("m")
            return self._send(200, {**STATE, "speakers": list(m.speakers) if m else []})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/synth":
            return self._send(404, {"error": "not found"})
        if not STATE["ready"]:
            return self._send(503, {"error": "loading"})
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8"))
            t0 = time.time()
            sec = synth(req["text"], req.get("speaker", "xenia"), req.get("rate", 0), req.get("volume", 100), req["path"])
            log(f"synth {len(req['text'])} chars -> {sec:.1f}s audio in {time.time() - t0:.2f}s")
            self._send(200, {"path": req["path"], "sec": sec})
        except Exception as e:
            log(f"synth failed: {e!r}")
            self._send(500, {"error": str(e)})

    def log_message(self, *a):
        pass


def main():
    device = (sys.argv[1] if len(sys.argv) > 1 else "auto").lower()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)  # bound first: a second copy fails here and exits
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        load(device)
    except Exception as e:
        STATE["error"] = str(e)
        log(f"load failed: {e!r}")
        raise
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    sys.stdout = sys.stderr = open(os.path.join(HERE, "tts_server.log"), "a", encoding="utf-8", buffering=1)
    main()
