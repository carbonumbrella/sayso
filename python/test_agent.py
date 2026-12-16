# Offline routing tests for gemma_agent.command_route (user commands, plugins, built-ins): every side-effecting action is stubbed,
# so this checks only WHICH action and arguments a phrase maps to. Run: python test_agent.py
import sys
sys.stdout.reconfigure(encoding="utf-8")
import gemma_agent as g
# the tests assume the normal online setup, whatever this PC's settings are now ("Полностью офлайн" without a
# model silences everything): the offline mode has its own block at the end
_settings_get = g.voice_settings.get
g.voice_settings.get = lambda key, *a: False if key == "offline" else _settings_get(key, *a)
g.start_apps()  # cache the real Start menu list before _ps_out is stubbed

calls = []
for name in ["volume", "mic", "brightness", "night_light", "media", "timer", "screenshot", "telegram", "power",
             "open_settings", "window", "system_info", "power", "open_app", "close_app", "send_file", "show_file", "_key", "_audio", "_ps_out",
             "fullscreen", "optiscaler"]:
    def stub(*a, _n=name, **k):
        calls.append((_n, a, k))
        return "shot.png" if _n == "screenshot" else ("50" if _n == "_audio" else (0, "x") if _n == "_ps_out" else _n)
    setattr(g, name, stub)
for name in ["set_location", "where_am_i", "weather", "wikipedia", "web_answer", "rate"]:  # internet skills
    def stub(*a, _n=name, **k):
        calls.append((_n, a, k))
        return _n
    setattr(g.net_skills, name, stub)
g.plugins.REG["modules"]["ambilight"].ambilight = lambda p: calls.append(("ambilight", (), {})) or ("amb", False)
g.open_own_app = lambda key, name: calls.append(("own_app", (key,), {})) or ("own", False)
g.usercmd.items = lambda: []  # the user's own command file must not change routing tests
g.running_process = lambda n: "aimp" if "имп" in n or "imp" in n else None
g._paste_text = lambda t: (calls.append(("type", (t,), {})), g.note_typed())
g.rescan_apps = lambda: calls.append(("rescan_apps", (), {})) or "rescan"
g.os.startfile = lambda u: calls.append(("startfile", (u,), {}))
g.user32 = type("U", (), {
    "LockWorkStation": staticmethod(lambda: calls.append(("lock", (), {}))),
    "GetForegroundWindow": staticmethod(lambda: 1),
})()

CASES = [  # phrase, expected first call name, expected args/kwargs subset (or None)
    ("громкость двадцать пять", "volume", {"level": 25}),
    ("сделай громкость 30%", "volume", {"level": 30}),
    ("сделай громче на пять", "volume", {"step": 5}),
    ("потише", "volume", {"step": -15}),
    ("выключи звук", "volume", {"mute": True}),
    ("включи звук", "volume", {"mute": False}),
    ("яркость семьдесят пять процентов", "brightness", {"level": 75}),
    ("яркость на максимум", "brightness", {"level": 100}),
    ("сделай экран темнее на десять", "brightness", {"step": -10}),
    ("отключи микрофон", "mic", (True,)),
    ("включи микрофон", "mic", (False,)),
    ("отключи ночной свет", "night_light", (False,)),
    ("включи ночной свет", "night_light", (True,)),
    ("включи автоповорот экрана", "_key", None),
    ("разверни на полный экран", "fullscreen", None),
    ("разверни наполний экран", "fullscreen", None),  # as Whisper wrote it (dictate.log 2026-11-04)
    ("сделай на весь экран", "fullscreen", None),
    ("открой оптискейлер", "optiscaler", None),
    ("меню оптискалера", "optiscaler", None),
    ("отправь скриншот экрана в телеграм", "screenshot", None),
    ("сделай скриншот", "screenshot", None),
    ("поставь таймер на двадцать пять минут", "timer", ("set", 1500)),
    ("таймер на 30 секунд", "timer", ("set", 30)),
    ("отмени таймер", "timer", ("cancel",)),
    ("напомни через десять минут позвонить маме", "timer", ("set", 600, "Позвонить маме")),
    ("напомни через 2 часа что надо выключить духовку", "timer", ("set", 7200, "Надо выключить духовку")),
    ("пауза", "media", ("play_pause",)),
    ("следующий трек", "media", ("next",)),
    ("открой настройки блютуз", "open_settings", None),
    ("сверни все окна", "window", ("minimize_all",)),
    ("настройки подсветки", "own_app", ("ambilight",)),
    ("открой настройки подсветки", "own_app", ("ambilight",)),
    ("открой подсветку", "own_app", ("ambilight",)),
    ("настройки хаптика", "own_app", ("kbdhaptic",)),
    ("открой настройки вибрации", "own_app", ("kbdhaptic",)),
    ("настройки сейсо", "own_app", ("sayso",)),
    ("покажи настройки помощника", "own_app", ("sayso",)),
    ("включи подсветку", "ambilight", None),
    ("подсветка только кнопки", "ambilight", ()),
    ("только кнопки", "ambilight", ()),
    ("подсветка только кнопки красным", "ambilight", ()),
    ("подсветка кнопки", "ambilight", ()),
    ("подсветка кнопки красный", "ambilight", ()),
    ("сколько времени", "system_info", ("time",)),
    ("какой сегодня день", "system_info", ("date",)),
    ("сколько заряда у батареи", "system_info", ("battery",)),
    ("сколько места на диске", "system_info", ("disk",)),
    ("заблокируй компьютер", "lock", None),
    ("усыпи консоль", "power", ("sleep", 0)),
    ("отправь компьютер в сон", "power", ("sleep", 0)),
    ("отправь компьютер в гибернацию", "power", ("hibernate", 0)),
    ("выключи компьютер", "power", ("shutdown", 0)),
    ("выключи компьютер через пять минут", "power", ("shutdown", 300)),
    ("перезагрузи компьютер", "power", ("restart", 0)),
    ("отмени выключение", "power", ("cancel",)),
    ("открой ютуб", "startfile", ("https://www.youtube.com",)),
    ("открой хром", "open_app", ("chrome",)),
    ("запусти игру форза", "open_app", ("форза",)),
    ("отправь мне в телеграм файл оптискейлер", "send_file", None),
    ("отправь последнее фото в телеграм", "send_file", None),
    ("скинь мне pdf резюме", "send_file", None),
    ("найди файл оптискейлер", "show_file", None),
    ("покажи мне последний скаченный файл", "show_file", None),
    ("покажи мне последний файл в загрузках", "show_file", None),
    ("где торрент лего бэтмен", "show_file", None),
    ("открой папку видео", "open_app", None),
    ("откроемте гравити", "open_app", ("гравити",)),
    ("открой программу клауди на пк", "open_app", ("клауди",)),
    ("открой новое окно терминала", "open_app", ("terminal",)),
    ("открой проводник на рабочем столе", "open_app", None),
    ("закрой все окна проводника", "close_app", ("explorer",)),
    ("закрой диспетчер задач", "close_app", ("taskmgr",)),
    ("отправь 56 в телеграмм", "telegram", ("--message", "56")),
    ("я сейчас в бангкоке", "set_location", ("бангкоке",)),
    ("моё местоположение москва", "set_location", ("москва",)),
    ("где я", "where_am_i", ()),
    ("какая погода", "weather", ("какая погода",)),
    ("погода в казани завтра", "weather", ("погода в казани завтра",)),
    ("нужен ли зонт", "weather", ("нужен ли зонт",)),
    ("обнови список приложений", "rescan_apps", ()),
    ("какой курс рубля к доллару", "rate", ()),
    ("сколько стоит евро", "rate", ()),
    ("выключаем бинт-лайт", "ambilight", ()),
    ("выключи по цветку", "ambilight", ()),
    ("закрой аимп", "close_app", ("aimp",)),
    ("убей аимп", "close_app", ("aimp",)),
    ("выключи аимп", "close_app", ("aimp",)),
    ("включи aimp", "open_app", ("aimp",)),
    ("выключи ambient light", "ambilight", ()),
    ("курс бата к доллару", "rate", ()),
    ("что такое собака", "wikipedia", ("собака",)),
    ("кто такой бэтмен найди в интернете", "wikipedia", ("бэтмен",)),
    ("кто сейчас президент франции", "web_answer", ("кто сейчас президент франции",)),
]
MATH = [("сколько будет 22 плюс 54", "76"), ("семь на восемь", "56"), ("сто минус тридцать", "70"),
        ("двадцать пять умножить на четыре", "100"), ("корень из 144", "12"), ("10 разделить на 4", "2,5"),
        ("десять в степени миллион", "Слишком большое число"), ("открой хром", None), ("два х три", "6")]
GEMMA = ["открой какую-нибудь хрень", "как тебя зовут", "расскажи анекдот"]

bad = 0
for phrase, name, want in CASES:
    calls.clear()
    try:
        g.command_route(phrase, phrase)
    except Exception as e:
        calls.append(("EXC", (repr(e),), {}))
    got = calls[0] if calls else ("NONE", (), {})
    ok = got[0] == name and (want is None or (isinstance(want, dict) and all(got[2].get(k) == v for k, v in want.items()))
                              or (isinstance(want, tuple) and got[1][:len(want)] == want))
    bad += not ok
    print(("ok  " if ok else "FAIL"), phrase, "->", got[0], got[1], got[2])
for phrase, want in MATH:
    r = g.eval_math(phrase)
    bad += r != want
    print(("ok  " if r == want else "FAIL"), phrase, "->", r)
for phrase in GEMMA:
    calls.clear()
    r = g.command_route(phrase, phrase)
    bad += r is not None
    print(("ok  " if r is None else "FAIL"), phrase, "-> goes to Gemma" if r is None else f"-> fast {r}")

# the card's caption follows the assistant's name; a screenshot hides the card before the grab
sent = []
g.overlay_running = lambda: True
real_sock, real_get = g._ov_sock, g.voice_settings.get
g._ov_sock = type("S", (), {"sendto": staticmethod(lambda data, addr: sent.append(g.json.loads(data.decode("utf-8"))))})()
g.voice_settings.get = lambda key: "Вася" if key == "assistant_name" else real_get(key)
g.report("готово")
g.report("плохо", ok=False)
g.notify("таймер", "Таймер", kind="info")
titles = [m["title"] for m in sent]
ok = titles == ["Вася", "Вася: ошибка", "Таймер"] and sent[1]["kind"] == "error"
bad += not ok
print(("ok  " if ok else "FAIL"), "card captions ->", titles)
sent.clear()
g.hide_overlay_for_shot()
ok = [m["kind"] for m in sent] == ["hide"]
bad += not ok
print(("ok  " if ok else "FAIL"), "screenshot hides the card ->", sent)
g._ov_sock, g.voice_settings.get = real_sock, real_get

# an early-spoken first sentence (web and chat answers): "стоп" is heard at once, and a stop drops the rest
barge = []
g.on_speaking = barge.append
g.voice_settings.get = lambda key: False if key == "tts_one_speaker" else real_get(key)
calls.clear()
g.EARLY.clear()
g.EARLY["text"] = "Первое предложение."
g.speak_now("Первое предложение.")
g.time.sleep(0.2)
ok = barge == [True]
bad += not ok
print(("ok  " if ok else "FAIL"), "early voice turns the stop word listening on ->", barge)
g.stop_speaking()
calls.clear()
g.speak("Первое предложение. А это остаток ответа.")
g.time.sleep(0.2)
said = [c for c in calls if c[0] == "_ps_out" and "Say" in str(c[1])]
ok = not said and "text" not in g.EARLY
bad += not ok
print(("ok  " if ok else "FAIL"), "stop during generation: the rest is not spoken ->", said)
g.EARLY.clear()
calls.clear()
g.speak("Обычный ответ.")
g.time.sleep(0.2)
said = [c for c in calls if c[0] == "_ps_out" and "Say" in str(c[1])]
ok = len(said) == 1
bad += not ok
print(("ok  " if ok else "FAIL"), "a normal answer still speaks ->", len(said))
g.on_speaking, g.voice_settings.get = None, real_get

# "Полностью офлайн" without a model: commands only, short silent cards, nothing aloud
online_get = g.voice_settings.get
g.voice_settings.get = lambda key, *a: True if key == "offline" else {"provider": "none"} if key == "llm" else online_get(key, *a)
for phrase, want in (("купи слона", g.NO_COMMAND), ("какая погода", g.NEED_NET), ("кто такой бэтмен", g.NEED_NET),
                     ("давай поговорим", g.NO_COMMAND)):
    got = []
    real_notify, g.notify = g.notify, lambda text, *a, **k: got.append(text)
    calls.clear()
    g.handle(phrase)
    g.notify = real_notify
    said = [c for c in calls if c[0] == "_ps_out" and "Say" in str(c[1])]
    ok = got == [want] and not said
    bad += not ok
    print(("ok  " if ok else "FAIL"), f"offline, no model: {phrase} ->", got, said)
calls.clear()
g.speak("Таймер завершён")
g.time.sleep(0.2)
ok = not [c for c in calls if c[0] == "_ps_out" and "Say" in str(c[1])]
bad += not ok
print(("ok  " if ok else "FAIL"), "offline, no model: nothing is spoken")
g.voice_settings.get = online_get

# ====================================================================== EN & Bilingual Parity Tests
print("\n--- Bilingual (EN / auto / plugins / TTS) tests ---")
_en_mode = "en"
def _bilingual_get(key, *a):
    if key == "language":
        return _en_mode
    if key == "offline":
        return False
    return online_get(key, *a)

g.voice_settings.get = _bilingual_get

EN_CASES = [
    ("volume twenty five", "volume", {"level": 25}),
    ("set volume to 30%", "volume", {"level": 30}),
    ("louder by 5", "volume", {"step": 5}),
    ("quieter", "volume", {"step": -15}),
    ("mute sound", "volume", {"mute": True}),
    ("unmute", "volume", {"mute": False}),
    ("brightness seventy five percent", "brightness", {"level": 75}),
    ("brightness max", "brightness", {"level": 100}),
    ("darker by 10", "brightness", {"step": -10}),
    ("mute microphone", "mic", (True,)),
    ("unmute mic", "mic", (False,)),
    ("turn off night light", "night_light", (False,)),
    ("turn on night light", "night_light", (True,)),
    ("enable auto rotate", "_key", None),
    ("fullscreen", "fullscreen", None),
    ("send screenshot to telegram", "screenshot", None),
    ("take a screenshot", "screenshot", None),
    ("set timer for 25 minutes", "timer", ("set", 1500)),
    ("timer 30 seconds", "timer", ("set", 30)),
    ("cancel timer", "timer", ("cancel",)),
    ("remind me in 10 minutes to call mom", "timer", ("set", 600)),
    ("pause", "media", ("play_pause",)),
    ("next track", "media", ("next",)),
    ("previous track", "media", ("prev",)),
    ("open bluetooth settings", "open_settings", None),
    ("minimize all windows", "window", ("minimize_all",)),
    ("open ambilight settings", "own_app", ("ambilight",)),
    ("open kbdhaptic settings", "own_app", ("kbdhaptic",)),
    ("open sayso settings", "own_app", ("sayso",)),
    ("turn on stick lighting", "ambilight", None),
    ("buttons only red", "ambilight", ()),
    ("what time is it", "system_info", ("time",)),
    ("what day is it", "system_info", ("date",)),
    ("battery level", "system_info", ("battery",)),
    ("disk space", "system_info", ("disk",)),
    ("ram usage", "system_info", ("memory",)),
    ("cpu usage", "system_info", ("cpu",)),
    ("lock pc", "lock", None),
    ("hibernate console", "power", ("hibernate", 0)),
    ("put the computer to sleep", "power", ("sleep", 0)),
    ("shut down pc in 5 minutes", "power", ("shutdown", 300)),
    ("restart computer", "power", ("restart", 0)),
    ("cancel shutdown", "power", ("cancel",)),
    ("open youtube", "startfile", ("https://www.youtube.com",)),
    ("open chrome", "open_app", ("chrome",)),
    ("send file report to telegram", "send_file", None),
    ("find file resume", "show_file", None),
    ("open downloads folder", "open_app", None),
    ("close all explorer windows", "close_app", ("explorer",)),
    ("close task manager", "close_app", ("taskmgr",)),
    ("send 56 to telegram", "telegram", ("--message", "56")),
    ("I am in Tokyo", "set_location", None),
    ("where am I", "where_am_i", ()),
    ("what is the weather", "weather", None),
    ("weather in London tomorrow", "weather", None),
    ("do I need an umbrella", "weather", None),
    ("refresh apps list", "rescan_apps", ()),
    ("dollar exchange rate", "rate", None),
    ("close aimp", "close_app", ("aimp",)),
    ("open aimp", "open_app", ("aimp",)),
    ("what is a dog", "wikipedia", ("dog",)),
    ("who is the president of France", "web_answer", None),
]

for mode in ("en", "auto"):
    _en_mode = mode
    for phrase, name, want in EN_CASES:
        calls.clear()
        try:
            g.CTX.clear()
            g.command_route(phrase.lower(), phrase)
        except Exception as e:
            calls.append(("EXC", (repr(e),), {}))
        got = calls[0] if calls else ("NONE", (), {})
        ok = got[0] == name and (want is None or (isinstance(want, dict) and all(got[2].get(k) == v for k, v in want.items()))
                                  or (isinstance(want, tuple) and got[1][:len(want)] == want))
        bad += not ok
        if not ok:
            print(f"FAIL [{mode}] {phrase} -> {got[0]} {got[1]} {got[2]}")
print(f"ok   EN_CASES across [en, auto] ({len(EN_CASES) * 2} cases)")

_en_mode = "en"
EN_MATH = [
    ("what is 22 plus 54", "76"), ("seven times eight", "56"), ("one hundred minus thirty", "70"),
    ("twenty five multiplied by four", "100"), ("square root of 144", "12"), ("10 divided by 4", "2.5"),
    ("20 percent of 3000", "600"), ("open chrome", None),
]
for phrase, want in EN_MATH:
    r = g.eval_math(phrase.lower())
    bad += r != want
    if r != want:
        print("FAIL EN_MATH", phrase, "->", r, "want", want)
print(f"ok   EN_MATH ({len(EN_MATH)} cases)")

# Mixed auto phrase: Cyrillic triggers RU reply, Latin triggers EN reply
_en_mode = "auto"
ok = g._reply_ru("открой Steam") is True and g._reply_ru("open Steam") is False
bad += not ok
print("ok  " if ok else "FAIL", "auto mixed script ->", g._reply_ru("открой Steam"), g._reply_ru("open Steam"))

# Silero bypass on English text + russian(..., allow_en=True) pass-through + _voice_setup culture
_en_mode = "en"
g.silero_ready = lambda: True
g.on_ac = lambda: True
g.voice_settings.get = lambda k, *a: "silero" if k == "tts_engine" else ("en" if k == "language" else online_get(k, *a))
_orig_wanted = g.voice_settings.voice_loaded_wanted
g.voice_settings.voice_loaded_wanted = lambda: True
ok = (g.use_silero("Hello world") is False and g.use_silero("Привет мир") is True
      and g.russian("Hello world.", allow_en=True) == "Hello world."
      and g.russian("Hello world.", allow_en=False) == ""
      and "en-*" in g._voice_setup("Hello world"))
bad += not ok
print("ok  " if ok else "FAIL", "Silero EN bypass + LLM EN filter + SAPI setup")
g.voice_settings.voice_loaded_wanted = _orig_wanted
g.voice_settings.get = _bilingual_get

# Dictation editing EN + single-word RU protection
_en_mode = "ru"
ok = g.edit_route("space") is None and g.edit_route("copy") is None
bad += not ok
print("ok  " if ok else "FAIL", "RU single-word EN protection")

_en_mode = "en"
g.TYPED.update(hwnd=g.user32.GetForegroundWindow() if hasattr(g.user32, "GetForegroundWindow") else 1, t=g.time.time(), buf="hello foo world")
# Mock _same_window for headless unit check
_orig_same, _orig_erase = g._same_window, g._erase
g._same_window = lambda: True
g._erase = lambda n, keep: g.TYPED.update(buf=keep, last="", t=g.time.time())
calls.clear()
r1 = g.edit_route("replace foo with bar")
r2 = g.edit_route("new line")
g._same_window, g._erase = _orig_same, _orig_erase
ok = (r1 == "Replaced with 'bar'" and any(c[0] == "type" and "bar" in c[1][0] for c in calls) and r2 == "New line")
bad += not ok
print("ok  " if ok else "FAIL", "EN edit_route ->", r1, r2)

# Wake word EN match + claw_tweaks EN plugin check
import wake
ok = bool(wake.wake_re().match("Hey SaySo, volume 50")) and bool(wake.QUICK_STOP.fullmatch("stop"))
bad += not ok
print("ok  " if ok else "FAIL", "Wake EN + QUICK_STOP EN")

ct_mod = g.plugins.REG["modules"].get("claw_tweaks")
if ct_mod:
    _orig_ct = ct_mod.ct
    class _FakeCT:
        CURRENT_TDP, TDP_BOOST, TDP, TDP_BOOST_PL2, CPU_BOOST = 1, 2, 3, 4, 5
        EMULATION, CONTROLLER_MODE, HW_MOUSE, OSD, OSD_POSITION = 6, 7, 8, 9, 10
        FPS_LIMIT, REFRESH_RATE, REFRESH_RATES, FSE, AI_NOISE = 11, 12, 13, 14, 15
        LS_INSTALLED, LS_ENABLED = 16, 17
        ACT_OSD_CYCLE, ACT_OVERLAY_ONOFF, ACT_SUSPEND = 18, 19, 20
        ACT_STEAM_BIG_PICTURE, ACT_PLAYNITE, ACT_XBOX_APP, ACT_CLAWTWEAKS, ACT_LIBRARY = 21, 22, 23, 24, 25
        def get(self, fn): return "PL1:20W PL2:21W" if fn == 1 else "60 120" if fn == 13 else "60"
        def get_bool(self, fn): return False if fn in (2, 5) else True
        def get_int(self, fn, d=0): return 1
        def set_(self, fn, v): return str(v).lower() if isinstance(v, bool) else str(v)
        def extra(self, k, v): return True
        def action(self, a): return True
        def metrics(self): return {"cpuTemp": 55, "cpuWattage": 18, "fanRpm": 3200, "batteryLevel": 82, "gpuTemp": 52, "cpuUsage": 30}
        def settings(self): return {"MsiChargeLimit_On": True, "MsiChargeLimit_Pct": 80}
        def running_game(self): return {"name": "Forza", "fps": 60, "pid": 999}
    ct_mod.ct = _FakeCT()
    for phrase in ("fans max", "tdp 20 watts", "cpu boost off", "battery limit 80", "mouse mode", "hide overlay", "limit fps 40", "console status"):
        res = ct_mod.route(phrase, phrase)
        ok = res is not None and not g.re.search(r"[а-яё]", res[0], g.re.I)
        bad += not ok
        if not ok:
            print("FAIL claw_tweaks EN:", phrase, "->", res)
    ct_mod.ct = _orig_ct
    print("ok   claw_tweaks EN handlers")

g.voice_settings.get = online_get
print("TOTAL FAILED:", bad)
