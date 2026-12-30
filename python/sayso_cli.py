# SaySo helper CLI for the tray app: everything that needs Python (devices, Telegram, geocoding, models).
# Prints one JSON object on stdout. Usage: python sayso_cli.py <command> [args]
#   mics                     input devices        hw            hardware + recommended speech device
#   tg-link <token>          save token, read chat id (after /start)   tg-test   send a test message
#   secret <name>            value from stdin -> DPAPI secrets          location <city>
#   models                   models: installed, size, in use            download [key|auto]   remove <key>
#   gemma-download           Hugging Face token from stdin -> NPU server packages + Gemma model
#   match <phrase>           which user command a phrase hits (command editor test)
#   name-test <phrase>       does the wake regex accept it (name trainer)
#   claw-buttons             ClawTweaks M1/M2 now vs SaySo hotkeys      claw-buttons-set   write them (no game running)
import json, os, sys, time

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import voice_settings

def out(obj):
    print(json.dumps(obj, ensure_ascii=False))


def mics():
    """Full device names from WASAPI (MME cuts them to 31 characters); dictate.py opens the MME twin."""
    import sounddevice as sd
    apis = {i: h["name"] for i, h in enumerate(sd.query_hostapis())}
    names = []
    for d in sd.query_devices():
        if d["max_input_channels"] > 0 and "WASAPI" in apis.get(d["hostapi"], "") and d["name"].strip() not in names:
            names.append(d["name"].strip())
    default = sd.query_devices(kind="input")["name"].strip()
    return {"devices": names, "default": default}


def hw():
    return {"openvino": [], "npu": False, "gpu": "", "nvidia": False, "recommend": "CPU"}


STATE_FILE = os.path.join(HERE, "stt_state.json")  # dictate.py: the Whisper folder it has loaded, one being prepared


def stt_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def active_model():
    return stt_state().get("model", "")


def models():
    """Every optional model: installed or not, size, in use. Whisper keys as in voice_settings.WHISPER, plus gemma.
    The bool per key stays for older callers."""
    act = active_model()
    info = {}
    for key, w in voice_settings.WHISPER.items():
        d = voice_settings.whisper_dir(key)
        info[key] = {"installed": voice_settings.whisper_complete(key), "mb": w["mb"], "devices": list(w["devices"]),
                     "active": os.path.basename(d) == act, "dir": os.path.basename(d)}
    out = {k: v["installed"] for k, v in info.items()}
    out["info"] = info
    out["state"] = stt_state()
    return out


def remove(key):
    """Delete a model folder. The one dictation has loaded stays."""
    import shutil
    if key not in voice_settings.WHISPER:
        raise RuntimeError(f"unknown model {key!r}")
    d = voice_settings.whisper_dir(key)
    if os.path.basename(d) == active_model():
        raise RuntimeError(voice_settings.T("эта модель сейчас распознаёт речь: сначала выберите другую",
                                           "this speech model is currently active: switch to another one first"))
    if os.path.isdir(d):
        shutil.rmtree(d)
    return {"ok": True}


def tts_install(device="cpu"):
    """The Silero voice: <app>\\tts\\.venv (from the app's own base Python) + torch (CPU or CUDA) + silero, then the
    model downloaded and checked by one load. Progress: download_progress.json (key "silero")."""
    import shutil, subprocess, threading
    d = voice_settings.TTS_DIR
    os.makedirs(d, exist_ok=True)
    venv_py = os.path.join(d, ".venv", "Scripts", "python.exe")
    total = 2900 if device == "cuda" else 1100
    done = threading.Event()

    def watch():  # the venv and the model folder grow while pip and the download work
        while not done.wait(1):
            _progress("silero", _dir_bytes(d) // (1 << 20), total)
    threading.Thread(target=watch, daemon=True).start()
    try:
        if not os.path.exists(venv_py):
            base = getattr(sys, "_base_executable", sys.executable)
            r = subprocess.run([base, "-m", "venv", os.path.join(d, ".venv")], capture_output=True, text=True,
                               creationflags=0x08000000)
            if r.returncode:
                raise RuntimeError(voice_settings.T("не создалось окружение голоса: ", "failed to create voice venv: ") + (r.stderr or r.stdout).strip()[-300:])
        uv = shutil.which("uv") or os.path.join(HERE, "tools", "uv.exe")
        index = "https://download.pytorch.org/whl/" + ("cu126" if device == "cuda" else "cpu")

        def pip(*pkgs, extra=()):
            cmd = ([uv, "pip", "install", "--python", venv_py] if os.path.exists(uv) else
                   [venv_py, "-m", "pip", "install", "--disable-pip-version-check", "-q"]) + list(extra) + list(pkgs)
            r = subprocess.run(cmd, capture_output=True, text=True, creationflags=0x08000000)
            if r.returncode:
                raise RuntimeError(voice_settings.T("не установились пакеты голоса: ", "failed to install voice packages: ") + (r.stderr or r.stdout).strip()[-300:])
        pip("torch", extra=("--index-url", index))
        pip("silero", "omegaconf", "scipy", "num2words", "numpy")
        # the model: one load in the venv downloads it into tts\models and proves it works
        r = subprocess.run([venv_py, "-c", "import sys; sys.argv=['x','cpu']; import tts_server as t; t.load('cpu')"],
                           cwd=HERE, capture_output=True, text=True, creationflags=0x08000000, timeout=900)
        if r.returncode:
            raise RuntimeError(voice_settings.T("модель голоса не загрузилась: ", "failed to load voice model: ") + (r.stderr or r.stdout).strip()[-300:])
        with open(os.path.join(d, "installed.txt"), "w", encoding="ascii") as f:
            f.write(device)
        return {"ok": True}
    finally:
        done.set()
        try:
            os.remove(PROGRESS_FILE)
        except OSError:
            pass


def tts_load(on):
    """Silero in memory or not: voice_state.txt; the agent starts the server, here it is stopped right away."""
    import subprocess
    with open(voice_settings.VOICE_STATE, "w") as f:
        f.write("on" if on else "off")
    if on:
        import gemma_agent as g
        return {"ok": g.ensure_tts(wait=False)}
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' or Name='python.exe'\" | "
                    "? { $_.CommandLine -match 'tts_server' } | % { Stop-Process -Id $_.ProcessId -Force }"],
                   capture_output=True, creationflags=0x08000000)
    return {"ok": True}


def tts_status():
    import urllib.request
    st = {"installed": voice_settings.tts_installed(), "wanted": voice_settings.voice_loaded_wanted(),
          "ready": False, "device": "", "mb": 0}
    try:
        with urllib.request.urlopen("http://127.0.0.1:47345/health", timeout=1) as r:
            h = json.load(r)
        st.update(ready=bool(h.get("ready")), device=h.get("device", ""), error=h.get("error", ""))
    except Exception:
        pass
    try:
        with open(os.path.join(voice_settings.TTS_DIR, "installed.txt"), encoding="ascii") as f:
            st["build"] = f.read().strip()
    except OSError:
        pass
    return st


def download(key="tinyasr"):
    """Download Telegram TinyASR (en-ru-uk.tzf + tinylid.bin) from GitHub."""
    key = "tinyasr"
    dest = voice_settings.whisper_dir(key)
    if not voice_settings.whisper_complete(key):
        _download_gz_files(voice_settings.WHISPER[key]["files"], dest, key, voice_settings.WHISPER[key]["mb"])
        if not voice_settings.whisper_complete(key):
            raise RuntimeError("the model download is incomplete")
    return {"model": dest, "key": key}


def _download_gz_files(files, dest, key, total_mb):
    """Download gzip-compressed model files with progress tracking and atomic extraction."""
    import gzip, shutil, urllib.request
    os.makedirs(dest, exist_ok=True)
    total_bytes = max(1, total_mb << 20)
    done_total = 0
    try:
        for filename, url in files:
            out_path = os.path.join(dest, filename)
            if os.path.isfile(out_path):
                done_total += os.path.getsize(out_path)
                continue
            tmp_gz = out_path + ".gz.part"
            tmp_out = out_path + ".part"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "SaySo/0.3"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    with open(tmp_gz, "wb") as f:
                        while True:
                            chunk = r.read(256 * 1024)
                            if not chunk:
                                break
                            f.write(chunk)
                            done_total += len(chunk)
                            _progress(key, done_total // (1 << 20), max(1, total_bytes // (1 << 20)))
                with gzip.open(tmp_gz, "rb") as gz, open(tmp_out, "wb") as out_f:
                    shutil.copyfileobj(gz, out_f, length=1024 * 1024)
                os.replace(tmp_out, out_path)
            finally:
                for p in (tmp_gz, tmp_out):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
    finally:
        try:
            os.remove(PROGRESS_FILE)
        except OSError:
            pass


def _dir_bytes(d):
    total = 0
    for root, _, files in os.walk(d):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


PROGRESS_FILE = os.path.join(HERE, "download_progress.json")  # read by the installer and Settings while a model downloads


def _progress(key, mb, total_mb):
    try:
        with open(PROGRESS_FILE + ".tmp", "w", encoding="ascii") as f:
            json.dump({"key": key, "mb": int(mb), "total": int(total_mb)}, f)
        os.replace(PROGRESS_FILE + ".tmp", PROGRESS_FILE)
    except OSError:
        pass


def main(argv):
    cmd, args = (argv[0], argv[1:]) if argv else ("", [])
    try:
        if cmd == "mics":
            return out(mics())
        if cmd == "hw":
            return out(hw())
        if cmd == "claw-buttons":
            import claw_buttons
            return out(claw_buttons.state())
        if cmd == "claw-buttons-set":
            import claw_buttons
            return out(claw_buttons.write())
        if cmd == "models":
            return out(models())
        if cmd == "folder-apps":  # Settings "Папки с программами": what each folder gives "открой …"
            import gemma_agent as g
            res = {}
            for folder in voice_settings.get("app_folders") or []:
                names = [n for n, _ in g.folder_apps_in(folder)]
                res[folder] = {"count": len(names), "names": names, "exists": os.path.isdir(folder)}
            return out(res)
        if cmd == "download":
            return out(download(args[0] if args else "tinyasr"))
        if cmd == "setup":  # setup <full|minimal>: the installer's choice
            # every update runs this again: "minimal" turns the assistant off only on a fresh profile, never one the
            # user has turned on since (each update over a minimal install switched it off again)
            fresh = "assistant" not in voice_settings.load_raw()
            if args and (args[0] != "minimal" or fresh):
                voice_settings.put("assistant", args[0] != "minimal")
            return out({"ok": True})
        if cmd == "tts-install":
            return out(tts_install(args[0] if args else "cpu"))
        if cmd == "tts-load":
            return out(tts_load(args[0] == "on"))
        if cmd == "tts-status":
            return out(tts_status())
        if cmd == "tts-remove":
            import shutil
            tts_load(False)
            voice_settings.put("tts_engine", "windows")
            time.sleep(1)
            shutil.rmtree(voice_settings.TTS_DIR, ignore_errors=True)
            return out({"ok": not os.path.exists(voice_settings.TTS_DIR)})
        if cmd == "remove":
            return out(remove(args[0]))
        if cmd == "tg-link":
            import tg
            token = args[0].strip()
            chat, name = tg.link(token)
            voice_settings.set_secret("telegram_token", token)
            return out({"chat_id": chat, "name": name})
        if cmd == "tg-test":
            import tg
            tg.send_message(voice_settings.T("SaySo: проверка связи. Всё работает 👍",
                                             "SaySo: test message. Everything works 👍"))
            return out({"ok": True})
        if cmd == "secret":
            voice_settings.set_secret(args[0], sys.stdin.read().strip())
            return out({"ok": True})
        if cmd == "location":
            import net_skills
            return out({"text": net_skills.set_location(" ".join(args))})
        if cmd == "match":
            import commands
            hit = commands.match(" ".join(args).lower())
            return out({"command": hit[0] if hit else None, "tail": hit[1] if hit else ""})
        if cmd == "help-gen":
            import gemma_agent as g
            g.write_commands_help()
            return out({"ok": True})
        if cmd == "llm-test":  # the model chosen in Settings answers a short prompt
            import time, urllib.request
            import gemma_agent as g
            if g.provider() == "none":
                return out({"error": voice_settings.T("выбрано «Без модели»", "'No model' is selected")})
            t0 = time.time()
            prompt = voice_settings.T("Ответь одним словом: работает", "Reply with one word: ok")
            body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": 10,
                    "temperature": 0}
            with urllib.request.urlopen(g.llm_request(body), timeout=90) as r:
                text = json.load(r)["choices"][0]["message"]["content"].strip()
            return out({"text": text, "seconds": round(time.time() - t0, 1)})
        if cmd == "name-test":
            import wake
            m = wake.wake_re().match(" ".join(args))
            return out({"wake": bool(m), "command": m.group(1) if m else ""})
        return out({"error": f"unknown command {cmd!r}"})
    except Exception as e:
        return out({"error": str(e)})


if __name__ == "__main__":
    main(sys.argv[1:])
    sys.stdout.flush()
    os._exit(0)  # a download given up on still has its threads (hf_xet): do not wait for them
