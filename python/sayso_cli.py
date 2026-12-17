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
    info = {"openvino": [], "npu": False, "gpu": "", "nvidia": False}
    try:
        import openvino as ov
        core = ov.Core()
        info["openvino"] = core.available_devices
        info["npu"] = "NPU" in info["openvino"]
        if "GPU" in info["openvino"]:
            info["gpu"] = core.get_property("GPU", "FULL_DEVICE_NAME")
    except Exception as e:
        info["error"] = repr(e)
    try:
        import subprocess
        r = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=5)
        info["nvidia"] = r.returncode == 0 and "GPU" in r.stdout
    except Exception:
        pass
    # NPU first (low power, frees the GPU for games), then an Intel GPU via OpenVINO, else the CPU.
    # NVIDIA via faster-whisper is not bundled yet: an NVIDIA-only PC uses the CPU path.
    info["recommend"] = "NPU" if info["npu"] else "GPU" if "intel" in info["gpu"].lower() else "CPU"
    return info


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
    g = voice_settings.gemma_dir()
    info["gemma"] = {"installed": g is not None, "mb": 3300, "devices": ["NPU"], "dir": os.path.basename(g or ""),
                     "active": g is not None and voice_settings.get("llm").get("provider") == "npu"}
    out = {k: v["installed"] for k, v in info.items()}
    out["info"] = info
    out["state"] = stt_state()
    return out


def remove(key):
    """Delete a model folder (and its compiled NPU cache). The one dictation has loaded stays."""
    import shutil
    if key == "gemma":
        d = voice_settings.gemma_dir()
        if not d:
            return {"ok": True}
        if voice_settings.get("llm").get("provider") == "npu":
            raise RuntimeError(voice_settings.T("Gemma выбрана на вкладке «Помощник»: сначала выберите там другой вариант",
                                               "Gemma is active on the Assistant tab: select another option there first"))
        shutil.rmtree(d)
        return {"ok": True}
    if key not in voice_settings.WHISPER:
        raise RuntimeError(f"unknown model {key!r}")
    d = voice_settings.whisper_dir(key)
    if os.path.basename(d) == active_model():
        raise RuntimeError(voice_settings.T("эта модель сейчас распознаёт речь: сначала выберите другую",
                                           "this speech model is currently active: switch to another one first"))
    if os.path.isdir(d):
        shutil.rmtree(d)
    cache = os.path.join(HERE, "npu_cache", os.path.basename(d))
    if os.path.isdir(cache):
        shutil.rmtree(cache, ignore_errors=True)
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


def gemma_download(token):
    """Gemma for the NPU server: its packages, then the gated model with the user's own Hugging Face token
    (the user accepted Google's license on the model page). The token is used once and not stored."""
    import importlib.util, subprocess
    if not token:
        raise RuntimeError(voice_settings.T("вставьте токен Hugging Face", "paste your Hugging Face token"))
    if not all(importlib.util.find_spec(m) for m in ("fastapi", "uvicorn", "pydantic")):
        req = os.path.join(HERE, "requirements-npu.txt")
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r", req],
                           capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(voice_settings.T("не установились пакеты сервера: ", "failed to install server packages: ") + (r.stderr or r.stdout).strip()[-300:])
    dest = os.path.join(HERE, voice_settings.GEMMA_REPO.split("/")[1])
    try:
        snapshot_watched(voice_settings.GEMMA_REPO, dest, "gemma", 3300, token=token)  # resumes a partial download
    except FetchError as e:
        if e.kind == "GatedRepoError":  # (also what a wrong token gets: the gated files answer 401 as "no access")
            raise RuntimeError(voice_settings.T(
                "нет доступа: проверьте токен и примите лицензию Gemma на странице модели тем же аккаунтом",
                "access denied: check your token and accept the Gemma license on its model page with the same account"))
        if e.status == 401:
            raise RuntimeError(voice_settings.T("токен не подошёл", "invalid token"))
        raise
    if not voice_settings.gemma_dir():
        raise RuntimeError(voice_settings.T("модель скачалась не полностью, запустите загрузку ещё раз",
                                           "model download is incomplete, run download again"))
    return {"model": dest}


def download(key="auto"):
    """A speech model by catalog key; "auto" (the installer) = the one setting stt_model wants on this PC's device."""
    if key not in voice_settings.WHISPER:
        key = voice_settings.whisper_key(voice_settings.get("stt_model"), hw()["recommend"])
    dest = voice_settings.whisper_dir(key)
    if not voice_settings.whisper_complete(key):
        url = voice_settings.WHISPER[key].get("url")
        if url:
            _download_zip(url, dest, key, voice_settings.WHISPER[key]["mb"])
        else:
            repo = voice_settings.WHISPER[key].get("repo")
            if not repo:
                raise RuntimeError("no download source configured for " + key)
            snapshot_watched(repo, dest, key, voice_settings.WHISPER[key]["mb"])
        if not voice_settings.whisper_complete(key):
            raise RuntimeError("the model download is incomplete")
    return {"model": dest, "key": key}


def _download_zip(url, dest, key, total_mb):
    """Download a model .zip archive (e.g. from GitHub Releases) with progress tracking and extract it."""
    import tempfile, urllib.request, zipfile
    os.makedirs(dest, exist_ok=True)
    tmp_zip = os.path.join(tempfile.gettempdir(), f"sayso_{key}.zip")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "SaySo/0.3"})
        with urllib.request.urlopen(req, timeout=60) as r:
            total = int(r.headers.get("Content-Length") or (total_mb << 20))
            done_bytes = 0
            with open(tmp_zip, "wb") as f:
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    done_bytes += len(chunk)
                    _progress(key, done_bytes // (1 << 20), max(1, total // (1 << 20)))
        with zipfile.ZipFile(tmp_zip, "r") as zf:
            zf.extractall(dest)
    finally:
        for p in (tmp_zip, PROGRESS_FILE):
            try:
                os.remove(p)
            except OSError:
                pass


def prepare():
    """Installer step after the download: compile the model dictation starts with for the NPU now (~80 s the first
    time on the Claw), so the first start and the wizard's mic test do not wait for it. Same device rule and cache
    folders as dictate.py; turbo for the NPU starts on small (compiled in the background later), so small is it."""
    dev = (voice_settings.get("stt_device") or "auto").upper()
    if dev == "AUTO":
        dev = hw()["recommend"]
    if dev != "NPU":
        return {"skipped": dev}
    key = voice_settings.whisper_key(voice_settings.get("stt_model"), "NPU")
    if key == "turbo-npu":
        return {"skipped": "turbo-npu"}
    if not voice_settings.whisper_complete(key):
        return {"skipped": key}
    model = voice_settings.whisper_dir(key)
    cache = os.path.join(HERE, "npu_cache", os.path.basename(model))
    t = time.time()
    if voice_settings.WHISPER[key].get("engine") == "gigaam":
        import gigaam_stt
        gigaam_stt.GigaAMPipeline(model, "NPU", cache_dir=cache)
    else:
        import openvino_genai as og
        og.WhisperPipeline(model, "NPU", CACHE_DIR=cache)
    return {"prepared": key, "seconds": round(time.time() - t, 1)}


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


SLOW = (
    "модель качается слишком медленно: huggingface.co почти не отдаёт файлы. Возможно, для скачивания "
    "потребуется VPN. Запустите загрузку ещё раз, скачанное сохранится",
    "model download stalled: huggingface.co is responding too slowly. A VPN may be required; retry to resume.")


def snapshot_watched(repo, dest, key="", total_mb=0, token=None, window=90, min_rate=30_000):
    """snapshot_download (it resumes: files already there are kept) that does not hang. Without a VPN (Russia, 2026-11)
    only the hf_xet transfer crawls at ~1 KB/s; plain HTTP from huggingface.co ran at full speed there (244 MB in 36 s),
    so the child process downloads with xet off. A crawl still ends the try instead of hanging the installer.
    (hf-mirror.com was tried: huggingface_hub fails on it, its API redirects back to huggingface.co.)
    Progress: download_progress.json."""
    try:
        res = _fetch_watched(repo, dest, "https://huggingface.co", token, key, total_mb, window, min_rate)
        if res == "slow":
            raise RuntimeError(voice_settings.T(*SLOW))
        if res is not None:
            raise res
    finally:
        try:
            os.remove(PROGRESS_FILE)
        except OSError:
            pass


class FetchError(RuntimeError):
    def __init__(self, msg, kind="", status=0):
        super().__init__(msg)
        self.kind, self.status = kind, status


def _fetch_watched(repo, dest, endpoint, token, key, total_mb, window, min_rate):
    """One snapshot_download in a child process: None when done, "slow" when it crawled (killed), else the error."""
    import subprocess
    p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "_fetch", repo, dest, endpoint],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         creationflags=0x08000000)
    p.stdin.write((token or "").encode())
    p.stdin.close()
    mark, at = _dir_bytes(dest), time.time()
    while p.poll() is None:
        time.sleep(1)
        now = _dir_bytes(dest)
        _progress(key, now // (1 << 20), total_mb)
        if time.time() - at >= window:
            if now - mark < min_rate * window:
                p.kill()
                p.wait()
                return "slow"
            mark, at = now, time.time()
    try:
        res = json.loads(p.stdout.read().decode("utf-8").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return FetchError(voice_settings.T(f"загрузка оборвалась (код {p.returncode})",
                                           f"download aborted (code {p.returncode})"))
    return None if res.get("ok") else FetchError(res.get("error", ""), res.get("kind", ""), res.get("status", 0))


def _fetch_child(repo, dest, endpoint):
    # plain HTTP: files grow in place (.cache\...\*.incomplete), so the progress and the crawl check can see them;
    # hf_xet assembles them in its own cache out of sight
    os.environ["HF_HUB_DISABLE_XET"] = "1"
    from huggingface_hub import snapshot_download
    token = sys.stdin.read().strip() or None
    try:
        snapshot_download(repo, local_dir=dest, token=token, endpoint=endpoint)
        out({"ok": True})
    except Exception as e:
        out({"error": str(e), "kind": type(e).__name__,
             "status": getattr(getattr(e, "response", None), "status_code", 0) or 0})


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
        if cmd == "gemma-download":  # token on stdin, never on the command line
            return out(gemma_download(sys.stdin.read().strip()))
        if cmd == "_fetch":  # internal: one download try, see snapshot_watched
            return _fetch_child(*args[:3])
        if cmd == "folder-apps":  # Settings "Папки с программами": what each folder gives "открой …"
            import gemma_agent as g
            res = {}
            for folder in voice_settings.get("app_folders") or []:
                names = [n for n, _ in g.folder_apps_in(folder)]
                res[folder] = {"count": len(names), "names": names, "exists": os.path.isdir(folder)}
            return out(res)
        if cmd == "prepare":
            return out(prepare())
        if cmd == "download":
            return out(download(args[0] if args else "auto"))
        if cmd == "setup":  # setup <full|minimal> <auto|gigaam-v4|turbo>: the installer's choices
            # every update runs this again: "minimal" turns the assistant off only on a fresh profile, never one the
            # user has turned on since (each update over a minimal install switched it off again)
            fresh = "assistant" not in voice_settings.load_raw()
            if args[0] != "minimal" or fresh:
                voice_settings.put("assistant", args[0] != "minimal")
            if len(args) > 1 and args[1] in ("gigaam-v4", "turbo", "small"):  # auto keeps the user's earlier choice
                voice_settings.put("stt_model", "gigaam-v4" if args[1] == "small" else args[1])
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
            if not g.gemma_on():
                return out({"error": voice_settings.T("Gemma выгружена: включите её на вкладке «Основное»",
                                                      "Gemma is unloaded: enable it on the General tab")})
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
