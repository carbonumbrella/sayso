# ClawAmbilight plugin: the MSI Claw stick LEDs (ClawAmbilight app) by voice. Idle when the app is not installed.
import json, os, re, subprocess

ABOUT = "Подсветка стиков MSI Claw голосом (нужна программа ClawAmbilight)"
ABOUT_EN = "MSI Claw stick lighting by voice (requires ClawAmbilight)"

A = None  # the agent module (set in register)

AMBI_EXE = os.path.join(os.environ["LOCALAPPDATA"], "Programs", "ClawAmbilight", "ClawAmbilight.exe")  # installer path
AMBI_CFG = os.path.join(os.environ["APPDATA"], "ClawAmbilight", "settings.json")
AMBI_COLORS = [
    (r"красн|\bred\b", "#FF3B30"),
    (r"оранж|\borange\b", "#FF9500"),
    (r"жёлт|желт|\byellow\b", "#FFCC00"),
    (r"зел[её]н|\bgreen\b", "#34C759"),
    (r"бирюз|голуб|\bcyan\b|\bteal\b", "#00C7BE"),
    (r"син|\bblue\b", "#3E7BFA"),
    (r"фиолет|сиренев|\bpurple\b|\bviolet\b", "#AF52DE"),
    (r"розов|малин|\bpink\b", "#FF2D55"),
    (r"бел|\bwhite\b", "#FFFFFF"),
]
AMBI_BUTTONS = r"кноп(?:к|ок)|\babxy\b|\bbuttons?\b"  # only the ABXY light, the sticks dark


def _is_ru(p):
    if A and hasattr(A, "_reply_ru"):
        return A._reply_ru(p)
    return bool(re.search(r"[а-яё]", p, re.I))


def ambi_too_old():
    """The buttons mode came in 0.9.9: an older app fails to read the settings and falls back to its defaults."""
    if not os.path.exists(AMBI_EXE):
        return False
    rc, out = A._ps_out("(Get-Item '%s').VersionInfo.FileVersion" % AMBI_EXE.replace("'", "''"))
    try:
        return tuple(int(x) for x in out.strip().split(".")[:3]) < (0, 9, 9)
    except ValueError:
        return False


def ambilight(p):
    """Controller backlight (ClawAmbilight.exe) by voice: the app watches its settings.json."""
    ru = _is_ru(p)
    try:
        with open(AMBI_CFG, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    say = None
    if re.search(r"\b(вы|от)ключ\w*|погаси\w*|убери\w*|turn off|switch off|disable|\boff\b", p):
        cfg["enabled"], say = False, ("Подсветка выключена" if ru else "Lighting turned off")
    else:
        cfg["enabled"] = True
        color = next((hexc for pat, hexc in AMBI_COLORS if re.search(pat, p)), None)
        # "левый (стик) синий, правый красный" / "left stick blue right red"
        left = re.search(r"(?:лев\w*|left)[\s,-]+(?:(?:стик\w*|stick)[\s,-]+)?(?:и[\s,-]+|to[\s,-]+)?(\w+)", p)
        right = re.search(r"(?:прав\w*|right)[\s,-]+(?:(?:стик\w*|stick)[\s,-]+)?(?:и[\s,-]+|to[\s,-]+)?(\w+)", p)
        side = lambda m: m and next((h for pat, h in AMBI_COLORS if re.search(pat, m.group(1))), None)
        if re.search(AMBI_BUTTONS, p):
            if ambi_too_old():
                return ("Для режима только кнопки обнови ClawAmbilight до версии 0.9.9" if ru
                        else "Update ClawAmbilight to 0.9.9 for buttons-only mode"), False
            cfg["mode"], say = "buttons", ("Светятся только кнопки" if ru else "Buttons-only lighting enabled")
            if color:
                cfg["buttonsColor"] = color
        elif re.search(r"нинтендо|nintendo|джой ?кон|joy-?con|свитч|switch", p):
            cfg.update(mode="static", staticLeft="#0AB9E6", staticRight="#FF3C28")
            say = "Подсветка как у Joy-Con" if ru else "Joy-Con colors set"
        elif side(left) or side(right):
            cfg["mode"] = "static"
            if side(left):
                cfg["staticLeft"] = side(left)
            if side(right):
                cfg["staticRight"] = side(right)
            say = "Цвета сторон подсветки изменены" if ru else "Side stick colors updated"
        elif color:
            cfg.update(mode="static", staticColor=color, staticLeft=color, staticRight=color)
            say = "Подсветка одним цветом" if ru else "Static lighting color set"
        elif re.search(r"ярк\w* режим|режим\w* ярк|насыщ|вибрант|\bярко\b|vibrant|vivid", p):
            cfg["mode"], say = "vibrant", ("Подсветка в ярком режиме" if ru else "Vibrant ambilight mode")
        elif re.search(r"мягк|спокойн|эмбиент|амбиент|ambient|по экрану|от экрана|за экраном|soft|gentle|from screen", p):
            cfg["mode"], say = "ambient", ("Подсветка в мягком режиме" if ru else "Soft ambilight mode")
        if re.search(r"как (у )?экран|синхрон|под экран|sync with screen|match display|match screen|screen brightness", p):
            cfg["brightnessSource"], say = "display", ("Яркость подсветки как у экрана" if ru else "Lighting brightness synced with display")
        n = A.parse_level(p).get("level")  # "50", "fifty", "пятьдесят", "max"
        if n is not None:
            cfg["brightnessSource"], cfg["brightness"] = "manual", int(n)
            say = f"Яркость подсветки {cfg['brightness']} процентов" if ru else f"Lighting brightness {cfg['brightness']} percent"
        say = say or ("Подсветка включена" if ru else "Lighting turned on")
    os.makedirs(os.path.dirname(AMBI_CFG), exist_ok=True)
    tmp = AMBI_CFG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, AMBI_CFG)
    rc, out = A._ps_out("@(Get-Process ClawAmbilight -ErrorAction SilentlyContinue).Count")
    if out.strip() in ("", "0") and os.path.exists(AMBI_EXE):
        subprocess.Popen([AMBI_EXE, "--tray"])
    return say, False


SIDE_COLOR = (r"(?:лев\w*|прав\w*|left|right)[\s,-]+(?:(?:стик\w*|stick)[\s,-]+)?(?:и[\s,-]+|to[\s,-]+)?"
              r"(?:красн|оранж|ж[её]лт|зел|бирюз|голуб|син|фиолет|сиренев|розов|малин|бел|"
              r"red|orange|yellow|green|cyan|teal|blue|purple|violet|pink|white)")
# Whisper hears "подсветку" as "по цветку" and "эмбиент лайт" as "бинт-лайт"
BACKLIGHT = (r"подсвет|посветк|пациентк|по\s?цвет|по\s?свет\w*\s|\brgb\b|светодиод|эмбиент|амбиент|амбилайт|"
             r"ambilight|ambient|бинт\W?лайт|backlight|stick light\w*|controller light\w*|thumbstick light\w*")


def route(p, text):
    if re.search(BACKLIGHT + "|" + SIDE_COLOR + r"|только кнопк|buttons only", p) and not re.search(r"ночн\w* (свет|режим)|night light", p):
        return ambilight(p)
    return None


def register(api):
    global A
    A = api.agent
    if not (os.path.exists(AMBI_EXE) or os.path.exists(AMBI_CFG)):
        api.log("ClawAmbilight is not installed, plugin idle")
        return
    api.route(route, "before")
    import voice_settings
    ru = voice_settings.ui_lang() == "ru"
    api.tool("ambilight", '{"what": str}',
             "подсветка стиков Claw: вкл/выкл, цвет, режим, яркость" if ru
             else "Claw stick lighting: on/off, color, mode, brightness",
             lambda args, phrase: ambilight(phrase.lower()))
    api.help("🌈 Подсветка: вкл/выкл · мягкая / яркая · кнопки · кнопки красный · красным · как у нинтендо · левый … правый … · яркость N" if ru
             else "🌈 Ambilight: on/off · ambient / vibrant · buttons · buttons red · blue · Joy-Con colors · left … right … · brightness N")
