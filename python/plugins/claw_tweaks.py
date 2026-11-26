# ClawTweaks plugin: the MSI Claw quick settings by voice (fans, TDP and power presets, CPU boost, charge limit,
# controller mode, in-game overlay, FPS limit, refresh rate, game pause/end, full screen experience, AI noise
# cancellation, Lossless Scaling, launchers, sensors). Talks to the ClawTweaks helper through _claw_ipc.
# A phrase is read as action + object + value, so the user does not have to remember exact wording:
# "убери фпс", "спрячь оверлей" and "выключи мониторинг" are the same command. Registers nothing on a PC
# without ClawTweaks.
import json, importlib, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import _claw_ipc as ct
importlib.reload(ct)  # dictate.py reloads plugins on file change, the helper module must follow

ABOUT = "MSI Claw через ClawTweaks: вентиляторы, мощность (TDP), буст, лимит заряда, мышь или геймпад, оверлей, лимит FPS, пауза игры, датчики"
ABOUT_EN = "MSI Claw via ClawTweaks: fans, TDP power, boost, charge limit, mouse/gamepad, overlay, FPS cap, game pause, sensors"

A = None  # the agent module

# PL1 only (PL2 = PL1 + 1), or (PL1, PL2) for the separate PL2 mode
PRESETS = {"eco": (8, ("эко", "eco")), "medium": (15, ("средний", "balanced")),
           "high": (30, ("высокая производительность", "high performance")), "turbo": ((30, 37), ("турбо", "turbo"))}
OSD_LEVELS = {8: ("базовый", "basic"), 1: ("минимальный", "minimal"), 2: ("компактный", "compact"),
              3: ("расширенный", "extended"), 4: ("полный", "full")}
POS_NAMES = {1: ("слева вверху", "top left"), 2: ("вверху по центру", "top center"), 3: ("справа вверху", "top right"),
             4: ("слева внизу", "bottom left"), 5: ("внизу по центру", "bottom center"), 6: ("справа внизу", "bottom right")}


def _is_ru(p):
    if A and hasattr(A, "_reply_ru"):
        return A._reply_ru(p)
    return bool(re.search(r"[а-яё]", p, re.I))


# --- words ---------------------------------------------------------------------------------------------
OFF = (r"\b(?:выключи|выключай|отключи|отключай|выруби|убери|убрать|скрой|спрячь|деактивир|сними|сбрось)\w*|\bбез\b|"
       r"\b(?:turn off|switch off|disable|hide|remove|clear|reset|unlimit|stop)\b|\boff\b|\bwithout\b")
ON = (r"\b(?:включи|включай|вруби|запусти|активируй|покажи|показывай|верни|открой|дай|поставь|сделай|установи|выстави)\w*|"
      r"\b(?:turn on|switch on|enable|show|activate|set|put|open|launch|start|make)\b|\bon\b")
ASK = (r"\b(?:сколько|какой|какая|какое|какие|каков\w*|скажи|узнай|статус|насколько|проверь|ли)\b|\bчто с\b|"
       r"\b(?:what is|what's|how many|how much|how hot|status|check|tell me)\b")

FAN = r"вентилятор|кулер|обдув|охлажд|охлади|вертушк|продув|\bfan"
FAN_MAX = r"максим|на полную|на всю|полн\w* (?:мощ|скор|обор)|\bтурбо|\b100\b|\bсто\b|сильн|громч|продуй|продув|охлади|\bmax(?:imum)?\b|\bfull\b|\bhundred\b"
FAN_AUTO = r"авто|обычн|стандарт|норм|как было|по умолчан|тише|тих|сброс|верни|\bauto\b|\bnormal\b|\bdefault\b|\bquiet\b"
POWER = r"тдп|\btdp\b|ти ?ди ?пи|тэ ?дэ ?пэ|мощност|\bватт|\bвт\b|\bwatts?\b|\bpower\b|энергопотреблен|потреблен"
ECO = (r"\bэко\w*|\beco\b|энергосбереж|тих\w* режим|режим тиш|для батаре|батаре\w* дольше|дольше от батаре|"
       r"минимальн\w* (?:мощн|режим|производительн)|quiet mode|power saver|battery saver mode")
MEDIUM = (r"средн\w* (?:режим|мощн|тдп|ти ?ди ?пи|производительн|уровен)|(?:режим|тдп|мощност\w*) средн|"
          r"баланс|сбалансир|обычн\w* режим|стандартн\w* режим|balanced mode|medium power|standard mode")
MAX_SAVING = (r"максимальн\w* (?:эконом|энергосбереж)|макс\w* эконом|эконом\w* (?:по максимуму|на максимум)|"
              r"самый экономн|самая экономн|экономн\w* по максимуму|max(?:imum)? (?:power )?saving|extreme battery saver")
SAVING = {"tdp": 8, "hz": 48, "fps": 48, "brightness": 10}
HIGH = (r"(?:высок\w*|максимальн\w*|полн\w*|всю) (?:производительн|мощн)|производительн\w* режим|режим производительн|"
        r"игров\w* режим|на полную мощн|\bperformance|перформанс|high performance|gaming mode")
TURBO = r"турбо|\bturbo|выжми"
BOOST = r"буст|boost"
CHARGE = r"заряд|заряж|батаре|аккумулятор|\bcharge|\bbattery"
CHARGE_LIMIT = r"огранич|лимит|береги|сбереги|бережн|защит|не больше|до \d+|до (?:восьмидесят|девяност|семидесят|шестидесят|пятидесят)|\blimit|\bcap\b|\bprotect"
CHARGE_FULL = r"до конца|полностью|до (?:100|ста)\b|(?:сними|убери|отключи|выключи)\w* (?:лимит|огранич)|без (?:лимит|огранич)|\bfull\b|to 100|no limit|remove limit"
MOUSE = r"\bмыш|\bмышк|курсор|режим рабочего стола|десктоп|\bmouse\b|\bdesktop mode\b|\bcursor\b"
INPUT = r"режим\w* (?:управлени|ввода|контроллер|геймпад)|input mode|controller mode"
PAD = r"геймпад|гейм ?пад|геймпат|гимпат|джойстик|контроллер|gamepad|controller|joystick"
EXT_PAD = r"внешн\w* (?:геймпад|гейм ?пад|контроллер|джойстик)|external (?:gamepad|controller)"
OSD = (r"оверле|[оаэеуі]верл|everly|overlay|\bосд\b|\bosd\b|счетчик\w* (?:фпс|кадр)|мониторинг|\bфпс\b|\bfps\b|"
       r"статистик\w* (?:фпс|игр|на экран)|показател\w* на экран|fps counter|stats")
FPS_ASK = r"(?:сколько|какой|какая|какие)\s+(?:сейчас\s+)?(?:фпс|fps|кадр)|фпс сейчас|(?:what|how many|current)\s+(?:is\s+the\s+)?fps|fps now"
FPS_LIMIT = (r"(?:огранич\w*|лимит\w*|предел\w*|потолок|залоч\w*|зафиксир\w*)\s+(?:\w+\s+)?(?:фпс|fps|кадр)|"
             r"(?:фпс|fps|кадр\w*)\s+(?:до|не больше|на)\s+\S+|"
             r"(?:limit|cap|lock)\s+(?:\w+\s+)?fps|fps\s+(?:limit|cap)\b|"
             r"(?:частот\w*\s+кадр\w*|фпс|fps)\s+\d+|\bкадр\w*\s+\d+|\d+\s+(?:кадр|фпс|fps)")
GAME = r"\bигр[уаеыоой]*\b|\bигрушк|\bgame\b"
FREEZE = r"замороз|заморож|пауз|приостанов|останови|\bfreeze\b|\bpause\b|\bsuspend\b"
UNFREEZE = r"размороз|разморож|продолж|возобнов|сними\b.*пауз|сними\b.*стоп|с паузы|\bunfreeze\b|\bresume\b|\bunpause\b|\bcontinue\b"
KILL = (r"\b(?:заверши|закрой|убей|выруби|прибей|выкинь)\w*\s+(?:\w+\s+)?игр|игра завис|зависш\w* игр|игра не отвеча|"
        r"\b(?:kill|close|quit|terminate|end|force close)\s+(?:the\s+)?game\b|game (?:froze|is frozen|not responding)")
FSE = (r"полноэкранн\w* (?:режим|интерфейс|xbox|иксбокс)|режим консоли|консольн\w* режим|(?:xbox|иксбокс)[ -]режим|"
       r"режим (?:xbox|иксбокс)|\bfse\b|full ?screen experience")
NOISE = r"шумодав|шумоподав|подавлени\w* шум|шумопод|\bnoise\s*cancel|\bai noise\b"
LOSSLESS = r"lossless|лос+лес|лослесс|лоселес|лосслес"
KEYBOARD = r"(?:экранн|сенсорн|виртуальн)\w* клавиатур|(?:покажи|вызови|открой|дай)\w* клавиатур|(?:on-?screen|touch|virtual) keyboard"
TEMP = r"температур|градус|горяч|нагрел|нагре[вт]|перегре|\btemp(?:erature)?\b|\bdegrees\b|\bhow hot\b"
HW = r"процессор|консол|чип|ядр|приставк|железк|желез|\bcpu\b|видеокарт|\bгпу\b|\bgpu\b|клав\b|девайс|устройств|\bdevice\b|\bconsole\b|\bclaw\b"
STATUS = (r"(?:состояни|статус|сводк|отчет)\w* (?:консоли|железа|системы|клав|приставки)|как (?:там )?консоль|"
          r"(?:console|system|claw|hardware)\s+status|how is (?:the )?(?:console|claw)")
REFRESH = r"частот\w* (?:экрана|обновлени|кадров экрана)|герц|\bгц\b|refresh rate|\bhz\b|hertz"
LAUNCH = [(r"big picture|биг ?пикчер|бигпикчер", ct.ACT_STEAM_BIG_PICTURE, ("Steam Big Picture", "Steam Big Picture")),
          (r"playnite|плейнайт", ct.ACT_PLAYNITE, ("Playnite", "Playnite")),
          (r"(?:приложени\w*|апп?) (?:xbox|иксбокс)|xbox app", ct.ACT_XBOX_APP, ("приложение Xbox", "Xbox app")),
          (r"(?:клав|клоу|claw|кло)\s*твикс|clawtweaks|клавтвикс|клотвикс", ct.ACT_CLAWTWEAKS, ("ClawTweaks", "ClawTweaks")),
          (r"библиотек\w* игр|game library", ct.ACT_LIBRARY, ("библиотеку игр", "game library"))]

# --- numbers -------------------------------------------------------------------------------------------
_UNITS = {"ноль": 0, "один": 1, "одна": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5, "пяти": 5,
          "шесть": 6, "шести": 6, "семь": 7, "семи": 7, "восемь": 8, "восьми": 8, "девять": 9, "девяти": 9,
          "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9}
_TEENS = {"десять": 10, "десяти": 10, "одиннадцать": 11, "двенадцать": 12, "двенадцати": 12, "тринадцать": 13,
          "четырнадцать": 14, "пятнадцать": 15, "пятнадцати": 15, "шестнадцать": 16, "семнадцать": 17,
          "восемнадцать": 18, "девятнадцать": 19,
          "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
          "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"двадцать": 20, "двадцати": 20, "тридцать": 30, "тридцати": 30, "сорок": 40, "сорока": 40,
         "пятьдесят": 50, "пятидесяти": 50, "шестьдесят": 60, "шестидесяти": 60, "семьдесят": 70,
         "семидесяти": 70, "восемьдесят": 80, "восьмидесяти": 80, "девяносто": 90, "девяноста": 90,
         "сто": 100, "ста": 100,
         "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
         "eighty": 80, "ninety": 90, "hundred": 100}


def numbers(p):
    """Numbers in a phrase, digits or words: 'двадцать пять' / 'twenty five' -> 25."""
    out, words, i = [], re.findall(r"\d+|[а-яa-z]+", p), 0
    while i < len(words):
        w = words[i]
        if w.isdigit():
            out.append(int(w))
        elif w in _TENS:
            n = _TENS[w]
            if n < 100 and i + 1 < len(words) and words[i + 1] in _UNITS:
                n, i = n + _UNITS[words[i + 1]], i + 1
            out.append(n)
        elif w in _TEENS:
            out.append(_TEENS[w])
        elif w in _UNITS:
            out.append(_UNITS[w])
        i += 1
    return out


def norm(p):
    p = p.lower().replace("ё", "е")
    p = re.sub(r"(\d)\s*%", r"\1 процентов", p)
    return re.sub(r"\s+", " ", re.sub(r"[^\w%\s-]", " ", p)).strip()


def has(rx, p):
    return re.search(rx, p) is not None


def _no_answer(ru):
    return ("ClawTweaks не отвечает, проверь, что он запущен" if ru
            else "ClawTweaks is not responding, check that it is running"), False


def n_(n, one, few, many, en_unit=None, ru=True):
    """Formats number with Russian plural or English unit."""
    if not ru and en_unit is not None:
        v = int(n) if isinstance(n, float) and n.is_integer() else n
        return f"{v} {en_unit}"
    if isinstance(n, float) and not n.is_integer():
        return f"{n} {few}"
    n = int(n or 0)
    k = abs(n) % 100
    form = many if 11 <= k <= 14 else one if k % 10 == 1 else few if 2 <= k % 10 <= 4 else many
    return f"{n} {form}"


DEG, PCT, WATT = ("градус", "градуса", "градусов"), ("процент", "процента", "процентов"), ("ватт", "ватта", "ватт")
RPM, FPS = ("оборот", "оборота", "оборотов"), ("кадр", "кадра", "кадров")


# --- handlers: each returns (reply, speak) or None -------------------------------------------------------
def fans(p, ru=True):
    if not has(FAN, p):
        return None
    if has(r"оборот|скорост|как крут|громко ли|шумят|\bspeed\b|\brpm\b", p) or (has(ASK, p) and not has(ON, p)):
        m = ct.metrics()
        if not m:
            return _no_answer(ru)
        if ru:
            full = " (на максимуме)" if (m.get("fanRpm") or 0) >= 7000 else ""
            return (f"Вентиляторы: {n_(m.get('fanRpm', 0), *RPM)} в минуту{full}" if m.get('fanRpm') else "Вентиляторы сейчас стоят"), True
        full = " (max)" if (m.get("fanRpm") or 0) >= 7000 else ""
        return (f"Fans: {m.get('fanRpm', 0)} RPM{full}" if m.get('fanRpm') else "Fans are currently idle"), True
    if has(OFF, p) or has(FAN_AUTO, p):
        return (("Вентиляторы в автоматическом режиме" if ru else "Fans set to automatic"), False) if ct.extra("MsiFanFullBlast", "off") else _no_answer(ru)
    if has(FAN_MAX, p) or has(ON, p):
        return (("Вентиляторы на максимуме" if ru else "Fans set to maximum speed"), False) if ct.extra("MsiFanFullBlast", "on") else _no_answer(ru)
    return None


PL1_MAX, PL2_MAX = 30, 37
PL_WORD = r"\bp[\s-]?l(?=[\s\d-]|$)|\bпл(?=[\s\d-]|$)|\bп[еэи][\s-]?[еэ]?л[ьл]?(?=[\s\d-]|$)"
PL_ORDINAL = {1: r"перв\w* лимит|first limit", 2: r"втор\w* лимит|second limit"}


def pl_values(p):
    """{1: PL1, 2: PL2, 0: one-slider value} said with "PL"."""
    s = re.sub(PL_WORD, " pl ", p).replace("-", " ")
    for k, rx in PL_ORDINAL.items():
        s = re.sub(rx, f" pl {k} ", s)
    out = {}
    for seg in s.split(" pl ")[1:]:
        nums = numbers(re.sub(r"\b(one|two)\b", lambda m: "1" if m.group(1) == "one" else "2", seg))[:2]
        if len(nums) == 2 and nums[0] in (1, 2):
            out[nums[0]] = nums[1]
        elif len(nums) == 2:
            out[1], out[2] = nums
        elif nums and 100 <= nums[0] <= 999 and str(nums[0])[0] in "12":
            out[int(str(nums[0])[0])] = int(str(nums[0])[1:])
        elif nums and 1000 <= nums[0] <= 9999:
            out[1], out[2] = divmod(nums[0], 100)
        elif nums:
            out[0] = nums[0]
    return out


def _limits():
    """(PL1, PL2) the helper applies now, None when it does not answer."""
    m = re.search(r"PL1:(\d+)W PL2:(\d+)W", ct.get(ct.CURRENT_TDP) or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def _say_limits(lead="", ru=True):
    lim = _limits()
    if not lim:
        return _no_answer(ru)
    if ru:
        return f"{lead}PL1 {n_(lim[0], *WATT)}, PL2 {n_(lim[1], *WATT)}", False
    return f"{lead}PL1 {lim[0]} W, PL2 {lim[1]} W", False


def _set_tdp(w, label="", ru=True):
    if not 5 <= w <= PL1_MAX:
        return (f"Мощность можно от 5 до {PL1_MAX} ватт" if ru else f"Power can be set from 5 to {PL1_MAX} watts"), False
    if ct.set_(ct.TDP_BOOST, False) is None or ct.set_(ct.TDP, w) is None:
        return _no_answer(ru)
    lead = (f"Режим {label}: " if ru else f"{label.capitalize()} mode: ") if label else ""
    return _say_limits(lead, ru=ru)


def _set_pair(pl1, pl2, ru=True):
    if not 5 <= pl1 <= PL1_MAX:
        return (f"PL1 можно от 5 до {PL1_MAX} ватт" if ru else f"PL1 can be set from 5 to {PL1_MAX} watts"), False
    if not pl1 < pl2 <= PL2_MAX:
        return (f"PL2 должен быть больше PL1 и не выше {PL2_MAX} ватт" if ru else f"PL2 must exceed PL1 and be at most {PL2_MAX} watts"), False
    for fn, v in ((ct.TDP_BOOST, True), (ct.TDP, pl1), (ct.TDP_BOOST_PL2, pl2)):
        if ct.set_(fn, v) is None:
            return _no_answer(ru)
    return _say_limits(ru=ru)


def _set_preset(key, ru=True):
    w, labels = PRESETS[key]
    label = labels[0] if ru else labels[1]
    if isinstance(w, tuple):
        msg, ok = _set_pair(*w, ru=ru)
        lead = f"Режим {label}: {msg}" if ru else f"{label.capitalize()} mode: {msg}"
        return (lead if msg.startswith("PL1 ") else msg), ok
    return _set_tdp(w, label, ru=ru)


def _saving_file():
    return os.path.join(A.voice_settings.USER_DIR, "claw_max_saving.json")


POWER_MODES = {
    "961cc777-2547-4f9d-8174-7d86181b8a7a": ("эффективность", "best power efficiency"),
    "00000000-0000-0000-0000-000000000000": ("баланс", "balanced"),
    "ded574b5-45a0-4f42-8737-46345c09c238": ("производительность", "best performance"),
}
EFFICIENCY = "961cc777-2547-4f9d-8174-7d86181b8a7a"


def _power_mode(guid=None):
    return A.power_mode(guid) if hasattr(A, "power_mode") else None


def _brightness_now():
    rc, out = A._ps_out("(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightness).CurrentBrightness")
    return int(out) if rc == 0 and out.strip().isdigit() else None


def max_saving(p, ru=True):
    """One phrase, four settings; 'выключи максимальную экономию' / 'turn off max saving' restores saved values."""
    if not has(MAX_SAVING, p):
        return None
    if has(OFF, p) or has(r"\bотмен\w*|\bзаверш\w*|\bхватит\b|\bпрекрат\w*|\bcancel\b|\brestore\b", p):
        return _saving_off(ru=ru)
    try:
        if not os.path.exists(_saving_file()):
            before = {"boost": ct.get_bool(ct.TDP_BOOST), "tdp": ct.get_int(ct.TDP), "cpu_boost": ct.get_bool(ct.CPU_BOOST),
                      "pl2": ct.get_int(ct.TDP_BOOST_PL2), "hz": ct.get_int(ct.REFRESH_RATE),
                      "fps": ct.get_int(ct.FPS_LIMIT, 0), "brightness": _brightness_now(), "power_mode": _power_mode()}
            with open(_saving_file(), "w", encoding="utf-8") as f:
                json.dump(before, f)
    except Exception as e:
        A.log(f"max saving: could not keep the old values: {e!r}")
    done = []
    if ct.set_(ct.TDP_BOOST, False) is not None and ct.set_(ct.TDP, SAVING["tdp"]) is not None:
        done.append(f"{SAVING['tdp']} ватт" if ru else f"{SAVING['tdp']} W")
    if ct.set_(ct.CPU_BOOST, False) is not None:
        done.append("буст выключен" if ru else "boost off")
    rates = [int(x) for x in re.findall(r"\d+", ct.get(ct.REFRESH_RATES) or "")]
    hz = SAVING["hz"] if SAVING["hz"] in rates else min(rates) if rates else None
    if hz and ct.set_(ct.REFRESH_RATE, hz) is not None:
        done.append(f"{hz} герц" if ru else f"{hz} Hz")
    if ct.set_(ct.FPS_LIMIT, SAVING["fps"]) is not None:
        done.append(f"лимит {SAVING['fps']} кадров" if ru else f"{SAVING['fps']} FPS cap")
    try:
        A.brightness(level=SAVING["brightness"])
        done.append(f"яркость {SAVING['brightness']}" if ru else f"brightness {SAVING['brightness']}")
    except Exception as e:
        A.log(f"max saving: brightness failed: {e!r}")
    if _power_mode(EFFICIENCY):
        done.append("режим Windows: эффективность" if ru else "Windows power: efficiency")
    if not done:
        return _no_answer(ru)
    return ("Максимальная экономия: " if ru else "Maximum power saving: ") + ", ".join(done), False


def _saving_off(ru=True):
    try:
        with open(_saving_file(), encoding="utf-8") as f:
            b = json.load(f)
    except (OSError, ValueError):
        return ("Максимальная экономия не включена, возвращать нечего" if ru
                else "Max power saving is not active"), False
    done = []
    if b.get("tdp"):
        if b.get("boost") and b.get("pl2"):
            ok = all(ct.set_(fn, v) is not None for fn, v in ((ct.TDP_BOOST, True), (ct.TDP, b["tdp"]), (ct.TDP_BOOST_PL2, b["pl2"])))
            label = f"{b['tdp']}/{b['pl2']} ватт" if ru else f"{b['tdp']}/{b['pl2']} W"
        else:
            ok = ct.set_(ct.TDP_BOOST, False) is not None and ct.set_(ct.TDP, b["tdp"]) is not None
            label = f"{b['tdp']} ватт" if ru else f"{b['tdp']} W"
        if ok:
            done.append(label)
    if b.get("cpu_boost") is not None and ct.set_(ct.CPU_BOOST, b["cpu_boost"]) is not None:
        done.append((f"буст {'включён' if b['cpu_boost'] else 'выключен'}" if ru
                     else f"boost {'on' if b['cpu_boost'] else 'off'}"))
    if b.get("hz") and ct.set_(ct.REFRESH_RATE, b["hz"]) is not None:
        done.append(f"{b['hz']} герц" if ru else f"{b['hz']} Hz")
    if b.get("fps") is not None and ct.set_(ct.FPS_LIMIT, b["fps"]) is not None:
        done.append((f"лимит {b['fps']} кадров" if b["fps"] else "без лимита кадров") if ru
                    else (f"{b['fps']} FPS cap" if b["fps"] else "FPS cap removed"))
    if b.get("brightness") is not None:
        try:
            A.brightness(level=b["brightness"])
            done.append(f"яркость {b['brightness']}" if ru else f"brightness {b['brightness']}")
        except Exception as e:
            A.log(f"max saving off: brightness failed: {e!r}")
    if b.get("power_mode") and _power_mode(b["power_mode"]):
        pm = POWER_MODES.get(b["power_mode"])
        pm_s = (pm[0] if ru else pm[1]) if pm else ("прежний" if ru else "previous")
        done.append(("режим Windows: " if ru else "Windows power: ") + pm_s)
    if not done:
        return _no_answer(ru)
    os.remove(_saving_file())
    return ("Вернула как было: " if ru else "Restored settings: ") + ", ".join(done), False


def power(p, ru=True):
    for rx, key in ((TURBO, "turbo"), (ECO, "eco"), (MEDIUM, "medium"), (HIGH, "high")):
        if has(rx, p) and not has(FAN, p):
            return _set_preset(key, ru=ru)
    pl = pl_values(p)
    if not has(POWER, p) and not pl and not has(PL_WORD, p):
        return None
    if pl and not has(ASK, p):
        if 1 in pl and 2 in pl:
            return _set_pair(pl[1], pl[2], ru=ru)
        if 2 in pl:
            cur = _limits()
            return _set_pair(cur[0], pl[2], ru=ru) if cur else _no_answer(ru)
        if 1 in pl:
            if ct.get_bool(ct.TDP_BOOST):
                cur = _limits()
                return _set_pair(pl[1], max(cur[1], pl[1] + 1), ru=ru) if cur else _no_answer(ru)
            return _set_tdp(pl[1], ru=ru)
        return _set_tdp(pl[0], ru=ru)
    nums = [n for n in numbers(p) if 4 <= n <= 40]
    if not nums:
        nums = [n for x in re.findall(r"\b\d{4}\b", p) for n in divmod(int(x), 100)]
    if nums and not has(ASK, p):
        return _set_pair(nums[0], nums[1], ru=ru) if len(nums) > 1 else _set_tdp(nums[0], ru=ru)
    if has(ASK, p) or has(r"потребля|потреблени|draw|usage|current", p):
        lim, m = _limits(), ct.metrics()
        if not lim:
            return _no_answer(ru)
        if ru:
            now = f", сейчас потребляет {n_(m['cpuWattage'], *WATT)}" if m.get("cpuWattage") is not None else ""
            return f"PL1 {n_(lim[0], *WATT)}, PL2 {n_(lim[1], *WATT)}{now}", True
        now = f", drawing {m['cpuWattage']} W" if m.get("cpuWattage") is not None else ""
        return f"PL1 {lim[0]} W, PL2 {lim[1]} W{now}", True
    if has(r"максим|\bmax(?:imum)?\b", p):
        return _set_preset("high", ru=ru)
    if has(r"миним|\bmin(?:imum)?\b", p):
        return _set_preset("eco", ru=ru)
    return None


def boost(p, ru=True):
    if not has(BOOST, p):
        return None
    if has(ASK, p) and not has(ON + "|" + OFF, p):
        b = ct.get_bool(ct.CPU_BOOST)
        return _no_answer(ru) if b is None else (
            (f"Буст процессора {'включён' if b else 'выключен'}" if ru else f"CPU boost is {'on' if b else 'off'}"), True)
    on = not has(OFF, p)
    got = ct.set_(ct.CPU_BOOST, on)
    if got is None:
        return _no_answer(ru)
    state_on = got.lower() == "true"
    return (f"Буст процессора {'включён' if state_on else 'выключен'}" if ru else f"CPU boost {'enabled' if state_on else 'disabled'}"), False


def charge(p, ru=True):
    if not has(CHARGE, p) or not (has(CHARGE_LIMIT, p) or has(CHARGE_FULL, p)):
        return None
    if has(ASK, p) and not has(ON, p):
        s, m = ct.settings(), ct.metrics()
        if not s.get("MsiChargeLimit_On"):
            return ("Лимит заряда выключен, батарея заряжается до конца" if ru
                    else "Charge limit is off, battery charges to 100%"), True
        pct_v = m.get("chargeLimit") or s.get("MsiChargeLimit_Pct", 80)
        return (f"Батарея заряжается до {n_(pct_v, *PCT)}" if ru else f"Charge limit is {pct_v}%"), True
    pct = next((n for n in numbers(p) if 50 <= n <= 100), None)
    if has(CHARGE_FULL, p) or pct == 100:
        ok = ct.extra("MsiChargeLimit", f"false:{ct.settings().get('MsiChargeLimit_Pct', 80)}")
        return (("Лимит заряда снят, батарея зарядится до конца" if ru else "Charge limit disabled, charging to 100%"), False) if ok else _no_answer(ru)
    pct = pct or 80
    ok = ct.extra("MsiChargeLimit", f"true:{pct}")
    return ((f"Батарея будет заряжаться до {pct} процентов" if ru else f"Battery charge limit set to {pct}%"), False) if ok else _no_answer(ru)


def controller(p, ru=True):
    if has(EXT_PAD, p):
        on = not has(OFF, p)
        got = ct.set_(365, on)
        return _no_answer(ru) if got is None else (
            (f"Режим внешнего геймпада {'включён' if on else 'выключен'}" if ru
             else f"External gamepad mode {'enabled' if on else 'disabled'}"), False)
    mouse, pad = has(MOUSE, p), has(PAD, p)
    if not (mouse or pad or (has(INPUT, p) and has(ASK, p))) or has(r"клик|нажми|подвинь|кнопк|свет|цвет|вибрац|\bclick|\bbutton|\blight", p):
        return None
    virtual = ct.get_bool(ct.EMULATION)
    if virtual is None:
        return _no_answer(ru)
    fn = ct.CONTROLLER_MODE if virtual else ct.HW_MOUSE
    if has(ASK, p) and not has(ON + "|" + OFF, p):
        v = ct.get_bool(fn)
        return _no_answer(ru) if v is None else (
            (f"Сейчас режим {'геймпада' if v == virtual else 'мыши'}" if ru
             else f"Currently in {'gamepad' if v == virtual else 'mouse'} mode"), True)
    if not (has(ON + "|" + OFF, p) or has(r"режим|стик|mode|stick", p)):
        return None
    want_pad = pad if not has(OFF, p) else not pad
    got = ct.set_(fn, want_pad if virtual else not want_pad)
    if got is None:
        return _no_answer(ru)
    is_pad = (got.lower() == "true") == virtual
    if ru:
        return ("Режим геймпада" if is_pad else "Режим мыши: стики управляют курсором"), False
    return ("Gamepad mode" if is_pad else "Mouse mode: sticks control cursor"), False


def _osd_position(p):
    row = "top" if has(r"верх|вверху|сверху|наверх|\btop\b|\bupper\b", p) else "bottom" if has(r"низ|ниж|внизу|снизу|вниз|\bbottom\b|\blower\b", p) else None
    col = ("left" if has(r"\bлев|слева|налево|\bleft\b", p) else "right" if has(r"\bправ|справа|направо|\bright\b", p)
           else "mid" if has(r"центр|середин|посередин|\bcenter\b|\bmiddle\b", p) else None)
    if not row and not col:
        return None
    cur = ct.get_int(ct.OSD_POSITION, 1)
    row = row or ("top" if cur <= 3 else "bottom")
    col = col or {1: "left", 2: "mid", 3: "right"}[(cur - 1) % 3 + 1]
    return {"top": 0, "bottom": 3}[row] + {"left": 1, "mid": 2, "right": 3}[col]


def overlay(p, ru=True):
    if has(FPS_ASK, p):
        g = ct.running_game()
        if not g:
            return ("Игра не запущена, кадры считать не в чем" if ru else "No game is running"), True
        return (f"{g['name']}: {n_(g['fps'], *FPS)} в секунду" if ru else f"{g['name']}: {g['fps']} FPS"), True
    if has(FPS_LIMIT, p) or (has(r"фпс|fps|кадр", p) and has(r"лимит|огранич|\bcap\b", p)):
        if has(OFF, p) and not numbers(p):
            got = ct.set_(ct.FPS_LIMIT, 0)
            return _no_answer(ru) if got is None else (("Ограничение кадров снято" if ru else "FPS limit removed"), False)
        n = next((n for n in numbers(p) if 15 <= n <= 240), None)
        if n is None:
            cur = ct.get_int(ct.FPS_LIMIT, 0)
            if ru:
                return (f"Кадры ограничены {cur} в секунду" if cur else "Кадры не ограничены"), True
            return (f"FPS limited to {cur}" if cur else "FPS is unlimited"), True
        got = ct.set_(ct.FPS_LIMIT, n)
        return _no_answer(ru) if got is None else ((f"Кадры ограничены {got} в секунду" if ru else f"FPS capped at {got}"), False)
    if not has(OSD, p):
        return None
    level = ct.get_int(ct.OSD)
    if level is None:
        return _no_answer(ru)
    if has(OFF, p):
        ct.set_(ct.OSD, 0)
        return ("Оверлей выключен" if ru else "Overlay turned off"), False
    pos = _osd_position(p)
    style = next((lv for rx, lv in ((r"базов|прост|только фпс|\bbasic\b|fps only", 8),
                                    (r"миним|маленьк|горизонт|строк|полоск|\bminimal\b", 1),
                                    (r"компакт|средн|\bcompact\b", 2),
                                    (r"расширен|больш|\bextended\b", 3),
                                    (r"полн|подробн|детальн|вертикал|максим|все показател|\bfull\b|\bdetailed\b", 4)) if has(rx, p)), None)
    if has(r"следующ|друг\w* вид|смени|переключи|по кругу|\bcycle\b|\bnext\b", p) and not pos and style is None:
        ct.action(ct.ACT_OSD_CYCLE)
        new = ct.get_int(ct.OSD, 0)
        if ru:
            return (f"Оверлей: {OSD_LEVELS[new][0] if new in OSD_LEVELS else new}" if new else "Оверлей выключен"), False
        return (f"Overlay: {OSD_LEVELS[new][1] if new in OSD_LEVELS else new}" if new else "Overlay turned off"), False
    if style is not None:
        ct.set_(ct.OSD, style)
    elif level == 0:
        ct.action(ct.ACT_OVERLAY_ONOFF)
    if pos:
        ct.set_(ct.OSD_POSITION, pos)
        pname = POS_NAMES[pos][0 if ru else 1]
        return (f"Оверлей {pname}" if ru else f"Overlay moved to {pname}"), False
    if style is not None:
        sname = OSD_LEVELS[style][0 if ru else 1]
        return f"{'Оверлей' if ru else 'Overlay'}: {sname}", False
    return ("Оверлей включён" if ru else "Overlay turned on"), False


def game(p, ru=True):
    if has(KILL, p):
        g = ct.running_game()
        name = g.get("name") or ("активная игра" if ru else "active game")
        title = f"Закрыть {name}?" if ru else f"Close {name}?"
        msg = "Игра будет завершена принудительно, несохранённый прогресс пропадёт." if ru else "The game will be terminated and unsaved progress will be lost."
        ok_lbl = "Закрыть игру" if ru else "Close game"
        if not A.confirm(title, msg, ok=ok_lbl):
            return ("Отменено" if ru else "Cancelled"), False
        return (("Игра закрывается" if ru else "Closing the game"), False) if ct.extra("EndForegroundTask", "") else _no_answer(ru)
    if not has(GAME, p):
        return None
    unfreeze, freeze = has(UNFREEZE, p), has(FREEZE, p)
    if not (freeze or unfreeze):
        return None
    g = ct.running_game()
    if not g:
        if unfreeze:
            ct.action(ct.ACT_SUSPEND)
            return ("Снимаю паузу" if ru else "Resuming game"), False
        return ("Игра не найдена" if ru else "No running game found"), False
    state = ct.suspended(g["pid"])
    if unfreeze and state is False:
        return (f"{g['name']} не на паузе" if ru else f"{g['name']} is not paused"), False
    if freeze and not unfreeze and state:
        return (f"{g['name']} уже на паузе" if ru else f"{g['name']} is already paused"), False
    ct.action(ct.ACT_SUSPEND)
    if ru:
        return (f"{g['name']} продолжается" if unfreeze else f"{g['name']} на паузе"), False
    return (f"{g['name']} resumed" if unfreeze else f"{g['name']} paused"), False


def switches(p, ru=True):
    for rx, fn, names, e in ((FSE, ct.FSE, ("Полноэкранный режим Xbox", "Xbox full-screen mode"), ""),
                             (NOISE, ct.AI_NOISE, ("Шумоподавление микрофона", "Microphone noise cancellation"), "о")):
        name = names[0 if ru else 1]
        if has(rx, p):
            if has(ASK, p) and not has(ON + "|" + OFF, p):
                v = ct.get_int(fn)
                if v is None:
                    return _no_answer(ru)
                if ru:
                    return (f"{name} {'включен' + e if v == 1 else 'недоступн' + (e or 'ен') if v < 0 else 'выключен' + e}"), True
                return f"{name} is {'on' if v == 1 else 'unavailable' if v < 0 else 'off'}", True
            got = ct.set_(fn, 0 if has(OFF, p) else 1)
            if got is None:
                return _no_answer(ru)
            if got.startswith("-"):
                return (f"{name} на этом устройстве недоступн{e or 'ен'}" if ru else f"{name} is not supported on this device"), False
            if ru:
                return f"{name} {('включен' if got == '1' else 'выключен') + e}", False
            return f"{name} {'enabled' if got == '1' else 'disabled'}", False
    if has(LOSSLESS, p):
        if ct.get_bool(ct.LS_INSTALLED) is False:
            return ("Lossless Scaling не установлен" if ru else "Lossless Scaling is not installed"), False
        on = not has(OFF, p)
        got = ct.set_(ct.LS_ENABLED, on)
        return _no_answer(ru) if got is None else (
            (f"Lossless Scaling {'включён' if on else 'выключен'}" if ru else f"Lossless Scaling {'enabled' if on else 'disabled'}"), False)
    if has(KEYBOARD, p) and not has(OFF, p):
        return (("Экранная клавиатура" if ru else "Touch keyboard"), False) if ct.extra("ToggleTouchKeyboard", "") else _no_answer(ru)
    if has(REFRESH, p):
        rates = [int(x) for x in re.findall(r"\d+", ct.get(ct.REFRESH_RATES) or "")]
        n = next((n for n in numbers(p) if n in rates), None)
        if n:
            got = ct.set_(ct.REFRESH_RATE, n)
            return _no_answer(ru) if got is None else ((f"Частота экрана {got} герц" if ru else f"Refresh rate set to {got} Hz"), False)
        if has(r"максим|\bmax(?:imum)?\b", p) and rates:
            got = ct.set_(ct.REFRESH_RATE, max(rates))
            return _no_answer(ru) if got is None else ((f"Частота экрана {got} герц" if ru else f"Refresh rate set to {got} Hz"), False)
        cur = ct.get(ct.REFRESH_RATE)
        if cur is None:
            return _no_answer(ru)
        if ru:
            return f"Частота экрана {cur} герц, доступно: {', '.join(map(str, rates))}", True
        return f"Refresh rate is {cur} Hz, available: {', '.join(map(str, rates))}", True
    if has(r"открой|запусти|покажи|включи|вызови|\bopen\b|\blaunch\b|\bstart\b|\bshow\b", p):
        for rx, act, names in LAUNCH:
            if has(rx, p):
                name = names[0 if ru else 1]
                return ((f"Открываю {name}" if ru else f"Opening {name}"), False) if ct.action(act) else _no_answer(ru)
    return None


def sensors(p, ru=True):
    if has(STATUS, p):
        m, tdp, g = ct.metrics(), ct.get_int(ct.TDP), ct.running_game()
        if not m:
            return _no_answer(ru)
        if ru:
            parts = [f"процессор {n_(m.get('cpuTemp'), *DEG)}, {n_(m.get('cpuWattage'), *WATT)} из {tdp}",
                     f"вентиляторы {n_(m.get('fanRpm'), *RPM)}" if m.get("fanRpm") else "вентиляторы стоят", f"батарея {n_(m.get('batteryLevel'), *PCT)}"]
            if g:
                parts.append(f"{g['name']}, {n_(g['fps'], *FPS)}")
            return "Консоль: " + ", ".join(parts), True
        parts = [f"CPU {m.get('cpuTemp')}°C, {m.get('cpuWattage')} W of {tdp} W",
                 f"fans {m.get('fanRpm')} RPM" if m.get("fanRpm") else "fans idle", f"battery {m.get('batteryLevel')}%"]
        if g:
            parts.append(f"{g['name']} at {g['fps']} FPS")
        return "Console: " + ", ".join(parts), True
    if has(TEMP, p) and (has(HW, p) or has(r"насколько горяч|не перегре|перегрева|\boverheat|\bhot\b", p)):
        m = ct.metrics()
        if not m:
            return _no_answer(ru)
        if ru:
            gpu = f", видеокарта {n_(m['gpuTemp'], *DEG)}" if (m.get("gpuTemp") or -1) > 0 else ""
            return f"Процессор {n_(m.get('cpuTemp'), *DEG)}{gpu}, нагрузка {n_(m.get('cpuUsage'), *PCT)}", True
        gpu = f", GPU {m['gpuTemp']}°C" if (m.get("gpuTemp") or -1) > 0 else ""
        return f"CPU {m.get('cpuTemp')}°C{gpu}, load {m.get('cpuUsage')}%", True
    if has(r"какая игра|во что (?:я )?игра|что за игра запущ|what game is running|which game", p):
        g = ct.running_game()
        if ru:
            return (f"Запущена {g['name']}, {n_(g['fps'], *FPS)} в секунду" if g else "Игра не запущена"), True
        return (f"Running {g['name']} at {g['fps']} FPS" if g else "No game is running"), True
    return None


HANDLERS = (max_saving, game, charge, overlay, fans, boost, power, controller, switches, sensors)


def route(p, text):
    raw = text or p
    ru = _is_ru(raw)
    pn = norm(raw)
    for h in HANDLERS:
        r = h(pn, ru=ru)
        if r:
            return r
    return None


def tool(args, phrase):
    """LLM fallback: the model passes the request in its own words; the same parser handles it."""
    q = str(args.get("what") or phrase)
    ru = _is_ru(q)
    return route(norm(q), q) or (("Такой команды для ClawTweaks нет" if ru else "Unknown ClawTweaks command"), False)


def register(api):
    global A
    A = api.agent
    if not ct.installed():
        api.log("ClawTweaks is not installed, plugin idle")
        return
    api.route(route, stage="before")
    import voice_settings
    ru = voice_settings.ui_lang() == "ru"
    api.tool("claw_tweak", '{"what": str}',
             "настройки MSI Claw через ClawTweaks: вентиляторы, мощность и режимы питания, буст, лимит заряда, "
             "мышь или геймпад, оверлей и его позиция, лимит FPS, частота экрана, пауза или закрытие игры, "
             "режим Xbox, шумоподавление, датчики. what = просьба пользователя своими словами" if ru else
             "MSI Claw settings via ClawTweaks: fans, TDP/power modes, boost, battery limit, mouse/gamepad, overlay/position, "
             "FPS cap, refresh rate, pause/kill game, Xbox FSE, AI noise cancel, sensors. what = user request in plain words",
             tool)
    api.help("🎮 ClawTweaks: вентиляторы на максимум / как было · мощность 15 ватт, тдп 25 30 (PL1 и PL2), pl2 35, эко / средний / "
             "высокая производительность / турбо режим · максимальная экономия (8 ватт, без буста, 48 герц и 48 кадров, яркость 10, режим Windows «эффективность») / выключи максимальную экономию · буст вкл/выкл · береги батарею / заряжай до конца · режим мыши / геймпада · "
             "покажи / убери фпс, оверлей слева внизу, подробный оверлей · ограничь фпс до 40 · частота экрана 60 · "
             "поставь игру на паузу / продолжи / закрой игру · режим Xbox · шумоподавление · "
             "температура процессора, сколько фпс, как там консоль" if ru else
             "🎮 ClawTweaks: fans max / auto · TDP 15 watts, PL 25 30, PL2 35, eco / balanced / high performance / turbo · "
             "max power saving / turn off max power saving · boost on/off · battery limit 80 / charge to 100 · mouse / gamepad mode · "
             "show / hide overlay, overlay bottom left, full overlay · cap FPS 40 · refresh rate 60 Hz · "
             "pause / resume / close game · Xbox mode · AI noise cancel · CPU temp, FPS now, console status")
