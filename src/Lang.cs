using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text.Json.Nodes;
using System.Windows;

namespace ClawVoice
{
    public static class Lang
    {
        public static string Preference { get; private set; } = ReadPref();
        public static bool IsRu { get; private set; } = ResolveRu(Preference);
        public static CultureInfo Culture => CultureInfo.GetCultureInfo(IsRu ? "ru-RU" : "en-US");

        public static string Normalize(string? pref)
        {
            if (string.Equals(pref, "ru", StringComparison.OrdinalIgnoreCase)) return "ru";
            if (string.Equals(pref, "en", StringComparison.OrdinalIgnoreCase)) return "en";
            return "auto";
        }

        static string ReadPref()
        {
            try
            {
                if (File.Exists(Stack.SettingsFile))
                {
                    var obj = JsonNode.Parse(File.ReadAllText(Stack.SettingsFile)) as JsonObject;
                    return Normalize((string?)obj?["ui_language"]);
                }
            }
            catch { }
            return "auto";
        }

        static bool DetectOsRu()
        {
            CultureInfo.CurrentUICulture.ClearCachedData();
            return CultureInfo.CurrentUICulture.TwoLetterISOLanguageName.Equals("ru", StringComparison.OrdinalIgnoreCase);
        }

        static bool ResolveRu(string pref) => Normalize(pref) switch
        {
            "ru" => true,
            "en" => false,
            _ => DetectOsRu()
        };

        public static bool Apply(ResourceDictionary? res, string? pref = null)
        {
            string norm = pref != null ? Normalize(pref) : ReadPref();
            bool nextRu = ResolveRu(norm);
            bool changed = nextRu != IsRu || norm != Preference;
            Preference = norm;
            IsRu = nextRu;
            if (res != null)
            {
                foreach (var kv in Strings)
                    res["Str_" + kv.Key] = nextRu ? kv.Value.Ru : kv.Value.En;
            }
            return changed;
        }

        public static string T(string ru, string en) => IsRu ? ru : en;

        public static string S(string key)
        {
            string k = key.StartsWith("Str_", StringComparison.Ordinal) ? key[4..] : key;
            return Strings.TryGetValue(k, out var pair) ? (IsRu ? pair.Ru : pair.En) : key;
        }

        public static string F(string key, params object[] args) =>
            string.Format(Culture, S(key), args);

        static readonly Dictionary<string, (string Ru, string En)> Strings = new()
        {
            ["CloseTip"] = ("Закрыть", "Close"),
            ["TabMain"] = ("Основное", "General"),
            ["TabSys"] = ("Распознавание", "Recognition"),
            ["TabVoice"] = ("Звук и голос", "Sound & Voice"),
            ["TabModel"] = ("Помощник", "Assistant"),
            ["TabTg"] = ("Телеграм", "Telegram"),
            ["TabCmd"] = ("Команды", "Commands"),
            ["TabPlug"] = ("Плагины", "Plugins"),
            ["TabMore"] = ("Ещё", "More"),

            // Main tab
            ["MinTitle"] = ("Установлена только диктовка", "Dictation-only installation"),
            ["MinSub"] = (
                "Команды, имя помощника, ответы голосом, Телеграм и плагины выключены. Кнопка ниже включает их, языковая модель не обязательна.",
                "Commands, wake word, spoken replies, Telegram and plugins are disabled. The button below enables them, no language model is required."),
            ["MinBtn"] = ("Включить помощника", "Enable assistant"),
            ["AssOn1"] = ("Помощник включён. Для свободного разговора можно подключить языковую модель на ", "Assistant enabled. For free chat you can connect a language model on the "),
            ["AssOnLink"] = ("вкладке «Помощник»", "Assistant tab"),
            ["SecPower"] = ("ВКЛЮЧЕНИЕ", "POWER"),
            ["DictTitle"] = ("Диктовка и голосовые команды", "Dictation and voice commands"),
            ["DictTip"] = (
                "Главный выключатель SaySo. Держите кнопку диктовки и говорите: текст появится у курсора. Кнопка команды: нажмите и скажите, что сделать. Выключено: модель распознавания выгружается.",
                "Master SaySo switch. Hold the dictation key and speak to insert text at the cursor. Press the command key to issue a voice command. Off unloads the speech model."),
            ["ListenTitle"] = ("Откликаться на имя", "Respond to wake name"),
            ["ListenTip"] = (
                "Помощник откликается на фразу, которая начинается с его имени: «Сэйсо, громкость сорок». Работает в режиме «Всегда» у «Микрофона наготове»: микрофон всё время открыт, около 1% процессора, от батареи это расходует заряд.",
                "Responds to phrases starting with its name: 'SaySo, volume forty'. Requires Mic Ready set to Always (keeps microphone open, ~1% CPU, uses battery)."),
            ["GemmaTitle"] = ("Модель загружена", "Model loaded"),
            ["GemmaTip"] = (
                "Gemma 3 4B на этом ПК: свободные вопросы и необычные команды. Пока загружена, занимает около 3.8 ГБ памяти. Простые команды работают и без неё.",
                "Local Gemma 3 4B for free chat and complex commands. Uses about 3.8 GB RAM while loaded. Built-in commands work without it."),
            ["SecOther"] = ("ПРОЧЕЕ", "GENERAL"),
            ["MicReadyTitle"] = ("Микрофон наготове", "Mic readiness"),
            ["MicReadyTip"] = (
                "Пока микрофон открыт, запись начинается сразу и захватывает 0.4 с до нажатия, а в трее горит значок микрофона. Закрытый микрофон просыпается около секунды, и начало фразы может потеряться.",
                "While open, recording starts immediately and captures 0.4 s before the press, showing a mic badge in the tray. Closed mics take ~1 s to wake up."),
            ["MicReadyAlways"] = ("Всегда", "Always"),
            ["MicReadyLinger"] = ("5 минут", "5 minutes"),
            ["MicReadyPress"] = ("При нажатии", "On press"),
            ["BeepTitle"] = ("Звуковой сигнал", "Sound cues"),
            ["BeepTip"] = (
                "Писк в начале и в конце записи и когда помощник ждёт следующую фразу. Карточка на экране показывает запись и без него.",
                "Plays a short tone when recording starts, ends, and during follow-up listening. The on-screen overlay still shows status without cues."),
            ["BeepSub"] = ("Писк при нажатии кнопки и в конце записи", "Beep on button press and end of recording"),
            ["BeepVolLabel"] = ("Громкость сигнала", "Cue volume"),
            ["LogTitle"] = ("Журнал диктовки", "Dictation log"),
            ["LogTip"] = (
                "dictate.log в папке программы: что распознано и выполнено, ошибки. Помогает разобраться, если что-то не сработало. Выключено: в файл пишутся только ошибки.",
                "Saves recognized text, actions, and errors to dictate.log in the program folder. When disabled, only errors are logged."),
            ["LogSub"] = ("Распознанный текст и события в dictate.log", "Recognized text and events in dictate.log"),
            ["AutostartTitle"] = ("Запускать вместе с Windows", "Start with Windows"),
            ["AutostartTip"] = (
                "SaySo запускается при входе в Windows вместе с диктовкой. Выключено: запуск с ярлыка.",
                "Starts SaySo and dictation automatically at Windows logon. When disabled, launch from shortcut."),
            ["AutostartSub"] = ("Помощник и диктовка TinyASR", "Assistant and TinyASR dictation"),

            ["SecKeys"] = ("СОЧЕТАНИЯ КЛАВИШ", "HOTKEYS"),
            ["KeysTip"] = (
                "Две кнопки: диктовку держат, команду нажимают. Одна кнопка: коротко нажать для команды, держать для диктовки. Работают поверх игр. На MSI Claw с ClawTweaks кнопка ниже назначит их на M1 (и M2).",
                "Two keys: hold for dictation, tap for command. One key: tap for command, hold for dictation. Works over games. On MSI Claw with ClawTweaks, the button below assigns them to M1/M2."),
            ["KeysOne"] = ("Одна кнопка", "One key"),
            ["KeysTwo"] = ("Две кнопки", "Two keys"),
            ["HotkeyTip"] = ("Нажмите и затем нужное сочетание. Esc: отмена", "Click and press the key combination. Esc to cancel"),
            ["HotkeyCmdLabel"] = ("Команда", "Command"),
            ["HotkeyReset"] = ("По умолчанию", "Reset defaults"),
            ["CommandsBtn"] = ("Что умеет", "Commands list"),
            ["AmbiBtn"] = ("Подсветка", "Ambilight"),
            ["LogBtn"] = ("Журнал", "Log"),

            // Voice tab
            ["SecSpeak"] = ("ГОЛОС ОТВЕТОВ", "RESPONSE VOICE"),
            ["SpeakTip"] = (
                "Голоса Windows, новые добавляются в Параметрах: «Время и язык», «Речь». Скорость и громкость меняют только голос помощника.",
                "Windows voices (install more in Settings > Time & language > Speech). Rate and volume apply only to the assistant voice."),
            ["SpeakTitle"] = ("Отвечать голосом", "Spoken replies"),
            ["SpeakOffTip"] = (
                "Выключено: ответы только на карточке. Сигналы записи и таймера остаются. В «Полностью офлайн» без модели голоса нет всегда.",
                "Off shows replies only on screen cards. Recording and timer beeps still play. Offline without a model never speaks."),
            ["SpeakCmdTitle"] = ("Озвучивать команды", "Speak command confirmations"),
            ["SpeakCmdTip"] = (
                "Короткое подтверждение голосом после команды: «TDP 20 ватт. Установлено». Работает, когда включено «Отвечать голосом».",
                "Speaks short confirmations after commands like 'Volume 40. Done'. Requires Spoken replies to be enabled."),
            ["VoiceTest"] = ("Послушать", "Preview"),
            ["RateLabel"] = ("Скорость", "Speed"),
            ["VolLabel"] = ("Громкость", "Volume"),
            ["SecSilero"] = ("ЕСТЕСТВЕННЫЙ ГОЛОС", "NEURAL VOICE"),
            ["SileroTip"] = (
                "Silero: русские нейросетевые голоса, звучат живее голосов Windows. Пока модель загружена, она занимает около 800 МБ памяти. На батарее и для английских ответов помощник говорит голосом Windows.",
                "Silero provides neural Russian voices (~800 MB RAM when loaded). On battery or for English replies, SaySo automatically speaks via the Windows voice."),
            ["SileroDevLabel"] = ("Устройство", "Device"),
            ["SileroRemove"] = ("Удалить", "Remove"),
            ["SileroLicense"] = (
                "Модель скачивается с сервера авторов Silero, условия использования: github.com/snakers4/silero-models",
                "Downloaded from the Silero authors' servers, terms: github.com/snakers4/silero-models"),
            ["SecMic"] = ("МИКРОФОН (ЗАПИСЬ ЗВУКА)", "MICROPHONE (INPUT)"),
            ["MicTip"] = (
                "Устройство для диктовки и команд: встроенный массив микрофонов, гарнитура или Bluetooth-наушники. «По умолчанию» берёт устройство из параметров Windows.",
                "Device for dictation and commands: built-in mic array, headset, or Bluetooth. Default uses the Windows system input device."),
            ["MicRefreshTip"] = ("Обновить список устройств", "Refresh device list"),
            ["MicTestBtn"] = ("Проверить", "Test mic"),
            ["MicHeardInit"] = ("Нажмите «Проверить» и скажите фразу", "Click Test mic and say something"),
            ["SecMicProc"] = ("ОБРАБОТКА МИКРОФОНА", "MIC PROCESSING"),
            ["MicProcTip"] = (
                "Аппаратная: шум и музыку убирает драйвер микрофона (Intel Smart Sound на MSI Claw). Для Bluetooth-гарнитур и внешних микрофонов выбирайте «Обычная».",
                "Hardware uses the microphone driver noise suppression (Intel Smart Sound on MSI Claw). Pick Standard for Bluetooth headsets and external mics."),
            ["MicProcHw"] = ("Аппаратная", "Hardware"),
            ["MicProcOff"] = ("Обычная", "Standard"),
            ["MicFxBtn"] = ("Звук в Windows", "Windows Sound"),
            ["MicFxTip"] = ("Открывает свойства микрофона в Windows.", "Opens Windows microphone properties."),
            ["VoiceHint"] = ("Микрофон переключается автоматически после выбора.", "Microphone changes apply automatically."),

            // Model tab
            ["SecName"] = ("ИМЯ ПОМОЩНИКА", "WAKE NAME"),
            ["NameTip"] = (
                "На это слово откликается помощник, так он себя и называет. Лучше 2-3 слога, не похожие на частые слова. «Тренировать имя» учит распознавание вашему произношению.",
                "The wake word that triggers the assistant. 2 to 3 distinct syllables work best. Train name teaches Whisper how you pronounce it."),
            ["SaveBtn"] = ("Сохранить", "Save"),
            ["NameHintInit"] = ("Зовите по имени в начале фразы: «Сэйсо, громкость сорок».", "Start a phrase with the name: 'SaySo, volume forty'."),
            ["TrainBtn"] = ("Тренировать имя", "Train name"),
            ["SecModel"] = ("ПОМОЩНИК И ЯЗЫКОВАЯ МОДЕЛЬ", "ASSISTANT & LANGUAGE MODEL"),
            ["ModelTip"] = (
                "Модель нужна для разговора и необычных команд, без неё работают команды из «Что умеет». Локально: Gemma на этом ПК, около 4 ГБ памяти. Свой сервер: Ollama, LM Studio. Облако: Gemini, нужен ключ.",
                "Required for free chat and complex requests; built-in commands work without it. Local runs Gemma on this PC (~4 GB RAM). Custom server: Ollama/LM Studio. Cloud: Gemini API key."),
            ["ProvNone"] = ("Без модели", "No model"),
            ["ProvNpu"] = ("Локально", "Local"),
            ["ProvServer"] = ("Свой сервер", "Server"),
            ["ProvCloud"] = ("Облако", "Cloud"),
            ["SecNet"] = ("ИНТЕРНЕТ", "INTERNET"),
            ["OffTitle"] = ("Полностью офлайн", "Fully offline"),
            ["OffTip"] = (
                "Отключает погоду, поиск, Википедию, облако и свой сервер. Остаются диктовка, команды, плагины, Телеграм и Gemma на этом ПК. С «Без модели»: только команды, без голоса.",
                "Disables weather, web search, Wikipedia, cloud, and custom server. Dictation, local commands, plugins, Telegram, and local Gemma continue working."),
            ["OffSub"] = (
                "Без погоды, поиска, Википедии, облака и своего сервера. Диктовка, команды и Телеграм работают",
                "No weather, web search, Wikipedia, cloud or server. Dictation, commands and Telegram work"),
            ["SecFollow"] = ("СЛУШАТЬ ПОСЛЕ ОТВЕТА", "FOLLOW-UP LISTENING"),
            ["FollowTip"] = (
                "Сколько секунд помощник ждёт следующую фразу без имени и кнопки. 0: не ждёт. Пока ждёт, музыка звучит тише.",
                "Seconds to keep listening for a follow-up after a reply without key or name. 0 disables it."),
            ["SecLlmDev"] = ("ГДЕ ЗАПУСКАТЬ GEMMA", "GEMMA DEVICE"),
            ["LlmDevTip"] = (
                "NPU: экономно, видеокарта свободна для игр. Видеокарта: быстрее всего. Процессор: на любом ПК, но медленно. Около 4 ГБ памяти в любом случае.",
                "NPU saves power and keeps GPU free for games. GPU is fastest. CPU works anywhere but slowly. Uses ~4 GB RAM."),
            ["Auto"] = ("Авто", "Auto"),
            ["Gpu"] = ("Видеокарта", "GPU"),
            ["Cpu"] = ("Процессор", "CPU"),
            ["SecHf"] = ("ТОКЕН HUGGING FACE (НЕ СОХРАНЯЕТСЯ)", "HUGGING FACE TOKEN (NOT SAVED)"),
            ["GemmaHow"] = ("Как получить токен", "How to get a token"),
            ["GemmaGet"] = ("Скачать Gemma", "Download Gemma"),
            ["SecUrl"] = ("АДРЕС (OPENAI-СОВМЕСТИМЫЙ)", "URL (OPENAI-COMPATIBLE)"),
            ["SecModelName"] = ("МОДЕЛЬ", "MODEL"),
            ["SecApiKey"] = ("КЛЮЧ API (ХРАНИТСЯ ЗАШИФРОВАННЫМ)", "API KEY (ENCRYPTED)"),
            ["GeminiKeyBtn"] = ("Получить бесплатный ключ Gemini", "Get free Gemini API key"),
            ["TestBtn"] = ("Проверить", "Test"),

            // Telegram tab
            ["SecTg"] = ("СВОЙ БОТ В ТЕЛЕГРАМЕ", "PERSONAL TELEGRAM BOT"),
            ["TgTip"] = (
                "Помощник присылает в ваш личный бот скриншоты, файлы и ответы: «отправь это в телеграм». Токен хранится зашифрованным.",
                "Sends screenshots, files, and replies to your bot when you say 'send this to telegram'. Token is stored encrypted."),
            ["TgSteps"] = (
                "1. Создайте бота у @BotFather и скопируйте токен.  2. Вставьте токен ниже.  3. Впишите ID чата или напишите боту /start и нажмите «Привязать».",
                "1. Create a bot via @BotFather and copy its token.  2. Paste the token below.  3. Enter your Chat ID or send /start to your bot and click Link."),
            ["SecTgToken"] = ("ТОКЕН БОТА (ХРАНИТСЯ ЗАШИФРОВАННЫМ)", "BOT TOKEN (ENCRYPTED)"),
            ["SecTgChat"] = ("ID ЧАТА", "CHAT ID"),
            ["TgLink"] = ("Привязать", "Link"),
            ["TgTest"] = ("Отправить проверку", "Send test"),
            ["SecTgEx"] = ("ЧТО МОЖНО СКАЗАТЬ", "WHAT YOU CAN SAY"),
            ["TgEx1"] = ("«Скриншот в телеграм»", "'Screenshot to telegram'"),
            ["TgEx2"] = ("«Напиши в телеграм купить хлеб»", "'Send buy milk to telegram'"),
            ["TgEx3"] = ("«Отправь последнее фото» или «отправь скачанный файл»", "'Send last photo' or 'send downloaded file'"),
            ["TgEx4"] = ("«Найди файл отчёт», потом «отправь этот файл в телеграм»", "'Find file report', then 'send this file to telegram'"),
            ["TgEx5"] = ("После ответа: «отправь это в телеграм»", "After a reply: 'send that to telegram'"),
            ["TgEx6"] = ("«Отправь список команд в телеграм»", "'Send commands list to telegram'"),
            ["TgPrivacy"] = (
                "Сообщения идут только в ваш чат с вашим ботом. Команды из Телеграма помощник не принимает.",
                "Messages are only sent from this PC to your bot chat. SaySo does not accept incoming Telegram commands."),

            // Commands tab
            ["SecMyCmd"] = ("МОИ КОМАНДЫ", "MY COMMANDS"),
            ["MyCmdTip"] = (
                "Свои фразы и действия: сайт, программа, папка, сочетание клавиш, текст, webhook или PowerShell (с подтверждением). Срабатывают раньше встроенных. «*» ловит любой хвост: «найди в ютубе *».",
                "Custom phrases and actions: URL, app, folder, hotkey, text, webhook, or PowerShell (with confirmation). Matched before built-in routes. '*' matches any tail: 'search youtube *'."),
            ["CmdNew"] = ("Новая", "New"),
            ["CmdDel"] = ("Удалить", "Delete"),
            ["SecCmdSay"] = ("ФРАЗЫ (ПО ОДНОЙ В СТРОКЕ, * = ЛЮБОЙ ХВОСТ)", "PHRASES (ONE PER LINE, * = WILDCARD TAIL)"),
            ["SecCmdDo"] = ("ДЕЙСТВИЕ", "ACTION"),
            ["SecCmdArg"] = ("ПАРАМЕТР", "PARAMETER"),
            ["SecCmdReply"] = ("ОТВЕТ ПОМОЩНИКА (НЕОБЯЗАТЕЛЬНО)", "ASSISTANT REPLY (OPTIONAL)"),
            ["CmdFolder"] = ("Открыть файл", "Open file"),
            ["SecCmdTest"] = ("ПРОВЕРИТЬ ФРАЗУ", "TEST PHRASE"),

            // Plugins tab
            ["SecPlug"] = ("ПЛАГИНЫ", "PLUGINS"),
            ["PlugTip"] = (
                "Команды для отдельных программ, например ClawAmbilight или ClawTweaks. Плагин без своей программы молчит, выключенный не загружается.",
                "App-specific command modules such as ClawAmbilight or ClawTweaks. Inactive plugins stay silent; disabled ones are not loaded."),
            ["PlugSub"] = (
                "Свой плагин: Python-файл с функцией register(api) в папке плагинов. Изменения подхватываются сами.",
                "Custom plugin: drop a Python file with register(api) into the plugins folder. Changes reload automatically."),
            ["PlugFolder"] = ("Открыть папку плагинов", "Open plugins folder"),

            // Recognition (System) tab
            ["SecStt"] = ("МОДЕЛЬ РАСПОЗНАВАНИЯ", "SPEECH MODEL"),
            ["SttTip"] = (
                "TinyASR (Telegram): сверхлёгкая INT4-модель (36 МБ, CPU, EN/RU/UK + пунктуация и автоопределение языка).",
                "TinyASR (Telegram): ultra-light INT4 model (36 MB, CPU, EN/RU/UK + punctuation and auto language detection)."),
            ["SttSmall"] = ("Быстрая", "Fast"),
            ["SttTurbo"] = ("Точная", "Accurate"),
            ["SttGigaam"] = ("GigaAM v4", "GigaAM v4"),
            ["SecSttDev"] = ("ГДЕ РАСПОЗНАВАТЬ РЕЧЬ", "RECOGNITION DEVICE"),
            ["SttDevTip"] = (
                "NPU: экономно, видеокарта свободна для игр. Видеокарта: быстрее всего. Процессор: на любом ПК, но медленно. Смена перезапускает диктовку.",
                "NPU saves power and keeps GPU free for games. GPU is fastest. CPU works everywhere but slowly. Switching restarts dictation."),
            ["HwInit"] = ("Определяю железо…", "Detecting hardware..."),
            ["SttAskGet"] = ("Скачать и переключить", "Download & switch"),
            ["Cancel"] = ("Отмена", "Cancel"),
            ["SecLang"] = ("ЯЗЫК РАСПОЗНАВАНИЯ", "SPEECH LANGUAGE"),
            ["LangTip"] = (
                "Язык распознавания речи и голосовых ответов. «Авто» определяет язык каждой фразы, на коротких фразах иногда ошибается.",
                "Speech recognition and spoken reply language. Auto detects language per utterance (short words may occasionally misdetect)."),
            ["SecUiLang"] = ("ЯЗЫК ИНТЕРФЕЙСА", "INTERFACE LANGUAGE"),
            ["UiLangTip"] = (
                "Авто следует за языком интерфейса Windows. Язык распознавания речи выше задаётся отдельно.",
                "Auto follows the Windows display language. Speech recognition language above is configured independently."),
            ["SecSttCtx"] = ("СЛОВАРЬ ТЕРМИНОВ (TINYASR)", "CUSTOM TERMS (TINYASR)"),
            ["SttCtxTip"] = (
                "Слова, бренды и термины (до ~32 шт., через запятую или с новой строки), которые TinyASR подтягивает при распознавании речи. Применяется сразу без перезапуска.",
                "Words, brands, and technical terms (up to ~32, comma- or newline-separated) boosted by TinyASR during decoding. Applies immediately without restart."),
            ["SttCtxHint"] = ("Через запятую или с новой строки (до ~32 терминов)", "Comma- or newline-separated (up to ~32 terms)"),
            ["SttCtxSaved"] = ("Словарь сохранён, работает сразу", "Terms saved, active immediately"),
            ["ToVoice1"] = ("Выбор микрофона и проверка записи: на вкладке ", "Microphone selection and recording test: on the "),
            ["ToVoiceLink"] = ("«Звук и голос»", "Sound & Voice tab"),
            ["SecDlModels"] = ("СКАЧАННЫЕ МОДЕЛИ", "DOWNLOADED MODELS"),
            ["DlModelsTip"] = (
                "Единственная модель распознавания речи — Telegram TinyASR (~36 МБ). Её можно скачать заново, если файлы повреждены или удалены.",
                "The speech recognition engine is Telegram TinyASR (~36 MB). Re-download it here if files are missing."),

            // More tab
            ["SecFolders"] = ("ПАПКИ С ПРОГРАММАМИ", "APP FOLDERS"),
            ["FoldersTip"] = (
                "«Открой …» знает программы из меню «Пуск». Добавьте папку с портативными программами или играми, и помощник найдёт их по имени.",
                "App launching reads Start Menu apps by default. Add custom folders with portable apps or games so SaySo can open them by name."),
            ["AddFolder"] = ("Добавить папку", "Add folder"),
            ["SecCity"] = ("ГОРОД ДЛЯ ПОГОДЫ", "WEATHER CITY"),
            ["CityTip"] = (
                "Для ответов о погоде. Хранится только на этом ПК, можно сказать и голосом: «мой город Москва»",
                "Used for weather replies. Stored only on this PC; you can also say 'I am in London'."),
            ["SecData"] = ("ДАННЫЕ", "DATA"),
            ["DataTip"] = (
                "Экспорт сохраняет настройки, имя, команды и плагины в zip на рабочий стол, без токенов и ключей",
                "Exports settings, wake name, custom commands and plugins to a Desktop zip (API keys and tokens are excluded)."),
            ["Export"] = ("Экспорт настроек", "Export settings"),
            ["Import"] = ("Импорт", "Import"),
            ["Diag"] = ("Собрать отчёт для диагностики", "Collect diagnostic report"),
            ["DiagTip"] = (
                "Журналы, настройки и сведения о железе в zip на рабочий стол, без токенов и ключей",
                "Saves logs, settings and hardware info to a Desktop zip (tokens and API keys are excluded)."),
            ["SecAbout"] = ("О ПРОГРАММЕ", "ABOUT"),
            ["AboutTip"] = (
                "Проверяет последний выпуск на GitHub. Новую версию запустите поверх старой, настройки и модели сохранятся. Без вас SaySo ничего не скачивает.",
                "Checks the latest release on GitHub. Run a new installer over the current one to keep settings and models. Nothing downloads automatically."),
            ["AboutDesc"] = ("Голосовой помощник и диктовка для Windows. Открытый код, лицензия MIT.", "Voice assistant and dictation for Windows. Open source, MIT license."),
            ["CheckUpdate"] = ("Проверить обновления", "Check for updates"),
            ["GetUpdate"] = ("Скачать новую версию", "Download new version"),
            ["RepoBtn"] = ("Страница на GitHub", "GitHub page"),
            ["GuideBtn"] = ("Инструкция", "User guide"),

            // Dynamic code-behind strings
            ["PressCombo"] = ("Нажмите сочетание…  {0:0}", "Press shortcut…  {0:0}"),
            ["CmdArgHint"] = ("Введите сочетание клавиш", "Press or enter a key shortcut"),
            ["NeedModifier"] = ("Нужен хотя бы один модификатор (Ctrl, Alt, Shift, Win) или F13-F24 / Pause", "Need at least one modifier (Ctrl, Alt, Shift, Win) or F13-F24 / Pause"),
            ["ComboBusy"] = ("Это сочетание уже занято другой кнопкой", "This shortcut is already used by the other action"),
            ["ComboSaved"] = ("Сохранено: {0}. Работает через секунду; если занято другой программой, останется старое", "Saved: {0}. Active in a second; if taken by another app, the previous one stays"),
            ["SysDefaultVoice"] = ("Голос системы по умолчанию", "System default voice"),
            ["LoadingList"] = ("Загружаю список…", "Loading list…"),
            ["DefaultMic"] = ("Микрофон по умолчанию", "System default microphone"),
            ["MicFxOff"] = ("«Улучшение звука» выключено. Для диктовки лучше «Эффекты устройства по умолчанию».", "Audio enhancements are off. 'Device default effects' works better for dictation."),
            ["MicFxOk"] = ("Аппаратная работает, если драйвер это умеет, иначе как обычная.", "Hardware mode works if the driver supports it, otherwise falls back to standard."),
            ["MicReadyAlwaysHint"] = ("Микрофон открыт постоянно, в том числе от батареи. Это расходует заряд. В трее горит значок микрофона", "Microphone stays open continuously, even on battery (uses power). Tray mic badge is visible."),
            ["MicReadyPressHint"] = ("Микрофон открыт только пока нажата кнопка", "Microphone opens only while the key is held."),
            ["MicReadyLingerHint"] = ("После нажатия микрофон открыт ещё 5 минут, в трее горит значок микрофона", "Microphone stays open for 5 minutes after a press; tray mic badge is visible."),
            ["NameShort"] = ("Имя слишком короткое", "Name is too short"),
            ["NameSaved"] = ("Готово: зовите «{0}, …». Чтобы имя узнавалось лучше, нажмите «Тренировать имя».", "Done: call '{0}, …'. Click 'Train name' to improve wake accuracy."),
            ["GemmaHere"] = ("Gemma скачана. Включается тумблером на вкладке «Основное».", "Gemma is downloaded. Enable it on the General tab."),
            ["GemmaMissing"] = ("Gemma ещё не скачана (3.3 ГБ). Нужен бесплатный аккаунт Hugging Face, где принята лицензия Gemma, и его токен.", "Gemma is not downloaded yet (3.3 GB). Requires a free Hugging Face account with the Gemma license accepted and a token."),
            ["ProvNoneOffline"] = ("Только команды: ответы карточкой, без голоса. Интернета и свободного разговора нет.", "Commands only: card replies without speech. No internet lookup or free chat."),
            ["ProvNoneOnline"] = ("Команды, плагины и ответы из интернета работают без модели. Свободного разговора нет.", "Built-in commands, plugins and web answers work without a model. No free chat."),
            ["ProvNpuHint"] = ("Gemma 3 4B прямо на этом компьютере, без интернета. Около 4 ГБ памяти, устройство выбирается ниже.", "Gemma 3 4B locally on this PC, offline. ~4 GB RAM; device is chosen below."),
            ["ProvServerHint"] = ("Свой сервер: Ollama (http://127.0.0.1:11434), LM Studio (http://127.0.0.1:1234), llama.cpp.", "Local/custom server: Ollama (http://127.0.0.1:11434), LM Studio (http://127.0.0.1:1234), llama.cpp."),
            ["ProvCloudHint"] = ("Облачная модель. Бесплатный Gemini: адрес и модель уже подставлены, нужен только ключ. Фразы для модели уходят в интернет.", "Cloud model. Free Gemini endpoint and model are pre-filled; just enter your API key. Queries go online."),
            ["GemmaReloading"] = ("Перезагружаю Gemma на новом устройстве, это до полуминуты…", "Reloading Gemma on the selected device (~30 s)…"),
            ["PasteHfToken"] = ("Вставьте токен Hugging Face.", "Paste your Hugging Face token."),
            ["GemmaDl"] = ("Скачиваю Gemma, 3.3 ГБ. Это может занять от нескольких минут до получаса, окно можно закрыть позже…", "Downloading Gemma (3.3 GB). This may take several minutes; you can close this window later…"),
            ["GemmaDlProg"] = ("Скачиваю Gemma: {0}. Окно можно закрыть позже.", "Downloading Gemma: {0}. You can close this window later."),
            ["NotDownloaded"] = ("Не скачалась: {0}", "Download failed: {0}"),
            ["KeyNotSaved"] = ("Ключ не сохранён: {0}", "Key not saved: {0}"),
            ["Saved"] = ("Сохранено. ", "Saved. "),
            ["AssistantOnAdded"] = ("Помощник включён. ", "Assistant enabled. "),
            ["GemmaToggleHint"] = ("Gemma включается тумблером на вкладке «Основное».", "Toggle Gemma on the General tab."),
            ["SpeakHintOn"] = ("Ответы читаются выбранным голосом", "Replies are read aloud using the selected voice"),
            ["SpeakHintOff"] = ("Ответы только на карточке, без голоса", "Replies shown on card only, no voice"),
            ["SpeakCmdNeedVoice"] = ("Нужен включённый голос ответов", "Requires spoken replies enabled"),
            ["SpeakCmdOn"] = ("Команды подтверждаются голосом", "Commands are confirmed aloud"),
            ["SpeakCmdOff"] = ("Команды только на карточке", "Commands shown on card only"),
            ["ModelAssistantOff"] = ("Помощник выключен: установлена только диктовка", "Assistant is off: dictation-only mode"),
            ["ModelCloudBlocked"] = ("Облако выключено", "Cloud disabled"),
            ["ModelServerBlocked"] = ("Свой сервер выключен", "Custom server disabled"),
            ["ModelOfflineSuffix"] = (" режимом «Полностью офлайн»: команды работают без модели", " by Fully offline mode: commands work without a model"),
            ["ModelUnnamed"] = ("модель не указана", "model not specified"),
            ["ModelCloudOn"] = ("✓  Подключено: облако, {0}", "✓  Connected: cloud, {0}"),
            ["ModelServerOn"] = ("✓  Подключено: свой сервер, {0}", "✓  Connected: custom server, {0}"),
            ["GemmaLoaded"] = ("загружена", "loaded"),
            ["GemmaLoading"] = ("загружается", "loading"),
            ["GemmaUnloaded"] = ("выгружена", "unloaded"),
            ["ModelNpuOn"] = ("✓  Подключено: Gemma на этом компьютере ({0}), {1}", "✓  Connected: local Gemma ({0}), {1}"),
            ["ModelNone"] = ("Без модели: команды работают, свободного разговора нет", "No model: commands work, free chat off"),
            ["OfflineDisabledTip"] = ("Выключено: включён режим «Полностью офлайн»", "Disabled while Fully offline mode is on"),
            ["AskingModel"] = ("Спрашиваю модель…", "Querying model…"),
            ["NoReply"] = ("Не ответила: {0}", "No response: {0}"),
            ["RepliedIn"] = ("Ответила за {0} с: «{1}»", "Replied in {0} s: '{1}'"),
            ["ModelWorksIn"] = ("Модель работает, ответила за {0} с", "Model works, replied in {0} s"),
            ["Searching"] = ("Ищу…", "Searching…"),
            ["Failed"] = ("Не получилось: {0}", "Failed: {0}"),
            ["CityNotSet"] = ("не задан", "not set"),
            ["ChatIdNum"] = ("ID чата это число, например 123456789", "Chat ID must be a number, e.g. 123456789"),
            ["PasteBotToken"] = ("Вставьте токен бота от @BotFather", "Paste your bot token from @BotFather"),
            ["BadBotToken"] = ("Это не похоже на токен бота от @BotFather", "That does not look like a @BotFather bot token"),
            ["TokenNotSaved"] = ("Токен не сохранён: {0}", "Token not saved: {0}"),
            ["ChatSaved"] = ("Сохранено: чат {0}. Нажмите «Отправить проверку».", "Saved: chat {0}. Click 'Send test'."),
            ["TgWaiting"] = ("Жду сообщение боту (до 20 секунд): напишите ему /start или что угодно…", "Waiting up to 20 s for a message to your bot: send /start or anything…"),
            ["TgNoMsg"] = ("Токен сохранён, но сообщения боту не пришло. Напишите ему что угодно и нажмите «Привязать» ещё раз или впишите ID чата вручную.", "Token saved, no message received yet. Message your bot and click Link again, or enter your Chat ID manually."),
            ["TgLinked"] = ("Привязано: {0} (чат {1}). ID можно скопировать из поля.", "Linked: {0} (chat {1}). Copy the ID if needed."),
            ["ActOpenApp"] = ("Открыть программу", "Open application"),
            ["ArgApp"] = ("ПРОГРАММА (НАЗВАНИЕ ИЛИ ПУТЬ)", "APP (NAME OR PATH)"),
            ["ActOpenUrl"] = ("Открыть сайт", "Open website"),
            ["ArgUrl"] = ("АДРЕС ({*} = ХВОСТ ФРАЗЫ)", "URL ({*} = PHRASE TAIL)"),
            ["ActOpenFolder"] = ("Открыть папку", "Open folder"),
            ["ArgFolder"] = ("ПАПКА", "FOLDER"),
            ["ActHotkey"] = ("Нажать сочетание клавиш", "Press shortcut keys"),
            ["ArgKeys"] = ("СОЧЕТАНИЕ КЛАВИШ", "SHORTCUT KEYS"),
            ["ActTypeText"] = ("Напечатать текст", "Type text"),
            ["ArgText"] = ("ТЕКСТ ({*} = ХВОСТ ФРАЗЫ)", "TEXT ({*} = PHRASE TAIL)"),
            ["ActWebhook"] = ("Вызвать webhook", "Call webhook"),
            ["ArgWebhook"] = ("АДРЕС WEBHOOK", "WEBHOOK URL"),
            ["ActScript"] = ("Команда PowerShell (с подтверждением)", "PowerShell command (with confirmation)"),
            ["ArgScript"] = ("КОМАНДА POWERSHELL", "POWERSHELL COMMAND"),
            ["ActSay"] = ("Только ответить", "Reply only"),
            ["ArgNone"] = ("НЕ НУЖЕН", "NOT NEEDED"),
            ["CmdPick"] = ("Выберите команду слева или создайте новую", "Select a command on the left or create a new one"),
            ["CmdNeedPhrase"] = ("Нужна хотя бы одна фраза", "Enter at least one trigger phrase"),
            ["CmdSaved"] = ("Сохранено, работает сразу", "Saved and active immediately"),
            ["CmdMatch"] = ("Сработает: «{0}»", "Matched: '{0}'"),
            ["CmdMatchTail"] = (", хвост «{0}»", ", tail '{0}'"),
            ["CmdNoMatch"] = ("Ни одна моя команда не подходит: фразу разберут встроенные команды или модель", "No custom command matched: built-in commands or the LLM will handle it"),
            ["PlugBuiltin"] = ("встроенный", "built-in"),
            ["PlugUser"] = ("свой", "custom"),
            ["NoPlugins"] = ("Плагинов нет", "No plugins found"),
            ["HwFailed"] = ("Не удалось определить железо: {0}", "Hardware detection failed: {0}"),
            ["HwFound"] = ("Найдено: {0}. Рекомендуется: {1}.", "Detected: {0}. Recommended: {1}."),
            ["ModSmallTitle"] = ("Быстрая (Whisper small)", "Fast (Whisper small)"),
            ["ModSmallShort"] = ("Быстрая (Whisper small)", "Fast (Whisper small)"),
            ["ModSmallNote"] = ("~0.8 ГБ памяти", "~0.8 GB RAM"),
            ["ModTurboTitle"] = ("Whisper turbo для видеокарты и процессора", "Whisper turbo for GPU & CPU"),
            ["ModTurboShort"] = ("Whisper turbo", "Whisper turbo"),
            ["ModTurboNote"] = ("~1.3-2 ГБ памяти", "~1.3-2 GB RAM"),
            ["ModTurboNpuTitle"] = ("Whisper turbo для NPU", "Whisper turbo for NPU"),
            ["ModTurboNpuNote"] = ("первый запуск ~6 мин, ~2 ГБ памяти", "first compile ~6 min, ~2 GB RAM"),
            ["ModGigaamTitle"] = ("GigaAM v4 (Сбер, RU/EN, пунктуация)", "GigaAM v4 (Sber, RU/EN, punctuation)"),
            ["ModGigaamShort"] = ("GigaAM v4", "GigaAM v4"),
            ["ModGigaamNote"] = ("NPU/GPU/CPU, первый запуск на NPU ~1 мин", "NPU/GPU/CPU, first NPU compile ~1 min"),
            ["ModTinyAsrTitle"] = ("TinyASR (Telegram, EN/RU/UK, пунктуация)", "TinyASR (Telegram, EN/RU/UK, punctuation)"),
            ["ModTinyAsrShort"] = ("TinyASR", "TinyASR"),
            ["ModTinyAsrNote"] = ("работает на CPU, сверхлёгкая (INT4), скачивается с GitHub", "runs on CPU, ultra-light (INT4), downloads from GitHub"),
            ["ModGemmaTitle"] = ("Gemma 3 4B, языковая модель", "Gemma 3 4B language model"),
            ["ModGemmaNote"] = ("~4 ГБ памяти, нужен токен", "~4 GB RAM, token required"),
            ["ModelsReadErr"] = ("Не удалось прочитать модели: {0}", "Failed to list models: {0}"),
            ["ModNotDl"] = ("не скачана", "not downloaded"),
            ["ModPrepNpu"] = ("готовится для NPU", "compiling for NPU"),
            ["ModActive"] = ("используется", "active"),
            ["ModDl"] = ("скачана", "downloaded"),
            ["Select"] = ("Выбрать", "Select"),
            ["Selected"] = ("Выбрана", "Selected"),
            ["Delete"] = ("Удалить", "Delete"),
            ["Download"] = ("Скачать", "Download"),
            ["ModActiveTip"] = ("Сейчас используется: сначала выберите другую модель", "Currently active: switch to another model first"),
            ["GB"] = ("ГБ", "GB"),
            ["MB"] = ("МБ", "MB"),
            ["MbOf"] = ("{0} из {1} МБ", "{0} of {1} MB"),
            ["DlBg"] = ("Скачиваю: {0}. Окно можно закрыть, загрузка продолжится.", "Downloading: {0}. You can close this window; download continues in the background."),
            ["Downloading"] = ("Скачиваю…", "Downloading…"),
            ["ModDone"] = ("Модель скачана.", "Model downloaded."),
            ["ModDlFail"] = ("Не скачалась: {0}. Возможно, для скачивания потребуется VPN. Повторите загрузку: скачанное не пропадёт.", "Download failed: {0}. A VPN may be needed; retry to resume partial files."),
            ["Deleting"] = ("Удаляю…", "Deleting…"),
            ["NotDeleted"] = ("Не удалилась: {0}", "Delete failed: {0}"),
            ["Deleted"] = ("Удалено: {0}.", "Deleted: {0}."),
            ["SttNeedModel"] = ("Для {0} нужна модель «{1}», {2} МБ. Она не скачана.", "{0} requires '{1}' ({2} MB), which is not downloaded."),
            ["SttNoModel"] = ("Для {0} нет скачанной модели. Скачайте её справа, в «Скачанных моделях».", "No speech model downloaded for {0}. Download one on the right."),
            ["SttPrepSmall"] = ("Работает GigaAM v4. Whisper turbo для NPU готовится первый раз, около 6 минут, потом включится сам.", "Running GigaAM v4. Whisper turbo NPU model is compiling (~6 min on first use) and will switch automatically."),
            ["SttPrepWait"] = ("Whisper turbo для NPU готовится первый раз, около 6 минут. Диктовка заработает, когда модель будет готова.", "Whisper turbo NPU model is compiling (~6 min on first use). Dictation will start once ready."),
            ["SttMoved"] = (" На {0} запустить не удалось, подробности в dictate.log.", " Failed to start on {0}; see dictate.log."),
            ["SttReady"] = ("Готово: {0} на {1}.{2}", "Ready: {0} on {1}.{2}"),
            ["SttRestarting"] = ("{0}  Перезапускаю распознавание, диктовка пока не работает… {1} с", "{0}  Restarting speech recognition, dictation paused… {1} s"),
            ["SttTimeout"] = ("Распознавание долго не запускается. Подробности в dictate.log в папке программы.", "Speech engine is taking too long to start. Check dictate.log in the app folder."),
            ["NoAppFolders"] = ("Пока нет: «открой …» знает программы из меню «Пуск».", "None yet: app launching already indexes your Start Menu."),
            ["FolderUnreadable"] = ("не удалось прочитать", "failed to read"),
            ["FolderMissing"] = ("папка не найдена", "folder not found"),
            ["FolderNoApps"] = ("программ не нашлось", "no apps found"),
            ["TapToSeeAll"] = ("Нажмите, чтобы увидеть все", "Click to view all"),
            ["Remove"] = ("Убрать", "Remove"),
            ["RemovedFolder"] = ("Убрано: {0}", "Removed: {0}"),
            ["FolderAppsHead"] = ("«Открой …» знает из этой папки: {0}", "Apps indexed in this folder: {0}"),
            ["PickAppFolder"] = ("Папка с программами или играми", "Select folder with apps or games"),
            ["FolderExists"] = ("Эта папка уже в списке", "This folder is already listed"),
            ["FolderAdded"] = ("Добавлено. Скажите «открой …» и название программы.", "Added. Say 'open …' followed by the app name."),
            ["Exported"] = ("Сохранено на рабочий стол: {0}. Токены и ключи не входят, их вводят заново.", "Saved to Desktop: {0}. API keys and tokens are excluded."),
            ["ImportFilter"] = ("Настройки SaySo (*.zip)|*.zip", "SaySo settings (*.zip)|*.zip"),
            ["Imported"] = ("Настройки загружены", "Settings imported"),
            ["Collecting"] = ("Собираю…", "Collecting…"),
            ["ReportReady"] = ("Отчёт на рабочем столе: {0}. Токенов и ключей в нём нет.", "Report saved to Desktop: {0}. No tokens or keys included."),
            ["Checking"] = ("Проверяю…", "Checking…"),
            ["DownloadVer"] = ("Скачать SaySo {0}", "Download SaySo {0}"),
            ["NewerFound"] = ("Есть новая версия {0}. Скачайте установщик и запустите поверх: настройки и модели сохранятся.", "New version {0} available. Run the new installer on top to keep settings and models."),
            ["NoReleases"] = ("Выпусков на GitHub не нашлось", "No GitHub releases found"),
            ["LatestVer"] = ("Установлена последняя версия ({0})", "Up to date ({0})"),
            ["CheckFailed"] = ("Не удалось проверить: {0}. Возможно, нет интернета.", "Update check failed: {0}. Check your internet connection.")
        };
    }
}
