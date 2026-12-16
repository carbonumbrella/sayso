# -*- coding: utf-8 -*-
# Voice assistant for the MSI Claw: dictate.py (hold Ctrl+Win+Shift+G) hands the transcribed
# phrase to handle(). Routing:
#   1. noise filter (Whisper hallucinations on silence)
#   2. fast_route(): plain Python regex for basic commands (brightness, volume, mic, night light,
#      media, time/battery/..., screenshot, timer, lock, settings pages, arithmetic). Instant, no model.
#   3. Gemma 3 4B on the NPU server (:8081) for everything else: picks ONE tool as JSON.
# Dangerous actions (power, force-kill, arbitrary PowerShell) always go through confirm.ps1, a
# modern WPF Yes/No dialog with auto-cancel. Feedback: Windows toast; voice for answers/info.
# Standalone: python gemma_agent.py "<phrase>"   (--dry: show the route without executing)
import os, re, sys, json, time, math, base64, ctypes, difflib, socket, subprocess, threading, winreg, queue
import urllib.request, urllib.parse, urllib.error
from datetime import datetime
import voice_settings
import importlib, net_skills  # internet skills: location, weather, currency, Wikipedia, web answers
import plugins, commands as usercmd  # SaySo: plugins (route/tool/app hooks) and the user's command files
net_skills = importlib.reload(net_skills)  # dictate.py reloads this module on edits: refresh the helper too
plugins, usercmd = importlib.reload(plugins), importlib.reload(usercmd)

HERE = os.path.dirname(os.path.abspath(__file__))


def shots_dir():
    """The system Screenshots folder (where Win+PrtScn saves; may be in OneDrive or localized)."""
    class GUID(ctypes.Structure):
        _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]
    g = GUID(0xB7BEDE81, 0xDF94, 0x4682, (ctypes.c_ubyte * 8)(0xA7, 0xD8, 0x57, 0xA5, 0x26, 0x20, 0xB8, 0x6F))
    p = ctypes.c_wchar_p()
    try:
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0x8000, None, ctypes.byref(p)) == 0:  # KF_FLAG_CREATE
            path = p.value
            ctypes.windll.ole32.CoTaskMemFree(p)
            return path
    except OSError:
        pass
    return os.path.join(os.path.expanduser("~"), "Pictures", "Screenshots")


SHOTS = shots_dir()
PY = sys.executable.replace("pythonw.exe", "python.exe")
PYW = sys.executable.replace("python.exe", "pythonw.exe")
TELEGRAM = os.path.expanduser(r"~\.claude\skills\telegram-sender\scripts\send_telegram.py")
CONFIRM = os.path.join(HERE, "confirm.ps1")
CONFIRM_PORT = 47331  # ClawVoice tray app
NO_WINDOW = 0x08000000

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32


def log(msg):
    print(f"[agent] {msg}", flush=True)


# ====================================================================== feedback

class PSHost:
    """One persistent powershell.exe (ps_host.ps1) for helper calls: ~10-50 ms per call instead of
    ~0.4-0.7 s to spawn PowerShell and recompile the audio C# every time. It stays for good (~80 MB): every
    button press calls it (stop the voice, duck other apps), and closing it on idle made the first press after a
    pause pay ~1 s again."""

    def __init__(self):
        self.p, self.q, self.lock = None, None, threading.Lock()

    def _start(self):
        self.p = subprocess.Popen(["powershell", "-NoProfile", "-NoLogo", "-ExecutionPolicy", "Bypass", "-File",
                                   os.path.join(HERE, "ps_host.ps1")], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        self.q = queue.Queue()
        threading.Thread(target=lambda p=self.p, q=self.q: [q.put(l) for l in p.stdout], daemon=True).start()
        self._send(f"Add-Type -TypeDefinition @'\n{_AUDIO_CS}\n'@", 60)
        self.cs = _AUDIO_CS

    def _send(self, cmd, timeout):
        self.p.stdin.write(base64.b64encode(cmd.encode("utf-8")) + b"\n")
        self.p.stdin.flush()
        rc, _, out = self.q.get(timeout=timeout).decode().strip().partition(" ")
        return int(rc), base64.b64decode(out).decode("utf-8", "replace").strip()

    def run(self, cmd, timeout=30):
        with self.lock:
            try:
                if self.p is None or self.p.poll() is not None:
                    self._start()
                return self._send(cmd, timeout)
            except Exception as e:  # hung or dead worker: drop it, next call starts a fresh one
                log(f"ps host error: {e!r}")
                try:
                    self.p.kill()
                except Exception:
                    pass
                self.p = None
                return 1, str(e)


# kept across the hot reloads of this module (dictate.py reloads it on every edit): a new host per reload left
# the old powershell.exe hosts running, and ducking then lowered them as "other apps" (2026-11-07: four hosts,
# the voice at 4%)
_host = globals().get("_host") or PSHost()


def _ps_out(cmd, timeout=60):
    return _host.run(cmd, timeout)


def _ps_fresh(cmd, timeout=120):
    """Separate powershell.exe for user commands (run_command) so they cannot touch the host state."""
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + cmd], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW)
    return r.returncode, (r.stdout or r.stderr).strip()


def _q(s):
    return "'" + str(s).replace("'", "''") + "'"


OVERLAY_PORT = 47330
_ov_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


def overlay_running():
    """ClawOverlay holds the named mutex Local\\ClawOverlay while it runs."""
    h = kernel32.OpenMutexW(0x00100000, False, "Local\\ClawOverlay")  # SYNCHRONIZE
    if h:
        kernel32.CloseHandle(h)
    return bool(h)


def assistant_title():
    """The card's caption: the assistant's current name, it can change at any time in the settings."""
    return voice_settings.get("assistant_name") or voice_settings.T("Сэйсо", "SaySo")


def _reply_ru(text=""):
    """Target reply language ('ru' True / 'en' False) matching speech language or detected utterance script."""
    lang = str(voice_settings.get("language") or "ru").lower()
    if lang in ("ru", "en"):
        return lang == "ru"
    if text:
        return bool(re.search(r"[а-яё]", text, re.I))
    return voice_settings.ui_lang() == "ru"


def _ru(text=""):
    return _reply_ru(text or CTX.get("q", ""))


def overlay(kind, text="", title=None, ms=0):
    """Instant on-screen message (overlay/ClawOverlay.exe). False when the overlay is not running."""
    if not overlay_running():
        return False
    msg = {"kind": kind, "title": title or assistant_title(), "text": text, "ms": ms}
    _ov_sock.sendto(json.dumps(msg, ensure_ascii=False).encode("utf-8"), ("127.0.0.1", OVERLAY_PORT))
    return True


def notify(text, title=None, kind=None, ms=0):
    title = title or assistant_title()
    # own overlay first: Windows toasts queue, animate slowly and are hidden by Do Not Disturb / in games
    is_err = "ошибка" in title.lower() or "error" in title.lower()
    if overlay(kind or ("error" if is_err else "ok"), text, title, ms):
        return
    threading.Thread(target=_ps_out, args=(f"Show-Toast {_q(title)} {_q(text)}",), daemon=True).start()


_speak_pending = threading.Event()  # set until SpeakAsync has actually been called in the host


SPOKEN = {"text": ""}  # what the voice is saying now: a stop word inside the answer is not a barge-in


EARLY = {}  # "text": first sentence already spoken while Gemma was still generating (web answers)


def one_speaker():
    """Setting tts_one_speaker: the voice plays on the left speaker only (tts_player.py), "стоп" is heard better."""
    return bool(voice_settings.get("tts_one_speaker"))


def _voice_setup(text):
    is_ru_text = bool(re.search(r"[а-яё]", text, re.I))
    voice = str(voice_settings.get("tts_voice") or "").replace("'", "")
    if voice and is_ru_text:
        pick = f"try {{ $tts.SelectVoice('{voice}') }} catch {{}}; "
    elif voice and not is_ru_text:
        pick = (f"$sel = $tts.GetInstalledVoices() | ? {{ $_.VoiceInfo.Name -eq '{voice}' -and $_.VoiceInfo.Culture.Name -like 'en-*' }}; "
                "$v = if ($sel) { $sel | Select-Object -First 1 } else { $tts.GetInstalledVoices() | ? { $_.VoiceInfo.Culture.Name -like 'en-*' } | Select-Object -First 1 }; "
                "if ($v) { $tts.SelectVoice($v.VoiceInfo.Name) }; ")
    else:  # no voice chosen: one that speaks the reply's language
        culture = "ru" if is_ru_text else "en"
        pick = (f"$v = $tts.GetInstalledVoices() | ? {{ $_.VoiceInfo.Culture.Name -like '{culture}-*' }} | "
                f"Select-Object -First 1; if ($v) {{ $tts.SelectVoice($v.VoiceInfo.Name) }}; ")
    rate = max(-10, min(10, int(voice_settings.get("tts_rate"))))
    vol = max(0, min(100, int(voice_settings.get("tts_volume"))))
    return f"{pick}$tts.Rate = {rate}; $tts.Volume = {vol}; "


_tts_n = [0]


def _synth_wav(text, setup):
    _tts_n[0] += 1
    path = os.path.join(voice_settings.USER_DIR, f"tts_{os.getpid()}_{_tts_n[0]}.wav")
    fmt = ("New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(24000, "
           "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)")
    rc, out = _ps_out(f"{setup}$tts.SpeakAsyncCancelAll(); $tts.SetOutputToWaveFile({_q(path)}, ({fmt})); "
                      f"try {{ $tts.Speak({_q(text)}) }} finally {{ $tts.SetOutputToDefaultAudioDevice() }}")
    if rc != 0:
        log(f"tts to file failed: {out[-200:]}")
        return None
    return path


# ---------------------------------------------------------------- Silero voice (optional)
# tts_server.py in its own venv (see voice_settings.TTS_DIR). Used when the engine is "silero", the model is loaded
# (voice_state.txt = on) and the PC is on AC: on battery the Windows voice speaks and the model just stays in memory.
TTS_URL = "http://127.0.0.1:47345"
_tts_seen = {"t": 0.0, "ok": False}


def on_ac():
    class S(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("pct", ctypes.c_ubyte), ("saver", ctypes.c_ubyte),
                    ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]
    st = S()
    return not kernel32.GetSystemPowerStatus(ctypes.byref(st)) or st.ac != 0  # unknown counts as AC (desktops)


def silero_ready():
    """The server answers and its model is loaded (cached 3 s: called for every sentence)."""
    if time.time() - _tts_seen["t"] < 3:
        return _tts_seen["ok"]
    ok = False
    try:
        with urllib.request.urlopen(TTS_URL + "/health", timeout=0.5) as r:
            ok = bool(json.load(r).get("ready"))
    except Exception:
        pass
    _tts_seen.update(t=time.time(), ok=ok)
    return ok


def ensure_tts(wait=False):
    """Start the Silero server when it is wanted and not running. wait: until the model is loaded (~10-60 s)."""
    if not (voice_settings.tts_installed() and voice_settings.voice_loaded_wanted()):
        return False
    if silero_ready():
        return True
    try:
        urllib.request.urlopen(TTS_URL + "/health", timeout=0.5).close()  # up, still loading
    except Exception:
        subprocess.Popen([voice_settings.TTS_PYTHON, os.path.join(HERE, "tts_server.py"),
                          str(voice_settings.get("tts_device") or "auto")], cwd=HERE, creationflags=NO_WINDOW)
        log("Silero voice server started")
    if wait:
        for _ in range(240):
            time.sleep(0.5)
            _tts_seen["t"] = 0
            if silero_ready():
                return True
    return False


def use_silero(text=""):
    # the cheap checks first: a refused localhost connection takes ~2 s on Windows.
    # Silero v5_ru is Russian-only: bypass it for English-only text so SAPI speaks cleanly.
    if text and not re.search(r"[а-яё]", text, re.I):
        return False
    return (voice_settings.get("tts_engine") == "silero" and voice_settings.voice_loaded_wanted() and on_ac()
            and silero_ready())


def _silero_wav(text):
    _tts_n[0] += 1
    path = os.path.join(voice_settings.USER_DIR, f"tts_{os.getpid()}_{_tts_n[0]}.wav")
    body = json.dumps({"text": text, "speaker": voice_settings.get("silero_voice") or "xenia", "path": path,
                       "rate": voice_settings.get("tts_rate") or 0, "volume": voice_settings.get("tts_volume") or 100})
    try:
        req = urllib.request.Request(TTS_URL + "/synth", body.encode("utf-8"), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            json.load(r)
        return path
    except Exception as e:
        log(f"Silero synth failed, the Windows voice speaks: {e!r}")
        _tts_seen.update(t=time.time(), ok=False)
        return None


def voice_model(on, ru=None):
    """'загрузи / выгрузи голосовую модель': the Silero voice in memory and in use, or the Windows voice and the
    memory freed."""
    ru = _ru() if ru is None else ru
    if on and not voice_settings.tts_installed():
        return ("Голос Silero не скачан. Скачать его можно в настройках, вкладка «Голос»" if ru
                else "Silero voice is not downloaded. You can download it in Settings > Sound & Voice")
    with open(voice_settings.VOICE_STATE, "w") as f:
        f.write("on" if on else "off")
    voice_settings.put("tts_engine", "silero" if on else "windows")
    if on:
        threading.Thread(target=ensure_tts, daemon=True).start()
        return "Загружаю голосовую модель, это до минуты" if ru else "Loading neural voice model, up to a minute"
    _tts_seen.update(t=0, ok=False)
    _ps_out("Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' or Name='python.exe'\" | "
            "? { $_.CommandLine -match 'tts_server' } | % { Stop-Process -Id $_.ProcessId -Force }", timeout=15)
    return ("Голосовая модель выгружена, говорю голосом Windows" if ru
            else "Neural voice model unloaded, speaking with Windows voice")


def voice_route(p):
    ru = _ru(p)
    if re.search(r"(?:выгрузи|выключи|отключи|убери)\w*\s+(?:голосов\w+\s+модел\w*|модел\w*\s+голоса|силеро|silero)|"
                 r"(?:стандартн|обычн|виндовс|windows|майкрософт|microsoft)\w*\s+голос|голос\w*\s+(?:windows|виндовс|майкрософт|microsoft)|"
                 r"(?:unload|disable|turn off)\s+(?:the\s+)?(?:voice model|silero|neural voice)|use windows voice", p):
        return voice_model(False, ru=ru), False
    if re.search(r"(?:загрузи|включи|верни)\w*\s+(?:голосов\w+\s+модел\w*|модел\w*\s+голоса|голос\w*\s+(?:силеро|silero)|"
                 r"силеро|silero|естественн\w+\s+голос)|"
                 r"(?:load|enable|turn on)\s+(?:the\s+)?(?:voice model|silero|neural voice)", p):
        return voice_model(True, ru=ru), False
    return None


def own_playback(text):
    """Played by tts_player (one speaker only, or the Silero voice) instead of SAPI straight to the speakers."""
    return one_speaker() or use_silero(text)


# ---------------------------------------------------------------- Latin words for the Russian voice
# The card keeps "Wi-Fi выключен"; the voice gets "вай-фай выключен". A Russian voice garbles Latin, Silero skips it,
# and the default system voice may switch to an English one for a phrase without Cyrillic. Known words from the
# list, capital-letter abbreviations letter by letter, the rest by rough English spelling rules. A reply with no
# Cyrillic at all (the English plugin) stays English.
VOICE_WORDS = {
    "windows": "виндоус", "wi-fi": "вай-фай", "wifi": "вай-фай", "bluetooth": "блютус", "chrome": "хром",
    "google": "гугл", "youtube": "ютуб", "telegram": "телеграм", "steam": "стим", "xbox": "иксбокс", "aimp": "аимп",
    "clawtweaks": "клав твикс", "claw": "клав", "tweaks": "твикс", "gemini": "джемини", "gemma": "джемма",
    "silero": "силеро", "sayso": "сэйсо", "playnite": "плейнайт", "lossless": "лослес", "scaling": "скейлинг",
    "optiscaler": "оптискейлер", "microsoft": "майкрософт", "edge": "эдж", "firefox": "файрфокс",
    "discord": "дискорд", "spotify": "спотифай", "ok": "окей", "alt": "альт", "enter": "энтер", "insert": "инсерт",
    "ctrl": "контрол", "shift": "шифт", "joy-con": "джойкон", "intel": "интел", "nvidia": "энвидиа",
    "openvino": "опен вино", "forza": "форза", "horizon": "хорайзон", "animal": "энимал", "well": "вэл",
    "ori": "ори", "the": "зе", "of": "оф", "and": "энд", "game": "гейм", "pass": "пасс", "store": "стор",
    "office": "офис", "word": "ворд", "excel": "эксель", "notepad": "нотпад", "explorer": "эксплорер",
    "whisper": "виспер", "turbo": "турбо", "boost": "буст", "ambilight": "амбилайт", "github": "гитхаб",
    "gmail": "джимейл", "mail": "мейл", "cloud": "клауд", "claude": "клод", "antigravity": "антигравити",
}
LETTERS = {"a": "эй", "b": "би", "c": "си", "d": "ди", "e": "и", "f": "эф", "g": "джи", "h": "эйч", "i": "ай",
           "j": "джей", "k": "кей", "l": "эл", "m": "эм", "n": "эн", "o": "оу", "p": "пи", "q": "кью", "r": "ар",
           "s": "эс", "t": "ти", "u": "ю", "v": "ви", "w": "дабл-ю", "x": "экс", "y": "уай", "z": "зед"}
_RULES = [("tion", "шн"), ("igh", "ай"), ("sh", "ш"), ("ch", "ч"), ("th", "з"), ("ph", "ф"), ("ck", "к"),
          ("qu", "кв"), ("oo", "у"), ("ee", "и"), ("ea", "и"), ("ai", "эй"), ("ay", "эй"), ("ou", "ау"), ("ow", "оу"),
          ("oa", "оу"), ("kn", "н"), ("wh", "у"), ("wr", "р"), ("x", "кс"), ("j", "дж"), ("w", "в"), ("ce", "се"),
          ("ci", "си"), ("cy", "си"), ("c", "к"), ("a", "а"), ("b", "б"), ("d", "д"), ("e", "е"), ("f", "ф"),
          ("g", "г"), ("h", "х"), ("i", "и"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"),
          ("p", "п"), ("q", "к"), ("r", "р"), ("s", "с"), ("t", "т"), ("u", "у"), ("v", "в"), ("y", "и"), ("z", "з")]


def _spell_word(w):
    low = w.lower()
    if low in VOICE_WORDS:
        return VOICE_WORDS[low]
    if re.fullmatch(r"[A-Z]{1,5}", w):  # TDP, USB, NPU, the M of "M1": letter by letter
        return "-".join(LETTERS[c] for c in low)
    if len(low) > 3 and low.endswith("e") and low[-2] not in "aeiouy":
        low = low[:-1]  # a silent final e: "scale" -> "скейл" is closer than "скале"
    out, i = "", 0
    if low.startswith("e"):
        out, i = "э", 1
    elif low.startswith("y") and len(low) > 1 and low[1] in "aeiou":
        out, i = "й", 1
    while i < len(low):
        for a, b in _RULES:
            if low.startswith(a, i):
                out += b
                i += len(a)
                break
        else:
            out += low[i]
            i += 1
    return out


def to_voice(text):
    """The text for the voice: Latin words in Cyrillic (see above); unchanged when it has no Cyrillic at all."""
    if not text or not re.search(r"[А-Яа-яЁё]", text):
        return text
    text = re.sub(r"(?i)\b(?:wi-fi|joy-con)\b", lambda m: VOICE_WORDS[m.group(0).lower()], text)
    text = re.sub(r"[A-Za-z]+", lambda m: _spell_word(m.group(0)), text)
    text = re.sub(r"[^\W\dА-Яа-яЁё_]+", " ", text)  # other scripts (a Japanese game title): neither voice reads them
    return re.sub(r"(?<=[А-Яа-яЁё])(?=\d)|(?<=\d)(?=[А-Яа-яЁё])", " ", text)  # "эм1" -> "эм 1": the number is read


def _say_one_speaker(text, after=False):
    """The voice to wavs sentence by sentence by the host's SAPI (same voice settings); tts_player plays them,
    on one speaker if set: the first sentence starts at once while the next ones are written. A stop drops the rest."""
    import tts_player
    text = to_voice(text)  # the whole reply: a part split off it ("Открываю: | AIMP") has no Cyrillic of its own
    setup = _voice_setup(text)
    silero = use_silero(text)
    parts = [s for s in re.split(r"(?<=[.!?…:;])\s+|\n+", text) if s.strip()] or [text]
    gen = None
    for i, part in enumerate(parts):
        path = (_silero_wav(part) if silero else None) or _synth_wav(part, setup)  # Silero failed: Windows voice
        if path is None:
            return
        if gen is not None and tts_player.PLAYER.gen != gen:  # stopped meanwhile
            tts_player._remove(path)
            return
        tts_player.PLAYER.play(path, after=after or i > 0, left_only=one_speaker())
        gen = tts_player.PLAYER.gen


def aloud():
    """The one rule for the voice: the "Отвечать голосом" switch (speak_answers, on by default), and never in the
    "commands only" setup (offline, no model). Everything that speaks goes through report() / speak() / speak_now()."""
    return voice_settings.get("speak_answers") is not False and not bare()


def speak(text):
    if not aloud():  # timers and the other direct callers too
        return
    if EARLY.pop("cut", False):  # "стоп" (or a button press) over the early first sentence: drop the rest too
        EARLY.pop("text", None)
        return
    early = EARLY.pop("text", "")
    SPOKEN.update(text=text.lower(), t=time.time())
    _speak_pending.set()

    def run():
        try:
            if early and text.startswith(early):  # the start is already being said: queue only the rest
                rest = text[len(early):].strip()
                if rest:
                    if own_playback(early):  # the same engine as the start already playing
                        _say_one_speaker(rest, after=True)
                    else:
                        _ps_out(f"SayMore {_q(to_voice(rest))}")
                return
            if own_playback(text):
                _say_one_speaker(text)
            else:
                # the voice's own mixer level at full: Windows keeps one level per app (powershell.exe), and a
                # ducked or lowered PowerShell elsewhere made the voice quiet. Again once the session exists
                v = to_voice(text)
                _ps_out(f"{_voice_setup(v)}Say {_q(v)}; [Aud]::Full($PID)")
                threading.Timer(0.5, lambda: (_ps_out("[Aud]::Full($PID)"), _brand(f"{os.getpid()},{_host.p.pid}"))).start()
        finally:
            _speak_pending.clear()
    threading.Thread(target=run, daemon=True).start()


def stop_speaking():
    """Cut the TTS voice now (button press, wake phrase, "стоп"): like a smart speaker, talking over it wins."""
    _speak_pending.clear()
    if EARLY.get("text") is not None:  # an answer still being generated must not go on speaking afterwards
        EARLY["cut"] = True
    player = getattr(sys.modules.get("tts_player"), "PLAYER", None)  # (None while another thread still imports it)
    if player is not None:
        player.stop()
    _ps_out("$tts.SpeakAsyncCancelAll()", timeout=5)


def speaking():
    """True while the TTS voice talks: the follow-up window must not hear the assistant itself."""
    if _speak_pending.is_set():
        return True
    if getattr(sys.modules.get("tts_player"), "PLAYER", None) is not None and sys.modules["tts_player"].PLAYER.busy():
        return True
    rc, out = _ps_out("[string]$tts.State", timeout=5)
    return out.strip() == "Speaking"


def warm():
    """Called once in the background by dictate.py: start the host and cache the Start menu apps, so the first
    command does not pay for either."""
    _ps_out("1")
    start_apps()
    ensure_tts()  # the Silero voice, when it was loaded before (voice_state.txt = on)


def speech_ms(text):
    """About how long the voice reads text: the card stays up that long (the overlay's own cap is 9 s).
    Russian SAPI voices read ~14 characters a second at rate 0, each rate step ~10% faster or slower."""
    rate = max(-10, min(10, int(voice_settings.get("tts_rate") or 0)))
    overlay_default = min(9000, 2600 + 45 * len(text))  # what the card got before: short answers keep that
    return max(overlay_default, int(min(120, len(text) / (14 * (1 + rate * 0.1)) + 1.5) * 1000))


# "Озвучивать команды" (speak_commands): a command's confirmation is said in a terse onboard-computer manner.
# Restrained on purpose: the card text is kept, only a value with no verb gets "Установлено", and only a mode
# becomes "задействован" ("Тёмный режим задействован", but "Звук отключён" stays as it is).
DONE = r"включ|выключ|отключ|установ|огранич|снят|запущ|задейств|заблок|сохран|отправ|удал|открыва|запуска|закрыва|" \
       r"переключ|св[её]рн|разв[её]рн|закрыт|закрыв|отмен|заверш|очищ|скопир|вырез|встав|выдел|перевед|перехож|постав|готов|выполн|запомн|нашл|измен"


def robot_line(t):
    t = t.strip().rstrip(".!")
    if not t or t.endswith("?") or t.startswith("Не "):
        return t
    t = re.sub(r"(\bрежим\b.*?)\bвключ[её]н\b", r"\1задействован", t, count=1, flags=re.I)
    # a state already said ("Вентиляторы на максимуме", "в автоматическом режиме"), a typing echo or a dialog
    # title gets nothing added
    if re.search(DONE, t, re.I) or re.search(r"\b(?:в|на)\s+(?:\w+\s+)?(?:режиме|максимуме)\b|^(?:Уже|Сон|Гибернация)$", t):
        return t + "."
    # no full stop before the word: the voice paused too long. A value is "установлен", a thing switched to
    # (a theme, a keyboard, a backlight mode) is "задействован"
    plain = not re.search(r"[:,«»\n]|\b(?:не|нет|нельзя|недоступ\w*|пуст\w*|уже|будет|сейчас)\b", t, re.I) and len(t.split()) <= 6
    if plain and re.fullmatch(r"(?!(?:сейчас|сегодня|напомин|напомню)\b)[^\d]+\s\d+(?:\s+\w+)?", t, re.I):
        t += ", установлен" + _ending(t)  # "Яркость 30 процентов установлена"
    elif plain and re.match(r"(?:\w+\s+)?(?:тема|режим|клавиатура|подсветка|профиль|оверлей)\b", t, re.I):
        t += ", задействован" + _ending(t)  # "Светлая тема Windows задействована"
    return t + "."


def _ending(t):
    """The participle's ending after the phrase's first word: Яркость, Частота -> а; Кадры -> ы; Режим -> (none)."""
    w = (re.match(r"\w+", t.lower()) or [""])[0]
    if re.search(r"(?:ые|ие|[ыи])$", w) and not w.endswith("ий"):
        return "ы"
    if re.search(r"(?:ая|яя|ость|[ая])$", w):
        return "а"
    if re.search(r"(?:ое|ее|[ое])$", w):
        return "о"
    return ""


def robot(text):
    """The spoken confirmation of a command (several for a chain: 'Яркость 30. Мощность 20 ватт')."""
    if not text or not re.search(r"[а-яё]", text, re.I):
        return text
    lines = [robot_line(x) for x in re.split(r"(?<=[.!])\s+", text.strip()) if x.strip()]
    done = [i for i, x in enumerate(lines) if re.search(r", установлен\w?\.$", x)]
    for i in done[:-1]:  # a chain says it once, after the last value: not after each
        lines[i] = re.sub(r", установлен\w?\.$", ".", lines[i])
    return " ".join(lines)


# ---------------------------------------------------------------- the assistant's grammatical gender
# The replies speak of the assistant as "поняла / удалила"; a male voice says "понял / удалил". The gender follows
# the voice that speaks right now (on battery a Silero male voice gives way to the Windows voice, and its gender),
# and with the voice off, the voice chosen in Settings. Word list, not a "-ла" rule: "скала", "дела" stay.
SELF_F = ("вернула вставила выделила вырезала дописала заменила запомнила напечатала написала нашла оставила "
          "ответила открыла отменила отправила повторила поняла приняла расслышала сказала скопировала стёрла "
          "стерла удалила свернула сама смогла могла готова рада загрузила выгрузила включила выключила поставила "
          "сделала услышала узнала проверила сохранила очистила перевела прочитала посчитала нашла").split()
SELF_M = {"стёрла": "стёр", "стерла": "стёр", "нашла": "нашёл", "смогла": "смог", "могла": "мог", "сама": "сам",
          "рада": "рад", "готова": "готов"}
_SELF_RE = re.compile(r"\b(" + "|".join(sorted(set(SELF_F), key=len, reverse=True)) + r")\b", re.I)
_gender_cache = {}
MALE_SILERO = ("aidar", "eugene")


def voice_gender():
    """"m" or "f" for the voice that speaks now (see above)."""
    if voice_settings.get("tts_engine") == "silero" and (not aloud() or use_silero()):
        return "m" if (voice_settings.get("silero_voice") or "xenia") in MALE_SILERO else "f"
    name = str(voice_settings.get("tts_voice") or "")
    if name not in _gender_cache:
        try:
            rc, out = _ps_out(f"{_voice_setup('я')}[string]$tts.Voice.Gender", timeout=5)
            _gender_cache[name] = "m" if out.strip().splitlines()[-1:] == ["Male"] else "f"
        except Exception:
            _gender_cache[name] = "f"
    return _gender_cache[name]


def gendered(text):
    """The reply in the voice's gender: "Удалила слово" -> "Удалил слово" for a male voice."""
    if not text or voice_gender() != "m":
        return text

    def one(m):
        w = m.group(1)
        low = w.lower()
        out = SELF_M.get(low, low[:-1])
        return out[:1].upper() + out[1:] if w[:1].isupper() else out
    return _SELF_RE.sub(one, text)


def gender_note():
    """For the model's prompts: speak of yourself in the voice's gender."""
    return ("Говори о себе в мужском роде: понял, сделал, рад." if voice_gender() == "m"
            else "Говори о себе в женском роде: поняла, сделала, рада.")


# Two commands at once (a reply split by a pause, a press during an answer): only the latest one speaks; an older
# one that finishes later is dropped silently instead of talking over it.
_HGEN = [0]
_TL = threading.local()


def cancel_running():
    """A key press: commands still at work stay silent when they finish (stale)."""
    _HGEN[0] += 1


def stale():
    g = getattr(_TL, "gen", None)
    return g is not None and g != _HGEN[0]


def report(text, ok=True, vocal=False, command=False):
    if stale():
        log(f"superseded by a newer command, not shown: {text[:80]!r}")
        return
    if re.search(r"[а-яё]", text or "", re.I):
        text = gendered(text)
    if vocal and ok and CTX.get("q") and not CTX.get("remembered") and not CTX.get("forget"):
        CTX["remembered"] = True  # (one exchange per question)
        dialog_add(CTX["q"], text)
    log(("OK: " if ok else "FAIL: ") + text)
    # an answer meant to be heard stays on the card as long as reading it takes, also when the voice is off
    err_word = "ошибка" if _reply_ru(text) else "error"
    notify(text, assistant_title() if ok else f"{assistant_title()}: {err_word}", ms=speech_ms(text) if vocal else 0)
    if vocal or text.rstrip().endswith("?"):  # information or a question: a follow-up may come (_finish)
        CTX["follow"] = True
    vocal = vocal and aloud()
    if vocal:
        speak(text)
    elif command and ok and text and not CTX.get("end") and voice_settings.get("speak_commands") and aloud():
        speak(robot(text))  # ("Молчу" after "стоп" is not a command to confirm: CTX end)


def confirm(title, message, detail="", ok=None, danger=True, timeout=20):
    """Modern dialog: the ClawVoice tray app (instant, UDP 47331), else confirm.ps1. True only on an explicit Yes."""
    ok_lbl = ok or voice_settings.T("Выполнить", "Run")
    cancel_lbl = voice_settings.T("Отмена", "Cancel")
    req = {"title": title, "message": message, "detail": detail, "ok": ok_lbl, "cancel": cancel_lbl, "danger": danger,
           "timeout": timeout, "lang": voice_settings.ui_lang()}
    user32.AllowSetForegroundWindow(-1)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.sendto(json.dumps(req, ensure_ascii=False).encode("utf-8"), ("127.0.0.1", CONFIRM_PORT))
        s.settimeout(1.0)
        if json.loads(s.recv(256)).get("ack"):  # the tray shows the dialog; now wait for the answer
            s.settimeout(timeout + 10)
            yes = bool(json.loads(s.recv(256)).get("yes"))
            log(f"confirm '{title}': {'YES' if yes else 'no'}")
            return yes
    except (OSError, ValueError):
        pass  # no tray app (or it did not answer): the PowerShell dialog
    finally:
        s.close()
    payload = base64.b64encode(json.dumps({"title": title, "message": message, "detail": detail, "ok": ok_lbl,
                                           "cancel": cancel_lbl, "danger": danger, "timeout": timeout,
                                           "lang": voice_settings.ui_lang()},
                                          ensure_ascii=False).encode("utf-8")).decode()
    user32.AllowSetForegroundWindow(-1)
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", CONFIRM,
                            "-B64", payload], timeout=timeout + 15, creationflags=NO_WINDOW)
        yes = r.returncode == 0
    except Exception as e:
        log(f"confirm failed: {e}")
        yes = False
    log(f"confirm '{title}': {'YES' if yes else 'no'}")
    return yes


# ====================================================================== numbers

NUM_WORDS = {
    "ноль": 0, "нуль": 0, "один": 1, "одна": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4,
    "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "одиннадцать": 11,
    "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16,
    "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19, "двадцать": 20, "тридцать": 30,
    "сорок": 40, "пятьдесят": 50, "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80,
    "девяносто": 90, "сто": 100, "двести": 200, "триста": 300, "четыреста": 400, "пятьсот": 500,
    "шестьсот": 600, "семьсот": 700, "восемьсот": 800, "девятьсот": 900,
    "тысяча": 1000, "тысячи": 1000, "тысяч": 1000, "тысячу": 1000,
    "миллион": 10**6, "миллиона": 10**6, "миллионов": 10**6,
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
    "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
    "hundred": 100, "thousand": 1000, "million": 10**6,
}


def words_to_number(tokens):
    total = cur = 0
    for t in tokens:
        v = NUM_WORDS[t]
        if v == 100:
            cur = max(cur, 1) * 100
        elif v in (1000, 10**6):
            total += max(cur, 1) * v
            cur = 0
        else:
            cur += v
    return total + cur


def extract_number(text):
    """First number in the phrase: digits ("25", "2,5") or a run of number words ("двадцать пять" / "twenty five")."""
    m = re.search(r"\d+(?:[.,]\d+)?", text)
    if m:
        v = float(m.group(0).replace(",", "."))
        return int(v) if v.is_integer() else v
    run = []
    for tok in re.findall(r"[а-яёa-z]+", text.lower()):
        if tok in NUM_WORDS:
            run.append(tok)
        elif tok == "a" and not run:
            continue
        elif tok == "and" and run:
            continue
        elif run:
            break
    return words_to_number(run) if run else None


def parse_level(p):
    """{'level': n} / {'step': +-n} / {} from phrases like 'громкость 25', 'volume 40', 'louder'."""
    if re.search(r"\bмаксимум|\bна полную|\bмаксимальн|\bmax(?:imum)?\b|\bfull\b", p):
        return {"level": 100}
    if re.search(r"\bминимум|\bминимальн|\bmin(?:imum)?\b", p):
        return {"level": 0}
    n = extract_number(p)
    up = re.search(r"\b(увелич|прибав|добав|громче|ярче|подним|повыс|поярче|погромче|плюс|louder|brighter|increase|raise|higher|turn up|volume up|plus)", p)
    down = re.search(r"\b(уменьш|убав|сниз|тише|темнее|опуст|пониз|потише|потемнее|минус|quieter|darker|dimmer|decrease|reduce|lower|turn down|volume down|minus)", p)
    if up or down:
        step = int(n) if n is not None else 15
        return {"step": step if up else -step}
    if n is not None:
        return {"level": int(max(0, min(100, n)))}
    return {}


def eval_math(p):
    ru = _reply_ru(p)
    t = re.sub(r"^(сколько\s+будет|посчитай|вычисли|реши|скажи\s+сколько\s+будет|what\s+is|what's|calculate|compute|how\s+much\s+is|evaluate)\s*", "", p).strip(" ?!.")
    m = re.fullmatch(r"(?:(?:квадратный\s+)?корень\s+из|(?:square\s+)?root\s+of)\s+(.+)", t)
    if m:
        v = extract_number(m.group(1))
        if v is None:
            return None
        r = math.sqrt(v)
        s = str(int(r)) if r.is_integer() else f"{r:.3g}"
        return s.replace(".", ",") if ru else s
    ops = [
        (r"\s*(?:\+|\bплюс\b|\bприбавить\b|\bplus\b|\badded\s+to\b)\s*", "+"),
        (r"\s*(?:\bминус\b|\bотнять\b|\bminus\b|\bless\b|\s-\s)\s*", "-"),
        (r"\s*(?:\*|\bумножить\s+на\b|\bумножить\b|\bна\b|\bх\b|\bx\b|\btimes\b|\bmultiplied\s+by\b)\s*", "*"),
        (r"\s*(?:/|\bразделить\s+на\b|\bподелить\s+на\b|\bdivided\s+by\b|\bover\b)\s*", "/"),
        (r"\s*(?:\bв\s+степени\b|\bto\s+the\s+power\s+of\b|\^)\s*", "**"),
        (r"\s*(?:\bпроцент\w*\s+от\b|%\s*of|\bpercent\s+of\b)\s*", "%"),
    ]
    for pat, op in ops:
        parts = re.split(pat, t, maxsplit=1)
        if len(parts) != 2:
            continue
        a, b = (_pure_number(x) for x in parts)
        if a is None or b is None:
            continue
        if op == "/" and b == 0:
            return "На ноль делить нельзя" if ru else "Cannot divide by zero"
        if op == "**" and (abs(b) > 100 or abs(a) > 1e6):
            return "Слишком большое число" if ru else "Number is too large"
        r = {"+": a + b, "-": a - b, "*": a * b, "/": a / b if b else 0, "**": a ** b, "%": a * b / 100}[op]
        if isinstance(r, float):
            r = int(r) if r.is_integer() else round(r, 4)
        return str(r).replace(".", ",") if ru else str(r)
    return None


def _pure_number(s):
    """Number only if the WHOLE fragment is a number (so 'открой хром' never becomes math)."""
    s = s.strip()
    if re.fullmatch(r"-?\d+(?:[.,]\d+)?", s):
        v = float(s.replace(",", "."))
        return int(v) if v.is_integer() else v
    toks = [t for t in s.split() if t not in ("and",)]
    if toks and all(t in NUM_WORDS for t in toks):
        return words_to_number(toks)
    return None


# ====================================================================== system controls

_AUDIO_CS = r"""using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEndpointVolume{int f0();int f1();int f2();int f3();int SetMasterVolumeLevelScalar(float l,System.Guid c);
int f5();int GetMasterVolumeLevelScalar(out float l);int f7();int f8();int f9();int f10();
int SetMute([MarshalAs(UnmanagedType.Bool)]bool b,System.Guid c);int GetMute([MarshalAs(UnmanagedType.Bool)]out bool b);}
[Guid("D666063F-1587-4E43-81F1-B948E807363F"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice{int Activate(ref System.Guid id,int ctx,int p,[MarshalAs(UnmanagedType.IUnknown)]out object o);
int OpenPropertyStore(int access,out IPropertyStore s);}
struct PropKey{public System.Guid g;public int pid;}
[StructLayout(LayoutKind.Explicit,Size=24)]struct PropVar{[FieldOffset(0)]public short vt;[FieldOffset(8)]public int v;}
[Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IPropertyStore{int f0();int f1();int GetValue(ref PropKey k,out PropVar v);}
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator{int f();int GetDefaultAudioEndpoint(int d,int r,out IMMDevice e);}
[ComImport,Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]class MMDeviceEnumerator{}
public static class Aud{static IAudioEndpointVolume V(int flow){var e=(IMMDeviceEnumerator)new MMDeviceEnumerator();
IMMDevice d;e.GetDefaultAudioEndpoint(flow,1,out d);var id=typeof(IAudioEndpointVolume).GUID;object o;d.Activate(ref id,23,0,out o);
return (IAudioEndpointVolume)o;}
public static int Get(){float l;V(0).GetMasterVolumeLevelScalar(out l);return (int)System.Math.Round(l*100);}
public static void Set(int p){var v=V(0);v.SetMute(false,System.Guid.Empty);v.SetMasterVolumeLevelScalar(p/100f,System.Guid.Empty);}
public static void Mute(int flow,bool m){V(flow).SetMute(m,System.Guid.Empty);}
public static int FormFactor(){var e=(IMMDeviceEnumerator)new MMDeviceEnumerator();IMMDevice d;e.GetDefaultAudioEndpoint(0,1,out d);
IPropertyStore s;d.OpenPropertyStore(0,out s);var k=new PropKey{g=new System.Guid("1DA5D803-D492-4EDD-8C23-E0C0FFEE7F0E"),pid=0};
PropVar p;s.GetValue(ref k,out p);return p.v;}
static System.Collections.Generic.List<IAudioSessionControl2> Sessions(){var e=(IMMDeviceEnumerator)new MMDeviceEnumerator();
IMMDevice d;e.GetDefaultAudioEndpoint(0,1,out d);var id=typeof(IAudioSessionManager2).GUID;object o;d.Activate(ref id,23,0,out o);
IAudioSessionEnumerator se;((IAudioSessionManager2)o).GetSessionEnumerator(out se);int n;se.GetCount(out n);
var l=new System.Collections.Generic.List<IAudioSessionControl2>();for(int i=0;i<n;i++){IAudioSessionControl2 s;se.GetSession(i,out s);l.Add(s);}return l;}
public static void Full(int pid){foreach(var s in Sessions()){uint p;s.GetProcessId(out p);if(p!=pid)continue;
var v=(ISimpleAudioVolume)s;var g=System.Guid.Empty;v.SetMasterVolume(1f,ref g);}}
static bool Own(uint pid){try{return System.Diagnostics.Process.GetProcessById((int)pid).ProcessName.Equals("SaySo",System.StringComparison.OrdinalIgnoreCase);}catch{return false;}}
public static void Brand(string pids,string name,string icon){var k=new System.Collections.Generic.HashSet<string>(pids.Split(','));
foreach(var s in Sessions()){uint p;s.GetProcessId(out p);if(!k.Contains(p.ToString()))continue;var g=System.Guid.Empty;
s.SetDisplayName(name,ref g);if(icon.Length>0)s.SetIconPath(icon,ref g);}}
public static string DuckApps(float f,string keep){if(FormFactor()!=1)return "";var k=new System.Collections.Generic.HashSet<string>(keep.Split(','));
var sb=new System.Text.StringBuilder();foreach(var s in Sessions()){uint pid;s.GetProcessId(out pid);
if(s.IsSystemSoundsSession()==0||k.Contains(pid.ToString())||Own(pid))continue;var v=(ISimpleAudioVolume)s;float x;v.GetMasterVolume(out x);
if(x<0.02f)continue;string id;s.GetSessionInstanceIdentifier(out id);var g=System.Guid.Empty;v.SetMasterVolume(x*f,ref g);
sb.Append(id).Append('\t').Append(x.ToString(System.Globalization.CultureInfo.InvariantCulture)).Append('\n');}return sb.ToString();}
public static void UnduckApps(string state,float f){var was=new System.Collections.Generic.Dictionary<string,float>();
foreach(var line in state.Split('\n')){var p=line.Split('\t');if(p.Length==2)was[p[0]]=float.Parse(p[1],System.Globalization.CultureInfo.InvariantCulture);}
foreach(var s in Sessions()){string id;s.GetSessionInstanceIdentifier(out id);float x;if(!was.TryGetValue(id,out x))continue;
var v=(ISimpleAudioVolume)s;float c;v.GetMasterVolume(out c);var g=System.Guid.Empty;if(System.Math.Abs(c-x*f)<0.02f)v.SetMasterVolume(x,ref g);}}}
[Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionManager2{int f0();int f1();int GetSessionEnumerator(out IAudioSessionEnumerator e);}
[Guid("E2F5BB11-0570-40CA-ACDD-3AA01277DEE8"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionEnumerator{int GetCount(out int n);int GetSession(int i,out IAudioSessionControl2 s);}
[Guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionControl2{int f0();int f1();int SetDisplayName([MarshalAs(UnmanagedType.LPWStr)]string n,ref System.Guid c);int f3();int SetIconPath([MarshalAs(UnmanagedType.LPWStr)]string p,ref System.Guid c);int f5();int f6();int f7();int f8();
int GetSessionIdentifier([MarshalAs(UnmanagedType.LPWStr)]out string s);int GetSessionInstanceIdentifier([MarshalAs(UnmanagedType.LPWStr)]out string s);
int GetProcessId(out uint p);[PreserveSig]int IsSystemSoundsSession();}
[Guid("87CE5498-68D6-44E5-9215-6DA47EF883D8"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface ISimpleAudioVolume{int SetMasterVolume(float v,ref System.Guid c);int GetMasterVolume(out float v);}"""


def _audio(call):
    rc, out = _ps_out(call)
    if rc != 0:
        raise RuntimeError(out[-200:])
    return out


# ---------------------------------------------------------------- radios: Wi-Fi, Bluetooth, airplane mode
# Wi-Fi and Bluetooth: the WinRT radio API (no admin). Airplane mode: the system radio manager, the same switch
# as in Settings and the quick settings, toggled without opening a window (focus stays in the game).
_RADIO_PS = r"""
if (-not ('SaySoRM' -as [type])) {
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type @'
using System; using System.Runtime.InteropServices;
[ComImport, Guid("DB3AFBFB-08E6-46C6-AA70-BF9A34C30AB7"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IRadioManager { [PreserveSig] int IsRMSupported(out uint s); [PreserveSig] int GetUIRadioInstances(out IntPtr c);
  [PreserveSig] int GetSystemRadioState(out int on, out int p2, out int why); [PreserveSig] int SetSystemRadioState(int on); }
public static class SaySoRM {
  static IRadioManager M() { return (IRadioManager)Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("581333F6-28DB-41BE-BC7A-FF201F12F3F6"))); }
  public static int Airplane() { int on, p2, why; Marshal.ThrowExceptionForHR(M().GetSystemRadioState(out on, out p2, out why)); return on == 0 ? 1 : 0; }
  public static void SetAirplane(bool a) { Marshal.ThrowExceptionForHR(M().SetSystemRadioState(a ? 0 : 1)); }
}
'@
[Windows.Devices.Radios.Radio, Windows.System.Devices, ContentType = WindowsRuntime] | Out-Null
}
$at = ([System.WindowsRuntimeSystemExtensions].GetMethods() | ? { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Aw($op, [Type]$t) { $k = $at.MakeGenericMethod($t).Invoke($null, @($op)); $k.Wait(-1) | Out-Null; $k.Result }
function SaySoRadio($kind) {
  Aw ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus]) | Out-Null
  Aw ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]]) |
    % { $_ } | ? { "$($_.Kind)" -eq $kind } | Select -First 1
}
"""
RADIO_NAMES = {"WiFi": "Wi-Fi", "Bluetooth": "Bluetooth"}


def radio(kind, on=None, ru=None):
    """Wi-Fi / Bluetooth on, off, or (on=None) the current state as text."""
    ru = _ru() if ru is None else ru
    name = RADIO_NAMES[kind]
    if on is None:
        rc, out = _ps_out(_RADIO_PS + f"$r = SaySoRadio '{kind}'; if ($r) {{ \"$($r.State)\" }} else {{ 'none' }}")
    else:
        rc, out = _ps_out(_RADIO_PS + f"$r = SaySoRadio '{kind}'; if (-not $r) {{ 'none' }} else {{ "
                          f"\"$(Aw ($r.SetStateAsync('{'On' if on else 'Off'}')) ([Windows.Devices.Radios.RadioAccessStatus]))\" }}")
    out = out.strip().splitlines()[-1] if out.strip() else ""
    if rc != 0:
        raise RuntimeError(out[-200:] or "radio failed")
    if out == "none":
        return f"{name} на этом компьютере не найден" if ru else f"{name} adapter not found"
    if on is None:
        return (f"{name} {'включён' if out == 'On' else 'выключен'}" if ru
                else f"{name} is {'on' if out == 'On' else 'off'}")
    if out not in ("Allowed", ""):
        return (f"Windows не дала переключить {name}" if ru
                else f"Windows denied toggling {name}")
    return (f"{name} {'включён' if on else 'выключен'}" if ru
            else f"{name} turned {'on' if on else 'off'}")


def airplane(on=None, ru=None):
    ru = _ru() if ru is None else ru
    if on is None:
        rc, out = _ps_out(_RADIO_PS + "[SaySoRM]::Airplane()")
        if rc != 0:
            raise RuntimeError(out[-200:])
        return ("Режим полёта включён" if out.strip().endswith("1") else "Режим полёта выключен") if ru \
            else ("Airplane mode is on" if out.strip().endswith("1") else "Airplane mode is off")
    rc, out = _ps_out(_RADIO_PS + f"[SaySoRM]::SetAirplane(${'true' if on else 'false'})")
    if rc != 0:  # the direct switch failed: the Settings page with the same switch
        log(f"airplane switch failed: {out[-200:]}")
        os.startfile("ms-settings:network-airplanemode")
        return ("Не получилось переключить, открыла параметры режима полёта" if ru
                else "Could not toggle directly, opened Airplane mode settings")
    return ("Режим полёта включён" if on else "Режим полёта выключен") if ru \
        else ("Airplane mode turned on" if on else "Airplane mode turned off")


AIRPLANE = r"режим\w* (?:пол[её]т\w*|самол[её]т\w*)|авиа ?режим\w*|\bairplane\b|\bflight mode\b"
RADIO_WIFI = r"вай ?фай|wi-?fi|\bwifi\b|беспроводн\w* сет\w*"
RADIO_BT = r"блют\w*|bluetooth|блу ?тус"


def radio_route(p):
    """"выключи вайфай", "turn off wifi", "включи режим полёта", "is bluetooth on?"."""
    if re.search(r"настройк|параметр|settings", p):
        return None
    what = "air" if re.search(AIRPLANE, p) else "WiFi" if re.search(RADIO_WIFI, p) else \
        "Bluetooth" if re.search(RADIO_BT, p) else None
    if not what:
        return None
    ru = _ru(p)
    off = re.search(r"\b(?:выключи|выключай|отключи|отключай|выруби|деактивир|убери)\w*|\b(?:turn off|switch off|disable)\b", p)
    on = re.search(r"\b(?:включи|включай|вруби|активир|задейств|верни)\w*|\b(?:turn on|switch on|enable)\b", p)
    ask = not off and not on
    if ask and what == "air" and re.fullmatch(rf"(?:{AIRPLANE})", p):
        on, ask = True, False
    if ask and not re.search(r"включ|выключ|работа|\bли\b|статус|состояни|is |status|state|enabled", p):
        return None
    state = None if ask else bool(on and not off)
    msg = airplane(state, ru=ru) if what == "air" else radio(what, state, ru=ru)
    return msg, ask


def volume(level=None, step=None, mute=None, ru=None):
    ru = _ru() if ru is None else ru
    if mute is True:
        _audio("[Aud]::Mute(0,$true)")
        return "Звук выключен" if ru else "Sound muted"
    if mute is False and level is None and step is None:
        _audio("[Aud]::Mute(0,$false)")
        return "Звук включён" if ru else "Sound unmuted"
    if step is not None:
        level = int(_audio("[Aud]::Get()") or 50) + int(step)
    level = max(0, min(100, int(level if level is not None else 50)))
    _audio(f"[Aud]::Set({level})")
    return f"Громкость {level} процентов" if ru else f"Volume {level} percent"


if getattr(_host, "cs", _AUDIO_CS) != _AUDIO_CS and _host.p is not None:  # the audio helper changed: a fresh host
    try:
        _host.p.kill()
    except OSError:
        pass
    _host.p = None
DUCK_FACTOR = 0.2  # other apps at 20% of their own volume while the assistant listens or talks (about -14 dB)


def _brand(pids):
    """Our audio sessions as "SaySo" with its icon in the Windows volume mixer (not "Python" / "Windows PowerShell")."""
    exe = os.path.join(HERE, "app", "SaySo.exe")
    try:
        _audio(f"[Aud]::Brand('{pids}', 'SaySo', {_q(exe + ',0' if os.path.exists(exe) else '')})")
    except Exception as e:
        log(f"mixer name: {e!r}")


def duck_on():
    """Quieter OTHER apps while listening and answering, so the mic hears the user and the answer stays loud: the
    per-app session volumes, not the master volume (that took the voice down too). Only on speakers (endpoint form
    factor 1), not on headphones. Our own sessions are skipped: this process (beeps, tts_player) and the PowerShell
    host (the SAPI voice). Returns the state to restore, or None when nothing was changed."""
    if _host.p is None:
        _ps_out("1")
    keep = f"{os.getpid()},{_host.p.pid if _host.p else 0}"
    _brand(keep)
    return _audio(f"[Aud]::DuckApps({DUCK_FACTOR}, '{keep}')") or None


def duck_off(state):
    """Each app back to its old volume, unless the user has changed that app's volume in the meantime."""
    _audio(f"[Aud]::UnduckApps({_q(state)}, {DUCK_FACTOR})")


def mic(mute=True, ru=None):
    ru = _ru() if ru is None else ru
    _audio(f"[Aud]::Mute(1,${'true' if mute else 'false'})")
    return ("Микрофон отключён" if mute else "Микрофон включён") if ru else ("Microphone muted" if mute else "Microphone unmuted")


def brightness(level=None, step=None, ru=None):
    ru = _ru() if ru is None else ru
    if step is not None:
        rc, cur = _ps_out("(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightness).CurrentBrightness")
        level = (int(cur) if rc == 0 and cur.isdigit() else 50) + int(step)
    level = max(0, min(100, int(level if level is not None else 50)))
    rc, out = _ps_out("Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightnessMethods | Invoke-CimMethod "
                      f"-MethodName WmiSetBrightness -Arguments @{{Timeout=[UInt32]1; Brightness=[Byte]{level}}}")
    if rc != 0:
        raise RuntimeError(out[-200:])
    return f"Яркость {level} процентов" if ru else f"Brightness {level} percent"


NIGHT_KEY = (r"Software\Microsoft\Windows\CurrentVersion\CloudStore\Store\DefaultAccount\Current"
             r"\default$windows.data.bluelightreduction.bluelightreductionstate"
             r"\windows.data.bluelightreduction.bluelightreductionstate")


def night_light(on=None, ru=None):
    """Night light via its CloudStore blob: bytes 10 00 at offset 23 = active, byte 18 = payload length."""
    ru = _ru() if ru is None else ru
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, NIGHT_KEY) as k:
        d = bytearray(winreg.QueryValueEx(k, "Data")[0])
    is_on = d[23:25] == b"\x10\x00"
    if on is None:
        on = not is_on
    if on == is_on:
        if ru:
            return "Ночной свет уже включён" if on else "Ночной свет уже выключен"
        return "Night light is already on" if on else "Night light is already off"
    if on:
        d = d[:23] + b"\x10\x00" + d[23:]
        d[18] += 2
    else:
        d = d[:23] + d[25:]
        d[18] -= 2
    for i in range(10, 15):  # bump the change timestamp so the shell re-reads the state
        if d[i] != 0xFF:
            d[i] += 1
            break
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, NIGHT_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "Data", 0, winreg.REG_BINARY, bytes(d))
    if ru:
        return "Ночной свет включён" if on else "Ночной свет выключен"
    return "Night light turned on" if on else "Night light turned off"


def _key(*vks):
    for vk in vks:
        user32.keybd_event(vk, 0, 0, 0)
    for vk in reversed(vks):
        user32.keybd_event(vk, 0, 2, 0)


BROWSERS = ("chrome", "msedge", "firefox", "opera", "brave", "vivaldi", "explorer")


def fullscreen(ru=None):
    """'полный экран' / 'fullscreen'."""
    ru = _ru() if ru is None else ru
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
    if _proc_name(pid.value) in BROWSERS:
        _key(0x7A)  # F11
        return "Полный экран: F11" if ru else "Fullscreen: F11"
    _key(0x12, 0x0D)  # Alt+Enter
    return "Полный экран: Alt+Enter" if ru else "Fullscreen: Alt+Enter"


def optiscaler(ru=None):
    """'меню оптискейлера': Insert, OptiScaler's default menu key."""
    ru = _ru() if ru is None else ru
    _key(0x2D)
    return "Меню OptiScaler: Insert" if ru else "OptiScaler menu: Insert"


# ---------------------------------------------------------------- music: AIMP when it is installed
# "включи музыку": AIMP starts minimized (no window over the game, the focus stays) and plays from where it
# stopped; already running, it just plays. Without AIMP the system play key. AIMP's own command line: /PLAY, /PAUSE.
def aimp_exe():
    for d in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", "")):
        exe = os.path.join(d, "AIMP", "AIMP.exe")
        if d and os.path.exists(exe):
            return exe
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\AIMP.exe") as k:
            exe = winreg.QueryValue(k, None)
            return exe if exe and os.path.exists(exe) else None
    except OSError:
        return None


def _pids(image):
    r = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"], capture_output=True,
                       text=True, creationflags=NO_WINDOW)
    return {int(row.split('","')[1]) for row in r.stdout.splitlines() if row.startswith('"') and '","' in row}


def music(on=True, ru=None):
    ru = _ru() if ru is None else ru
    exe = aimp_exe()
    if not exe:
        media("play_pause" if on else "stop", ru=ru)
        return ("Музыка включена" if on else "Музыка выключена") if ru else ("Music on" if on else "Music off")
    running = _pids("AIMP.exe")
    if not on:
        if running:
            subprocess.Popen([exe, "/PAUSE"], creationflags=NO_WINDOW)
        return "Музыка на паузе" if ru else "Music paused"
    if not running:
        _aimp_start_in_tray()
    subprocess.Popen([exe, "/PLAY"], creationflags=NO_WINDOW)
    if not running:
        threading.Thread(target=aimp_hide_bar, args=(8.0,), daemon=True).start()
    return "Музыка включена" if ru else "Music playing"


def aimp_hide_bar(seconds=0.0):
    """Hide AIMP's "TrayControl" mini bar (classes TAIMPTrayControl and TASEScene "TrayControlFlow")."""
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    end = time.time() + seconds
    while True:
        pids = _pids("AIMP.exe")

        def cb(h, _):
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if pid.value in pids and user32.IsWindowVisible(h):
                title = ctypes.create_unicode_buffer(64)
                user32.GetWindowTextW(h, title, 64)
                if title.value.startswith("TrayControl"):
                    user32.ShowWindow(h, 0)  # SW_HIDE
            return True
        if pids:
            user32.EnumWindows(WNDENUMPROC(cb), 0)
        if time.time() >= end:
            return
        time.sleep(0.5)


def _aimp_start_in_tray():
    """AIMP restores on start the state it was closed in: [System] HiddenToTray=1 in its AIMP.ini (UTF-16) makes the
    fresh start go straight to the tray, no window and no taskbar button (a minimized start sat in the taskbar)."""
    ini = os.path.join(os.environ.get("APPDATA", ""), "AIMP", "AIMP.ini")
    try:
        with open(ini, encoding="utf-16", newline="") as f:
            text = f.read()
        old = text
        if re.search(r"(?m)^HiddenToTray=", text):
            text = re.sub(r"(?m)^HiddenToTray=\d*", "HiddenToTray=1", text, count=1)
        else:
            text = re.sub(r"(?m)^\[System\]\r?\n", lambda m: m.group(0) + "HiddenToTray=1\r\n", text, count=1)
        # and without the "TrayControl" mini bar it shows on top next to the tray
        text = re.sub(r"(?m)^TrayControl\.Visible=\d*", "TrayControl.Visible=0", text, count=1)
        if text == old:
            return
        with open(ini, "w", encoding="utf-16", newline="") as f:
            f.write(text)
    except OSError as e:
        log(f"AIMP tray start: {e!r}")


MUSIC_ON = re.compile(r"(?:ну\s+)?(?:включи|вруби|поставь|запусти|играй|сыграй|давай)\w*\s+(?:мне\s+)?(?:какую-нибудь\s+)?"
                      r"(?:музык\w*|музон\w*|песн\w*|плейлист\w*)|"
                      r"(?:play|turn on|start|resume)\s+(?:some\s+|the\s+)?(?:music|songs?|playlist)")
MUSIC_OFF = re.compile(r"(?:выключи|выруби|останови|отключи|убери)\w*\s+(?:эту\s+)?(?:музык\w*|музон\w*|песн\w*)|"
                       r"(?:turn off|stop|pause)\s+(?:the\s+)?music")


def music_route(p):
    ru = _ru(p)
    if MUSIC_ON.fullmatch(p):
        return music(True, ru=ru), False
    if MUSIC_OFF.fullmatch(p):
        return music(False, ru=ru), False
    return None


def media(action, ru=None):
    ru = _ru() if ru is None else ru
    vk = {"play_pause": 0xB3, "next": 0xB0, "prev": 0xB1, "stop": 0xB2}.get(action, 0xB3)
    _key(vk)
    if ru:
        return {"play_pause": "Пауза или воспроизведение", "next": "Следующий трек",
                "prev": "Предыдущий трек", "stop": "Остановлено"}.get(action, "Готово")
    return {"play_pause": "Play or pause", "next": "Next track",
            "prev": "Previous track", "stop": "Stopped"}.get(action, "Done")


SETTINGS = [  # (phrase regex, ms-settings page, ru name, en name)
    (r"блют|bluetooth|блу ?тус", "bluetooth", "Bluetooth", "Bluetooth"),
    (r"вай ?фай|wi-?fi|беспроводн|сет|network", "network-wifi", "Wi-Fi", "Wi-Fi"),
    (r"звук|аудио|sound|audio", "sound", "звук", "sound"),
    (r"ночн|night ?light", "nightlight", "ночной свет", "night light"),
    (r"экран|диспле|яркост|поворот|display|screen|brightness", "display", "экран", "display"),
    (r"батаре|питани|энерг|battery|power|sleep", "powersleep", "питание", "power & sleep"),
    (r"обновлен|update", "windowsupdate", "обновления", "Windows Update"),
    (r"приложени|программ|apps|programs", "appsfeatures", "приложения", "apps"),
    (r"мыш|тачпад|сенсорн|mouse|touchpad", "mousetouchpad", "мышь и тачпад", "mouse & touchpad"),
    (r"клавиатур|язык|раскладк|keyboard|language|region", "regionlanguage", "язык", "language"),
    (r"уведомлен|notification", "notifications", "уведомления", "notifications"),
    (r"хранилищ|памят|диск|storage|disk", "storagesense", "хранилище", "storage"),
    (r"тем|оформлен|фон|обои|theme|personaliz|background|wallpaper", "personalization", "персонализация", "personalization"),
]


def open_settings(p):
    ru = _ru(p)
    for pat, page, rname, ename in SETTINGS:
        if re.search(pat, p):
            os.startfile(f"ms-settings:{page}")
            return f"Открываю параметры: {rname}" if ru else f"Opening settings: {ename}"
    os.startfile("ms-settings:")
    return "Открываю параметры" if ru else "Opening Windows Settings"


INFO_RU = {
    "battery": "$b=Get-CimInstance Win32_Battery; if($b){$s=if($b.BatteryStatus -eq 2){', заряжается'}else{''}; "
               "'Заряд батареи {0} процентов{1}' -f $b.EstimatedChargeRemaining,$s}else{'Батарея не найдена'}",
    "disk": "'На диске C свободно {0:N0} гигабайт' -f ((Get-PSDrive C).Free/1GB)",
    "memory": "$o=Get-CimInstance Win32_OperatingSystem; 'Свободно {0:N1} из {1:N0} гигабайт памяти' -f "
              "($o.FreePhysicalMemory/1MB), ($o.TotalVisibleMemorySize/1MB)",
    "cpu": "'Загрузка процессора ' + (Get-CimInstance Win32_Processor).LoadPercentage + ' процентов'",
    "network": "$p=Get-NetConnectionProfile | Select -First 1; if($p){'Сеть ' + $p.Name}else{'Сеть не подключена'}",
    "ip": "'IP адрес ' + ((Get-NetIPAddress -AddressFamily IPv4 | ?{$_.IPAddress -notlike '127.*' -and "
          "$_.IPAddress -notlike '169.254.*'} | Select -First 1).IPAddress)",
    "uptime": "$t=(Get-Date)-(Get-CimInstance Win32_OperatingSystem).LastBootUpTime; "
              "'Компьютер работает {0} часов {1} минут' -f [int][math]::Floor($t.TotalHours), $t.Minutes",
}
INFO_EN = {
    "battery": "$b=Get-CimInstance Win32_Battery; if($b){$s=if($b.BatteryStatus -eq 2){', charging'}else{''}; "
               "'Battery {0}%{1}' -f $b.EstimatedChargeRemaining,$s}else{'No battery found'}",
    "disk": "'Drive C has {0:N0} GB free' -f ((Get-PSDrive C).Free/1GB)",
    "memory": "$o=Get-CimInstance Win32_OperatingSystem; 'Memory: {0:N1} of {1:N0} GB free' -f "
              "($o.FreePhysicalMemory/1MB), ($o.TotalVisibleMemorySize/1MB)",
    "cpu": "'CPU usage ' + (Get-CimInstance Win32_Processor).LoadPercentage + ' percent'",
    "network": "$p=Get-NetConnectionProfile | Select -First 1; if($p){'Connected to ' + $p.Name}else{'Not connected'}",
    "ip": "'IP address ' + ((Get-NetIPAddress -AddressFamily IPv4 | ?{$_.IPAddress -notlike '127.*' -and "
          "$_.IPAddress -notlike '169.254.*'} | Select -First 1).IPAddress)",
    "uptime": "$t=(Get-Date)-(Get-CimInstance Win32_OperatingSystem).LastBootUpTime; "
              "'System uptime {0} hours {1} minutes' -f [int][math]::Floor($t.TotalHours), $t.Minutes",
}
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
          "ноября", "декабря"]
WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
MONTHS_EN = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
             "November", "December"]
WEEKDAYS_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def system_info(what, ru=None):
    ru = _ru() if ru is None else ru
    now = datetime.now()
    if what == "time":
        return f"Сейчас {now:%H:%M}" if ru else f"It is {now:%H:%M}"
    if what == "date":
        return (f"Сегодня {WEEKDAYS[now.weekday()]}, {now.day} {MONTHS[now.month - 1]}" if ru
                else f"Today is {WEEKDAYS_EN[now.weekday()]}, {MONTHS_EN[now.month - 1]} {now.day}")
    tbl = INFO_RU if ru else INFO_EN
    if what not in tbl:
        return None
    return _ps_out(tbl[what])[1]


_timers = []


def timer(action="set", seconds=0, text="", ru=None):
    """Timer, or a reminder when `text` is given (toast + voice + Telegram at the due time)."""
    ru = _ru() if ru is None else ru
    if action == "cancel":
        n = len(_timers)
        for t in _timers:
            t.cancel()
        _timers.clear()
        return ("Таймер отменён" if n else "Активных таймеров нет") if ru \
            else ("Timer cancelled" if n else "No active timers")
    if seconds <= 0:
        return "Не поняла, на сколько поставить таймер" if ru else "I didn't catch how long to set the timer"

    def ring():
        title = ("Напоминание" if text else "Таймер") if ru else ("Reminder" if text else "Timer")
        body = text or ("Время вышло!" if ru else "Time is up!")
        notify(body, title, kind="info", ms=15000)
        import winsound
        for _ in range(3):
            winsound.Beep(1760, 250)
            time.sleep(0.1)
        spoken = (f"Напоминаю: {text}" if text else "Таймер завершён") if ru \
            else (f"Reminder: {text}" if text else "Timer finished")
        speak(spoken)
        if text:
            try:
                telegram("--message", spoken)
            except Exception as e:
                log(f"reminder telegram failed: {e}")
        if t in _timers:
            _timers.remove(t)
    t = threading.Timer(seconds, ring)
    t.daemon = True
    _timers.append(t)
    t.start()
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    if ru:
        parts = " ".join(x for x in [f"{h} ч" * bool(h), f"{m} мин" * bool(m), f"{s} сек" * bool(s)] if x)
        return f"Напомню через {parts}: {text}" if text else f"Таймер на {parts}"
    parts = " ".join(x for x in [f"{h} h" * bool(h), f"{m} min" * bool(m), f"{s} s" * bool(s)] if x)
    return f"Reminder in {parts}: {text}" if text else f"Timer set for {parts}"


def _window_rect():
    """Foreground window bounds in physical pixels (DWM frame without the invisible resize border)."""
    old = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2: same pixels as the grab
    try:
        hwnd = user32.GetForegroundWindow()
        r = (ctypes.c_long * 4)()
        if not hwnd or ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(hwnd), 9, ctypes.byref(r), 16):
            return None  # 9 = DWMWA_EXTENDED_FRAME_BOUNDS
        return tuple(r) if r[2] > r[0] and r[3] > r[1] else None
    finally:
        user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(old))


def _image_to_clipboard(img):
    """Put a PIL image on the clipboard as CF_DIB (pastes into messengers, Paint, Word)."""
    import io
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "BMP")
    data = buf.getvalue()[14:]  # a DIB is the BMP without its file header
    k32 = ctypes.WinDLL("kernel32")
    k32.GlobalAlloc.restype = k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    for _ in range(10):  # another app may hold the clipboard for a moment
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        return False
    try:
        user32.EmptyClipboard()
        h = k32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
        ctypes.memmove(k32.GlobalLock(h), data, len(data))
        k32.GlobalUnlock(h)
        return bool(user32.SetClipboardData(8, h))  # CF_DIB; the clipboard owns h now
    finally:
        user32.CloseClipboard()


def hide_overlay_for_shot():
    """The command's own card must not get into the picture: wait out its 160 ms fade and the next screen frames."""
    if overlay("hide"):
        time.sleep(0.3)


def screenshot(window=False):
    """Save to the system Screenshots folder and (setting screenshot_clipboard) copy to the clipboard."""
    from PIL import ImageGrab
    hide_overlay_for_shot()
    os.makedirs(SHOTS, exist_ok=True)
    prefix = "Снимок экрана" if _ru() else "Screenshot"
    stem = os.path.join(SHOTS, datetime.now().strftime(f"{prefix} %Y-%m-%d %H%M%S"))
    path, n = stem + ".png", 1
    while os.path.exists(path):  # two shots in one second
        n += 1
        path = f"{stem} ({n}).png"
    rect = _window_rect() if window else None
    img = ImageGrab.grab(bbox=rect, all_screens=True)
    img.save(path)
    if voice_settings.get("screenshot_clipboard"):
        _image_to_clipboard(img)
    CTX["file"] = path  # "отправь его в телеграм" after "сделай скриншот"
    return path


_tg = None


def telegram(*args):
    """Send to the user's Telegram: their own bot from Settings (tg.py), else the telegram-sender skill script
    (this PC before SaySo), imported in-process. Args like the old script: --message text / --file path."""
    global _tg
    import importlib.util, io, contextlib
    opts = dict(zip(args[::2], args[1::2]))
    import tg
    if tg.configured() or not os.path.exists(TELEGRAM):
        if "--file" in opts:
            tg.send_file(opts["--file"], opts.get("--message") or "")
        else:
            tg.send_message(opts.get("--message", ""))
        return
    if _tg is None:
        spec = importlib.util.spec_from_file_location("send_telegram", TELEGRAM)
        _tg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_tg)
    opts = dict(zip(args[::2], args[1::2]))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        token, chat_id = _tg.get_credentials()
        if "--file" in opts:
            _tg.send_document(token, chat_id, opts["--file"], opts.get("--message"))
        else:
            _tg.send_message(token, chat_id, opts.get("--message", ""))
    if "successfully" not in out.getvalue():
        raise RuntimeError(out.getvalue().strip()[-300:] or "Telegram: нет ответа")


def tg_text(phrase):
    t = re.sub(r"(?i)^.*?(телеграм\w*|telegram|тг)[\s,:.-]*", "", phrase).strip()
    if not t:  # "отправь 56 в телеграм" / "send hello to telegram"
        m = re.search(r"(?i)(?:напиши|отправ\w*|скинь|пошли|перешли|send|message|write|text)\s+(?:мне\s+|me\s+)?(.+?)\s+(?:в|во|to|on|via)\s+"
                      r"(?:телеграм|telegram|тг)", phrase)
        t = m.group(1).strip() if m else ""
    t = re.sub(r"(?i)^(сообщение|текст|напиши|что|message|text|that)\s+", "", t).strip()
    expr = re.search(r"(\d+(?:[.,]\d+)?)\s*([-+*/×xх])\s*(\d+(?:[.,]\d+)?)", t)
    if expr and re.search(r"(?i)ответ|решени|результат|сколько|посчитай|result|answer|calculate", t):
        op = {"-": "минус", "+": "плюс", "/": "разделить на"}.get(expr.group(2), "умножить на")
        r = eval_math(f"{expr.group(1)} {op} {expr.group(3)}")
        if r is not None:
            t = f"{expr.group(1)} {expr.group(2)} {expr.group(3)} = {r}"
    return t[:1].upper() + t[1:] if t else ""


# ====================================================================== windows & apps

APPS = {  # key: (launch target, process names, window classes, ru name, en name)
    "explorer": ("explorer.exe", ["explorer"], ["CabinetWClass"], "Проводник", "File Explorer"),
    "taskmgr": ("taskmgr.exe", ["taskmgr"], ["TaskManagerWindow"], "Диспетчер задач", "Task Manager"),
    "chrome": ("chrome", ["chrome"], [], "Google Chrome", "Google Chrome"),
    "edge": ("msedge", ["msedge"], [], "Microsoft Edge", "Microsoft Edge"),
    "notepad": ("notepad.exe", ["notepad"], [], "Блокнот", "Notepad"),
    "calc": ("calc.exe", ["calculatorapp", "calculator"], [], "Калькулятор", "Calculator"),
    "terminal": ("wt.exe", ["windowsterminal"], ["CASCADIA_HOSTING_WINDOW_CLASS"], "Терминал", "Terminal"),
    "settings": ("ms-settings:", ["systemsettings"], [], "Параметры", "Settings"),
    "steam": ("steam://open/main", ["steam", "steamwebhelper"], [], "Steam", "Steam"),
    "telegram": ("tg://", ["telegram"], [], "Telegram", "Telegram"),
    "paint": ("mspaint.exe", ["mspaint"], [], "Paint", "Paint"),
}
ALIASES = {"проводник": "explorer", "файлы": "explorer", "папки": "explorer", "explorer": "explorer",
           "file explorer": "explorer", "files": "explorer", "диспетчер задач": "taskmgr",
           "диспетчер": "taskmgr", "task manager": "taskmgr", "хром": "chrome", "гугл хром": "chrome",
           "google chrome": "chrome", "браузер": "chrome", "browser": "chrome", "эдж": "edge",
           "блокнот": "notepad", "notepad": "notepad", "калькулятор": "calc", "calculator": "calc",
           "терминал": "terminal", "консоль": "terminal", "terminal": "terminal", "параметры": "settings",
           "настройки": "settings", "settings": "settings", "стим": "steam", "телеграм": "telegram",
           "тг": "telegram", "пейнт": "paint", "paint": "paint"}
FOLDERS = [(r"рабоч\w* стол|desktop", "shell:Desktop", "Рабочий стол", "Desktop"),
           (r"загрузк|downloads?", "shell:Downloads", "Загрузки", "Downloads"),
           (r"документ|documents?", "shell:Personal", "Документы", "Documents"),
           (r"изображен|картинк|фото|pictures?", "shell:My Pictures", "Изображения", "Pictures"),
           (r"видео|videos?", "shell:My Video", "Видео", "Videos"),
           (r"музык|music", "shell:My Music", "Музыка", "Music"),
           (r"диск\w* [cс]\b|[cс]\s+drive|drive\s+[cс]\b", "C:\\", "Диск C", "Drive C")]
PROTECTED = {"explorer", "dwm", "csrss", "smss", "services", "lsass", "winlogon", "wininit", "svchost",
             "sihost", "fontdrvhost", "conhost", "python", "pythonw", "system", "registry", "audiodg",
             "ctfmon", "searchhost", "startmenuexperiencehost", "shellexperiencehost", "textinputhost", "applicationframehost"}


def _proc_name(pid):
    h = kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    buf, size = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
    name = ""
    if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
        name = os.path.basename(buf.value).lower().removesuffix(".exe")
    kernel32.CloseHandle(h)
    return name


def _uwp_pid(frame):
    """Process of the app hosted in a UWP ApplicationFrameWindow (its child Windows.UI.Core.CoreWindow)."""
    child = user32.FindWindowExW(frame, None, "Windows.UI.Core.CoreWindow", None)
    if not child:
        return 0
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(child, ctypes.byref(pid))
    return pid.value


def _cloaked(hwnd):
    """'Visible' but not on screen: suspended UWP CoreWindows, windows on other virtual desktops."""
    v = ctypes.c_int(0)
    ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(hwnd), 14, ctypes.byref(v), 4)  # DWMWA_CLOAKED
    return v.value != 0


def top_windows(procs=(), classes=(), title=""):
    """Visible top-level windows owned by any of `procs` or having any of `classes` (exact match only).
    UWP apps (Settings...) live in an ApplicationFrameWindow of ApplicationFrameHost: it matches by the
    hosted CoreWindow's process, or by `title` (the app's localized name) when that child is detached."""
    found = []

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4) or _cloaked(hwnd):  # skip owned popups
            return True
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if cls.value == "ApplicationFrameWindow" and procs:
            uwp = _uwp_pid(hwnd)
            if uwp:
                pid = ctypes.c_ulong(uwp)
            elif title:
                text = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, text, 256)
                if text.value.lower().startswith(title.lower()):
                    found.append((hwnd, pid.value))
                return True
        if cls.value in classes or (procs and _proc_name(pid.value) in procs):
            if user32.GetWindowTextLengthW(hwnd) > 0:
                found.append((hwnd, pid.value))
        return True
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    user32.EnumWindows(proto(cb), 0)
    return found


def activate(hwnd):
    user32.AllowSetForegroundWindow(-1)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.ShowWindow(hwnd, 3)      # SW_MAXIMIZE (handheld: full screen is the usable layout)
    if not user32.SetForegroundWindow(hwnd):
        user32.SwitchToThisWindow(hwnd, True)


_start_apps, _start_apps_t, _start_apps_folders = None, 0, ()
TRANSLIT = dict(zip("абвгдеёзийклмнопрстуфхцыэ", "abvgdeeziiklmnoprstufhcye"))
TRANSLIT.update({"ж": "zh", "ч": "ch", "ш": "sh", "щ": "sch", "ю": "yu", "я": "ya", "ь": "", "ъ": ""})


def _sound(s):
    """Rough phonetic key so 'клауди' ~ 'Claude', 'стим' ~ 'Steam'."""
    s = "".join(TRANSLIT.get(c, c) for c in s.lower())
    for a, b in (("ph", "f"), ("ck", "k"), ("c", "k"), ("q", "k"), ("w", "v"), ("x", "ks"), ("ee", "i"),
                 ("oo", "u"), ("ou", "u"), ("au", "a"), ("y", "i"), ("e", "i")):
        s = s.replace(a, b)
    s = re.sub(r"[^a-z0-9]", "", s)
    return re.sub(r"(.)\1+", r"\1", s)


def start_apps():
    """Start menu apps (incl. Store apps) + apps from plugins: [(name, AppID or path)].
    Rebuilt at startup and every 10 min, so newly installed apps and new game shortcuts are picked up."""
    global _start_apps, _start_apps_t, _start_apps_folders
    folders = tuple(voice_settings.get("app_folders") or [])
    if _start_apps is None or time.time() - _start_apps_t > 600 or folders != _start_apps_folders:
        _start_apps_folders = folders  # a folder added in Settings is searched on the next command
        rc, out = _ps_out("Get-StartApps | ForEach-Object { $_.Name + [char]9 + $_.AppID }", timeout=30)
        apps = [tuple(l.split("\t", 1)) for l in out.splitlines() if "\t" in l]
        apps[:0] = plugins.extra_apps() + folder_apps()  # the Claw plugin's Desktop\games, Settings "Папки с программами"
        _start_apps, _start_apps_t = apps, time.time()
    return _start_apps


FOLDER_SKIP = re.compile(r"(?i)unins|uninstall|setup|install|crash|update|redist|dxsetup|prereq|helper|report|"
                         r"vcredist|dotnet|launcherpatch|cefprocess|webhelper")


def folder_apps():
    """Settings "app_folders" (portable programs, games outside the Start menu): shortcuts (.lnk, .url) in the folder
    itself under their own names, and .exe files up to two levels down. A subfolder with one program is named after
    the folder ("Games\\Hades\\Hades.exe" -> "Hades"), several programs keep their file names. Setup, uninstall,
    crash reporters and the like are skipped."""
    return [app for root in voice_settings.get("app_folders") or [] for app in folder_apps_in(root)]


def folder_apps_in(root):
    found = []
    if not os.path.isdir(root):
        return found
    try:
        for f in os.listdir(root):
            if f.lower().endswith((".lnk", ".url")) and not FOLDER_SKIP.search(f):
                found.append((os.path.splitext(f)[0], os.path.join(root, f)))
    except OSError:
        return found
    base = os.path.normpath(root).count(os.sep)
    for path, dirs, files in os.walk(root):
        if os.path.normpath(path).count(os.sep) - base >= 2:
            dirs[:] = []  # two levels are enough for a game folder; deeper are its own tools
        exes = [f for f in files if f.lower().endswith(".exe") and not FOLDER_SKIP.search(f)]
        if len(exes) == 1 and os.path.normpath(path) != os.path.normpath(root):
            name = os.path.basename(path)
            if re.fullmatch(r"(?i)bin(64|32)?|x64|x86|win(64|32)?|binaries|game|release", name):
                name = os.path.basename(os.path.dirname(path))  # "Celeste\bin\Celeste.exe" -> "Celeste"
            found.append((name, os.path.join(path, exes[0])))
        else:
            found += [(os.path.splitext(f)[0], os.path.join(path, f)) for f in exes]
    return found


def find_app(query):
    q = _sound(query)
    if len(q) < 2:
        return None
    best, score = None, 0.0
    skip = re.compile(r"(?i)uninstall|удалить|readme|help|справк|documentation|website")
    for name, appid in start_apps():
        if skip.search(name):
            continue
        cand = [_sound(name)] + [_sound(w) for w in name.split()[:2]]
        s = max(difflib.SequenceMatcher(None, q, c).ratio() for c in cand if c)
        if s > score:
            best, score = (name, appid), s
    log(f"find_app {query!r} -> {best} ({score:.2f})")
    return best if score >= 0.72 else None


def open_app(name, phrase="", new_window=False):
    ru_out = _ru(phrase or name)
    p = (phrase or name).lower()
    for pat, target, rname, ename in FOLDERS:
        if re.search(pat, p) or re.search(pat, name.lower()):
            subprocess.Popen(["explorer.exe", target])
            disp = rname if ru_out else ename
            return f"Открываю: {disp}" if ru_out else f"Opening: {disp}"
    key = ALIASES.get(name.lower().strip(), name.lower().strip())
    new_window = new_window or bool(re.search(r"нов\w+ окн|ещё одн|еще одн|new window|another window", p))
    if key in APPS:
        target, procs, classes, rname, ename = APPS[key]
        disp = rname if ru_out else ename
        if not new_window:
            wins = top_windows(procs, classes, rname) or top_windows(procs, classes, ename)
            if wins:
                activate(wins[0][0])
                return f"{disp}: на весь экран" if ru_out else f"{disp}: focused"
        before = {h for h, _ in top_windows(procs, classes)}
        if key == "explorer":
            subprocess.Popen(["explorer.exe", "shell:HomeFolder"])
        elif new_window and key in ("chrome", "edge"):
            subprocess.Popen(["cmd", "/c", "start", "", target, "--new-window"], creationflags=NO_WINDOW)
        elif new_window and key == "terminal":
            subprocess.Popen(["wt.exe", "-w", "-1"])
        else:
            os.startfile(target)
        threading.Thread(target=_activate_new, args=(procs, classes, before), daemon=True).start()
        return (f"{'Новое окно' if new_window else 'Открываю'}: {disp}" if ru_out
                else f"{'New window' if new_window else 'Opening'}: {disp}")
    app = find_app(name)
    if app:
        os.startfile(app[1] if os.path.exists(app[1]) else f"shell:AppsFolder\\{app[1]}")
        return f"Открываю: {app[0]}" if ru_out else f"Opening: {app[0]}"
    return f"Не нашла программу «{name}»" if ru_out else f"Could not find '{name}'"


def _activate_new(procs, classes, before):
    for _ in range(40):
        time.sleep(0.15)
        new = [h for h, _ in top_windows(procs, classes) if h not in before]
        if new:
            activate(new[0])
            return


def running_process(name):
    """Process name of an open window that sounds like `name` (process name or title words), else None."""
    q = _sound(name)
    if len(q) < 2:
        return None
    best, score = None, 0.0
    seen = set()

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        seen.add((_proc_name(pid.value), buf.value))
        return True
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    user32.EnumWindows(proto(cb), 0)
    scores = {}
    for proc, title in seen:
        if not proc or proc in PROTECTED:
            continue
        cands = [_sound(proc)] + [_sound(w) for w in re.split(r"[\s\-–—|:]+", title)[:4] if w]
        s = max(difflib.SequenceMatcher(None, q, c).ratio() for c in cands if c)
        skel = lambda x: re.sub(r"[aeiou]", "", x)  # "клода" and "Claude" share the consonants k-l-d
        if len(skel(q)) >= 3 and any(skel(c) == skel(q) for c in cands if c):
            s = max(s, 0.85)
        scores[proc] = max(scores.get(proc, 0), s)
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    best, score = ranked[0] if ranked else (None, 0.0)
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    log(f"running_process {name!r} -> {best} ({score:.2f}, next {second:.2f})")
    # Whisper garbles names ("Клода" -> "клаву" ~ claude 0.60): a weaker match is accepted when it is the
    # clear winner among the few open windows; closing is polite (WM_CLOSE) and force needs a confirmation
    return best if score >= 0.75 or (score >= 0.55 and score - second >= 0.2) else None


def window_app(name, minimize):
    """'сверни клауди' minimizes its windows; 'разверни/покажи/переключись на хром' brings it to the front."""
    ru_out = _ru()
    key = ALIASES.get(name, name)
    if key in APPS:
        _, procs, classes, rname, ename = APPS[key]
        disp = rname if ru_out else ename
    else:
        procs, classes, rname, ename, disp = [key], [], name, name, name
    wins = top_windows(procs, classes, rname) or top_windows(procs, classes, ename)
    if not wins:
        return f"{disp}: окон не найдено" if ru_out else f"{disp}: no windows found"
    for h, _ in wins:
        if minimize:
            user32.ShowWindow(h, 6)  # SW_MINIMIZE
    if not minimize:
        activate(wins[0][0])
    return (f"{disp}: {'свернула' if minimize else 'на экране'}" if ru_out
            else f"{disp}: {'minimized' if minimize else 'focused'}")


def close_app(name):
    ru_out = _ru(name)
    key = ALIASES.get(name.lower().strip(), name.lower().strip())
    if key in APPS:
        _, procs, classes, rname, ename = APPS[key]
        disp = rname if ru_out else ename
    else:
        procs, classes, rname, ename, disp = [re.sub(r"[^\w.-]", "", key).removesuffix(".exe")], [], name, name, name
        hit = find_app(name)  # a program from "Папки с программами": its window belongs to that exe
        if hit and hit[1].lower().endswith(".exe"):
            procs.append(os.path.splitext(os.path.basename(hit[1]))[0].lower())
    if key == "explorer":  # only folder windows; never the shell process
        wins = top_windows((), ["CabinetWClass"])
        for h, _ in wins:
            user32.PostMessageW(h, 0x0010, 0, 0)  # WM_CLOSE
        return ("Окна проводника закрыты" if wins else "Окон проводника нет") if ru_out \
            else ("Explorer windows closed" if wins else "No Explorer windows open")
    wins = top_windows(procs, classes, rname) or top_windows(procs, classes, ename)
    if not wins:
        return f"{disp}: окон не найдено" if ru_out else f"{disp}: no windows found"
    for h, _ in wins:
        user32.PostMessageW(h, 0x0010, 0, 0)  # polite close: the app may ask to save
    for _ in range(13):  # up to ~2.5 s, but return as soon as the windows are gone
        time.sleep(0.2)
        left = top_windows(procs, classes, rname) or top_windows(procs, classes, ename)
        if not left:
            break
    if not left:
        return f"{disp} закрыт" if ru_out else f"{disp} closed"
    pname = _proc_name(left[0][1])
    if pname in PROTECTED or not re.fullmatch(r"[\w.-]+", pname or ""):
        return (f"{disp}: окно не закрылось, системный процесс не трогаю" if ru_out
                else f"{disp}: window did not close, protected system process")
    title = f"Завершить {disp} принудительно?" if ru_out else f"Force close {disp}?"
    msg = ("Программа не закрылась сама, возможно, она ждёт сохранения. "
           "При принудительном завершении несохранённые данные пропадут." if ru_out
           else "The app did not close normally; unsaved data may be lost if terminated.")
    ok_lbl = "Завершить" if ru_out else "Force close"
    if confirm(title, msg, f"taskkill /F /IM {pname}.exe", ok=ok_lbl):
        subprocess.run(["taskkill", "/F", "/IM", f"{pname}.exe"], capture_output=True, creationflags=NO_WINDOW)
        return f"{disp} завершён принудительно" if ru_out else f"{disp} force closed"
    return f"{disp}: оставила открытым" if ru_out else f"{disp}: left open"


# ---------- files

HOME = os.path.expanduser("~")
FILE_ROOTS = [os.path.join(HOME, d) for d in ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music",
                                               "OneDrive")] + [SHOTS]
FILE_KINDS = [  # (phrase regex, extensions)
    (r"фото|фотк|картинк|изображен|скрин|снимок|photo|image|picture|screenshot", {".png", ".jpg", ".jpeg", ".webp", ".heic", ".gif", ".bmp"}),
    (r"видео|ролик|запис|video|clip|recording", {".mp4", ".mkv", ".mov", ".avi", ".webm"}),
    (r"pdf|пдф", {".pdf"}),
    (r"таблиц|эксел|excel|spreadsheet", {".xlsx", ".xls", ".csv"}),
    (r"презентац|presentation|slides", {".pptx", ".ppt"}),
    (r"документ|ворд|word|document|doc\b", {".docx", ".doc", ".pdf", ".txt", ".md", ".odt", ".rtf"}),
    (r"музык|песн|трек|аудио|music|song|track|audio", {".mp3", ".flac", ".m4a", ".wav", ".ogg"}),
    (r"архив|archive|zip\b", {".zip", ".7z", ".rar"}),
    (r"торрент|torrent", {".torrent"}),
]
SKIP_DIRS = {"node_modules", "__pycache__", ".git", ".venv", "venv", "AppData", "$RECYCLE.BIN", "cache", "caches",
             "temp", "tmp", "logs", "rockstar games", "my games", "npu_cache"}
SKIP_EXT = (".lnk", ".ini", ".tmp", ".bin", ".dat", ".db", ".log", ".cache", ".json", ".xml", ".sys", ".dll",
            ".pak", ".sav", ".lock", ".crdownload", ".part")
DOWNLOAD_WORDS = r"скач\w*|закач\w*|загруж\w*|загрузк\w*|загрузок|downloaded|downloads?"
TG_LIMIT = 50 * 1024 * 1024  # Telegram bot API upload limit


def _all_files():
    for root in dict.fromkeys(FILE_ROOTS):
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if d.lower() not in SKIP_DIRS and not d.startswith(".")]
            for f in fns:
                if not f.startswith(("~$", ".")) and not f.lower().endswith(SKIP_EXT):
                    yield os.path.join(dp, f)


def _file_query(p):
    """The name part of a file request: 'найди мне файл отчёт' -> 'отчёт' / 'find file report' -> 'report'."""
    q = re.sub(r"(?:найди|найти|отправ\w*|скинь|пришли|перешли|покажи|открой|мне|пожалуйста|файл\w*|где|лежит|"
               r"find|search|send|show|open|locate|file\w*|where|is|the|a|an|me|please|on my pc|on disk|"
               r"(?:в|to|via)\s+(?:телеграм\w*|telegram|тг)|телеграм\w*|telegram|последн\w*|свеж\w*|недавн\w*|новы\w*|самы\w*|"
               r"latest|last|recent|newest|"
               r"(?:в|из|in|from)\s+(?:" + DOWNLOAD_WORDS + r")|" + DOWNLOAD_WORDS + r"|"
               r"под\s+названием|который\s+называется|называется|с\s+именем|с\s+рабочего\s+стола|"
               r"named|called|from\s+desktop)",
               " ", p)
    for pat, _ in FILE_KINDS:
        q = re.sub(pat + r"\w*", " ", q)
    return re.sub(r"\s+", " ", q).strip()


def find_file(p):
    """Best file for a spoken request: 'найди файл отчёт', 'last photo', 'pdf resume'."""
    exts = next((e for pat, e in FILE_KINDS if re.search(pat, p)), None)
    q = _file_query(p)
    files = [f for f in _all_files() if exts is None or os.path.splitext(f)[1].lower() in exts]
    if not files:
        return None
    newest = lambda fs: max(fs, key=lambda f: os.path.getmtime(f))
    if re.search(DOWNLOAD_WORDS, p):  # "скачанный / загруженный / в загрузках" -> only Downloads
        files = [f for f in files if f.startswith(os.path.join(HOME, "Downloads"))] or files
    if not q:  # "отправь последнее фото" / "send last photo"
        return newest(files) if re.search(r"последн|свеж|недавн|новы|latest|last|recent|newest|" + DOWNLOAD_WORDS, p) else None
    qs, words = _sound(q), [_sound(w) for w in q.split() if len(w) > 2]
    skel = lambda x: re.sub(r"[aeiou]", "", x)  # vowels drift in speech recognition, consonants hold
    best, score = None, 0.0
    for f in files:
        stem = _sound(os.path.splitext(os.path.basename(f))[0])
        sc = difflib.SequenceMatcher(None, qs, stem).ratio()
        if words:
            hits = [1.0 if w in stem else 0.9 if len(skel(w)) >= 3 and skel(w) in skel(stem) else 0.0 for w in words]
            sc = max(sc, 0.95 * sum(hits) / len(hits))
        sc += min(os.path.getmtime(f) / 1e12, 0.002)  # tiny bias to newer files on ties
        if sc > score:
            best, score = f, sc
    log(f"find_file {q!r} exts={exts and sorted(exts)} -> {best} ({score:.2f})")
    return best if score >= 0.6 else None


def _size(n):
    return f"{n / 1024 / 1024:.1f} МБ" if n >= 1024 * 1024 else f"{max(1, n // 1024)} КБ"


# Whole-disk search by name ("найди файл договор аренды"): every fixed drive minus system, program and game
# folders. C: walks in ~1 s that way (about 17k files), so no index is kept and results are always fresh.
DISK_SKIP = {d.lower() for d in SKIP_DIRS} | {
    "windows", "program files", "program files (x86)", "programdata", "recovery", "system volume information",
    "site-packages", "steamapps", "windowsapps", "xboxgames", "games", "msocache", "perflogs", "onedrivetemp"}


def _disk_files():
    mask = kernel32.GetLogicalDrives()
    stack = [f"{chr(65 + i)}:\\" for i in range(26) if mask >> i & 1 and kernel32.GetDriveTypeW(f"{chr(65 + i)}:\\") == 3]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        if e.name.lower() not in DISK_SKIP and not e.name.startswith((".", "$")):
                            stack.append(e.path)
                    elif not e.name.startswith(("~$", ".")) and not e.name.lower().endswith(SKIP_EXT):
                        yield e.path
        except OSError:
            pass


FOUND = {"file": None, "t": 0.0}  # the last file found or sent: "скопируй найденный файл" even after other commands
FOUND_TTL = 3600


def _name_matches(files, names, top=12):
    """Files whose names are close to any of the name variants, best first: [(score, path)]. Single words
    also count in the parent folder ("чейнджлог амбилайт" = ClawAmbilight/CHANGELOG.md)."""
    skel = lambda x: re.sub(r"[aeiou]", "", x)  # vowels drift in speech recognition, consonants hold
    qs = [(_sound(n), [_sound(w) for w in n.split() if len(w) > 2]) for n in names if _sound(n)]
    out = []
    for f in files:
        stem = _sound(os.path.splitext(os.path.basename(f))[0])
        if not stem:
            continue
        where = _sound(os.path.basename(os.path.dirname(f))) + stem
        best = 0.0
        for q, words in qs:
            sc = difflib.SequenceMatcher(None, q, stem).ratio()
            if words:
                # a consonant-skeleton hit is weaker: in long names it finds "Clavier" for "кловер"
                hits = [1.0 if w in where else 0.8 if len(skel(w)) >= 4 and skel(w) in skel(where) else 0.0
                        for w in words]
                sc = max(sc, 0.95 * sum(hits) / len(hits))
            best = max(best, sc)
        if best >= 0.8:
            out.append((best, f))
    out.sort(key=lambda x: (-x[0], -os.path.getmtime(x[1])))
    return out[:top]


def _clear(found):
    return len(found) == 1 or (len(found) > 1 and found[0][0] >= 0.95 and found[1][0] < 0.85)


def _json_obj(text):
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0)) if m else {}


def locate_files(p):
    """Files for a spoken request, best first ([] = nothing). A bare kind ("последнее фото") uses the old
    recent-file logic in the user folders. A name goes over the whole disk: Python first; only when that is
    not clear-cut, the model turns the phrase into name variants (speech recognition writes "кловер", the file
    is "Clover"; "договор" may be "contract") and then picks among the closest names. Cloud calls take 1-8 s."""
    q = _file_query(p)
    if not q:
        f = find_file(p)
        return [f] if f else []
    exts = next((e for pat, e in FILE_KINDS if re.search(pat, p)), None)
    files = list(_disk_files())
    files = [f for f in files if exts is None or os.path.splitext(f)[1].lower() in exts] or files
    names = [q]
    found = _name_matches(files, names)
    if not _clear(found) and gemma_on():
        try:
            plan = _json_obj(ask_messages([{"role": "system", "content":
                "Пользователь голосом ищет файл на компьютере, распознавание речи могло исказить слова. "
                "Ответь одним JSON без текста вокруг: {\"names\": [3-6 вариантов имени файла без расширения: "
                "как сказано, исправленное, латиницей, английский перевод]}"},
                {"role": "user", "content": p}], max_tokens=200))
            # (its guessed extensions are not asked for: for "чейнджлог" it said .txt/.pdf, the file is .md)
            names += [str(n) for n in plan.get("names") or [] if str(n).strip()][:6]
            found = _name_matches(files, names)
        except Exception as e:
            if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 429):
                raise
            log(f"locate_files names: {e!r}")
    log(f"locate_files {p!r} names={names} exts={exts and sorted(exts)} -> {found[:5]}")
    if not _clear(found) and len(found) > 1 and gemma_on():
        listing = "\n".join(f"{i}. {f} ({datetime.fromtimestamp(os.path.getmtime(f)):%d.%m.%Y})"
                            for i, (_, f) in enumerate(found, 1))
        try:
            pick = ask_messages([{"role": "system", "content":
                "Пользователь голосом попросил найти файл. Ниже найденные файлы. Подходит только файл, в имени "
                "или пути которого есть искомое название (с поправкой на ошибки распознавания речи), похожее "
                "звучание другого слова не подходит. Ответь только номерами подходящих файлов через запятую, "
                "лучший первым, не больше пяти. Если ни один не подходит, ответь 0."},
                {"role": "user", "content": f"Просьба: «{p}»\n{listing}"}], max_tokens=30)
            nums = [int(n) for n in re.findall(r"\d+", pick) if 0 < int(n) <= len(found)]
            if nums or re.fullmatch(r"\D*0\D*", pick):
                return [found[n - 1][1] for n in dict.fromkeys(nums)]
        except Exception as e:
            log(f"locate_files pick: {e!r}")
    return [f for _, f in found]


def send_file(p):
    ru = _ru(p)
    found = locate_files(p)
    f = found[0] if found else None
    if not f:
        return ("Не нашла такой файл" if ru else "Could not find that file"), True
    size = os.path.getsize(f)
    if size > TG_LIMIT:
        return (f"Файл {os.path.basename(f)} больше 50 МБ, Телеграм-бот его не примет" if ru
                else f"{os.path.basename(f)} exceeds the 50 MB Telegram bot limit"), True
    # no confirmation: the chat is the user's own, a wrong file there is harmless (limit checked above)
    CTX["file"] = f
    FOUND.update(file=f, t=time.time())
    telegram("--file", f, "--message", os.path.basename(f))
    return (f"Отправила в Телеграм: {os.path.basename(f)}" if ru
            else f"Sent to Telegram: {os.path.basename(f)}"), False


def show_file(p):
    ru = _ru(p)
    found = locate_files(p)
    if not found:
        return ("Не нашла такой файл" if ru else "Could not find that file"), True
    f = found[0]
    CTX["file"] = f  # "отправь его в телеграм"
    FOUND.update(file=f, t=time.time())
    subprocess.Popen(["explorer.exe", "/select,", f])
    folder = os.path.basename(os.path.dirname(f)) or os.path.dirname(f)
    if ru:
        more = "\nЕщё: " + ", ".join(os.path.basename(x) for x in found[1:4]) if len(found) > 1 else ""
        return f"Нашла: {os.path.basename(f)}, в папке {folder}{more}", False
    more = "\nMore: " + ", ".join(os.path.basename(x) for x in found[1:4]) if len(found) > 1 else ""
    return f"Found: {os.path.basename(f)}, in folder {folder}{more}", False


XBOX = r"(?:xbox|x-box|иксбокс\w*|икс бокс\w*)"
TO_DESKTOP = (rf"(?:выйди|выход|выйти)\w*\s+из\s+(?:режима?\s+)?{XBOX}|(?:выключи|отключи|закрой)\w*\s+(?:режим\w*\s+)?{XBOX}|"
              r"(?:перейди|переключи\w*|верни\w*|вернись|давай|хочу)\s+.*(?:рабоч\w* стол|windows|виндовс|винд[уы])|"
              r"^(?:режим\s+)?(?:windows|виндовс|рабочего стола|рабочий стол)$|"
              rf"(?:exit|leave|quit|disable|turn off)\s+(?:the\s+)?{XBOX}(?:\s+mode)?|"
              r"(?:switch|go|return)\s+(?:back\s+)?to\s+(?:desktop|windows)(?:\s+mode)?|^(?:desktop|windows)\s+mode$")
TO_XBOX = (rf"(?:перейди|переключи\w*|включи|запусти|верни\w*|вернись|давай|хочу)\s+.*(?:в\s+{XBOX}|режим\w*\s+{XBOX}|"
           rf"консольн\w* режим|режим\w* консоли)|^(?:режим\s+)?{XBOX}(?:\s+режим)?$|"
           rf"(?:switch|go|enter|turn on|enable)\s+.*(?:{XBOX}\s+mode|console\s+mode|^{XBOX}$)|"
           rf"^{XBOX}\s+mode$")


def xbox_mode(on, ru=None):
    ru = _ru() if ru is None else ru
    try:
        api = ctypes.WinDLL("api-ms-win-gaming-experience-l1-1-0")
        active = bool(api.IsGamingFullScreenExperienceActive())
    except (OSError, AttributeError):
        return ("Режим Xbox на этом компьютере недоступен" if ru else "Xbox mode is unavailable on this PC"), True
    if active == on:
        if ru:
            return ("Уже в режиме Xbox" if on else "Уже в режиме Windows"), True
        return ("Already in Xbox mode" if on else "Already in Windows desktop mode"), True
    if not (api.CanSetGamingFullScreenExperience() and api.SetGamingFullScreenExperience(bool(on)) == 0):
        _key(0x5B, 0x7A)  # Win+F11
    if ru:
        return ("Перехожу в режим Xbox" if on else "Перехожу в режим Windows"), False
    return ("Switching to Xbox mode" if on else "Switching to Windows desktop mode"), False


POWER_MODES = [("961cc777-2547-4f9d-8174-7d86181b8a7a", "эффективность", "efficiency", r"эффективн|эконом|efficien"),
               ("00000000-0000-0000-0000-000000000000", "баланс", "balanced", r"баланс|сбалансир|balanc"),
               ("ded574b5-45a0-4f42-8737-46345c09c238", "производительность", "performance", r"производительн|perform|перформанс|перфоманс")]
WIN_WORD = r"windows|виндовс\w*|виндус\w*|\bвинд[аыуе]\b|индус\w*|линдос\w*|режим\w* питани|power mode"


def power_mode(guid=None):
    """The Windows power mode GUID now; with guid: set it and return it. None when this PC has no power modes."""
    import uuid

    class GUID(ctypes.Structure):
        _fields_ = [("b", ctypes.c_ubyte * 16)]
    g = GUID()
    try:
        pp = ctypes.windll.powrprof
        if guid is None:
            return str(uuid.UUID(bytes_le=bytes(g.b))) if pp.PowerGetEffectiveOverlayScheme(ctypes.byref(g)) == 0 else None
        ctypes.memmove(g.b, uuid.UUID(guid).bytes_le, 16)
        return guid if pp.PowerSetActiveOverlayScheme(ctypes.byref(g)) == 0 else None
    except (AttributeError, OSError, ValueError):
        return None


def windows_theme(dark=None, ru=None):
    """Windows light / dark mode for the system and the apps (HKCU Personalize, no admin); dark=None toggles."""
    ru = _ru() if ru is None else ru
    key = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
        if dark is None:
            try:
                dark = winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 1
            except OSError:
                dark = True
        for name in ("AppsUseLightTheme", "SystemUsesLightTheme"):
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, 0 if dark else 1)
    res = ctypes.c_size_t()
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "ImmersiveColorSet", 0x0002, 3000, ctypes.byref(res))
    if ru:
        return "Тёмная тема Windows" if dark else "Светлая тема Windows"
    return "Windows dark theme" if dark else "Windows light theme"


def theme_route(p):
    """"тёмная тема", "dark theme", "light mode", "switch theme"."""
    if not re.search(r"\bтем[аыуе]\b|\bт[её]мн\w* (?:режим|оформлен)|\bсветл\w* (?:режим|оформлен)|dark (?:mode|theme)|light (?:mode|theme)|switch theme|toggle theme", p):
        return None
    ru = _ru(p)
    if re.search(r"т[её]мн|ночн|dark", p):
        return windows_theme(True, ru=ru), False
    if re.search(r"светл|light", p):
        return windows_theme(False, ru=ru), False
    if re.search(r"переключ|смени|поменя|другую|switch|toggle", p):
        return windows_theme(None, ru=ru), False
    return None


def night_route(p):
    """Night light ahead of the app routes."""
    ru = _ru(p)
    off = bool(re.search(r"\b(?:вы|от)ключ|убер|без |\b(?:turn off|switch off|disable)\b", p))
    if re.search(r"дневн\w* (?:свет|режим)", p):
        return night_light(off, ru=ru), False
    if re.search(r"ночн\w* (?:свет|режим)|night ?light", p):
        return night_light(None if re.search(r"переключ|toggle", p) else not off, ru=ru), False
    return None


def power_mode_route(p):
    """"Windows эффективность / баланс / производительность" / "Windows performance / efficiency power mode"."""
    win = re.search(WIN_WORD, p)
    if not win and not re.search(r"энергоэффективн", p):
        return None
    ru = _ru(p)
    for guid, rname, ename, rx in POWER_MODES:
        if re.search(rx, p):
            disp = rname if ru else ename
            if power_mode(guid):
                return (f"Режим питания Windows: {disp}" if ru else f"Windows power mode: {disp}"), False
            return ("Режим питания Windows не переключился: на этом компьютере его нет" if ru
                    else "Could not switch Windows power mode"), True
    if win and re.search(r"какой|какая|сейчас|текущ|what|current|status", p):
        cur = power_mode()
        disp = next((rname if ru else ename for g, rname, ename, _ in POWER_MODES if g == cur), None)
        if ru:
            return (f"Режим питания Windows: {disp}" if disp else "Режим питания Windows не определяется"), True
        return (f"Windows power mode: {disp}" if disp else "Windows power mode unavailable"), True
    return None


def xbox_route(p):
    ru = _ru(p)
    if re.search(TO_XBOX, p) and not re.search(r"приложени|\bапп?\b|app\b", p):
        return xbox_mode(True, ru=ru)
    if re.search(TO_DESKTOP, p):
        r = xbox_mode(False, ru=ru)
        if r[0].startswith(("Уже", "Already")) and not re.search(rf"{XBOX}|windows|виндовс|винд[уы]", p):
            return None
        return r
    return None


# Our own tray apps
OWN_APPS = [("sayso", r"сейсо|сей со|sayso|say so|помощник\w*|ассистент\w*|мурмур\w*", "SaySo", "SaySo"),
            ("ambilight", r"подсветк\w*|амбилайт\w*|ambilight", "подсветки", "ClawAmbilight"),
            ("kbdhaptic", r"хаптик\w*|хэптик\w*|кбд ?хаптик\w*|kbd ?haptic|вибрац\w*|вибро\w*", "kbdhaptic", "kbdhaptic")]


def own_app_exe(key):
    local = os.environ.get("LOCALAPPDATA", "")
    if key == "sayso":
        paths = [os.path.join(HERE, "app", "SaySo.exe")]
    elif key == "ambilight":
        paths = [os.path.join(local, "Programs", "ClawAmbilight", "ClawAmbilight.exe")]
    else:
        rc, out = _ps_out("(Get-Process kbdhaptic -ErrorAction SilentlyContinue | Select-Object -First 1).Path")
        paths = [out.strip(), os.path.join(local, "kbdhaptic", "kbdhaptic.exe"), r"C:\AI\kbd-haptic\kbdhaptic.exe"]
    return next((f for f in paths if f and os.path.isfile(f)), None)


def own_app_route(p):
    ru = _ru(p)
    for key, words, rname, ename in OWN_APPS:
        if re.search(rf"\b(?:настройк\w*|параметр\w*)\s+(?:\w+\s+)?(?:{words})|"
                     rf"(?:settings|preferences)\s+(?:for\s+)?(?:{words})|(?:{words})\s+settings", p) or re.match(
                rf"(?:открой|покажи|запусти|open|show|launch)\s+(?:мне\s+)?(?:{words})\s*$", p):
            return open_own_app(key, rname if ru else ename)
    return None


def open_own_app(key, name):
    ru = _ru()
    exe = own_app_exe(key)
    if not exe:
        return (f"Не нашла программу {name}" if ru else f"Could not find {name}"), True
    subprocess.Popen([exe] + (["--settings"] if key == "sayso" else []))
    return (f"Открываю настройки {name}" if ru else f"Opening {name} settings"), False


def window(action, ru=None):
    ru = _ru() if ru is None else ru
    if action == "minimize_all":
        _key(0x5B, 0x44)  # Win+D
        return "Окна свёрнуты" if ru else "Windows minimized"
    fg = user32.GetForegroundWindow()
    if action == "maximize" and fg:
        activate(fg)
        return "Окно развёрнуто" if ru else "Window maximized"
    if action == "close" and fg:
        user32.PostMessageW(fg, 0x0010, 0, 0)
        return "Окно закрыто" if ru else "Window closed"
    if action == "keyboard":
        os.startfile(r"C:\Program Files\Common Files\microsoft shared\ink\TabTip.exe")
        return "Экранная клавиатура" if ru else "On-screen keyboard"
    return "Нет активного окна" if ru else "No active window"


def suspend_windows():
    from ctypes import wintypes as win

    class TokenPrivileges(ctypes.Structure):
        # TOKEN_PRIVILEGES with one LUID_AND_ATTRIBUTES.
        _fields_ = [("count", win.DWORD), ("low", win.DWORD), ("high", win.LONG), ("attributes", win.DWORD)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    suspend = ctypes.WinDLL("powrprof", use_last_error=True).SetSuspendState
    suspend.argtypes = [win.BOOLEAN, win.BOOLEAN, win.BOOLEAN]
    suspend.restype = win.BOOLEAN
    kernel.GetCurrentProcess.restype = win.HANDLE
    kernel.CloseHandle.argtypes = [win.HANDLE]
    security.OpenProcessToken.argtypes = [win.HANDLE, win.DWORD, ctypes.POINTER(win.HANDLE)]
    security.LookupPrivilegeValueW.argtypes = [win.LPCWSTR, win.LPCWSTR, ctypes.c_void_p]
    privileges_ptr = ctypes.POINTER(TokenPrivileges)
    security.AdjustTokenPrivileges.argtypes = [
        win.HANDLE, win.BOOL, privileges_ptr, win.DWORD, privileges_ptr, ctypes.POINTER(win.DWORD)
    ]
    token = win.HANDLE()
    if not security.OpenProcessToken(kernel.GetCurrentProcess(), 0x20 | 0x08, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        requested = TokenPrivileges(count=1, attributes=2)  # SE_PRIVILEGE_ENABLED
        if not security.LookupPrivilegeValueW(None, "SeShutdownPrivilege",
                                              ctypes.byref(requested, TokenPrivileges.low.offset)):
            raise ctypes.WinError(ctypes.get_last_error())
        previous = TokenPrivileges()
        size = win.DWORD()
        adjusted = security.AdjustTokenPrivileges(token, False, ctypes.byref(requested), ctypes.sizeof(previous),
                                                  ctypes.byref(previous), ctypes.byref(size))
        error = ctypes.get_last_error()  # also check ERROR_NOT_ALL_ASSIGNED when the call returns True
        if not adjusted or error:
            raise ctypes.WinError(error)
        try:
            if not suspend(False, False, False):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            if previous.count:
                security.AdjustTokenPrivileges(token, False, ctypes.byref(previous), 0, None, None)
    finally:
        kernel.CloseHandle(token)


def sleep_pc(ru):
    try:
        suspend_windows()
    except OSError as error:
        log(f"Windows sleep failed: {error}")
        report("Не удалось перевести компьютер в сон." if ru else "Could not put the PC to sleep.", ok=False)


def power(action, delay=0, ru=None):
    ru = _ru() if ru is None else ru
    if action == "cancel":
        subprocess.run(["shutdown.exe", "/a"], capture_output=True, creationflags=NO_WINDOW)
        return "Выключение отменено" if ru else "Shutdown cancelled"
    if action == "sleep":
        if not confirm("Перевести в сон?" if ru else "Put PC to sleep?",
                       "Открытые программы останутся в памяти." if ru else "Open apps stay in memory.",
                       "sleep", ok="Сон" if ru else "Sleep"):
            return "Отменено" if ru else "Cancelled"
        threading.Timer(max(delay, 1), sleep_pc, args=(ru,)).start()
        return "Запрошен переход в сон" if ru else "Sleep requested"
    if ru:
        titles = {"hibernate": ("Перевести в гибернацию?", "Открытые программы сохранятся.", "/h", "Гибернация"),
                  "restart": ("Перезагрузить компьютер?", "Несохранённые данные пропадут.", "/r", "Перезагрузить"),
                  "shutdown": ("Выключить компьютер?", "Несохранённые данные пропадут.", "/s", "Выключить")}
    else:
        titles = {"hibernate": ("Hibernate PC?", "Open apps will be preserved.", "/h", "Hibernate"),
                  "restart": ("Restart PC?", "Unsaved data will be lost.", "/r", "Restart"),
                  "shutdown": ("Shut down PC?", "Unsaved data will be lost.", "/s", "Shut down")}
    if action not in titles:
        return "Не поняла, что сделать с питанием" if ru else "Unknown power action"
    title, msg, flag, ok = titles[action]
    if not confirm(title, msg, f"shutdown {flag}" + (f" /t {delay}" if delay and flag != "/h" else ""), ok=ok):
        return "Отменено" if ru else "Cancelled"
    if flag == "/h":
        threading.Timer(max(delay, 1), lambda: subprocess.Popen(["shutdown.exe", "/h"])).start()
        return "Гибернация" if ru else "Hibernating"
    subprocess.Popen(["shutdown.exe", flag, "/t", str(max(delay, 5)), "/c", "Voice command" if not ru else "Голосовая команда"])
    if ru:
        return "Выключаю" if flag == "/s" else "Перезагружаю"
    return "Shutting down" if flag == "/s" else "Restarting"


def run_command(command):
    ru = _ru()
    if not command.strip():
        return "Не поняла, какую команду выполнить" if ru else "No command to run"
    title = "Выполнить команду?" if ru else "Run command?"
    msg = (f"{assistant_title()} предлагает выполнить команду PowerShell." if ru
           else f"{assistant_title()} wants to run a PowerShell command.")
    if not confirm(title, msg, command, ok="Выполнить" if ru else "Run"):
        return "Команда отменена" if ru else "Command cancelled"
    rc, out = _ps_fresh(command)
    log(f"run_command rc={rc}: {out[:500]}")
    if rc != 0:
        raise RuntimeError(out[-200:] or f"code {rc}")
    return out[:200] or ("Команда выполнена" if ru else "Command finished")


# ====================================================================== fast route (no model)

SITES = [(r"ют[уь]б|youtube", "https://www.youtube.com", "YouTube", "YouTube"),
         (r"гугл\b|google", "https://www.google.com", "Google", "Google"),
         (r"википеди|wikipedia", None, "Википедию", "Wikipedia"),
         (r"гитхаб|github", "https://github.com", "GitHub", "GitHub"),
         (r"почт|gmail|джимейл|mail", "https://mail.google.com", "почту", "mail"),
         (r"чат ?гпт|chatgpt", "https://chatgpt.com", "ChatGPT", "ChatGPT"),
         (r"твич|twitch", "https://www.twitch.tv", "Twitch", "Twitch")]


def alias(name):
    """ALIASES key for an inflected name: 'проводника' -> explorer, 'хрома' -> chrome."""
    name = name.strip()
    if name in ALIASES or name in APPS:
        return ALIASES.get(name, name)
    for k in sorted(ALIASES, key=len, reverse=True):
        if len(k) >= 3 and name.startswith(k):
            return ALIASES[k]
    return None


def fast_route(p):
    """Basic commands handled by plain Python. Returns (result_text, vocal) or None."""
    ru = _ru(p)
    if re.search(r"(обнови|пересканир|перечитай|проверь|просканир)\w*\s+(?:список\s+)?(?:установленн\w+\s+)?(?:приложени|программ|игр)|"
                 r"(?:refresh|rescan|update|reload)\s+(?:the\s+)?(?:apps?|programs?|games?)\s+list", p):
        return rescan_apps(), True
    if voice_settings.get("offline") and re.search(
            r"погод|сколько градусов|температур\w* (?:на улице|за окном)|зонт|будет ли дождь|будет ли снег|курс\w*\s|"
            r"курс\w*$|где я\b|где мы\b|\bя\s+(?:сейчас\s+)?(?:нахожусь\s+|живу\s+)?в\s+|"
            r"\bweather\b|\bumbrella\b|\bforecast\b|exchange rate|where am i|\bi(?:'m| am) in\s+", p):
        return _need_net(ru), False
    m = (re.search(r"\bя\s+(?:сейчас\s+|теперь\s+|уже\s+)?(?:нахожусь\s+|живу\s+|прилетел\w*\s+|приехал\w*\s+)?в\s+(.+)$", p)
         or re.search(r"(?:моё|мое|мой)\s+(?:местоположение|город)\s+(?:теперь\s+)?(.+)$", p)
         or re.search(r"\b(?:i(?:'m| am)\s+(?:now\s+)?in|my\s+(?:city|location)\s+is|set\s+(?:my\s+)?location\s+(?:to\s+)?)\s*(.+)$", p))
    if m and not re.search(r"\bгде\b|\bwhere\b", p):
        return net_skills.set_location(m.group(1), llm()), True
    if re.search(r"где я\b|где мы\b|(?:моё|мое) местоположение$|какой у меня город|в каком я городе|"
                 r"\bwhere am i\b|\bwhat is my (?:city|location)\b", p):
        return net_skills.where_am_i(), True
    if re.search(r"погод|сколько градусов|температур\w* (?:на улице|за окном)|зонт|будет ли дождь|будет ли снег|"
                 r"\bweather\b|\bumbrella\b|\bforecast\b|\bhow (?:hot|cold|warm) is it\b", p):
        CTX["kind"] = "weather"
        return net_skills.weather(p, llm()), True
    if re.search(r"курс\w*|exchange rate|сколько стоит\s+(?:" + "|".join(c[0] for c in net_skills.CURRENCIES) + r")|"
                 r"(?:" + "|".join(c[0] for c in net_skills.CURRENCIES) + r")\s+(?:rate|to\s+\w+)", p):
        CTX["kind"] = "rate"
        return net_skills.rate(p), True
    if re.search(r"отмени\w* (выключени|перезагруз)|cancel (?:shutdown|restart)", p):
        return power("cancel", ru=ru), False
    for pat, action in [(r"гибернац|\bhibernate\b|\bhibernation\b", "hibernate"),
                        (r"усып|спящ\w* режим|в сон\b|\bsleep\b", "sleep"),
                        (r"перезагру|\brestart (?:the )?(?:pc|computer|system)\b|\breboot\b", "restart"),
                        (r"выключи\w* (компьютер|пк|консоль|ноутбук|систему)|заверши\w* работу|"
                         r"(?:shut\s*down|turn off|power off) (?:the )?(?:pc|computer|console|system)", "shutdown")]:
        if re.search(pat, p):
            if action in ("sleep", "hibernate") and re.search(r"параметр|настройк|settings|повер", p):
                continue
            n = extract_number(p)
            delay = int(n * (3600 if re.search(r"\bчас|\bhour", p) else 1 if re.search(r"секунд|\bsec", p) else 60)) if n else 0
            return power(action, delay, ru=ru), False
    if re.search(r"^(открой|запусти|зайди на|перейди на|open|go to|launch)\b", p) and not re.search(r"настройк|параметр|папк|програм|settings|folder|app", p):
        for pat, url, rname, ename in SITES:
            if re.search(pat, p):
                os.startfile(url or ("https://ru.wikipedia.org" if ru else "https://en.wikipedia.org"))
                disp = rname if ru else ename
                return (f"Открываю {disp}" if ru else f"Opening {disp}"), False
    m = re.match(r"^(?:откр\w*|запуст\w*|включи|вруби|open|launch|start|run)\s+(?:мне\s+|the\s+)?(?:приложение\s+|программу\s+|игру\s+|app\s+|game\s+)?(.+?)(?:\s+на\s+(?:пк|компьютере))?$", p)
    if m and not re.search(r"настройк|параметр|settings", p):
        name = re.sub(r"^(новое|ещё одно|еще одно|new|another)\s+(?:окно|window)\s+", "", m.group(1)).strip()
        if alias(name) or any(re.search(f[0], name) for f in FOLDERS) or find_app(name):
            return open_app(alias(name) or name, p), False
    m = re.match(r"^(сверни|спрячь|убери|разверни|покажи|переключись на|перейди в|верни|minimize|hide|maximize|restore|focus|switch to|show)\s+(?:окно\s+|программу\s+|the\s+)?(.+)$", p)
    if m and not re.search(r"^(вс[её]|окна|рабочий стол|all|windows|desktop)$", m.group(2)):
        target = alias(m.group(2)) or running_process(m.group(2))
        if target:
            return window_app(target, minimize=m.group(1) in ("сверни", "спрячь", "убери", "minimize", "hide")), False
    m = re.match(r"^(?:закр\w*|убей|убить|прибей|заверши\w*|выключи|выруби|close|quit|exit|kill|terminate)\s+"
                 r"(?:все\s+|all\s+)?(?:окна\s+|окно\s+|the\s+)?(?:процесс\s+|программу\s+|приложение\s+|app\s+)?(.+)$", p)
    if m:
        target = alias(m.group(1)) or running_process(m.group(1))
        if target:
            return close_app(target), False
    files_word = r"файл|документ|фото|фотк|картинк|изображен|видео|ролик|pdf|пдф|таблиц|презентац|архив|песн|торрент|\bfile\b|document|photo|picture|video|pdf|spreadsheet|archive"
    if re.search(files_word, p) and not re.search(r"сделай|снять|сними|take|capture", p):
        if re.search(r"телеграм|telegram|\bтг\b|отправ|скинь|пришли|перешли|\bsend\b", p):
            return send_file(p)
        if re.search(r"найди|найти|где|покажи|\bfind\b|\bshow\b|\bwhere\b|\blocate\b", p):
            return show_file(p)
    if re.search(r"телеграм|telegram|\bтг\b", p) and not re.search(r"скрин|снимок|screenshot", p):
        if re.search(r"буфер|clipboard", p):
            return run_tool("clipboard_to_telegram", {}, p)
        text = tg_text(p)
        if text and re.search(r"напиши|отправ|скинь|пошли|сообщ|\bsend\b|\bwrite\b|\bmessage\b", p):
            telegram("--message", text)
            return (f"Отправила в Телеграм: {text}" if ru else f"Sent to Telegram: {text}"), False
        return None
    if re.search(r"скрин|снимок экрана|screenshot|screen shot", p):
        if re.search(r"папк|folder|открой\w* (?:все )?(?:скрин|снимки)|open screenshots", p):
            os.startfile(SHOTS)
            return ("Папка скриншотов" if ru else "Screenshots folder"), False
        if re.search(r"област|част\w* экрана|выдел|фрагмент|кусо?к|region|area|selection|snip", p):
            hide_overlay_for_shot()
            _key(0x5B, 0x10, 0x53)
            time.sleep(0.6)
            return ("Выдели область" if ru else "Select region"), False
        win_only = bool(re.search(r"\bокн|\bwindow\b", p))
        clip = (" и скопирован в буфер" if ru else " and copied to clipboard") if voice_settings.get("screenshot_clipboard") else ""
        if re.search(r"телеграм|telegram|\bтг\b|отправ|скинь|пришли|\bsend\b", p):
            telegram("--file", screenshot(win_only), "--message", "Скриншот" if ru else "Screenshot")
            return ("Скриншот отправлен в Телеграм" if ru else "Screenshot sent to Telegram"), False
        if re.search(r"буфер|скопируй|clipboard|copy", p) and not clip:
            path = screenshot(win_only)
            from PIL import Image
            _image_to_clipboard(Image.open(path))
            return ("Скриншот в буфере" if ru else "Screenshot copied to clipboard"), False
        screenshot(win_only)
        if ru:
            return f"Скриншот {'окна ' if win_only else ''}сохранён{clip}", False
        return f"{'Window s' if win_only else 'S'}creenshot saved{clip}", False
    if re.search(r"опти ?ск[еаэ]й?л|optiscal", p):
        return optiscaler(ru=ru), False
    if re.search(r"(?:полн\w*|наполн\w*|весь|full) ?(?:экран|screen)|полноэкран|fullscreen", p):
        return fullscreen(ru=ru), False
    if re.search(r"дневн\w* (свет|режим)", p):
        on = None if re.search(r"переключ", p) else not re.search(r"\b(вы|от)ключ|убер|без ", p)
        return night_light(on, ru=ru), False
    if re.search(r"автоповорот|поворот\w* экран|ориентаци|auto[- ]?rotat|screen rotation", p):
        _key(0x5B, 0x41)
        return ("Открыла быстрые настройки: плитка «Автоповорот»" if ru
                else "Opened Quick Settings: Auto-rotate tile"), False
    if re.search(r"(настройк|параметр|settings)\w*", p) and re.search(r"открой|покажи|зайди|перейди|open|show|go to", p):
        return open_settings(p), False
    if re.search(r"микрофон|\bmic\b|\bmicrophone\b", p):
        unmute = bool(re.search(r"\bвключ|\bразглуш|\bвключи|\bunmute\b|\bturn on\b|\benable\b", p))
        mute_cmd = bool(re.search(r"\b(вы|от)ключ|\bmute\b|\bturn off\b|\bdisable\b", p))
        return mic(not unmute or mute_cmd, ru=ru), False
    if re.search(r"\bярк|\bярче|\bтемнее|\bbrightness\b|\bbrighter\b|\bdimmer\b|\bdarker\b", p):
        lv = parse_level(p)
        if not lv:
            if ru:
                return _ps_out("'Яркость ' + (Get-CimInstance -Namespace root/wmi -ClassName "
                               "WmiMonitorBrightness).CurrentBrightness + ' процентов'")[1], True
            return _ps_out("'Brightness ' + (Get-CimInstance -Namespace root/wmi -ClassName "
                           "WmiMonitorBrightness).CurrentBrightness + ' percent'")[1], True
        return brightness(**lv, ru=ru), False
    if re.search(r"\bгромк|\bзвук|\bгромче|\bтише|\bпотише|\bvolume\b|\blouder\b|\bquieter\b|\bsound\b|\bmute\b|\bunmute\b", p):
        if re.search(r"\b(вы|от)ключ\w* звук|без звука|\bзаглуш|\bmute\b", p) and "unmute" not in p:
            return volume(mute=True, ru=ru), False
        lv = parse_level(p)
        if re.search(r"\bвключ\w* звук|\bверни звук|\bunmute\b", p) and not lv:
            return volume(mute=False, ru=ru), False
        if not lv:
            val = _audio('[Aud]::Get()')
            return (f"Громкость {val} процентов" if ru else f"Volume {val} percent"), True
        return volume(**lv, ru=ru), False
    if re.search(r"\bпауз|останови (музык|видео|воспроизв)|продолж\w* (музык|воспроизв)|\bвоспроизв|\b(?:pause|resume|play)\b", p):
        if re.search(r"\bpause\b|\bplay\b|\bresume\b", p) and re.search(r"\bgame\b", p):
            pass  # game pause belongs to ClawTweaks
        else:
            media("play_pause", ru=ru)
            if ru:
                return ("Пауза" if re.search(r"пауз|останови", p) else "Воспроизведение"), False
            return ("Paused" if "pause" in p else "Playing"), False
    if re.search(r"следующ\w* (трек|песн|композ)|переключи (трек|песн)|next (?:track|song)", p):
        return media("next", ru=ru), False
    if re.search(r"предыдущ\w* (трек|песн|композ)|prev(?:ious)? (?:track|song)", p):
        return media("prev", ru=ru), False
    if re.search(r"таймер|напомин|напомни|\btimer\b|\bremind\b", p):
        if re.search(r"(отмен|сброс|удали|выключи)\w*\s+(все\s+)?(таймер|напоминан)|"
                     r"(?:cancel|clear|stop|delete)\s+(?:all\s+)?(?:timers?|reminders?)", p):
            return timer("cancel", ru=ru), True
        text = ""
        if re.search(r"напомни|\bremind\b", p):
            m = re.search(r"(?:минут\w*|секунд\w*|час\w*|полчаса|minutes?|mins?|seconds?|secs?|hours?|hrs?|half an hour)\s+(?:to\s+)?(.+)$", p)
            text = m.group(1).strip() if m else ""
            text = re.sub(r"^(?:что|чтобы|о том что|про|to|that)\s+", "", text)
            text = text[:1].upper() + text[1:]
        n = extract_number(p)
        if n is None and re.search(r"полчаса|half an hour", p):
            n, unit = 30, 60
        else:
            unit = 3600 if re.search(r"\bчас|\bhours?\b|\bhrs?\b", p) else 1 if re.search(r"секунд|\bseconds?\b|\bsecs?\b", p) else 60
            n = 1 if n is None and re.search(r"\b(минуту|час|a minute|an hour|minute|hour)\b", p) else n
        if n is None:
            return ("Не поняла, на сколько поставить таймер" if ru else "I didn't catch the timer duration"), True
        return timer("set", int(n * unit), text, ru=ru), True
    if re.search(r"заблокир|lock (?:the )?(?:computer|screen|pc|workstation)", p):
        user32.LockWorkStation()
        return ("Компьютер заблокирован" if ru else "PC locked"), False
    if re.search(r"сверн\w* (все )?окна|покажи рабочий стол|minimi[sz]e (?:all|everything)|show (?:the )?desktop", p):
        return window("minimize_all", ru=ru), False
    if re.search(r"экранн\w* клавиатур|(?:on-?screen|touch|virtual) keyboard", p):
        return window("keyboard", ru=ru), False
    for pat, what in [
        (r"сколько времени|который час|\bвремя\b|what time|the time|current time", "time"),
        (r"какое (сегодня )?число|какая (сегодня )?дата|какой (сегодня )?день|what (?:day|date) is it|today'?s date|the date", "date"),
        (r"заряд|батаре|аккумулятор|\bbattery\b", "battery"),
        (r"мест\w* на диске|свободн\w* мест|диск\w* свобод|disk space|free space", "disk"),
        (r"оперативн|памят\w* свобод|свободн\w* памят|free (?:ram|memory)|ram usage", "memory"),
        (r"загрузк\w* процессор|процессор загруж|cpu usage|cpu load", "cpu"),
        (r"\bip\b|айпи|ай пи", "ip"),
        (r"(?:какая|какой|какую)\s+(?:сеть|wi-?fi|вай ?фай)|к\s+какой\s+сети|подключ\w*\s+(?:ли\s+)?к\s+(?:сети|интернету)|what (?:wifi|network)|network name", "network"),
        (r"сколько (уже )?работает|аптайм|\buptime\b", "uptime"),
    ]:
        if re.search(pat, p):
            if info_only(p, what):
                return system_info(what, ru=ru), True
            if what == "time":
                m = re.search(r"\b(?:в|во|in)\s+([а-яёa-z-]+(?:\s+[а-яёa-z-]+)?)\s*$", p)
                if m and not bare():
                    try:
                        return net_skills.place_time(m.group(1), llm()), True
                    except Exception as e:
                        log(f"place time failed: {e!r}")
            break
    r = eval_math(p)
    if r is not None:
        return r, True
    return internet_question(p)


# words that may stand around a system question without changing it
INFO_FILLER = r"а|ну|и|скажи|подскажи|скажите|подскажите|пожалуйста|сейчас|сегодня|у|меня|мне|мой|моя|моё|мое|на|в|" \
              r"этом|компьютере|ноутбуке|пк|здесь|тут|узнай|покажи|проверь|ещё|еще|там|же|вот|какой|какая|какое|" \
              r"сколько|уже|осталось|точно|точное|примерно|" \
              r"what|what's|is|it|it's|the|my|me|tell|check|show|please|right|now|left|free|much|on|this|pc|computer|system|today"
INFO_OWN = {
    "time": r"времени|время|который|час|time|clock",
    "date": r"число|дата|день|недели|числа|date|day",
    "battery": r"заряд\w*|батаре\w*|аккумулятор\w*|процент\w*|уровень|battery|charge|level|percent",
    "disk": r"мест\w*|диск\w*|свобод\w*|гигабайт\w*|занят\w*|disk|drive|space|storage",
    "memory": r"оперативн\w*|памят\w*|свобод\w*|занят\w*|гигабайт\w*|memory|ram|usage|used",
    "cpu": r"загрузк\w*|процессор\w*|загруж\w*|нагрузк\w*|cpu|load|usage|processor",
    "ip": r"ip|айпи|ай|пи|адрес\w*|address",
    "network": r"сеть|сети|wi-?fi|wifi|вай|фай|вайфай|подключ\w*|интернет\w*|к|ли|network|name|connected",
    "uptime": r"работает|аптайм|компьютер|система|времени|uptime|running",
}


def info_only(p, what):
    """True when the phrase is just the system question."""
    words = re.findall(r"[a-zа-яё0-9'-]{2,}", p)
    return all(re.fullmatch(f"(?:{INFO_OWN[what]}|{INFO_FILLER})", w) for w in words)


def internet_question(p):
    """'что такое X' / 'what is X' -> Wikipedia; other factual questions -> DuckDuckGo + Gemma."""
    if CTX.get("chat_probe"):
        return None
    ru = _ru(p)
    p = re.sub(r",?\s*(?:найди|поищи|посмотри|глянь|загугли)\w*\s*(?:(?:в|по)\s+(?:интернете|сети|гуглу?|гугле))?\s*$|"
               r",?\s*(?:search\s+(?:online|the web)|google\s+it|look\s+it\s+up)\s*$",
               "", p).strip(" ,")
    m = (re.match(r"^(?:а\s+)?(?:что такое|кто такой|кто такая|кто такие|что значит|что означает|"
                  r"расскажи (?:мне )?(?:про|о|об))\s+(.+)$", p)
         or re.match(r"^(?:what is|what's|who is|who's|tell me about|define)\s+(?:a |an |the )?(.+)$", p))
    if m and re.search(r"^(?:who is|who's)\s+(?:the\s+)?(?:current\s+|present\s+)?(?:president|prime minister|chancellor|king|queen|mayor|governor|ceo|leader)\b", p):
        m = None
    if not m:
        m = (re.match(r"^(?:найди|поищи|загугли|погугли|узнай)\w*\s+(?:в\s+интернете\s+)?(?:(?:информацию|инфу|что-нибудь)\s+)?"
                      r"(?:(?:о|об|про)\s+)?(.+)$", p)
             or re.match(r"^(?:search(?:\s+for)?|look\s+up|google|find(?:\s+out)?)\s+(?:about\s+|on\s+the\s+web\s+)?(.+)$", p))
    if bare() and (m or re.match(r"^(?:узнай|спроси|поищи ответ|найди ответ)\w*\s", p)):
        return _need_net(ru), False
    try:
        if m:
            CTX.update(kind="wiki", query=m.group(1))
            text = net_skills.wikipedia(m.group(1)) or net_skills.web_answer(p, llm_voice())
            return (text, True) if text else None
        m = re.match(r"^(?:узнай|спроси|поищи ответ|найди ответ)\w*\s+(?:в интернете\s+)?(.+)$", p)
        if m or (re.match(r"^(?:а\s+)?(?:кто|что|где|когда|сколько|какой|какая|какое|какие|почему|зачем|как|чем|"
                           r"откуда|куда|чей|чья|who|what|where|when|how many|how much|how old|how tall|how far|how long|why|which)\b", p)
                 and not re.search(r"\b(тебя|ты|твой|твоё|тебе|себя|вас|you|your|yourself)\b", p)):
            CTX["kind"] = "web"
            text = net_skills.web_answer(m.group(1) if m else p, llm_voice())
            return (text, True) if text else None
    except Exception as e:
        log(f"internet answer failed, Gemma answers offline: {e!r}")
    return None


def rescan_apps():
    """'обнови список приложений': rebuild the Start-menu + Desktop\\games list."""
    ru = _ru()
    global _start_apps
    old = {n for n, _ in (_start_apps or [])}
    _start_apps = None
    new = start_apps()
    added = sorted({n for n, _ in new} - old) if old else []
    if ru:
        msg = f"Нашла {len(new)} {net_skills.plural(len(new), 'программу', 'программы', 'программ')}"
        if added:
            msg += ". Новые: " + ", ".join(added[:5]) + (" и другие" if len(added) > 5 else "")
        elif old:
            msg += ", новых нет"
        return msg
    msg = f"Found {len(new)} apps"
    if added:
        msg += ". New: " + ", ".join(added[:5]) + (" and more" if len(added) > 5 else "")
    elif old:
        msg += ", no new apps"
    return msg


GEMMA_STATE = os.path.join(HERE, "gemma_state.txt")  # "off": unloaded on purpose (tray / "выгрузи Гемму")


def provider():
    cfg = voice_settings.get("llm") or {}
    prov = cfg.get("provider", "npu")
    if voice_settings.get("offline") and prov in ("cloud", "server"):
        return "none"  # offline mode: nothing leaves the PC (an own server counts as network too; Settings greys both)
    return prov if prov in ("none", "npu", "server", "cloud") else "npu"


def llm_endpoint():
    url = ((voice_settings.get("llm") or {}).get("url") or "http://127.0.0.1:8081").rstrip("/")
    # a bare host (Ollama, LM Studio, our server) gets /v1; a URL with its own path is used as given
    # (Gemini: https://generativelanguage.googleapis.com/v1beta/openai)
    return url + "/v1" if urllib.parse.urlparse(url).path in ("", "/") else url


def llm_request(body):
    """POST /chat/completions to the configured model. Our npu_server understands "prefix"/"stop"/plain-text
    "stream"; other servers get a plain OpenAI request (+ model name, + API key)."""
    prov, cfg = provider(), voice_settings.get("llm") or {}
    if prov != "npu":
        # without our forced '{"tool": "' prefix a cloud model may open with a ```json line: the "\n" stop
        # would cut the whole answer, so it goes too
        body = {k: v for k, v in body.items() if k not in ("prefix", "repetition_penalty", "stop")}
        if not body.get("stream"):
            body.pop("stream", None)
        if "generativelanguage.googleapis.com" in llm_endpoint():
            body["reasoning_effort"] = "minimal"  # Gemini 3 thinks by default: 3.8 s -> 1.2 s for a short reply
        if cfg.get("model"):
            body["model"] = cfg["model"]
    headers = {"Content-Type": "application/json"}
    key = voice_settings.secret("llm_api_key") if prov in ("server", "cloud") else ""
    if key:
        headers["Authorization"] = "Bearer " + key
    return urllib.request.Request(llm_endpoint() + "/chat/completions", json.dumps(body).encode("utf-8"), headers)


NO_COMMAND = "Не знаю такой команды. Модель отключена"
NEED_NET = "Нужен интернет. Включён офлайн-режим"


def _no_command(ru=None):
    ru = _ru() if ru is None else ru
    return NO_COMMAND if ru else "Unknown command. Model is disabled"


def _need_net(ru=None):
    ru = _ru() if ru is None else ru
    return NEED_NET if ru else "Internet is needed. Offline mode is active"


def bare():
    """"Полностью офлайн" with no model = commands only, chosen on purpose: no offers to load a model, no advice,
    no network tries and no voice at all (aloud(); the user: commands should just act). Unknown phrases get
    NO_COMMAND, internet ones NEED_NET, every answer is a card only."""
    return bool(voice_settings.get("offline")) and not gemma_on()


def gemma_on():
    """A language model can be used now: provider set, and the built-in NPU one not unloaded on purpose."""
    prov = provider()
    if prov == "none":
        return False
    if prov != "npu":
        return True
    if not voice_settings.gemma_dir():
        return False  # not downloaded (Settings -> Model)
    try:
        return open(GEMMA_STATE).read().strip() == "on"
    except OSError:
        return False  # unloaded by default: ~3.7 GB of RAM for little gain; "загрузи Гемму" loads it


def llm():
    """Gemma for net_skills (city names, web summaries) or None while unloaded: they fall back to Python."""
    return ask_text if gemma_on() else None


def _speak_first(sentence):
    """Web answers: say the first real sentence while Gemma writes the rest."""
    if EARLY.get("text") is not None or len(sentence) < 8:
        return
    if (re.match(r"(?i)сегодня\s+\d+\s+\w+\s+\d{4}|Today is [A-Za-z]+ \d+, \d{4}", sentence)
            or re.search(r"(?i)не нашла|could not find the answer|\d{9,}|(.)\1{9,}", sentence)):
        return
    s = re.sub(r"^(Нашла?|Нашёл|Нашел),?\s+(что\s+)?", "", sentence).strip()
    if re.search(r"[а-яё]", s, re.I):
        s = gendered(s[:1].upper() + s[1:])
    else:
        s = s[:1].upper() + s[1:]
    EARLY["text"] = s
    speak_now(s)


def speak_now(text):
    """Start the voice at once without touching EARLY (used for the early first sentence)."""
    if not aloud() or stale():
        return
    SPOKEN.update(text=text.lower(), t=time.time())
    _speak_pending.set()

    def run():
        try:
            if own_playback(text):
                _say_one_speaker(text)
            else:
                _ps_out(f"Say {_q(to_voice(text))}; [Aud]::Full($PID)")  # the voice at full in the mixer: see speak()
                threading.Timer(0.5, lambda: _ps_out("[Aud]::Full($PID)")).start()
        finally:
            _speak_pending.clear()
    threading.Thread(target=run, daemon=True).start()
    if on_speaking:  # "стоп" is heard from the first sentence on, not only after the whole answer (_finish)
        on_speaking(True)


def llm_voice():
    """llm() for spoken web answers: streamed, the first sentence starts the voice early."""
    return (lambda prompt: ask_text(prompt, on_sentence=_speak_first)) if gemma_on() else None


def gemma_load(on, ru=None):
    """'загрузи / выгрузи Гемму': the state file is the switch, ensure_server() never starts Gemma while off."""
    ru = _ru() if ru is None else ru
    if on and not voice_settings.gemma_dir():
        return ("Gemma не скачана. Её можно скачать в настройках, вкладка «Помощник», вариант «Локально»" if ru
                else "Gemma is not downloaded. Download it in Settings > Assistant > Local")
    with open(GEMMA_STATE, "w") as f:
        f.write("on" if on else "off")
    if on:
        threading.Thread(target=ensure_server, daemon=True).start()
        return "Загружаю Gemma, это секунд десять" if ru else "Loading Gemma, about ten seconds"
    _ps_out("Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' or Name='python.exe'\" | "
            "? { $_.CommandLine -match 'npu_server' } | % { Stop-Process -Id $_.ProcessId -Force }", timeout=15)
    return ("Gemma выгружена, память свободна. Простые команды работают" if ru
            else "Gemma unloaded, RAM freed. Built-in commands stay active")


def ask_text(prompt, on_sentence=None):
    """Plain-text Gemma call (no tool JSON): spoken answers built from search results, city names."""
    ru = _ru(prompt)
    sys_msg = ("Ты голосовой помощник. Отвечай по-русски, кратко, без markdown. " + gender_note()
               if ru else "You are a voice assistant. Reply briefly in English, plain text without markdown.")
    return ask_messages([{"role": "system", "content": sys_msg}, {"role": "user", "content": prompt}], on_sentence)


def _stream_pieces(r):
    """Text as the model writes it: our npu_server sends plain text, other servers (Gemini, OpenAI-compatible)
    server-sent events ("data: {...choices[0].delta.content...}")."""
    if provider() == "npu":
        import codecs
        dec = codecs.getincrementaldecoder("utf-8")("ignore")  # a character split between chunks waits for the rest
        while chunk := r.read1(256):
            text = dec.decode(chunk)
            if text:
                yield text
        return
    for line in r:
        line = line.decode("utf-8", "ignore").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        try:
            delta = json.loads(data)["choices"][0].get("delta") or {}
        except (ValueError, KeyError, IndexError):
            continue
        if delta.get("content"):
            yield delta["content"]


def ask_messages(messages, on_sentence=None, max_tokens=150, temperature=0, repetition_penalty=None):
    if not ensure_server():
        raise RuntimeError("сервер Gemma не запустился")
    body = {"messages": messages, "max_tokens": max_tokens, "temperature": temperature,
            "stream": on_sentence is not None}
    if repetition_penalty:
        body["repetition_penalty"] = repetition_penalty
    with urllib.request.urlopen(llm_request(body), timeout=120) as r:
        if on_sentence is None:
            text = json.load(r)["choices"][0]["message"]["content"].strip()
        else:
            t, done = "", 0
            for piece in _stream_pieces(r):
                t += piece
                for m in re.finditer(r"[^.!?]*[.!?](?=\s)", t[done:]):
                    on_sentence(m.group(0).strip())
                    done += m.end()
            text = t.strip()
    log(f"model text: {text!r}")
    return re.sub(r"[*_#`]", "", text)


# ====================================================================== Gemma

SYSTEM = """Ты {name}, голосовой помощник на компьютере с Windows. Отвечай только по-русски.
О себе ничего не выдумывай: у тебя нет возраста, биографии и другого имени.
Ответ всегда ОДИН JSON-объект без текста вокруг: {"tool": "<имя>", "args": {...}, "say": "<короткая фраза>"}

Инструменты:
- open_app {"name": str, "new_window": bool}  открыть программу или папку (название как услышал)
- close_app {"name": str}  закрыть программу
- open_url {"url": str}  открыть сайт (полный адрес https://...)
- web_search {"query": str}  найти в интернете
- telegram_message {"text": str}  отправить текст в Telegram (text это само сообщение)
- clipboard_to_telegram {}  отправить в Telegram текст из буфера обмена
- media {"action": "play_pause"|"next"|"prev"}  музыка
- window {"action": "minimize_all"|"maximize"|"close"}  окна
- power {"action": "sleep"|"hibernate"|"shutdown"|"restart"|"cancel", "delay": секунды}  питание компьютера
- run_command {"command": str}  команда PowerShell, только если ничего выше не подходит
{extra_tools}- answer {}  ответить на вопрос или поговорить: ответ в "say", 1-3 предложения

Правила: если просят действие, которого нет в списке и нельзя сделать через run_command, выбери answer
и честно скажи, что не умеешь. Если фраза обрывочная или непонятная, выбери answer и переспроси,
предположив смысл по контексту. В answer НИКОГДА не пиши, что что-то включено, открыто или сделано.

Примеры:
"открой клауди" -> {"tool": "open_app", "args": {"name": "клауди"}, "say": "Открываю."}
"открой новое окно хрома" -> {"tool": "open_app", "args": {"name": "chrome", "new_window": true}, "say": "Новое окно."}
"закрой диспетчер задач" -> {"tool": "close_app", "args": {"name": "диспетчер задач"}, "say": "Закрываю."}
"открой ютуб" -> {"tool": "open_url", "args": {"url": "https://www.youtube.com"}, "say": "Открываю Ютуб."}
"кто такой бэтмен, найди в интернете" -> {"tool": "web_search", "args": {"query": "кто такой Бэтмен"}, "say": "Ищу."}
"напиши в телеграм купить молоко" -> {"tool": "telegram_message", "args": {"text": "Купить молоко"}, "say": "Отправила."}
"выключи компьютер через минуту" -> {"tool": "power", "args": {"action": "shutdown", "delay": 60}, "say": "Выключаю."}
"какие процессы едят больше всего памяти" -> {"tool": "run_command", "args": {"command": "Get-Process | Sort WS -Desc | Select -First 3 | % {'{0} {1:N0} МБ' -f $_.Name,($_.WS/1MB)}"}, "say": ""}
"что такое собака" -> {"tool": "answer", "args": {}, "say": "Собака это домашнее животное, потомок волка."}
"включи гирлянду на ёлке" -> {"tool": "answer", "args": {}, "say": "Это я пока не умею."}"""

SYSTEM_EN = """You are {name}, a Windows desktop voice assistant. Always reply in English.
Never invent a bio, age, or different name.
Always respond with ONE JSON object and no extra text: {"tool": "<name>", "args": {...}, "say": "<short reply>"}

Tools:
- open_app {"name": str, "new_window": bool}  open an app or folder (name as heard)
- close_app {"name": str}  close an application
- open_url {"url": str}  open a website (full https:// URL)
- web_search {"query": str}  search online
- telegram_message {"text": str}  send text to Telegram
- clipboard_to_telegram {}  send clipboard text to Telegram
- media {"action": "play_pause"|"next"|"prev"}  media control
- window {"action": "minimize_all"|"maximize"|"close"}  window control
- power {"action": "sleep"|"hibernate"|"shutdown"|"restart"|"cancel", "delay": seconds}  PC power
- run_command {"command": str}  PowerShell command only if nothing above fits
{extra_tools}- answer {}  answer a question or chat: put 1-3 short sentences in "say"

Rules: if asked for an impossible action, choose answer and say you cannot do it.
If unclear or cut off, choose answer and ask back. NEVER claim in answer that an action was performed.

Examples:
"open chrome" -> {"tool": "open_app", "args": {"name": "chrome"}, "say": "Opening."}
"open a new chrome window" -> {"tool": "open_app", "args": {"name": "chrome", "new_window": true}, "say": "New window."}
"close task manager" -> {"tool": "close_app", "args": {"name": "task manager"}, "say": "Closing."}
"open youtube" -> {"tool": "open_url", "args": {"url": "https://www.youtube.com"}, "say": "Opening YouTube."}
"search who is batman" -> {"tool": "web_search", "args": {"query": "who is Batman"}, "say": "Searching."}
"send buy milk to telegram" -> {"tool": "telegram_message", "args": {"text": "Buy milk"}, "say": "Sent."}
"shut down the pc in a minute" -> {"tool": "power", "args": {"action": "shutdown", "delay": 60}, "say": "Shutting down."}
"what is a dog" -> {"tool": "answer", "args": {}, "say": "A dog is a domesticated mammal descended from wolves."}
"turn on the christmas tree lights" -> {"tool": "answer", "args": {}, "say": "I cannot do that yet."}"""


def system_prompt(ru=True):
    """SYSTEM with the assistant's name, plugin tools and the user's own commands."""
    extra = "".join(f"- {name} {args}  {desc}\n" for name, (args, desc, _, _) in plugins.REG["tools"].items())
    says = [c["say"][0] for c in usercmd.items() if c.get("say")][:30]
    if says:
        extra += (('- user_command {"say": str}  команда пользователя, "say" одна из: ' if ru
                   else '- user_command {"say": str}  user command, "say" one of: ')
                  + "; ".join(says) + "\n")
    name = voice_settings.get("assistant_name") or ("Сэйсо" if ru else "SaySo")
    tmpl = SYSTEM if ru else SYSTEM_EN
    out = tmpl.replace("{name}", name).replace("{extra_tools}", extra)
    return (out + "\n" + gender_note()) if ru else out


CLAIMS = re.compile(r"(включен|выключен|отключен|открыт|закрыт|отправлен|установлен|сделан|готово|"
                    r"enabled|disabled|turned on|turned off|opened|closed|sent|completed|done)", re.I)


def ensure_server():
    """Start the Gemma NPU server if it is down. Returns True when ready."""
    if not gemma_on():
        return False
    if provider() != "npu":
        return True
    try:
        urllib.request.urlopen(llm_endpoint() + "/models", timeout=3)
        return True
    except Exception:
        pass
    report("Gemma загружается, это секунд десять" if _ru() else "Loading Gemma, about ten seconds", ok=True)
    subprocess.Popen([PYW, os.path.join(HERE, "npu_server.py")], cwd=HERE)
    for _ in range(80):
        time.sleep(2)
        try:
            urllib.request.urlopen(llm_endpoint() + "/models", timeout=3)
            return True
        except Exception:
            pass
    return False


def ask_gemma(text):
    ru = _reply_ru(text)
    if not ensure_server():
        raise RuntimeError("сервер Gemma не запустился" if ru else "Gemma server did not start")
    L = last()
    hist = dialog_messages()
    ctx = [(f"Вопрос: {hist[i]['content'][:200]}\nТвой ответ: {hist[i + 1]['content'][:400]}" if ru
            else f"Question: {hist[i]['content'][:200]}\nYour answer: {hist[i + 1]['content'][:400]}")
           for i in range(0, len(hist) - 1, 2)]
    if L and all(m["content"] != L["q"] for m in hist):
        ctx.append((f"Последняя команда: «{L['q'][:120]}», ответ: «{L['a'][:200]}»" if ru
                    else f"Last command: '{L['q'][:120]}', reply: '{L['a'][:200]}'"))
    if ctx:
        hdr = "(Контекст разговора, от старого к новому:\n" if ru else "(Conversation context, oldest to newest:\n"
        text = hdr + "\n".join(ctx) + ")\n" + text
    body = {"messages": [{"role": "system", "content": system_prompt(ru=ru)}, {"role": "user", "content": text}],
            "max_tokens": 300, "temperature": 0, "prefix": '{"tool": "', "stop": ["\n"], "stream": True}
    # streamed: an answer's first sentence is spoken while the model still writes the rest (a 3-sentence answer
    # took ~15 s before the voice started)
    reply, said = "", 0
    with urllib.request.urlopen(llm_request(body), timeout=120) as r:
        for piece in _stream_pieces(r):
            reply += piece
            if said or not re.search(r'"tool"\s*:\s*"answer"', reply):
                continue
            m = re.search(r'"say"\s*:\s*"((?:[^"\\]|\\.)*)', reply)
            if m:
                say = m.group(1).replace('\\"', '"').replace("\\n", " ")
                first = re.match(r"[^.!?]*[.!?](?=\s)", say)
                if first:
                    said = 1
                    _speak_first(first.group(0).strip())
    log(f"model: {reply!r}")
    m = re.search(r"\{.*\}", reply, re.S)
    if m:
        try:
            plan = json.loads(m.group(0))
            if isinstance(plan, dict):
                return plan
        except ValueError:
            pass
    t = re.search(r'"tool"\s*:\s*"(\w+)"', reply)
    if t:
        return {"tool": t.group(1), "args": {}, "say": ""}
    clean = re.sub(r"[{}\[\]\"`]", "", reply).strip()
    return {"tool": "answer", "args": {}, "say": clean[:200]}


# ---------------------------------------------------------------- conversation mode
# "давай поговорим" turns it on: phrases go to the model as a chat with memory (free text, no tool JSON);
# commands said as commands ("сделай громче", "открой ...") still run. One-off: "скажи мне ...",
# "как думаешь ...". Off: "хватит болтать" / "закончим разговор", or CHAT_IDLE seconds of silence.
CHAT = {"on": False, "t": 0.0, "history": []}
# The dialog memory, shared by questions and the conversation mode: the last exchanges (question, spoken answer;
# commands stay out). The cloud keeps 10, Gemma on the NPU 2 (its prompt is ~2000 tokens). Forgotten after
# DIALOG_IDLE of silence, on "пока" or "новая тема / забудь, о чём говорили".
DIALOG_IDLE = 600
FORGET = re.compile(r"(?:новая тема|давай о другом|давай сменим тему|сменим тему|забудь\s+(?:о чём|о чем|что|про что)?\s*"
                    r"(?:мы\s+)?(?:говорили|обсуждали)|забудь контекст|забудь разговор|начн[её]м сначала|"
                    r"new topic|change (?:the )?topic|forget (?:what we were talking about|context|conversation)|start over)")


def dialog_messages():
    if time.time() - CHAT.get("seen", 0) > DIALOG_IDLE:
        CHAT["history"] = []
    n = 2 if provider() == "npu" else 10
    return CHAT["history"][-2 * n:]


def dialog_add(q, a):
    CHAT["history"] = (dialog_messages() + [{"role": "user", "content": q}, {"role": "assistant", "content": a}])[-20:]
    CHAT["seen"] = time.time()
CHAT_IDLE = 180
CHAT_TURNS = 8  # messages kept (the NPU prompt is 2048 tokens)
CHAT_FOLLOW_SEC = 12
CHAT_SYSTEM = ("Ты {name}, голосовой помощник. Сейчас просто разговариваешь с пользователем на «ты». "
               "Отвечай по-русски, по существу, 2-5 предложений, без markdown и без приветствий. "
               "Не выдумывай погоду, курсы и новости. Если фраза непонятная, переспроси, что имелось в виду.")
CHAT_SYSTEM_EN = ("You are {name}, a friendly voice assistant having a conversation. "
                  "Reply concisely in English, 2-5 plain sentences without markdown or greetings. "
                  "Do not invent weather, prices, or news. If unclear, ask what the user meant.")
CHAT_ON = re.compile(r"(?:давай\s+|хочу\s+|можно\s+)?(?:поговорим|поболтаем|пообщаемся|побеседуем|поговорить|"
                     r"поболтать|пообщаться)(?:\s+с\s+тобой)?(?:\s+немного)?|поговори\s+со\s+мной|"
                     r"(?:включи|начни|давай)\s+(?:режим\s+)?(?:разговор\w*|болтовн\w*|беседу)|режим\s+разговора|"
                     r"(?:let'?s\s+)?(?:chat|talk)(?:\s+with\s+me)?|start\s+chatting|chat\s+mode")
CHAT_OFF = re.compile(r"(?:хватит|закончи\w*|заверши\w*|выйди\s+из|выключи|останови|прекрати)\s+"
                      r"(?:режим\w*\s+)?(?:разговор\w*|болта\w*|болтовн\w*|беседу|общени\w*)|конец\s+разговора|"
                      r"давай\s+закончим|(?:stop|end|exit|quit)\s+(?:the\s+)?(?:chat|conversation|talking)|stop\s+talking")
CHAT_ONCE = re.compile(r"^(?:скажи\s+мне|как\s+(?:ты\s+)?думаешь|что\s+ты\s+думаешь|давай\s+обсудим|"
                       r"поговори\s+со\s+мной\s+(?:о|об|про)|посоветуй|мне\s+нужен\s+совет|"
                       r"tell\s+me|what\s+do\s+you\s+think|let'?s\s+discuss|give\s+me\s+advice|i\s+need\s+advice)\b")
COMMAND_VERB = re.compile(r"^(?:включи|выключи|отключи|открой|закрой|запусти|сделай|поставь|отправь|сверни|"
                          r"разверни|убери|прибавь|убавь|заблокируй|перезагрузи|напиши|найди|скинь|"
                          r"громче|тише|ярче|темнее|скриншот|"
                          r"turn\s+on|turn\s+off|enable|disable|open|close|launch|start|set|send|minimize|"
                          r"maximize|mute|unmute|lock|restart|write|find|louder|quieter|brighter|darker|screenshot)\w*")


CONTINUE_SEC = 120
NUMS_ONLY = re.compile(r"(?:(?:а|и|ну|тогда|лучше|давай|теперь|может|на|сделай|поставь|and|then|make it|set it|to)\s+)*(\d+(?:[\s,.-]+\d+)*)")


def continue_last(p):
    """Only numbers right after a command with numbers."""
    m = NUMS_ONLY.fullmatch(p)
    L = last()
    if not m or not L or time.time() - L["t"] > CONTINUE_SEC or not re.search(r"\d", L["q"]):
        return None
    nums = " ".join(re.findall(r"\d+", m.group(1)))
    q = re.sub(r"\d+(?:[\s,.-]+\d+)*", nums, L["q"], count=1)
    r = command_route(q.lower().strip(" .!?,"), q)
    if r:
        log(f"continued «{L['q']}» as «{q}»")
        CTX["continued"] = q
    return r


def chat_followup():
    """dictate.py: listen longer after an answer while talking."""
    return CHAT_FOLLOW_SEC if CHAT["on"] else 0


def chat_reply(text):
    """One turn of free conversation with the model (history kept in CHAT)."""
    ru = _reply_ru(text)
    if bare():
        return _no_command(ru), False
    if not gemma_on():
        PENDING["load"] = time.time() + 20
        return ("Для разговора нужна Gemma. Загрузить её?" if ru
                else "Gemma is required for chat. Load it now?"), True
    name = voice_settings.get("assistant_name") or ("Сэйсо" if ru else "SaySo")
    sys_content = (CHAT_SYSTEM.replace("{name}", name) + " " + gender_note()) if ru else CHAT_SYSTEM_EN.replace("{name}", name)
    msgs = [{"role": "system", "content": sys_content}]
    L = last()
    hist = dialog_messages()
    if L and all(m["content"] != L["q"] for m in hist):
        msgs[0]["content"] += (f"\nПоследняя команда пользователя была «{L['q'][:120]}», помощник ответил "
                               f"«{L['a'][:200]}». Обрывочная фраза скорее всего продолжает её." if ru else
                               f"\nUser's last command was '{L['q'][:120]}' and the reply was '{L['a'][:200]}'. "
                               "A short fragment likely continues it.")
    msgs += hist + [{"role": "user", "content": text}]

    def first(sentence):
        sentence = re.sub(r"\s+", " ", re.sub(r"[*_#`]", "", sentence)).strip()
        if EARLY.get("text") is None and len(sentence) >= 4:
            if ru and re.search(r"[а-яё]", sentence, re.I):
                sentence = gendered(sentence)
            EARLY["text"] = sentence
            speak_now(sentence)
    reply = ask_messages(msgs, on_sentence=first, max_tokens=400, temperature=0, repetition_penalty=1.2)
    reply = re.sub(r"\s+", " ", reply).strip()
    if EARLY.get("text") and not reply.startswith(EARLY["text"]):
        EARLY.pop("text")
    CHAT["t"] = time.time()
    return reply or ("Не расслышала, повтори, пожалуйста" if ru else "I didn't catch that, please repeat"), True


def chat_route(text, p):
    """Conversation mode switches and turns."""
    ru = _reply_ru(text)
    if bare():
        CHAT.update(on=False, history=[])
        return None
    if CHAT["on"] and time.time() - CHAT["t"] > CHAT_IDLE:
        CHAT["on"] = False
    if CHAT_OFF.search(p):
        was = CHAT["on"]
        CHAT.update(on=False, history=[])
        CTX["end"] = True
        if ru:
            return ("Хорошо, поговорим потом" if was else "Мы и не разговаривали"), True
        return ("Okay, talk later" if was else "We were not chatting"), True
    cleaned = re.sub(r"^(?:ну|а|слушай|эй|hey|well|so)\s+", "", p)
    m = CHAT_ON.match(cleaned)
    if m:
        CHAT.update(on=True, t=time.time())
        topic = re.sub(r"^\W+", "", cleaned[m.end():])
        if topic or not gemma_on():
            return chat_reply(text)
        return ("Давай. О чём поговорим?" if ru else "Sure, what would you like to talk about?"), True
    if CHAT["on"]:
        if COMMAND_VERB.match(p):
            return None
        CTX["chat_probe"] = True
        try:
            cmd = chain_route(text, p) or command_route(p, text)
        finally:
            CTX.pop("chat_probe", None)
        if cmd:
            return cmd
        return chat_reply(text)
    if CHAT_ONCE.match(p):
        return chat_reply(text)
    return None


def russian(say, allow_en=False):
    if not say:
        return ""
    if not allow_en and re.search(r"[A-Za-z]{3,}", say) and not re.search(r"[А-Яа-яЁё]{3,}", say):
        return ""
    s = re.split(r"(?<=[.!?])\s+", say.strip())
    return " ".join(s[:3])  # the tool prompt asks for 1-3 sentences


def run_tool(tool, args, phrase):
    """Execute Gemma's choice. Returns (result_text, vocal)."""
    ru = _reply_ru(phrase)
    if tool == "open_app":
        return open_app(str(args.get("name", "")), phrase, bool(args.get("new_window"))), False
    if tool == "close_app":
        return close_app(str(args.get("name", ""))), False
    if tool == "open_url":
        url = re.sub(r"[^\w\-.:/?=&%~+]", "", str(args.get("url", "")))
        if not url:
            raise ValueError("нет адреса" if ru else "missing URL")
        os.startfile(url if "://" in url else "https://" + url)
        return ("Открываю сайт" if ru else "Opening website"), False
    if tool == "web_search":
        q = str(args.get("query") or phrase)
        CTX.update(kind="web", query=q)
        text = net_skills.wikipedia(q) or net_skills.web_answer(q, llm_voice())
        return (text or ("Не нашла ответа" if ru else "Could not find an answer")), True
    if tool in plugins.REG["tools"]:
        return plugins.REG["tools"][tool][2](args, phrase)
    if tool == "user_command":
        hit = usercmd.match(str(args.get("say", "")))
        if hit:
            return usercmd.run(sys.modules[__name__], *hit)
    if tool == "telegram_message":
        text = str(args.get("text") or "").strip() or tg_text(phrase)
        if not text:
            return ("Не поняла, что отправить" if ru else "What should I send?"), True
        telegram("--message", text)
        return ("Отправила в Телеграм" if ru else "Sent to Telegram"), False
    if tool == "clipboard_to_telegram":
        import pyperclip
        text = pyperclip.paste().strip()
        if not text:
            return ("Буфер обмена пуст" if ru else "Clipboard is empty"), True
        telegram("--message", text)
        return ("Буфер обмена отправлен в Телеграм" if ru else "Clipboard sent to Telegram"), False
    if tool == "media":
        return media(str(args.get("action", "play_pause")), ru=ru), False
    if tool == "window":
        return window(str(args.get("action", "minimize_all")), ru=ru), False
    if tool == "power":
        return power(str(args.get("action", "")), int(args.get("delay") or 0), ru=ru), False
    if tool == "run_command":
        return run_command(str(args.get("command", ""))), True
    return None, True


# ---------------------------------------------------------------- typing into the focused field

TYPED = {"hwnd": 0, "t": 0.0, "buf": "", "last": "", "case": ""}  # window that last got voice text (here or
#   via M1 in dictate.py), the text typed there by voice (to delete words or sentences exactly), the last
#   piece, and a pending "с большой / с маленькой буквы" for the next piece
PENDING = {}                    # "type": deadline after a bare "напиши" (the next utterance is the text)
TYPED_TTL = 300                # "отправь" presses Enter only in that window and only this long after


def note_typed(text=""):
    hwnd = user32.GetForegroundWindow()
    if hwnd != TYPED["hwnd"] or time.time() - TYPED["t"] > TYPED_TTL:
        TYPED["buf"] = ""
    TYPED.update(hwnd=hwnd, t=time.time(), buf=TYPED["buf"] + text, last=text)


def shape_dictation(text):
    """A dictated piece after "с большой / с маленькой буквы"."""
    case, TYPED["case"] = TYPED["case"], ""
    if case == "upper":
        return text[:1].upper() + text[1:]
    if case == "lower" and not re.match(r"[A-ZА-ЯЁ]{2}", text):  # not an abbreviation
        return text[:1].lower() + text[1:]
    return text


def _backspace(n):
    for _ in range(n):
        _key(0x08)


def _erase(chars, keep):
    """Delete the last `chars` characters typed by voice; the buffer becomes `keep`."""
    _backspace(chars)
    TYPED.update(buf=keep, last="", t=time.time())


EDIT_COUNTS = {"одно": 1, "один": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7,
               "восемь": 8, "девять": 9, "десять": 10,
               "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
PUNCT = {
    "точка": ".", "запятая": ",", "вопрос": "?", "вопросы": "?", "вопросительный знак": "?", "знак вопроса": "?",
    "восклицательный знак": "!", "восклицание": "!", "двоеточие": ":", "точка с запятой": ";",
    "многоточие": "...", "открой скобку": "(", "закрой скобку": ")", "кавычки": "\"",
    "period": ".", "full stop": ".", "comma": ",", "question mark": "?",
    "exclamation mark": "!", "exclamation point": "!", "colon": ":", "semicolon": ";",
    "ellipsis": "...", "open parenthesis": "(", "open paren": "(", "close parenthesis": ")", "close paren": ")",
    "quotes": "\"", "quote": "\"",
}


def edit_route(text, dictation=True):
    """Editing by voice when the whole utterance is an editing command."""
    p = re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text.lower().replace("ё", "е"))).strip()
    ru = _reply_ru(text)
    same = _same_window()
    if not p or (not dictation and not same):
        return None
    if voice_settings.get("language") == "ru" and p in ("space", "copy", "cut", "paste", "undo", "redo", "delete", "send"):
        return None
    buf = TYPED["buf"] if same else ""

    def need():
        return None if same else ("Не вижу текста, который я напечатала в этом окне" if ru
                                  else "I cannot find voice-typed text in this window")

    if re.fullmatch(r"(?:отправь|отправляй|отправить|отправим|отправите|отправьте|отправи|отправит|отправляем|отправка|"
                    r"отправь сообщение|ввод|энтер|enter|send(?: message)?|submit)", p):
        if not same and not _send_window():
            return ("Не вижу, куда отправлять. Сначала надиктуй текст" if ru
                    else "Not sure where to send; dictate some text first")
        _key(0x0D)
        TYPED.update(t=0, buf="")
        return "Отправлено" if ru else "Sent"
    m = re.fullmatch(r"(?:замени|исправь|поменяй) (.+?) на (.+)", p) or re.fullmatch(r"replace (.+?) with (.+)", p)
    if m:
        if need():
            return need()
        src = re.sub(r"[^\w\s]", " ", text).split()
        old, new = m.group(1), " ".join(src[len(src) - len(m.group(2).split()):])
        i = buf.lower().replace("ё", "е").rfind(old)
        if i < 0:
            return f"Не нашла «{old}» в надиктованном" if ru else f"Could not find '{old}' in dictated text"
        tail = buf[i + len(old):]
        _erase(len(buf) - i, buf[:i])
        _paste_text(new + tail)
        return f"Заменила на «{new}»" if ru else f"Replaced with '{new}'"
    m = (re.fullmatch(r"(?:удали|удалей|удели|уделить|удалий|у-да-ли|у да ли|удалил\w?|удалить|удалите|удаляй|дили|дилли|сотри|стереть|убери) (?:последн\w+ )?(\d+|\w+ )?слов\w*", p)
         or re.fullmatch(r"(?:delete|remove|erase) (?:the )?(?:last )?(\d+|\w+ )?words?", p))
    if m:
        if need():
            return need()
        n = m.group(1).strip() if m.group(1) else "1"
        n = int(n) if n.isdigit() else EDIT_COUNTS.get(n, 1)
        if buf.strip():
            keep = re.sub(r"(?:\S+\s*){1,%d}$" % n, "", buf)
            _erase(len(buf) - len(keep), keep)
        else:
            for _ in range(n):
                _key(0x11, 0x08)
            TYPED["buf"] = ""
        if ru:
            return "Удалила слово" if n == 1 else f"Удалила слов: {n}"
        return "Deleted word" if n == 1 else f"Deleted {n} words"
    if re.fullmatch(r"(?:удали|удалей|удели|уделить|удалий|у-да-ли|у да ли|удалил\w?|удалить|удалите|удаляй|дили|дилли|сотри|стереть|убери) (?:последн\w+ )?(?:предложени\w*|фраз\w*)|"
                    r"(?:delete|remove|erase) (?:the )?(?:last )?(?:sentence|phrase)", p):
        if need():
            return need()
        if not buf.strip():
            return "Не помню, что тут было написано" if ru else "No dictated buffer to trim"
        body = re.sub(r"[.!?…]+\s*$", "", buf.rstrip())
        cut = max(body.rfind(c) for c in ".!?…\n")
        keep = buf[:cut + 1] if cut >= 0 else ""
        if cut >= 0 and buf[cut + 1:cut + 2] == " ":
            keep += " "
        _erase(len(buf) - len(keep), keep)
        return "Удалила предложение" if ru else "Deleted sentence"
    if re.fullmatch(r"(?:удали|удалей|удели|уделить|удалий|у-да-ли|у да ли|удалил\w?|удалить|удалите|удаляй|дили|дилли|сотри|стереть|убери|смотри)(?: это| последнее| написанное| что написал\w*)?|"
                    r"(?:delete|erase|scratch)(?: that| this| last)?", p):
        if need():
            return need()
        if TYPED["last"] and buf.endswith(TYPED["last"]):
            _erase(len(TYPED["last"]), buf[:-len(TYPED["last"])])
        elif buf.strip():
            keep = re.sub(r"\S+\s*$", "", buf)
            _erase(len(buf) - len(keep), keep)
        else:
            _key(0x11, 0x5A)
            TYPED["buf"] = ""
        return "Стёрла" if ru else "Erased"
    if re.fullmatch(r"(?:очисти|очистить|очисти поле|(?:удали|удалить|удалите|удалим|удалей|удели|уделить|удалий|у-да-ли|у да ли|удалил\w?|дили|сотри|стереть|"
                    r"сотрите|стери|смотри|очисти|очистить|убери) (?:вс\w|весь текст|текст полностью|вс\w полностью))|"
                    r"(?:clear all|clear (?:the )?field|delete all(?: text)?|erase all)", p):
        if need():
            return need()
        _key(0x11, 0x41)
        _key(0x2E)
        TYPED["buf"] = ""
        return "Поле очищено" if ru else "Field cleared"
    if re.fullmatch(r"(?:новая строка|с новой строки|со следующей строки|следующая строка|перенос строки|перенеси строку|enter строка|new line|next line|line break)", p):
        _key(0x10, 0x0D)
        note_typed("\n")
        TYPED["case"] = "upper"
        return "Новая строка" if ru else "New line"
    if p in ("пробел", "space"):
        _paste_text(" ")
        return "Пробел" if ru else "Space"
    m = (re.fullmatch(r"(?:удали|удалей|удели|уделить|удалий|у-да-ли|у да ли|удалил\w?|удалить|удалите|удаляй|дили|дилли|"
                     r"сотри|стереть|убери) (.+)", p)
         or re.fullmatch(r"(?:delete|erase|remove) (.+)", p))
    if m and same and buf.strip():
        norm = buf.lower().replace("ё", "е")
        hits = list(re.finditer(r"(?<!\w)" + r"\W+".join(map(re.escape, m.group(1).split())) + r"(?!\w)", norm))
        if hits:
            i, j = hits[-1].start(), hits[-1].end()
            gone = buf[i:j]
            if i > 0 and buf[i - 1] == " ":
                i -= 1
            elif buf[j:j + 1] == " ":
                j += 1
            tail = buf[j:]
            _erase(len(buf) - i, buf[:i])
            if tail:
                _paste_text(tail)
            return f"Удалила «{gone}»" if ru else f"Deleted '{gone}'"
    if re.fullmatch(r"(?:новый абзац|абзац|с нового абзаца|new paragraph|paragraph)", p):
        _key(0x10, 0x0D)
        _key(0x10, 0x0D)
        note_typed("\n\n")
        TYPED["case"] = "upper"
        return "Новый абзац" if ru else "New paragraph"
    if p in PUNCT:
        mark = PUNCT[p]
        if same and mark not in "(\"":
            tail = re.search(r"[.,!?:;…]*\s?$", buf).group() if buf.endswith(" ") or buf[-1:] in ".,!?:;…" else ""
            if "\n" not in tail:
                _backspace(len(tail))
                TYPED["buf"] = buf[:len(buf) - len(tail)]
        _paste_text(mark + ("" if mark in "(\"" else " "))
        TYPED["case"] = "upper" if mark in ".?!..." else "lower" if mark in ",:;" else ""
        return mark
    if re.fullmatch(r"(?:с большой буквы|с заглавной|с заглавной буквы|capitalize next|uppercase next)", p):
        TYPED["case"] = "upper"
        return "Следующее с большой буквы" if ru else "Next word capitalized"
    if re.fullmatch(r"(?:с маленькой буквы|со строчной|со строчной буквы|с маленькой|lowercase next)", p):
        TYPED["case"] = "lower"
        return "Следующее с маленькой буквы" if ru else "Next word lowercase"
    if re.fullmatch(r"(?:отмени|отменить|отмена|отмена действия|верни|верни как было|назад|undo)", p):
        if need():
            return need()
        _key(0x11, 0x5A)
        TYPED["buf"] = ""
        return "Отменила" if ru else "Undone"
    if re.fullmatch(r"(?:повтори действие|вперед|redo)", p) or (dictation and p == "повтори"):
        if need():
            return need()
        _key(0x11, 0x59)
        TYPED["buf"] = ""
        return "Повторила" if ru else "Redone"
    if re.fullmatch(r"(?:выдели|выделить|выделите) (?:вс\w|весь текст)|select all", p):
        _key(0x11, 0x41)
        return "Выделила всё" if ru else "Selected all"
    if re.fullmatch(r"(?:скопируй вс\w|скопируй весь текст)|copy all", p):
        _key(0x11, 0x41)
        _key(0x11, 0x43)
        _key(0x11, 0x23)
        return "Текст скопирован" if ru else "Copied all"
    if re.fullmatch(r"(?:вырежи вс\w|вырежи весь текст)|cut all", p):
        if need():
            return need()
        _key(0x11, 0x41)
        _key(0x11, 0x58)
        TYPED["buf"] = ""
        return "Текст вырезан" if ru else "Cut all"
    if dictation and re.fullmatch(r"(?:скопируй|копируй|скопировать|copy)", p):
        _key(0x11, 0x43)
        return "Скопировала" if ru else "Copied"
    if dictation and re.fullmatch(r"(?:вырежи|вырезать|cut)", p):
        if need():
            return need()
        _key(0x11, 0x58)
        TYPED["buf"] = ""
        return "Вырезала" if ru else "Cut"
    if re.fullmatch(r"(?:вставь|вставить|вставь из буфера|paste)", p):
        _key(0x11, 0x56)
        TYPED.update(hwnd=user32.GetForegroundWindow(), t=time.time(), buf="")
        return "Вставила" if ru else "Pasted"
    if re.fullmatch(r"(?:в начало|в начало текста|курсор в начало|go to start|cursor to start|beginning of text)", p):
        _key(0x11, 0x24)
        TYPED["buf"] = ""
        return "В начале" if ru else "At start"
    if re.fullmatch(r"(?:в конец|в конец текста|курсор в конец|go to end|cursor to end|end of text)", p):
        _key(0x11, 0x23)
        return "В конце" if ru else "At end"
    return None


def _paste_text(text):
    """"напиши …": like dictation, through the clipboard but out of the Win+V history (clip.py)."""
    import clip
    old = clip.save()
    if not clip.set_text(text):
        import pyperclip
        pyperclip.copy(text)
    time.sleep(0.05)
    _key(0x11, 0x56)  # Ctrl+V by virtual keys: layout independent
    time.sleep(0.25)
    clip.restore(old)
    note_typed(text)


NO_SEND = {"CabinetWClass", "ExploreWClass", "Progman", "WorkerW", "Shell_TrayWnd", "ConsoleWindowClass",
           "CASCADIA_HOSTING_WINDOW_CLASS", "PseudoConsoleWindow"}


def _send_window():
    if _same_window():
        return True
    cls = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(user32.GetForegroundWindow(), cls, 128)
    return bool(cls.value) and cls.value not in NO_SEND


def _same_window():
    return TYPED["hwnd"] and user32.GetForegroundWindow() == TYPED["hwnd"] and time.time() - TYPED["t"] < TYPED_TTL


def typing_route(text, p):
    """'напиши …' / 'type …' types into the focused field, 'отправь' / 'send' presses Enter."""
    ru = _reply_ru(text)
    if re.match(r"^(?:напиши|отправь|скинь|пошли|write|send|message)\w*\s+(?:мне\s+|me\s+)?(?:в|во|to|on)\s+(?:телеграм|telegram|тг)\b", p):
        return None
    if PENDING.get("type", 0) > time.time() and not re.fullmatch(r"(отмена|не надо|ничего|cancel|never mind|nothing)", p):
        PENDING.pop("type")
        body = text.strip()
        _paste_text(body[:1].upper() + body[1:])
        return ("Написала" if ru else "Typed"), False
    if re.fullmatch(r"(напиши|допиши|пиши|type|write|dictate)", p):
        PENDING["type"] = time.time() + 15
        return ("Что написать?" if ru else "What should I type?"), True
    m = re.match(r"^\W*(напиши|допиши|с новой строки|новой строкой|новая строка|type|write|append|new line)(?:\s+мне)?[\s:,.-]+(.+)$",
                 text.strip(), re.I | re.S)
    if m:
        verb, body = m.group(1).lower(), m.group(2).strip()
        if verb in ("допиши", "append"):
            body = " " + body
        else:
            body = body[:1].upper() + body[1:]
            if verb not in ("напиши", "type", "write"):
                _key(0x10, 0x0D)
        _paste_text(body)
        if verb in ("допиши", "append"):
            return ("Дописала" if ru else "Appended"), False
        if verb in ("напиши", "type", "write"):
            return ("Написала" if ru else "Typed"), False
        return ("Написала с новой строки" if ru else "Typed on new line"), False
    if re.fullmatch(r"(отправь|отправляй|отправить|отправим|отправите|отправьте|отправи|отправит|отправляем|отправка|"
                    r"отправь сообщение|ввод|энтер|enter|send(?: message)?|submit)", p):
        if not _send_window():
            return ("Не вижу, куда отправлять. Сначала скажи: напиши и текст" if ru
                    else "Not sure where to send. Say: type followed by text"), True
        _key(0x0D)
        TYPED["t"] = 0
        return ("Отправлено" if ru else "Sent"), False
    edited = edit_route(text, dictation=False)
    if edited:
        return edited, False
    if re.fullmatch(r"(сотри|удали|удали это|удали последнее|смотри|очисти|очисти поле|delete|erase|clear all)", p):
        return ("Не вижу текста, который я напечатала в этом окне" if ru
                else "No voice-typed text found in this window"), True
    return None


# ---------------------------------------------------------------- dialog (Alice-style follow-ups)

LAST = {"q": "", "a": "", "kind": "", "file": None, "query": "", "t": 0.0}  # the previous exchange
CTX = {}            # filled by skills during one command: kind, file, query, end
after_reply = None  # set by dictate.py: opens the 6 s follow-up listening window
after_quiet = None  # set by dictate.py: no follow-up after this reply, the ducked speakers come back
on_speaking = None  # set by dictate.py: on_speaking(True/False) around the voice (barge-in "стоп")
LAST_TTL = 180      # follow-ups refer to answers younger than this


def last():
    return LAST if LAST["a"] and time.time() - LAST["t"] < LAST_TTL else None


HELP_SHORT = ("Я управляю звуком и яркостью, открываю и закрываю программы и игры, пишу текст "
              "в поле ввода, отправляю скриншоты и файлы в Телеграм, отвечаю на вопросы, говорю погоду и курс "
              "валют, ставлю таймеры. Скажи: отправь список команд в телеграм")
HELP_FILE = os.path.join(HERE, "commands.txt")  # shown by the SaySo tray menu ("Что умеет" / "Commands list")
HELP_FULL = """🎙 SaySo: голосовой помощник
🎙 Как позвать: держите кнопку диктовки и говорите: текст напечатается у курсора · нажмите кнопку команды и скажите команду · или скажите «{name}, …» (от сети, когда включено слушание) · после вопроса или ответа со сведениями я ещё слушаю несколько секунд · «стоп» перебивает ответ
🔊 Звук и экран: громкость 40 · громче, тише · какая громкость / яркость · выключи / включи звук · яркость 70 · ночной свет вкл/выкл · микрофон вкл/выкл · пауза, следующий / предыдущий трек · экранная клавиатура · автоповорот экрана
🖥 Окна и система: сверни окна · сверни / разверни / переключись на программу · полный экран (F11 в браузере, Alt+Enter в игре) · меню OptiScaler · заблокируй компьютер (экран блокировки) · включи / выключи вайфай, блютуз, режим полёта · загрузи / выгрузи голосовую модель, стандартный голос · включи / выключи музыку (AIMP свёрнутым) · выдели всё, скопируй, вырежи, вставь (в любом окне, и файлы тоже) · перейди в режим Windows / выйди из Xbox · перейди в режим Xbox · режим питания Windows: эффективность / баланс / производительность · тёмная / светлая тема, переключи тему · выключи, перезагрузи, усыпи (с подтверждением) · выключи компьютер через 10 минут · отмени выключение
📂 Программы и файлы: открой / закрой любую программу или игру · открой ютуб / гугл / почту / гитхаб · открой настройки блютуз / вайфай / звука / экрана … · настройки SaySo / подсветки / kbdhaptic · обнови список приложений · свои папки с программами и играми: настройки → «Ещё» · найди файл … (по всему диску) · открой / покажи / скопируй найденный файл
⌨️ Печать командой: напиши … · допиши … · с новой строки … · отправь (нажмёт Enter)
✏️ Правка голосом (кнопкой диктовки, фраза целиком): удали · удали слово / три слова · удали предложение · удали всё · удали <слова из текста> · замени … на … · пробел · новая строка · новый абзац · точка, запятая, вопрос · с большой / маленькой буквы · отмени, верни · повтори · выдели / скопируй / вырежи всё · скопируй, вставь · в начало, в конец · отправить · «напиши удали» печатает само слово
📸 Скриншоты (в «Изображения → Снимки экрана» и в буфер): скриншот · скриншот окна · скриншот области · открой папку скриншотов
📨 Телеграм: скриншот в телеграм · напиши в телеграм … · отправь буфер в телеграм · отправь файл / последнее фото / скачанный файл · отправь этот файл в телеграм
🌍 Интернет: погода · погода на завтра / в городе · курс валют · что такое … / кто такой … · любые вопросы · я сейчас в … · где я
ℹ️ О компьютере: время · дата · заряд · диск · память · процессор · IP · какая сеть · сколько работает компьютер
⏱ Таймеры и счёт: таймер на 10 минут · напомни через … · отмени таймеры · сколько будет 15 на 4 · 20 процентов от 3000
💬 После ответа: повтори · подробнее · скопируй ответ · отправь это в телеграм · а завтра? / а евро? · «а 50» после «громкость 30» · спасибо
🗣 Разговор (нужна языковая модель): давай поговорим (о …) · дальше просто говори, команды тоже работают · хватит болтать · разово: скажи мне … / как думаешь … / посоветуй …
🧠 Модель и слушание: выгрузи / загрузи Гемму (без неё работают все команды, кроме разговора) · включи / выключи слушание
✍️ Свои команды: настройки → «Команды»: открыть сайт или программу, нажать клавиши, webhook
❓ Помощь: что ты умеешь · список команд · что ты умеешь с файлами (команды по теме) · отправь список команд в телеграм"""

HELP_FULL_EN = """🎙 SaySo: voice assistant
🎙 Activation: hold the dictation key to type at the cursor · tap the command key to issue a command · or say '{name}, …' (with wake listening enabled) · follow-up listening stays open for a few seconds after answers · say 'stop' to interrupt playback
🔊 Sound & Display: volume 40 · louder, quieter · what is volume / brightness · mute / unmute · brightness 70 · night light on/off · mute / unmute mic · pause, next / previous track · on-screen keyboard · auto-rotate screen
🖥 Windows & System: minimize windows · minimize / maximize / switch to app · fullscreen (F11 / Alt+Enter) · OptiScaler menu · lock PC · wifi, bluetooth, airplane mode on/off · load / unload voice model · play / pause music · select all, copy, cut, paste · desktop / Xbox mode · Windows power mode: efficiency / balanced / performance · dark / light theme · sleep, hibernate, restart, shut down (with confirmation) · cancel shutdown
📂 Apps & Files: open / close any app or game · open youtube / google / mail / github · open bluetooth / wifi / sound / display settings · SaySo / ClawAmbilight / kbdhaptic settings · refresh apps list · custom app folders in Settings → More · find file … · open / show / copy found file
⌨️ Voice Typing: type … · append … · new line … · send (presses Enter)
✏️ Dictation Editing: delete · delete word / three words · delete sentence · clear all · delete <words> · replace … with … · space · new line · new paragraph · period, comma, question mark · capitalize / lowercase next · undo · redo · select / copy / cut all · copy, paste · go to start / end
📸 Screenshots: screenshot · window screenshot · screenshot region · open screenshots folder
📨 Telegram: send screenshot to telegram · send … to telegram · send clipboard to telegram · send file / last photo to telegram
🌍 Web & Weather: weather · weather tomorrow / in city · exchange rate · what is … / who is … · general questions · I am in … · where am I
ℹ️ System Info: time · date · battery · disk space · memory · CPU usage · IP · network · uptime
⏱ Timers & Math: timer 10 minutes · remind me in … to … · cancel timers · what is 15 times 4 · 20 percent of 3000
💬 Follow-ups: repeat · tell me more · copy reply · send to telegram · and tomorrow? / and euro? · thank you · goodbye
🗣 Chat Mode (requires LLM): let's chat · keep talking (commands still work) · stop talking · one-off: what do you think …
🧠 Model & Wake: load / unload Gemma · turn on / off listening
✍️ Custom Commands: Settings → Commands: URL, app, shortcut keys, webhook
❓ Help: what can you do · commands list · help with files · send commands list to telegram"""


def help_full(ru=None):
    ru = voice_settings.ui_lang() == "ru" if ru is None else ru
    name = voice_settings.get("assistant_name") or ("Сэйсо" if ru else "SaySo")
    text = (HELP_FULL if ru else HELP_FULL_EN).replace("{name}", name)
    if voice_settings.get("one_button"):
        if ru:
            text = text.replace("держите кнопку диктовки и говорите: текст напечатается у курсора · нажмите кнопку команды и скажите команду",
                                "держите кнопку и говорите: текст напечатается у курсора · коротко нажмите ту же кнопку и скажите команду")
        else:
            text = text.replace("hold the dictation key to type at the cursor · tap the command key to issue a command",
                                "hold the button to type at the cursor · tap the same button to issue a command")
    own = [c["say"][0].replace("*", "…").strip() for c in usercmd.items(lang="ru" if ru else "en") if c.get("say")][:12]
    if own:
        hdr = "✍️ Свои команды: " if ru else "✍️ Custom Commands: "
        add = "добавить свои: " if ru else "manage in "
        text = text.replace(hdr, hdr + " · ".join(own) + " · " + add)
    return text + "".join("\n" + line for line in plugins.REG["help"])


HELP_TOP = ["громкость 50", "сделай скриншот", "скриншот в телеграм", "напиши в телеграм купить хлеб",
            "найди файл отчёт за май", "погода на завтра", "таймер на 10 минут", "открой ютуб", "давай поговорим"]
HELP_TOP_EN = ["volume 50", "take a screenshot", "send screenshot to telegram", "send buy bread to telegram",
               "weather tomorrow", "timer for 10 minutes", "open youtube", "let's chat"]
HELP_TOPICS = {"тг": "телеграм", "telegram": "телеграм", "звук": "громк", "музык": "трек", "снимк": "скриншот",
               "скрин": "скриншот", "диктовк": "правка", "текст": "правка", "редактир": "правка",
               "питани": "мощност", "тдп": "мощност", "вентилятор": "вентилятор", "игр": "игр", "интернет": "интернет",
               "фото": "фото", "систем": "система", "модел": "модель", "гемм": "модель", "свет": "подсветк",
               "sound": "sound", "audio": "sound", "music": "music", "files": "files", "file": "files",
               "screen": "screenshot", "power": "power", "fans": "fans", "fan": "fans", "game": "game"}


def _help_lines(topic, ru=True):
    stems = set()
    for w in re.findall(r"\w{3,}", topic):
        stems.add(w[:max(4, len(w) - 3)])
        stems.update(v for k, v in HELP_TOPICS.items() if w.startswith(k))
    out = []
    for line in help_full(ru=ru).splitlines():
        title, _, body = line.partition(":")
        if not body or title.startswith("❓"):
            continue
        items = [i.strip() for i in re.split(r"\s+·\s+", body.strip()) if i.strip()]
        if any(s in title.lower() for s in stems):
            out += items
        else:
            out += [i for i in items if any(s in i.lower() for s in stems)]
    return list(dict.fromkeys(out))


def _help_list(items, ru=True):
    if ru:
        return "Можно сказать:\n" + "\n".join("• " + i.rstrip(".;") + "." for i in items[:12]) + \
            "\nПолный список: «отправь список команд в телеграм»."
    return "You can say:\n" + "\n".join("• " + i.rstrip(".;") + "." for i in items[:12]) + \
        "\nFull list: 'send commands list to telegram'."


def help_answer(p):
    ru = _reply_ru(p)
    m = (re.search(r"(?:умеешь|можешь|команды|команд)\s+(?:делать\s+)?(?:с|со|про|для|по|в|во|о|об|насчёт|насчет)\s+(.+)$", p)
         or re.search(r"(?:help|commands)\s+(?:with|for|about|on)\s+(.+)$", p))
    if not m:
        has_ct = any(l.startswith("🎮 ClawTweaks") for l in plugins.REG["help"])
        if ru:
            top = HELP_TOP + (["экорежим", "турбо режим"] if has_ct else [])
        else:
            top = HELP_TOP_EN + (["eco mode", "turbo mode"] if has_ct else [])
        return _help_list(top, ru=ru)
    items = _help_lines(m.group(1), ru=ru)
    if items:
        return _help_list(items, ru=ru)
    if gemma_on():
        try:
            return _help_llm(p, ru=ru)
        except Exception as e:
            log(f"help_answer: {e!r}")
    return (f"Про «{m.group(1)}» команд нет. Скажи: список команд" if ru
            else f"No commands found for '{m.group(1)}'. Say: commands list")


def _help_llm(p, ru=True):
    sys_msg = (
        "Ты голосовой помощник. Ниже полный список твоих голосовых команд. Ответь списком готовых фраз, которые "
        "пользователь может сказать: каждая с новой строки, начинается с «• », по-русски, без пояснений и "
        "markdown. Каждая фраза конкретная, с примером вместо многоточия.\n\n" + help_full(True)
        if ru else
        "You are a voice assistant. Below is your command reference. Reply with ready-to-say phrases "
        "starting with '• ' one per line, in English, without extra commentary.\n\n" + help_full(False))
    text = ask_messages([{"role": "system", "content": sys_msg}, {"role": "user", "content": p}], max_tokens=400)
    lines = [l.strip() for l in text.splitlines() if l.strip().startswith(("•", "-"))]
    if len(lines) < 3:
        raise ValueError(f"not a list: {text!r}")
    lines = ["• " + l.lstrip("•- ").rstrip(".;…").strip("«»\"") + "." for l in lines[:12]]
    if ru:
        return "Можно сказать:\n" + "\n".join(lines) + "\nПолный список: «отправь список команд в телеграм»."
    return "You can say:\n" + "\n".join(lines) + "\nFull list: 'send commands list to telegram'."


def dialog_route(p):
    """Follow-ups to the previous answer: repeat, send/copy it, more detail, goodbye."""
    ru = _reply_ru(p)
    gemma = r"(?:гемм?[ауые]|джемм?[ауые]|гим+[ауые]|гемм?ой|gemma|модель|нейросеть|model)"
    if re.fullmatch(rf"(?:выгрузи|выгрузить|отключи|отключить|выключи|выключить|останови|закрой|unload|disable|stop|close)\w*\s+(?:the\s+)?{gemma}", p):
        return gemma_load(False, ru=ru), True
    if re.fullmatch(rf"(?:загрузи|загрузить|включи|включить|запусти|запустить|подними|load|enable|start)\w*\s+(?:the\s+)?{gemma}", p) or (
            PENDING.get("load", 0) > time.time() and re.fullmatch(r"(да|давай|загрузи|ага|конечно|yes|yeah|yep|sure|ok|okay|load it)\w*", p)):
        PENDING.pop("load", None)
        return gemma_load(True, ru=ru), True
    if PENDING.get("load", 0) > time.time() and re.fullmatch(r"(нет|не надо|не нужно|не|отмена|не стоит|потом|"
                                                             r"не загружай|не хочу|no|nope|cancel|not now|later)\w*", p):
        PENDING.pop("load", None)
        CTX["end"] = True
        return ("Хорошо, без Gemma" if ru else "Okay, leaving Gemma unloaded"), False
    PENDING.pop("load", None)
    if re.fullmatch(r"(стоп|ступ|стопе|хватит|замолчи|молчи|тихо|умолкни|помолчи|достаточно|stop|enough|be quiet|shut up|quiet|hush)", p):
        stop_speaking()
        CTX["end"] = True
        return ("Молчу" if ru else "Okay"), False
    if re.fullmatch(r"(а\s+)?(ты\s+)?кто\s+ты(\s+такая)?|(а\s+)?ты\s+кто(\s+такая)?|как\s+тебя\s+зовут|"
                    r"представься|твоё имя|твое имя|who are you|what is your name|what's your name", p):
        name = voice_settings.get("assistant_name") or ("Сэйсо" if ru else "SaySo")
        return (f"Я {name}, голосовой помощник. Скажи: что ты умеешь" if ru
                else f"I am {name}, your voice assistant. Say: what can you do"), True
    if re.fullmatch(r"(ну\s+)?(а\s+)?(как\s+(у\s+тебя\s+|твои\s+|то\s+и\s+|ты\s+и\s+)?дела|как\s+ты|как\s+жизнь|как\s+поживаешь|что\s+нового)"
                    r"(\s+у\s+тебя)?|how are you(?: doing)?|how's it going|what's up", p):
        return ("Всё хорошо, работаю. Чем помочь?" if ru else "Doing well, ready to help. What do you need?"), True
    if FORGET.search(p) and len(p.split()) <= 6:
        CTX["forget"] = True
        return ("Хорошо, начнём с чистого листа" if ru else "Okay, starting fresh"), True
    w = (r"(?:спасибо\w*|благодарю|вс[её]|отбой|пока|ладно|понятно|ок|окей|отлично|большое|огромное|"
         r"до\s+свидания|до\s+встречи|на\s+этом\s+вс[её]|"
         r"thanks?|thank\s+you|bye|goodbye|see\s+you|ok|okay|all\s+good|never\s+mind|that'?s\s+all)")
    if re.fullmatch(rf"(?:(?:ну|а|хорошо|alright|fine|well)[\s,!.]+)?{w}(?:[\s,!.]+{w})*", p):
        CTX["end"] = True
        if re.search(r"пока|до\s+свидания|до\s+встречи|\bbye\b|goodbye|see\s+you", p):
            CTX["forget"] = True
            return ("Пока!" if ru else "Bye!"), True
        if re.search(r"спасиб|благодар|thank", p):
            return ("Пожалуйста" if ru else "You're welcome"), True
        return ("Хорошо" if ru else "Okay"), True
    if re.search(r"что ты (?:умеешь|можешь)|что умеешь|какие (?:у тебя )?(?:есть )?команды|(?:список|перечень)\w* "
                 r"команд|перечисли\w*(?: мне)?(?: (?:свои|все|твои))? команды|помощь$|справка$|"
                 r"what can you do|(?:list|show) (?:your )?commands|commands list|\bhelp$", p):
        if re.search(r"телеграм|telegram|\bтг\b", p) and re.search(r"отправ|скинь|пришли|перешли|пошли|\bsend\b", p):
            telegram("--message", help_full(ru=ru))
            return ("Отправила список команд в Телеграм" if ru else "Sent commands list to Telegram"), False
        return help_answer(p), True
    f = FOUND["file"]
    if (f and time.time() - FOUND["t"] < FOUND_TTL and re.search(r"\bфайл|найденн|\bfile\b", p)
            and re.search(r"\b(?:эт\w*|его|найденн\w*|this|that|it|found)\b", p)):
        if not os.path.exists(f):
            return ("Найденного файла уже нет на месте" if ru else "That file is no longer on disk"), True
        CTX.update(meta=True, file=f)
        if re.search(r"копир|copy", p):
            rc, out = _ps_out(f"Set-Clipboard -LiteralPath {_q(f)}")
            if ru:
                return (f"Скопировала файл {os.path.basename(f)}", False) if rc == 0 else (f"Не скопировала: {out}", True)
            return (f"Copied file {os.path.basename(f)}", False) if rc == 0 else (f"Copy failed: {out}", True)
        if re.search(r"телеграм|telegram|\bтг\b", p):
            if os.path.getsize(f) > TG_LIMIT:
                return (f"Файл {os.path.basename(f)} больше 50 МБ, Телеграм-бот его не примет" if ru
                        else f"{os.path.basename(f)} exceeds the 50 MB Telegram bot limit"), True
            telegram("--file", f, "--message", os.path.basename(f))
            return (f"Отправила в Телеграм: {os.path.basename(f)}" if ru else f"Sent to Telegram: {os.path.basename(f)}"), False
        if re.search(r"открой|запусти|open|launch", p):
            os.startfile(f)
            return (f"Открываю {os.path.basename(f)}" if ru else f"Opening {os.path.basename(f)}"), False
        if re.search(r"покажи|где|show|where", p):
            subprocess.Popen(["explorer.exe", "/select,", f])
            return (f"{os.path.basename(f)}, в папке {os.path.dirname(f)}" if ru
                    else f"{os.path.basename(f)}, in folder {os.path.dirname(f)}"), False
    L = last()
    if not L:
        return None
    if re.match(r"(повтори|ещё раз|еще раз|не расслышал|не услышал|что ты сказала|что-что|не поняла?\b|"
                r"repeat(?: that)?|say(?: that)? again|what did you say)", p):
        CTX["meta"] = True
        return L["a"], True
    if (re.search(r"(отправ|скинь|пришли|перешли|пошли|send)\w*", p) and re.search(r"телеграм|telegram|\bтг\b", p)
            and not re.search(r"скрин|снимок|сделай|фото|файл|скачан|screenshot|photo|file", p)):
        rest = tg_text(p).lower()
        if not rest or re.match(r"(это|его|её|ее|ответ|результат|курс|погод|прогноз|свой|мне|вс[её]|it|this|that|reply|answer)", rest):
            if L["file"] and os.path.exists(L["file"]) and not re.search(r"ответ|текст|reply|answer", rest):
                telegram("--file", L["file"], "--message", os.path.basename(L["file"]))
                CTX["meta"] = True
                return ("Отправила файл в Телеграм" if ru else "Sent file to Telegram"), False
            telegram("--message", L["a"])
            CTX["meta"] = True
            return ("Отправила ответ в Телеграм" if ru else "Sent reply to Telegram"), False
    if re.match(r"(скопируй|копируй|copy)\w*", p) and re.search(r"\bответ|\breply\b|\banswer\b", p):
        import pyperclip
        pyperclip.copy(L["a"])
        CTX["meta"] = True
        return ("Скопировала ответ" if ru else "Copied reply"), False
    if re.match(r"(а\s+)?(подробнее|поподробнее|расскажи (подробнее|больше|ещё|еще)|больше|tell me more|more details?)\b", p):
        if L["kind"] == "wiki" and L["query"]:
            text = net_skills.wikipedia(L["query"], sentences=5)
            if text:
                CTX.update(kind="wiki", query=L["query"])
                return text, True
        if bare():
            return _no_command(ru), False
        if not gemma_on():
            return ("Подробнее без Gemma не расскажу. Скажи: загрузи Гемму" if ru
                    else "More details require Gemma. Say: load Gemma"), True
        prompt = (f"Предыдущий вопрос: {L['q']}\nТвой ответ: {L['a']}\nРасскажи подробнее, 3-4 коротких предложения." if ru
                  else f"Previous question: {L['q']}\nYour answer: {L['a']}\nExplain in more detail in 3-4 short sentences.")
        return ask_text(prompt), True
    m = re.match(r"(?:а|и|and|what about|how about)\s+(.+)$", p)
    if m:
        rest = m.group(1)
        if L["kind"] == "weather":
            CTX["kind"] = "weather"
            return net_skills.weather(("погода " if ru else "weather ") + rest, llm()), True
        if L["kind"] == "rate":
            CTX["kind"] = "rate"
            return net_skills.rate(("курс " if ru else "rate ") + rest), True
        if L["kind"] in ("wiki", "web"):
            CTX["kind"] = "web"
            text = net_skills.web_answer(f"{rest} ({L['q']})", llm_voice())
            if text:
                return text, True
    return None


def _finish(text, result):
    if stale():  # a newer command runs: its own finish decides the window and the dialog memory
        return
    if CTX.get("meta"):  # repeat / send / copy act ON the last answer: keep it as the dialog context
        LAST["t"] = time.time()
    else:
        LAST.update(q=CTX.get("continued") or text, a=result or "", kind=CTX.get("kind", ""), file=CTX.get("file"),
                    query=CTX.get("query", ""), t=time.time())
    # the "я ещё слушаю" window only where a next phrase is likely (user decision 2026-11-06): the assistant asked
    # something, the answer was information (weather, rate, a question: "а завтра?", "подробнее"), a file was just
    # found ("отправь его в телеграм"), or the conversation mode is on. After a plain action (volume, an app,
    # ClawTweaks) it stays shut, and the ducked sound comes back at once.
    follow = bool(CTX.get("follow") or CHAT["on"] or FOUND["t"] >= CTX.get("t0", time.time()))
    end = bool(CTX.get("end"))
    if (after_reply is None or end or not follow) and not _speak_pending.is_set():
        if after_quiet is not None:
            after_quiet()  # no window: the ducked speakers come back now, not on the 26 s safety timer
        return

    def run():  # open the follow-up window only after the voice has finished (no self-hearing)
        talking = speaking()
        if talking and on_speaking:
            on_speaking(True)  # the mic listens for "стоп" while the voice talks
        try:
            time.sleep(0.25)
            for _ in range(240):
                if not speaking():
                    break
                time.sleep(0.25)
        finally:
            if talking and on_speaking:
                on_speaking(False)
        if after_reply is None or end or not follow:
            if after_quiet is not None:
                after_quiet()
            return
        try:
            after_reply()
        except Exception as e:
            log(f"follow-up failed: {e!r}")
    threading.Thread(target=run, daemon=True).start()


# Several commands in one phrase: "яркость 30, TDP 20, частота кадров 48, частота экрана 48".
# A phrase is cut only where the next piece starts like a command, so "напомни через час, что надо позвонить"
# or "открой блокнот и напиши привет" stay whole.
CHAIN_START = (r"(?:яркост|громкост|звук|тдп|tdp|ти ?ди ?пи|тэ ?дэ ?пэ|мощност|частот|фпс|fps|кадр|герц|гц|режим|"
               r"вентилятор|кулер|буст|boost|турбо|подсветк|экран|ночн|тёмн|темн|светл|дневн|заряд|лимит|огранич|"
               r"шумодав|lossless|громче|тише|блютуз|bluetooth|вай ?фай|wi-?fi|авиа|"
               r"включи|выключи|отключи|открой|закрой|запусти|поставь|сделай|установи|выстави|убавь|прибавь|увеличь|"
               r"уменьши|верни|сбрось|переключи|смени|сверни|заблокируй|сколько|какая|какой|который|"
               r"brightness|volume|sound|power|fans?|refresh|limit|cap|night|dark|light|battery|charge|"
               r"turn|enable|disable|set|make|open|close|launch|mute|unmute|louder|quieter|brighter|darker|minimize|lock)")
CHAIN_CUT = re.compile(r"\s*[,;.]\s*(?:(?:и|а|and|then)\s+)?(?:(?:потом|затем|and then|then)\s+)?|\s+(?:(?:и|а|and)\s+)?(?:потом|затем|and then)\s+|\s+(?:и|and|then)\s+|"
                       r"(?P<num>(?<=\d)(?:\s*(?:%|процент\w*|percent|ватт\w*|watts?|вт|w|герц\w*|hz|hertz|гц|кадр\w*|fps|фпс))?)(?:\s*[,;.])?(?:\s+(?:и|а|and))?(?:\s+(?:потом|затем|then))?\s+")


def split_chain(p):
    """The pieces of a multi-command phrase, or [p] when it is one command."""
    parts, start = [], 0
    for m in CHAIN_CUT.finditer(p):
        if m.end() <= start or m.end() >= len(p) or not re.match(CHAIN_START, p[m.end():]):
            continue
        piece = p[start:m.end("num") if m.group("num") is not None else m.start()].strip(" ,;.")
        if piece:
            parts.append(piece)
        start = m.end()
    parts.append(p[start:].strip(" ,;."))
    return [x for x in parts if x]


def chain_route(text, p):
    """Run each piece through the no-model routes."""
    ru = _reply_ru(text)
    parts = split_chain(p)
    if len(parts) < 2:
        return None
    first = command_route(parts[0], parts[0])
    if not first:
        return None
    said, missed, vocal = [first[0]], [], first[1]
    for part in parts[1:]:
        try:
            r = command_route(part, part)
        except Exception as e:
            log(f"chain piece {part!r} failed: {e!r}")
            r = None
        if r and r[0]:
            said.append(r[0])
            vocal = vocal or r[1]
        else:
            missed.append(part)
    log(f"chain: {parts}")
    msg = ". ".join(s.rstrip(" .") for s in said if s)
    if missed:
        msg += (". Не поняла: " if ru else ". Did not understand: ") + ", ".join(f"«{m}»" for m in missed)
        vocal = True
    return msg, vocal


def clipboard_route(p):
    """By the assistant, in any window: Ctrl+A/C/X/V."""
    ru = _reply_ru(p)
    if re.fullmatch(r"(?:выдели|выделить|выделите) (?:вс\w|весь текст)|select all", p):
        _key(0x11, 0x41)
        return ("Выделила всё" if ru else "Selected all"), False
    if re.fullmatch(r"(?:скопируй|копируй|скопировать)(?: (?:выделенное|это|выделение))?|copy(?: (?:selection|that|this))?", p):
        _key(0x11, 0x43)
        return ("Скопировала" if ru else "Copied"), False
    if re.fullmatch(r"(?:вырежи|вырезать)(?: (?:выделенное|это))?|cut(?: (?:selection|that|this))?", p):
        _key(0x11, 0x58)
        return ("Вырезала" if ru else "Cut"), False
    if re.fullmatch(r"(?:вставь|вставить|вставь из буфера|paste(?: from clipboard)?)", p):
        _key(0x11, 0x56)
        TYPED.update(hwnd=user32.GetForegroundWindow(), t=time.time(), buf="")
        return ("Вставила" if ru else "Pasted"), False
    return None


def command_route(p, text):
    """Everything that needs no model, in order."""
    if not CTX.get("q"):
        CTX["q"] = text
    ru = _reply_ru(text)
    hit = usercmd.match(p)
    if hit:
        return usercmd.run(sys.modules[__name__], *hit)
    if re.search(r"\bфайл|\bfile\b", p) and re.match(r"(?:а\s+)?(?:найди|найти|поищи|где|покажи|find|locate|search|show|where)", p):
        return show_file(p)
    cb = clipboard_route(p)
    if cb:
        return cb
    mu = music_route(p)
    if mu:
        return mu
    vr = voice_route(p)
    if vr:
        return vr
    nl_ = night_route(p)
    if nl_:
        return nl_
    th = theme_route(p)
    if th:
        return th
    rd = radio_route(p)
    if rd:
        return rd
    pm = power_mode_route(p)
    if pm:
        return pm
    xb = xbox_route(p)
    if xb:
        return xb
    own = own_app_route(p)
    if own:
        return own
    return plugins.route("before", p, text) or fast_route(p) or plugins.route("after", p, text)


def handle(text, dry=False):
    _HGEN[0] += 1
    _TL.gen = _HGEN[0]
    p = text.lower().strip(" .!?,")
    ru = _reply_ru(text)
    t0 = time.time()
    CTX.clear()
    CTX["t0"] = t0
    CTX["q"] = text
    EARLY.clear()
    if not dry:
        try:
            typed = typing_route(text, p)
        except Exception as e:
            typed = (f"{'Не получилось' if ru else 'Failed'}: {e}", True)
        if typed:
            report(typed[0], vocal=typed[1])
            CTX["meta"] = True
            _finish(text, typed[0])
            return
    said = SPOKEN.get("text", "")
    norm = lambda t: re.sub(r"gemma|(?:дж|г)[еиэ]м+а", "гемма", t)
    if not dry and said and time.time() - SPOKEN.get("t", 0) < speech_ms(said) / 1000 + 3 and len(p) >= 8 \
            and set(re.findall(r"\d+", p)) <= set(re.findall(r"\d+", said)) \
            and difflib.SequenceMatcher(None, norm(p), norm(said)[:len(p) + 4]).ratio() > 0.7:
        log(f"ignored self-echo: {text!r}")
        overlay("hide")
        return
    if not dry and len(p.split()) == 1 and re.search(r"ключ|откр|закр|запуст|отправ|покаж|найди|^(?:open|close|launch|send|show|find)$", p):
        report("Не поняла, что именно" if ru else "I didn't catch what you meant", vocal=True)
        _finish(text, None)
        return
    try:
        if not dry:
            fast = dialog_route(p) or chat_route(text, p) or chain_route(text, p) or command_route(p, text) or continue_last(p)
            if fast:
                if CTX.get("end"):
                    CHAT["on"] = False
                if CTX.get("forget"):
                    CHAT["history"] = []
                report(fast[0], vocal=fast[1], command=True)
                log(f"done (fast) in {time.time() - t0:.1f}s")
                _finish(text, fast[0])
                return
        if bare():
            report(_no_command(ru), vocal=False)
            _finish(text, None)
            return
        if not gemma_on():
            if provider() == "npu" and voice_settings.gemma_dir():
                PENDING["load"] = time.time() + 20
                report("Без Gemma это не умею. Загрузить её?" if ru else "That requires Gemma. Load it now?", vocal=True)
            else:
                report(("Это я умею только с языковой моделью. Её можно подключить в настройках, вкладка «Помощник»" if ru
                        else "That requires a language model. Configure one in Settings > Assistant"), vocal=True)
            _finish(text, None)
            return
        plan = ask_gemma(text)
        tool, args = plan.get("tool", "answer"), plan.get("args") or {}
        say = russian(str(plan.get("say") or ""), allow_en=not ru)
        if dry:
            print(f"{text!r} -> {tool} {args} say={say!r}")
            return plan
        result, vocal = run_tool(tool, args, text)
        if result is None:
            if not say or re.match(r"(?i)(?:(?:я\s+)?(?:не\s+знаю|не\s+понимаю|не\s+поняла)|(?:i\s+)?(?:don'?t|do\s+not)\s+(?:know|understand))\W*$", say):
                if len(p.split()) >= 3:
                    say, vocal = chat_reply(text)
                else:
                    L = last()
                    if ru:
                        say = (f"Не поняла «{text.strip(' .')}». Если это к команде «{L['q']}», скажи её целиком"
                               if L and time.time() - L["t"] < CONTINUE_SEC else
                               f"Не поняла «{text.strip(' .')}». Скажи иначе или «давай поговорим»")
                    else:
                        say = (f"I didn't catch '{text.strip(' .')}'. Say the full command if continuing '{L['q']}'"
                               if L and time.time() - L["t"] < CONTINUE_SEC else
                               f"I didn't catch '{text.strip(' .')}'. Try rephrasing or say 'let's chat'")
                    vocal = True
            elif CLAIMS.search(say) and re.search(r"\b(включи|выключи|открой|закрой|сделай|поставь|turn on|turn off|enable|disable|open|close|set)", p):
                say = "Это я пока не умею" if ru else "I cannot do that yet"
            result = say
        report(result, vocal=vocal, command=True)
        _finish(text, result)
    except Exception as e:
        if isinstance(e, urllib.error.HTTPError) and e.code == 429:
            report(("Лимит запросов к модели исчерпан, попробуй через минуту" if ru
                    else "Model rate limit reached, try again in a minute"), ok=False, vocal=True)
        elif isinstance(e, urllib.error.HTTPError) and e.code in (401, 403):
            report(("Модель не приняла ключ API, проверь его в настройках" if ru
                    else "Invalid model API key, check Settings > Assistant"), ok=False, vocal=True)
        else:
            report(f"{'Не получилось' if ru else 'Failed'}: {e}", ok=False)
        _finish(text, None)
    log(f"done in {time.time() - t0:.1f}s")


def write_commands_help():
    try:
        with open(HELP_FILE, "w", encoding="utf-8") as _f:
            _f.write(help_full())
    except OSError:
        pass


plugins.load(sys.modules[__name__])
usercmd.ensure_example()
write_commands_help()


def watched_files():
    """dictate.py reloads this module when any of these change (code of the agent and of the plugins)."""
    return [__file__, net_skills.__file__, plugins.__file__, usercmd.__file__] + list(plugins.files().values())


def handle_async(text):
    threading.Thread(target=handle, args=(text,), daemon=True).start()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    dry = "--dry" in sys.argv
    phrase = " ".join(a for a in sys.argv[1:] if a != "--dry").strip()
    if not phrase:
        print('Usage: python gemma_agent.py [--dry] "<phrase>"')
    else:
        handle(phrase, dry=dry)
