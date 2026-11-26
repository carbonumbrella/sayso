using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;

namespace ClawVoice
{
    /// <summary>First start after installing (settings without "setup_done"): language, hotkeys, language model,
    /// microphone with a test recording (last: the first start compiles Whisper meanwhile), then a first command to try. Everything can be changed later in Settings.</summary>
    public sealed class WizardWindow : Window
    {
        readonly TextBlock _title, _text;
        readonly StackPanel _body;
        readonly Button _back, _next;
        int _page;
        JsonObject _hw = new();

        static Style S(string key) => (Style)Application.Current.FindResource(key);

        public WizardWindow()
        {
            Title = "SaySo"; Width = 640; SizeToContent = SizeToContent.Height; ResizeMode = ResizeMode.NoResize;
            Responsive.Attach(this, 640);  // re-centered and width-capped on rotation
            WindowStyle = WindowStyle.None; AllowsTransparency = true; Background = Brushes.Transparent;
            WindowStartupLocation = WindowStartupLocation.CenterScreen;
            FontFamily = new FontFamily("Segoe UI Variable Text, Segoe UI"); FontSize = 14;
            Icon = System.Windows.Media.Imaging.BitmapFrame.Create(new Uri("pack://application:,,,/app.ico"));
            SetResourceReference(ForegroundProperty, "Fg");
            _title = new TextBlock { FontSize = 22, FontWeight = FontWeights.SemiBold };
            _text = new TextBlock { TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 10, 0, 0) };
            _text.SetResourceReference(TextBlock.ForegroundProperty, "Sub");
            _body = new StackPanel { Margin = new Thickness(0, 16, 0, 0), MinHeight = 150 };
            _back = new Button { Content = "Назад", Style = S("Flat") };
            _next = new Button { Content = "Дальше", Style = S("Flat"), Foreground = Brushes.White };
            _next.SetResourceReference(BackgroundProperty, "Accent");
            _back.Click += (_, _) => Show(_page - 1);
            _next.Click += (_, _) => { if (_page == 4) Finish(); else Show(_page + 1); };
            var buttons = new Grid { Margin = new Thickness(0, 20, 0, 0) };
            buttons.ColumnDefinitions.Add(new ColumnDefinition());
            buttons.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(8) });
            buttons.ColumnDefinitions.Add(new ColumnDefinition());
            Grid.SetColumn(_next, 2);
            buttons.Children.Add(_back); buttons.Children.Add(_next);
            var panel = new StackPanel { Margin = new Thickness(28, 24, 28, 24) };
            foreach (var c in new UIElement[] { _title, _text, _body, buttons }) panel.Children.Add(c);
            Content = new Border { Style = S("Frame"), Child = panel };
            MouseLeftButtonDown += (_, _) => { try { DragMove(); } catch { } };
            Task.Run(() => _hw = Stack.Cli("hw"));
            Show(0);
        }

        static TextBlock Section(string t)
        {
            var b = new TextBlock { Text = t, Style = S("Label") };
            return b;
        }

        /// <summary>For SaySo.exe --render wizard0..4 (UX pictures without a window).</summary>
        public void GoTo(int page) => Show(page);

        void Show(int page)
        {
            bool assistant = (bool?)SettingsWindow.Read()["assistant"] != false;
            if (!assistant && page == 2) page = _page < 2 ? 3 : 1;  // dictation only: no model page
            _page = Math.Clamp(page, 0, 4);
            _body.Children.Clear();
            _back.Visibility = _page == 0 ? Visibility.Hidden : Visibility.Visible;
            _back.Content = Lang.T("Назад", "Back");
            _next.Content = _page == 4 ? Lang.T("Готово", "Done") : Lang.T("Дальше", "Next");
            var s = SettingsWindow.Read();
            string name = (string?)s["assistant_name"] ?? Lang.T("Сэйсо", "SaySo");
            switch (_page)
            {
                case 0:
                    _title.Text = Lang.T("Привет! Это SaySo", "Hi! This is SaySo");
                    _text.Text = Lang.T(
                        "Голосовой помощник, который работает на этом компьютере: диктовка в любое поле ввода и команды голосом. Настроим за минуту.",
                        "An on-device voice assistant and dictation engine for Windows: dictate into any text field and run voice commands. Takes a minute to set up.");
                    _body.Children.Add(Section(Lang.T("ЯЗЫК", "LANGUAGE")));
                    var seg = new UniformGrid { Rows = 1 };
                    foreach (var (title, code) in new[] { ("Русский", "ru"), ("English", "en"), (Lang.T("Авто", "Auto"), "auto") })
                    {
                        var rb = new RadioButton { Content = title, GroupName = "wlang", Style = S("Seg"),
                                                   IsChecked = ((string?)s["language"] ?? (Lang.IsRu ? "ru" : "en")) == code };
                        rb.Click += (_, _) =>
                        {
                            SettingsWindow.Set("language", code);
                            SettingsWindow.Set("ui_language", code);
                            Lang.Apply(Application.Current.Resources, code);
                            Show(0);
                        };
                        seg.Children.Add(rb);
                    }
                    _body.Children.Add(new Border { Style = S("SegBox"), Child = seg });
                    var langSub = new TextBlock
                    {
                        Text = Lang.T("«Авто» следует за языком Windows и распознаёт речь автоматически. В настройках язык интерфейса и речи можно задать отдельно.",
                                      "Auto follows your Windows UI language and auto-detects speech. Both can be set separately in Settings later."),
                        TextWrapping = TextWrapping.Wrap, FontSize = 12, Margin = new Thickness(4, 10, 0, 0)
                    };
                    langSub.SetResourceReference(TextBlock.ForegroundProperty, "Sub");
                    _body.Children.Add(langSub);
                    break;
                case 3:
                    _title.Text = Lang.T("Микрофон", "Microphone");
                    _text.Text = Lang.T(
                        "Выберите микрофон и нажмите «Проверить»: скажите любую фразу, и я покажу, что услышала.",
                        "Pick your microphone and click Test mic: say any phrase and check the recognized text.");
                    var box = new ComboBox { Style = S("Combo") };
                    var heard = new TextBlock { TextWrapping = TextWrapping.Wrap, Margin = new Thickness(4, 10, 0, 0) };
                    var test = new Button { Content = Lang.T("Проверить", "Test mic"), Style = S("Flat"), Margin = new Thickness(0, 10, 0, 0) };
                    _body.Children.Add(Section(Lang.T("МИКРОФОН", "MICROPHONE"))); _body.Children.Add(box); _body.Children.Add(test); _body.Children.Add(heard);
                    Task.Run(() => Stack.Cli("mics")).ContinueWith(t => Dispatcher.Invoke(() =>
                    {
                        var list = new List<string> { Lang.T("Микрофон по умолчанию", "Default microphone") };
                        if (t.Result["devices"] is JsonArray a) list.AddRange(a.Select(x => (string)x!));
                        box.ItemsSource = list;
                        box.SelectedIndex = Math.Max(0, list.IndexOf((string?)SettingsWindow.Read()["mic_device"] ?? ""));
                        box.SelectionChanged += (_, _) =>
                        {
                            SettingsWindow.Set("mic_device", box.SelectedIndex <= 0 ? "" : (string)box.SelectedItem);
                            ((App)Application.Current).RestartDictationSoon();
                            heard.Text = Lang.T("Микрофон сменён, через пару секунд можно проверять", "Microphone switched, wait a second before testing");
                        };
                    }));
                    test.Click += async (_, _) =>
                    {
                        test.IsEnabled = false;
                        string r = await Record(4, st => heard.Text = st);
                        if (r.StartsWith("!"))  // the first request can meet the mic still opening: one quiet retry
                        {
                            await Task.Delay(1500);
                            r = await Record(4, st => heard.Text = st);
                        }
                        test.IsEnabled = true;
                        heard.Text = r.StartsWith("!") ? Lang.T("Не получилось: ", "Failed: ") + r[1..]
                                   : r.Length == 0 ? Lang.T("Ничего не услышала. Проверьте микрофон", "Nothing heard. Check your microphone")
                                   : Lang.T($"Услышала: «{r}»", $"Heard: '{r}'");
                    };
                    break;
                case 1:
                    _title.Text = Lang.T("Кнопки", "Hotkeys");
                    string dict = SettingsWindow.HotkeyText((string?)s["hotkey_dictation"] ?? SettingsWindow.DefaultDictation),
                           cmd = SettingsWindow.HotkeyText((string?)s["hotkey_gemma"] ?? SettingsWindow.DefaultGemma);
                    if (assistant && s["one_button"] is null) { SettingsWindow.Set("one_button", true); s = SettingsWindow.Read(); }  // first run: one key
                    bool one = assistant && (bool?)s["one_button"] == true;
                    _text.Text = !assistant
                        ? Lang.T(
                            $"Диктовка: держите {dict}, говорите, отпустите: текст вставится у курсора. «Удали» стирает последний кусок. Сочетание меняется в настройках.",
                            $"Dictation: hold {dict}, speak, release to insert text at cursor. Say 'delete' to remove the last segment. Shortcut can be changed in Settings.")
                        : one
                        ? Lang.T(
                            $"Одна кнопка {dict}. Коротко нажмите и скажите команду, например «громкость сорок». Держите, говорите, отпустите: текст вставится у курсора, «удали» стирает последний кусок. А ещё можно позвать по имени: «{name}, сколько времени?».",
                            $"Single key {dict}. Tap it and say a command such as 'volume forty'. Hold and speak to dictate text at cursor (say 'delete' to remove the last part). Or call by wake word: '{name}, what time is it?'.")
                        : Lang.T(
                            $"Диктовка: держите {dict}, говорите, отпустите: текст вставится у курсора, «удали» стирает последний кусок. Команда: нажмите {cmd} и скажите, например, «громкость сорок». А ещё можно позвать по имени: «{name}, сколько времени?».",
                            $"Dictation: hold {dict}, speak, release to dictate at cursor. Command: press {cmd} and say e.g. 'volume forty'. Or call by name: '{name}, what time is it?'.");
                    if (assistant)
                    {
                        var keys = new UniformGrid { Rows = 1 };
                        foreach (var (title, val) in new[] { (Lang.T("Одна кнопка", "One key"), true), (Lang.T("Две кнопки", "Two keys"), false) })
                        {
                            var rb = new RadioButton { Content = title, GroupName = "wkeys", Style = S("Seg"), IsChecked = one == val };
                            rb.Click += (_, _) => { SettingsWindow.Set("one_button", val); Show(1); };
                            keys.Children.Add(rb);
                        }
                        _body.Children.Add(new Border { Style = S("SegBox"), Child = keys });
                    }
                    _body.Children.Add(new ClawButtonsPanel(wizard: true));  // MSI Claw with ClawTweaks: one press sets M1 (and M2)
                    break;
                case 2:
                    _title.Text = Lang.T("Языковая модель (необязательно)", "Language Model (optional)");
                    _text.Text = Lang.T(
                        "Без модели работают все команды, диктовка и ответы из интернета. Модель нужна для свободного разговора и сложных просьб.",
                        "All built-in commands, dictation and web lookups work without a language model. A model adds free conversation and complex requests.");
                    // Gemini (free key) for everyone; Gemma only where there is an NPU (on a CPU it makes no sense)
                    bool npu = (bool?)_hw["npu"] == true;
                    bool gemma = (bool?)Stack.Cli("models")["gemma"] == true;
                    var prov = (string?)(s["llm"] as JsonObject)?["provider"] ?? "none";
                    var mseg = new UniformGrid { Rows = 1 };
                    var keyPanel = new StackPanel { Visibility = prov == "cloud" ? Visibility.Visible : Visibility.Collapsed };
                    var note = new TextBlock { TextWrapping = TextWrapping.Wrap, FontSize = 12, Margin = new Thickness(4, 8, 0, 0) };
                    note.SetResourceReference(TextBlock.ForegroundProperty, "Sub");
                    void Note(string code) => note.Text = code == "cloud"
                        ? Lang.T("Бесплатный ключ Gemini: нажмите «Получить ключ», войдите в Google-аккаунт, нажмите «Create API key» и вставьте ключ сюда.",
                                 "Free Gemini API key: click Get key, sign in with Google, click Create API key, and paste it below.")
                        : code == "npu" ? (gemma ? Lang.T("Gemma уже скачана и будет работать на этом компьютере, без интернета.", "Gemma is already downloaded and runs locally offline.")
                                                 : Lang.T("Gemma скачивается потом в настройках, вкладка «Помощник». Нужен бесплатный аккаунт Hugging Face.", "Download Gemma later in Settings > Assistant. Requires a free Hugging Face account."))
                        : Lang.T("Модель можно подключить позже на вкладке «Помощник».", "You can connect a model later on the Assistant tab.");
                    var options = new List<(string, string)> { (Lang.T("Без модели", "No model"), "none"), (Lang.T("Gemini, бесплатно", "Gemini (free)"), "cloud") };
                    options.Add((Lang.T("Локально", "Local"), "npu"));
                    foreach (var (title, code) in options)
                    {
                        var rb = new RadioButton { Content = title, GroupName = "wprov", Style = S("Seg"), IsChecked = prov == code };
                        rb.Click += (_, _) =>
                        {
                            SettingsWindow.Set("llm", new JsonObject
                            {
                                ["provider"] = code,
                                ["url"] = code == "cloud" ? "https://generativelanguage.googleapis.com/v1beta/openai" : "http://127.0.0.1:8081",
                                ["model"] = code == "cloud" ? "gemini-3.5-flash-lite" : ""
                            });
                            keyPanel.Visibility = code == "cloud" ? Visibility.Visible : Visibility.Collapsed;
                            Note(code);
                        };
                        mseg.Children.Add(rb);
                    }
                    _body.Children.Add(Section(Lang.T("МОДЕЛЬ", "MODEL")));
                    _body.Children.Add(new Border { Style = S("SegBox"), Child = mseg });
                    var key = new PasswordBox { Style = S("Secret") };
                    var keyRow = new Grid { Margin = new Thickness(0, 8, 0, 0) };
                    keyRow.ColumnDefinitions.Add(new ColumnDefinition());
                    keyRow.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(8) });
                    keyRow.ColumnDefinitions.Add(new ColumnDefinition());
                    var getKey = new Button { Content = Lang.T("Получить ключ", "Get key"), Style = S("Flat") };
                    getKey.Click += (_, _) => Stack.Open("https://aistudio.google.com/apikey");
                    var saveKey = new Button { Content = Lang.T("Сохранить ключ", "Save key"), Style = S("Flat") };
                    saveKey.Click += (_, _) =>
                    {
                        if (key.Password.Trim().Length == 0) return;
                        var r = Stack.Cli("secret llm_api_key", key.Password.Trim());
                        key.Password = "";
                        note.Text = r["error"] is { } err
                            ? Lang.T("Ключ не сохранён: ", "Failed to save key: ") + err
                            : Lang.T("Ключ сохранён. Можно говорить «давай поговорим».", "Key saved. You can say 'let's talk'.");
                    };
                    Grid.SetColumn(saveKey, 2);
                    keyRow.Children.Add(getKey);
                    keyRow.Children.Add(saveKey);
                    keyPanel.Children.Add(Section(Lang.T("КЛЮЧ GEMINI (ХРАНИТСЯ ЗАШИФРОВАННЫМ)", "GEMINI API KEY (ENCRYPTED)")));
                    keyPanel.Children.Add(key);
                    keyPanel.Children.Add(keyRow);
                    _body.Children.Add(keyPanel);
                    Note(prov);
                    _body.Children.Add(note);
                    break;
                case 4 when !assistant:
                    _title.Text = Lang.T("Готово", "All set");
                    _text.Text = Lang.T(
                        $"Откройте любое поле ввода, держите {SettingsWindow.HotkeyText((string?)s["hotkey_dictation"] ?? SettingsWindow.DefaultDictation)} и говорите. Голосовые команды и помощника можно включить потом в настройках.",
                        $"Focus any text field, hold {SettingsWindow.HotkeyText((string?)s["hotkey_dictation"] ?? SettingsWindow.DefaultDictation)} and speak. Voice commands and assistant can be enabled later in Settings.");
                    break;
                case 4:
                    _title.Text = Lang.T("Готово", "All set");
                    string tap = (bool?)s["one_button"] == true
                        ? Lang.T("коротко нажмите ", "tap ") + SettingsWindow.HotkeyText((string?)s["hotkey_dictation"] ?? SettingsWindow.DefaultDictation)
                        : Lang.T("нажмите ", "press ") + SettingsWindow.HotkeyText((string?)s["hotkey_gemma"] ?? SettingsWindow.DefaultGemma);
                    _text.Text = Lang.T(
                        $"Попробуйте: «{name}, сколько времени?» или {tap} и скажите «что ты умеешь». Чтобы я лучше узнавала имя по вашему голосу, пройдите короткую тренировку.",
                        $"Try saying '{name}, what time is it?' or {tap} and say 'what can you do'. Run a quick wake-word training below to improve recognition.");
                    var train = new Button { Content = Lang.T("Тренировать имя", "Train wake word"), Style = S("Flat") };
                    train.Click += (_, _) => ((App)Application.Current).ShowTrainer();
                    _body.Children.Add(train);
                    break;
            }
        }

        /// <summary>Records through dictate.py (UDP 47323). UDP "connection reset" means nobody listens yet: right
        /// after the microphone is changed dictate.py restarts, and on a CPU (AMD) the model takes 10-20 s to load,
        /// so keep asking for up to 40 s before calling it not running.</summary>
        public static async Task<string> Record(int sec, Action<string> status)
        {
            // a first start loads (and on an NPU compiles) Whisper for up to a minute: wait for it quietly, and say
            // "Говори" only once dictate.py answers, or the word flashed between the waits and the speech was lost
            var until = DateTime.Now.AddSeconds(90);
            while (true)
            {
                try
                {
                    using var udp = new UdpClient(0, AddressFamily.InterNetwork);
                    var ep = new IPEndPoint(IPAddress.Loopback, 47323);
                    byte[] ping = Encoding.UTF8.GetBytes("{\"cmd\":\"ping\"}");
                    await udp.SendAsync(ping, ping.Length, ep);
                    var pong = udp.ReceiveAsync();
                    if (await Task.WhenAny(pong, Task.Delay(3000)) != pong) throw new SocketException((int)SocketError.ConnectionReset);
                    _ = pong.Result;  // surfaces a "connection reset" (nobody listens yet) as the exception below
                    status(Lang.T("Говорите…", "Speak..."));
                    byte[] req = Encoding.UTF8.GetBytes($"{{\"cmd\":\"record\",\"sec\":{sec}}}");
                    await udp.SendAsync(req, req.Length, new IPEndPoint(IPAddress.Loopback, 47323));
                    var recv = udp.ReceiveAsync();
                    if (await Task.WhenAny(recv, Task.Delay(sec * 1000 + 15000)) != recv)
                        return "!" + Lang.T("диктовка ещё запускается, попробуйте через минуту", "dictation is still starting, try again in a minute");
                    var j = JsonNode.Parse(Encoding.UTF8.GetString(recv.Result.Buffer))!;
                    return j["error"] is { } e ? "!" + e : ((string?)j["text"] ?? "").Trim();
                }
                catch (Exception e) when (e is SocketException { SocketErrorCode: SocketError.ConnectionReset } ||
                                          e.InnerException is SocketException { SocketErrorCode: SocketError.ConnectionReset })
                {
                    if (DateTime.Now > until)
                        return "!" + Lang.T("распознавание речи не запустилось. Причина в журнале dictate.log в папке программы",
                                            "speech recognition did not start. See dictate.log in the program folder");
                    status(Lang.T(
                        $"Распознавание запускается, при первом запуске это до минуты… {(int)(DateTime.Now - until.AddSeconds(-90)).TotalSeconds} с",
                        $"Starting speech engine (up to a minute on first launch)… {(int)(DateTime.Now - until.AddSeconds(-90)).TotalSeconds} s"));
                    await Task.Delay(2000);
                }
                catch (Exception e) { return "!" + e.Message; }
            }
        }

        void Finish()
        {
            SettingsWindow.Set("setup_done", true);
            ((App)Application.Current).RestartDictationSoon();  // language / microphone from the wizard
            Close();
        }
    }
}
