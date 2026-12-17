using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net.Http;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;

namespace ClawVoice
{
    /// <summary>SaySo settings. Everything applies at once: settings.json is re-read by Python on use; language,
    /// microphone and speech device restart the dictation; secrets go to the DPAPI file via sayso_cli.</summary>
    public partial class SettingsWindow : Window
    {
        bool _loading, _gemmaBusy;
        readonly ClawButtonsPanel _clawButtons = new();  // offers to put the new hotkeys on M1/M2 after a change
        readonly DispatcherTimer _tick = new() { Interval = TimeSpan.FromSeconds(1) };
        App AppRef => (App)Application.Current;

        public SettingsWindow()
        {
            InitializeComponent();
            Responsive.Attach(this, 900, PagesScroll, TabsGrid);  // portrait Claw: one column, scrolling, centered
            TitleBar.MouseLeftButtonDown += (_, e) => { if (e.ButtonState == MouseButtonState.Pressed) DragMove(); };
            CloseBtn.Click += (_, _) => Close();
            // closing destroys the window (App makes a new one on show): a hidden WPF window keeps its pages'
            // memory. Only a download in progress keeps it, hidden, so its progress and result are not lost.
            Closing += (_, e) => { if (_modelBusy || _gemmaBusy) { e.Cancel = true; Hide(); } };
            foreach (var (tab, page) in Tabs()) tab.Checked += (_, _) => ShowPage(page);

            // main
            DictationSwitch.Click += (_, _) => { bool on = DictationSwitch.IsChecked == true; Task.Run(() => AppRef.SetDictation(on)); };
            GemmaSwitch.Click += (_, _) => { bool on = GemmaSwitch.IsChecked == true; Task.Run(() => AppRef.SetGemma(on)); };
            ListenSwitch.Click += (_, _) => Stack.Listening = ListenSwitch.IsChecked == true;
            foreach (var (rb, mode) in new[] { (MicReadyAlways, "always"), (MicReadyLinger, "linger"), (MicReadyPress, "press") })
                rb.Click += (_, _) => { Set("mic_ready", mode); MicReadyShow(); States(); };
            BeepSwitch.Click += (_, _) => Set("beeps", BeepSwitch.IsChecked == true);
            SpeakSwitch.Click += (_, _) => { Set("speak_answers", SpeakSwitch.IsChecked == true); SpeakGate(); };
            SpeakCmdSwitch.Click += (_, _) => { Set("speak_commands", SpeakCmdSwitch.IsChecked == true); SpeakGate(); };
            LogSwitch.Click += (_, _) =>
            {
                Set("dictation_log", LogSwitch.IsChecked == true);
                LogBtn.IsEnabled = LogSwitch.IsChecked == true;
                AppRef.RestartDictationSoon();  // dictate.py opens its log at start
            };
            AutostartSwitch.Click += (_, _) => Autostart.Apply(AutostartSwitch.IsChecked == true);
            // turns the assistant on right here (commands without a model work); the model stays optional, one click away
            EnableAssistantBtn.Click += (_, _) =>
            {
                Set("assistant", true);
                Gate();
                Reload();
                AssistantOnNote.Visibility = Visibility.Visible;
            };
            ToModelLink.Click += (_, _) => TabModel.IsChecked = true;
            ToVoiceLink.Click += (_, _) => TabVoice.IsChecked = true;
            CommandsBtn.Click += (_, _) => AppRef.ShowCommands();
            AmbiBtn.Click += (_, _) => App.OpenAmbilight();
            AmbiBtn.Visibility = App.AmbilightInstalled ? Visibility.Visible : Visibility.Collapsed;
            LogBtn.Click += (_, _) => Stack.Open(Stack.DictateLog);
            HotkeyDictation.Click += (_, _) => Capture(HotkeyDictation);
            foreach (var (rb, one) in new[] { (KeysOne, true), (KeysTwo, false) })
                rb.Click += (_, _) => { Set("one_button", one); KeysMode(); _ = _clawButtons.Refresh(); };
            HotkeyGemma.Click += (_, _) => Capture(HotkeyGemma);
            HotkeyReset.Click += (_, _) => { Set("hotkey_dictation", DefaultDictation); Set("hotkey_gemma", DefaultGemma);
                                             HotkeyHint.Text = Lang.T("Вернула сочетания по умолчанию", "Restored default shortcuts"); ShowHotkeys(); _ = _clawButtons.Refresh(); };
            PreviewKeyDown += OnCaptureKey;
            _tick.Tick += (_, _) => States();
            IsVisibleChanged += (_, _) => { if (IsVisible) _tick.Start(); else _tick.Stop(); };

            // voice
            NameBtn.Click += (_, _) => SaveName();
            NameBox.KeyDown += (_, e) => { if (e.Key == Key.Return) SaveName(); };
            TrainBtn.Click += (_, _) => AppRef.ShowTrainer();
            foreach (var (rb, lang) in new[] { (LangRu, "ru"), (LangEn, "en"), (LangAuto, "auto") })
                rb.Click += (_, _) => { Set("language", lang); AppRef.RestartDictationSoon(); };
            foreach (var (rb, uiLang) in new[] { (UiLangAuto, "auto"), (UiLangRu, "ru"), (UiLangEn, "en") })
                rb.Click += (_, _) =>
                {
                    Set("ui_language", uiLang);
                    Lang.Apply(Application.Current.Resources, uiLang);
                    RefreshLanguage();
                    _ = Task.Run(() => Stack.Cli("help-gen"));
                };
            MicBox.SelectionChanged += (_, _) =>
            {
                if (_loading || MicBox.SelectedIndex < 0) return;
                Set("mic_device", MicBox.SelectedIndex == 0 ? "" : (string)MicBox.SelectedItem);
                AppRef.RestartDictationSoon();
                MicHeardText.Text = Lang.T("Микрофон сменён, через секунду можно проверять", "Microphone changed, wait a second before testing");
            };
            MicRefreshBtn.Click += async (_, _) => await RefreshMicsAsync();
            MicBox.DropDownOpened += async (_, _) => await RefreshMicsAsync();
            MicTestBtn.Click += async (_, _) =>
            {
                MicTestBtn.IsEnabled = false;
                MicHeardText.Text = Lang.T("Слушаю…", "Listening...");
                string r = await WizardWindow.Record(4, s => MicHeardText.Text = s);
                if (r.StartsWith("!"))
                {
                    await Task.Delay(1500);
                    r = await WizardWindow.Record(4, s => MicHeardText.Text = s);
                }
                MicTestBtn.IsEnabled = true;
                MicHeardText.Text = r.StartsWith("!") ? Lang.T("Не получилось: ", "Failed: ") + r[1..]
                                  : r.Length == 0 ? Lang.T("Ничего не услышала. Проверьте микрофон", "Nothing heard. Check your microphone")
                                  : Lang.T($"Услышала: «{r}»", $"Heard: '{r}'");
            };
            foreach (var (rb, proc) in new[] { (MicProcHw, "auto"), (MicProcOff, "normal") })
                rb.Click += (_, _) => { Set("mic_processing", proc); AppRef.RestartDictationSoon(); MicFxHint(); };
            MicFxBtn.Click += (_, _) => Stack.Open("ms-settings:sound-defaultinputproperties");
            Activated += (_, _) => MicFxHint();  // back from the Windows sound settings
            ClawButtonsHost.Content = _clawButtons;
            FollowSlider.ValueChanged += (_, _) => { Labels(); if (!_loading) Set("follow_sec", (int)FollowSlider.Value); };
            RateSlider.ValueChanged += (_, _) => { Labels(); if (!_loading) Set("tts_rate", (int)RateSlider.Value); };
            VolumeSlider.ValueChanged += (_, _) => { Labels(); if (!_loading) Set("tts_volume", (int)VolumeSlider.Value); };
            VoiceBox.SelectionChanged += (_, _) =>
            {
                if (_loading || VoiceBox.SelectedIndex < 0) return;
                VoicePicked((string)VoiceBox.SelectedItem, VoiceBox.SelectedIndex == 0);
            };
            VoiceTestBtn.Click += (_, _) =>
            {
                string item = VoiceBox.SelectedIndex <= 0 ? "" : (string)VoiceBox.SelectedItem;
                string? key = SileroKey(item);
                bool enSample = key == null && Voices.IsEnglishVoice(item);
                string text = enSample
                    ? $"{AssistantName()}: this is how my voice sounds."
                    : $"{AssistantName()}: так звучит мой голос.";
                if (key != null) SileroPreview(key, (int)RateSlider.Value, (int)VolumeSlider.Value, text);
                else Voices.Preview(item, (int)RateSlider.Value, (int)VolumeSlider.Value, text);
            };
            InitSilero();

            // model
            // another variant: the last check's "Ответила за 1.0 с" belonged to the old one
            foreach (var rb in new[] { ProvNone, ProvNpu, ProvServer, ProvCloud }) rb.Click += (_, _) => { ModelStatus.Text = ""; ModelFields(); };
            // "Скачать Gemma" needs the token first: grey until one is pasted
            HfTokenBox.PasswordChanged += (_, _) => GemmaGetBtn.IsEnabled = HfTokenBox.Password.Trim().Length > 0;
            GemmaGetBtn.IsEnabled = false;
            ModelSaveBtn.Click += (_, _) => SaveModel();
            ModelTestBtn.Click += async (_, _) => await TestModel();
            GeminiKeyBtn.Click += (_, _) => Stack.Open("https://aistudio.google.com/apikey");
            GemmaHowBtn.Click += (_, _) => Stack.Open(GuideUrl() + (Lang.IsRu ? "#gemma-на-этом-компьютере" : ""));
            GemmaGetBtn.Click += async (_, _) => await GetGemma();
            _ = DetectNpu();
            OfflineSwitch.Click += (_, _) => { Set("offline", OfflineSwitch.IsChecked == true); OfflineGate(); ModelFields(); ShowModelNow(); };
            CityBtn.Click += async (_, _) => await SetCity();
            CityBox.KeyDown += async (_, e) => { if (e.Key == Key.Return) await SetCity(); };

            // telegram
            TgLinkBtn.Click += async (_, _) => await TgLink();
            TgTestBtn.Click += async (_, _) =>
            {
                if (Read()["telegram_chat_id"] is null) { Toast(Lang.T("Сначала привяжите бота: напишите ему /start и нажмите «Привязать»", "Link the bot first: send /start to it and click Link"), false); return; }
                TgStatus.Text = Lang.T("Отправляю…", "Sending...");
                var r = await Task.Run(() => Stack.Cli("tg-test"));
                TgStatus.Text = r["error"] is { } err ? Lang.T("Не получилось: ", "Failed: ") + err : Lang.T("Отправлено, проверьте Телеграм", "Sent, check Telegram");
                Toast(TgStatus.Text, r["error"] is null);
            };

            // commands
            CmdDo.ItemsSource = GetActions().Select(a => a.Title).ToList();
            CmdDo.SelectionChanged += (_, _) => { CmdArgLabel.Text = CmdDo.SelectedIndex >= 0 ? GetActions()[CmdDo.SelectedIndex].ArgTitle : Lang.S("SecCmdArg"); CmdArgPlaceholder(); };
            CmdArg.PreviewKeyDown += OnCmdArgKey;
            CmdArg.TextChanged += (_, _) => CmdArgPlaceholder();
            CmdList.SelectionChanged += (_, _) => CmdShow();
            CmdNewBtn.Click += (_, _) =>
            {
                _cmds.Add(new JsonObject { ["say"] = new JsonArray(Lang.T("новая команда", "new command")), ["do"] = "open_url", ["url"] = "https://" });
                CmdWrite(); CmdFill(); CmdList.SelectedIndex = _cmds.Count - 1;
            };
            CmdDelBtn.Click += (_, _) => { if (CmdList.SelectedIndex >= 0) { _cmds.RemoveAt(CmdList.SelectedIndex); CmdWrite(); CmdFill(); } };
            CmdSaveBtn.Click += (_, _) => CmdSave();
            CmdFolderBtn.Click += (_, _) => { if (!File.Exists(CmdFile())) CmdWrite(); Stack.Open(CmdFile()); };
            CmdTestBtn.Click += async (_, _) => await CmdTest();
            CmdTestBox.KeyDown += async (_, e) => { if (e.Key == Key.Return) await CmdTest(); };

            // plugins
            PlugFolderBtn.Click += (_, _) => { Directory.CreateDirectory(Stack.UserPluginsDir); Stack.Open(Stack.UserPluginsDir); };

            // system
            foreach (var (rb, dev) in new[] { (DevAuto, "auto"), (DevNpu, "NPU"), (DevGpu, "GPU"), (DevCpu, "CPU") })
                rb.Click += async (_, _) => await SwitchStt(null, dev);
            SttAskGet.Click += async (_, _) => await SttAskDownload();
            SttAskCancel.Click += (_, _) => SttAskClose();
            foreach (var (rb, dev) in new[] { (LlmDevAuto, "auto"), (LlmDevNpu, "NPU"), (LlmDevGpu, "GPU"), (LlmDevCpu, "CPU") })
                rb.Click += (_, _) => ChooseLlmDevice(dev);
            AddAppFolderBtn.Click += async (_, _) => await AddAppFolder();
            ExportBtn.Click += (_, _) => Export();
            ImportBtn.Click += (_, _) => Import();
            DiagBtn.Click += async (_, _) => await Diagnostics();
            UpdateBtn.Click += async (_, _) => await CheckUpdate();
            UpdateGetBtn.Click += (_, _) => { if (_updatePage.Length > 0) Stack.Open(_updatePage); };
            RepoBtn.Click += (_, _) => Stack.Open(RepoUrl);
            GuideBtn.Click += (_, _) => Stack.Open(GuideUrl());
            UpdateVersionText();
        }

        void UpdateVersionText() =>
            VersionText.Text = "SaySo " + (typeof(App).Assembly.GetName().Version?.ToString(3) ?? "") + Lang.T(" (бета)", " (beta)");

        public void RefreshLanguage()
        {
            AppRef.RefreshTrayTexts();
            UpdateVersionText();
            CmdDo.ItemsSource = GetActions().Select(a => a.Title).ToList();
            CmdFill();
            Reload();
            _voiceLoaded = false;
            _sysLoaded = false;
            if (PageVoice.IsVisible) LoadVoicePage();
            if (PageSys.IsVisible) { LoadSysPage(); LoadVoicePage(); _ = FillModels(); }
            if (PagePlug.IsVisible) PlugFill();
            if (PageMore.IsVisible) _ = FillAppFolders();
            _ = _clawButtons.Refresh();
            SileroRefresh();
        }

        IEnumerable<(RadioButton, FrameworkElement)> Tabs() => new (RadioButton, FrameworkElement)[]
            { (TabMain, PageMain), (TabVoice, PageVoice), (TabModel, PageModel), (TabTg, PageTg), (TabCmd, PageCmd),
              (TabPlug, PagePlug), (TabSys, PageSys), (TabMore, PageMore) };

        void ShowPage(FrameworkElement page)
        {
            foreach (var (_, p) in Tabs()) p.Visibility = p == page ? Visibility.Visible : Visibility.Collapsed;
            if (page == PageVoice) LoadVoicePage();
            if (page == PageCmd) CmdFill();
            if (page == PagePlug) PlugFill();
            if (page == PageSys) { LoadSysPage(); LoadVoicePage(); _ = FillModels(); }  // the mic list lives on this page now
            if (page == PageMore) _ = FillAppFolders();
            if (page == PageTg)
            {
                var id = Read()["telegram_chat_id"];
                TgChatBox.Text = id?.ToString() ?? "";
                TgStatus.Text = id is not null ? Lang.T($"Привязан чат {id}", $"Linked chat {id}") : Lang.T("Бот ещё не привязан", "Bot is not linked yet");
            }
        }

        public void ShowTab(string name)
        {
            var tab = name switch { "voice" => TabVoice, "model" => TabModel, "telegram" => TabTg, "commands" => TabCmd,
                                    "plugins" => TabPlug, "sys" or "system" => TabSys, "more" => TabMore, _ => TabMain };
            tab.IsChecked = true;
        }

        // ---------------- settings file

        public static JsonObject Read()
        {
            try { return JsonNode.Parse(File.ReadAllText(Stack.SettingsFile))!.AsObject(); }
            catch { return new JsonObject(); }
        }

        static readonly JsonSerializerOptions Pretty = new() { WriteIndented = true,
            Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping };

        public static void Set(string key, JsonNode? value)
        {
            var s = Read();
            s[key] = value;
            try
            {
                Directory.CreateDirectory(Stack.UserDir);
                File.WriteAllText(Stack.SettingsFile, s.ToJsonString(Pretty));
            }
            catch (Exception e) { Log.Write("settings: " + e.Message); }
        }

        static string AssistantName() => (string?)Read()["assistant_name"] ?? Lang.T("Сэйсо", "SaySo");

        public void Reload()
        {
            _loading = true;
            var s = Read();
            FollowSlider.Value = (double?)s["follow_sec"] ?? 6;
            RateSlider.Value = (double?)s["tts_rate"] ?? 0;
            VolumeSlider.Value = (double?)s["tts_volume"] ?? 100;
            MicReadyShow();
            BeepSwitch.IsChecked = (bool?)s["beeps"] ?? true;
            LogSwitch.IsChecked = LogBtn.IsEnabled = DictationLogOn;
            OfflineSwitch.IsChecked = (bool?)s["offline"] ?? false;
            OfflineGate();
            AutostartSwitch.IsChecked = Autostart.IsSet();
            NameBox.Text = AssistantName();
            string lang = (string?)s["language"] ?? (Lang.IsRu ? "ru" : "en");
            (lang == "en" ? LangEn : lang == "auto" ? LangAuto : LangRu).IsChecked = true;
            string uiLang = Lang.Normalize((string?)s["ui_language"]);
            (uiLang == "ru" ? UiLangRu : uiLang == "en" ? UiLangEn : UiLangAuto).IsChecked = true;
            ((string?)s["mic_processing"] == "normal" ? MicProcOff : MicProcHw).IsChecked = true;
            MicFxHint();
            string dev = (string?)s["stt_device"] ?? "auto";
            (dev == "NPU" ? DevNpu : dev == "GPU" ? DevGpu : dev == "CPU" ? DevCpu : DevAuto).IsChecked = true;
            Gate();
            var llm = s["llm"] as JsonObject ?? new JsonObject();
            string prov = (string?)llm["provider"] ?? "none";
            (prov == "none" ? ProvNone : prov == "server" ? ProvServer : prov == "cloud" ? ProvCloud : ProvNpu).IsChecked = true;
            UrlBox.Text = (string?)llm["url"] ?? "";
            ModelBox.Text = (string?)llm["model"] ?? "";
            ShowModelNow();
            KeyBox.Password = "";
            ModelFields();
            CityNow.Text = Lang.T("Сейчас: ", "Current: ") + CurrentCity();
            AmbiBtn.Visibility = File.Exists(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                @"Programs\ClawAmbilight\ClawAmbilight.exe")) ? Visibility.Visible : Visibility.Hidden;
            _capturing = null;
            ShowHotkeys();
            States();
            _loading = false;
            Labels();
        }

        void Labels()
        {
            FollowText.Text = FollowSlider.Value == 0 ? Lang.T("выкл", "off") : Lang.T($"{FollowSlider.Value:0} с", $"{FollowSlider.Value:0} s");
            RateText.Text = RateSlider.Value > 0 ? $"+{RateSlider.Value:0}" : $"{RateSlider.Value:0}";
            VolumeText.Text = $"{VolumeSlider.Value:0}%";
        }

        void States()
        {
            DictationSwitch.IsChecked = AppRef.DictationWanted;
            DictationSub.Text = App.DictationRunning ? Lang.T("Работает: диктовка, кнопка команды, имя", "Running: dictation, command key, wake word")
                : AppRef.DictationWanted ? Lang.T("Запускается…", "Starting...") : Lang.T("Выключена, кнопки не работают", "Off, hotkeys inactive");
            bool always = MicReady() == "always";
            bool listen = Stack.Listening && always;
            ListenTitle.Text = Lang.T($"Откликаться на «{AssistantName()}»", $"Respond to '{AssistantName()}'");
            ListenSwitch.IsEnabled = always;
            ListenSwitch.IsChecked = listen;
            ListenSub.Text = !always ? Lang.T("Нужен режим «Всегда» у «Микрофона наготове»", "Requires Mic readiness set to Always")
                : listen ? Lang.T("Слушаю имя, микрофон всегда открыт", "Listening for wake word, mic stays open") : Lang.T("Выключено, зовите кнопкой", "Off, trigger via hotkey");
            string prov = (string?)(Read()["llm"] as JsonObject)?["provider"] ?? "none";
            bool npu = prov == "npu";
            // the switch only loads / unloads the local Gemma: with any other variant it would stay grey for nothing
            GemmaRow.Visibility = GemmaLine.Visibility = npu ? Visibility.Visible : Visibility.Collapsed;
            GemmaSwitch.IsEnabled = npu;
            GemmaTitle.Text = npu ? Lang.T("Gemma загружена", "Gemma loaded") : Lang.T("Языковая модель", "Language model");
            bool gemma = Stack.GemmaWanted;
            GemmaSwitch.IsChecked = npu && gemma;
            GemmaSub.Text = !npu ? (prov == "none" ? Lang.T("Без модели: команды и ответы из интернета", "No model: built-in commands and web answers") : Lang.T("Внешняя модель, настраивается на вкладке «Помощник»", "External model, configured on the Assistant tab"))
                : App.GemmaLoaded ? Lang.T("В памяти, около 3.8 ГБ. Выключите, чтобы освободить", "In RAM (~3.8 GB). Turn off to free memory") : gemma ? Lang.T("Загружается…", "Loading...") : Lang.T("Выгружена: простые команды работают, разговор нет", "Unloaded: built-in commands work, free chat off");
            StatusText.Text = "";
        }

        // ---------------- hotkeys (voice_settings.parse_hotkey format; Python re-registers within a second)

        public const string DefaultDictation = "Win+Ctrl+Alt+W", DefaultGemma = "Win+Ctrl+Shift+G";
        const int CaptureSec = 10;

        /// <summary>A combination as the user reads it: Win first, then Ctrl, Alt, Shift, the key (any stored order).</summary>
        public static string HotkeyText(string? combo)
        {
            if (string.IsNullOrWhiteSpace(combo)) return "";
            string[] order = { "win", "ctrl", "alt", "shift" };
            var parts = combo.Replace(" ", "").Split('+', StringSplitOptions.RemoveEmptyEntries);
            return string.Join("+", parts.OrderBy(p => { int i = Array.IndexOf(order, p.ToLowerInvariant()); return i < 0 ? 9 : i; }));
        }
        Button? _capturing;
        readonly DispatcherTimer _captureTimer = new() { Interval = TimeSpan.FromMilliseconds(200) };
        DateTime _captureUntil;
        bool _captureWired;

        void ShowHotkeys()
        {
            var s = Read();
            HotkeyDictation.Content = HotkeyText((string?)s["hotkey_dictation"] ?? DefaultDictation);
            HotkeyGemma.Content = HotkeyText((string?)s["hotkey_gemma"] ?? DefaultGemma);
            KeysMode();
        }

        /// <summary>"Одна кнопка" (setting one_button): the dictation key alone, tap = command, hold = dictation; the command
        /// row hides. Only with the assistant on (a dictation-only install has no command to tap for).</summary>
        void KeysMode()
        {
            bool assistant = AssistantOn, one = assistant && (bool?)Read()["one_button"] == true;
            KeysModeBox.Visibility = assistant ? Visibility.Visible : Visibility.Collapsed;
            (one ? KeysOne : KeysTwo).IsChecked = true;
            HotkeyDictLabel.Text = one ? Lang.T("Кнопка", "Button") : Lang.T("Диктовка", "Dictation");
            var row = one ? Visibility.Collapsed : Visibility.Visible;
            HotkeyCmdLabel.Visibility = HotkeyGemma.Visibility = row;
            HotkeyHint.Text = one ? Lang.T("Коротко нажать: команда. Держать: диктовка.", "Tap: command. Hold: dictation.")
                                  : Lang.T("Диктовку держат, команду нажимают. Кнопку на корпусе назначьте на то же сочетание в её утилите.", "Hold for dictation, tap for commands. Map a rear paddle to the same shortcut in its utility.");
        }

        void Capture(Button b)
        {
            ShowHotkeys();
            _capturing = b;
            _captureUntil = DateTime.Now.AddSeconds(CaptureSec);
            CaptureCountdown();
            b.Focus();
            if (!_captureWired)
            {
                _captureWired = true;
                _captureTimer.Tick += (_, _) => CaptureCountdown();
                Deactivated += (_, _) => StopCapture();  // switched away: nothing to wait for
            }
            _captureTimer.Start();
        }

        /// <summary>"Нажми сочетание… 9": waiting gives up after CaptureSec and shows the old combination again.</summary>
        void CaptureCountdown()
        {
            if (_capturing == null) { _captureTimer.Stop(); return; }
            double left = (_captureUntil - DateTime.Now).TotalSeconds;
            if (left <= 0) { StopCapture(); return; }
            _capturing.Content = Lang.F("Str_PressCombo", Math.Ceiling(left));
        }

        void StopCapture()
        {
            _captureTimer.Stop();
            if (_capturing == null) return;
            _capturing = null;
            ShowHotkeys();
        }

        /// <summary>The pressed combination as "Win+Ctrl+Alt+Shift+Key", or null while only modifiers are down.</summary>
        string? PressedCombo(KeyEventArgs e)
        {
            Key key = e.Key == Key.System ? e.SystemKey : e.Key;
            if (key is Key.LeftCtrl or Key.RightCtrl or Key.LeftAlt or Key.RightAlt or Key.LeftShift or Key.RightShift
                or Key.LWin or Key.RWin) return null;
            var mods = Keyboard.Modifiers;
            bool win = Keyboard.IsKeyDown(Key.LWin) || Keyboard.IsKeyDown(Key.RWin);
            return (win ? "Win+" : "") + (mods.HasFlag(ModifierKeys.Control) ? "Ctrl+" : "") +
                   (mods.HasFlag(ModifierKeys.Alt) ? "Alt+" : "") + (mods.HasFlag(ModifierKeys.Shift) ? "Shift+" : "") + KeyName(key);
        }

        /// <summary>Commands tab, action "Нажать сочетание клавиш": the field records the pressed keys (typing
        /// "Ctrl+Shift+M" by hand still works). A plain key without a modifier is typed as text; Backspace clears.</summary>
        void CmdArgPlaceholder()
        {
            var actions = GetActions();
            bool keys = CmdDo.SelectedIndex >= 0 && CmdDo.SelectedIndex < actions.Length && actions[CmdDo.SelectedIndex].Arg == "keys";
            CmdArgHint.Text = Lang.S("Str_CmdArgHint");
            CmdArgHint.Visibility = keys && CmdArg.Text.Length == 0 ? Visibility.Visible : Visibility.Collapsed;
        }

        void OnCmdArgKey(object sender, KeyEventArgs e)
        {
            var actions = GetActions();
            if (CmdDo.SelectedIndex < 0 || CmdDo.SelectedIndex >= actions.Length || actions[CmdDo.SelectedIndex].Arg != "keys") return;
            Key key = e.Key == Key.System ? e.SystemKey : e.Key;
            bool win = Keyboard.IsKeyDown(Key.LWin) || Keyboard.IsKeyDown(Key.RWin);
            if (Keyboard.Modifiers == ModifierKeys.None && !win && key is not (>= Key.F1 and <= Key.F24)) return;
            e.Handled = true;  // also keeps Alt from opening a menu and Ctrl+A from selecting
            if (PressedCombo(e) is { } combo) CmdArg.Text = combo;
        }

        void OnCaptureKey(object sender, KeyEventArgs e)
        {
            if (_capturing == null) return;
            e.Handled = true;
            Key key = e.Key == Key.System ? e.SystemKey : e.Key;
            if (key == Key.Escape) { StopCapture(); return; }
            if (key is Key.LeftCtrl or Key.RightCtrl or Key.LeftAlt or Key.RightAlt or Key.LeftShift or Key.RightShift
                or Key.LWin or Key.RWin) return;  // wait for the main key
            var mods = Keyboard.Modifiers;
            bool win = Keyboard.IsKeyDown(Key.LWin) || Keyboard.IsKeyDown(Key.RWin);
            bool lone = key is >= Key.F13 and <= Key.F24 || key is Key.Pause or Key.Scroll;  // keys nobody types
            if (mods == ModifierKeys.None && !win && !lone)
            {
                HotkeyHint.Text = Lang.S("Str_NeedModifier");
                return;
            }
            string combo = (win ? "Win+" : "") + (mods.HasFlag(ModifierKeys.Control) ? "Ctrl+" : "") +
                           (mods.HasFlag(ModifierKeys.Alt) ? "Alt+" : "") + (mods.HasFlag(ModifierKeys.Shift) ? "Shift+" : "") + KeyName(key);
            var other = _capturing == HotkeyDictation ? HotkeyGemma : HotkeyDictation;
            if (string.Equals(other.Content as string, combo, StringComparison.OrdinalIgnoreCase))
            {
                HotkeyHint.Text = Lang.S("Str_ComboBusy");
                return;
            }
            Set(_capturing == HotkeyDictation ? "hotkey_dictation" : "hotkey_gemma", combo);
            _capturing = null;
            _captureTimer.Stop();
            ShowHotkeys();
            HotkeyHint.Text = Lang.F("Str_ComboSaved", combo);
            _ = _clawButtons.Refresh();  // the back buttons now differ: the panel offers to update them
        }

        static string KeyName(Key key)
        {
            if (key is >= Key.A and <= Key.Z) return key.ToString();
            if (key is >= Key.D0 and <= Key.D9) return ((int)(key - Key.D0)).ToString();
            if (key is >= Key.F1 and <= Key.F24) return key.ToString();
            return key switch
            {
                Key.Pause => "Pause", Key.Space => "Space", Key.PageUp => "PageUp", Key.PageDown => "PageDown",
                Key.End => "End", Key.Home => "Home", Key.Insert => "Insert", Key.Delete => "Delete",
                Key.PrintScreen => "PrintScreen", Key.Scroll => "ScrollLock", Key.Left => "Left", Key.Up => "Up",
                Key.Right => "Right", Key.Down => "Down", Key.Tab => "Tab",
                _ => "0x" + KeyInterop.VirtualKeyFromKey(key).ToString("X2"),
            };
        }

        // ---------------- voice page

        bool _voiceLoaded;

        async void LoadVoicePage()
        {
            if (_voiceLoaded) return;
            _voiceLoaded = true;
            _loading = true;
            var voices = new List<string> { Lang.S("Str_SysDefaultVoice") };
            voices.AddRange(Voices.Installed());
            voices.AddRange(SileroItems());
            VoiceBox.ItemsSource = voices;
            var cfg = Read();
            string chosen = (string?)cfg["tts_engine"] == "silero" && SileroInstalled
                ? SileroItemFor((string?)cfg["silero_voice"] ?? "xenia") : (string?)cfg["tts_voice"] ?? "";
            VoiceBox.SelectedIndex = Math.Max(0, voices.IndexOf(chosen));
            SileroRefresh();
            _loading = false;
            await RefreshMicsAsync();
        }

        async Task RefreshMicsAsync()
        {
            if (MicBox.ItemsSource == null)
            {
                _loading = true;
                MicBox.ItemsSource = new List<string> { Lang.S("Str_LoadingList") };
                MicBox.SelectedIndex = 0;
                _loading = false;
            }
            var r = await Task.Run(() => Stack.Cli("mics"));
            var mics = new List<string> { Lang.S("Str_DefaultMic") };
            if (r["devices"] is JsonArray arr) mics.AddRange(arr.Select(x => (string)x!));
            string current = (string?)Read()["mic_device"] ?? "";
            _loading = true;
            MicBox.ItemsSource = mics;
            MicBox.SelectedIndex = Math.Max(0, mics.IndexOf(current));
            _loading = false;
        }

        /// <summary>Hardware processing needs Windows "Audio enhancements" on: without them the driver adds no gain,
        /// the voice is 3-4x quieter and dictation falls back to the normal silence gate (dictate.py sysfx_off).</summary>
        void MicFxHint()
        {
            bool off = MicProcHw.IsChecked == true && SysFxOff();
            MicProcHint.Text = off ? Lang.S("Str_MicFxOff") : Lang.S("Str_MicFxOk");
            MicProcHint.Foreground = (System.Windows.Media.Brush)FindResource(off ? "Danger" : "Sub");
        }

        /// <summary>Any working capture endpoint with "Audio enhancements" off (Disable_SysFx = 1, readable by users).</summary>
        static bool SysFxOff()
        {
            try
            {
                using var root = Microsoft.Win32.Registry.LocalMachine.OpenSubKey(
                    @"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture");
                if (root == null) return false;
                foreach (string ep in root.GetSubKeyNames())
                {
                    using var k = root.OpenSubKey(ep);
                    if (k?.GetValue("DeviceState") is not int state || state != 1) continue;
                    using var fx = k.OpenSubKey("FxProperties");
                    if (fx?.GetValue("{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},5") is int v && v == 1) return true;
                }
            }
            catch (Exception e) { Log.Write("sysfx check: " + e.Message); }
            return false;
        }

        /// <summary>"Микрофон наготове" (mic_ready, dictate.py): always on AC / 5 min after a press / only while held.
        /// An old "warm_mic" switch set by hand on counts as "always"; otherwise the default is 5 minutes.</summary>
        static string MicReady()
        {
            var s = Read();
            return (string?)s["mic_ready"] ?? ((bool?)s["warm_mic"] == true ? "always" : "linger");
        }

        void MicReadyShow()
        {
            string m = MicReady();
            (m == "always" ? MicReadyAlways : m == "press" ? MicReadyPress : MicReadyLinger).IsChecked = true;
            MicReadyHint.Text = m switch
            {
                "always" => Lang.S("Str_MicReadyAlwaysHint"),
                "press" => Lang.S("Str_MicReadyPressHint"),
                _ => Lang.S("Str_MicReadyLingerHint"),
            };
        }

        void SaveName()
        {
            string name = NameBox.Text.Trim();
            if (name.Length < 2) { NameHint.Text = Lang.S("Str_NameShort"); return; }
            var names = (Read()["wake_names"] as JsonArray)?.Select(x => (string)x!).ToList() ?? new List<string>();
            string low = name.ToLowerInvariant();
            // a new name starts its own list: the old name's spellings kept waking the assistant on the old name
            if (!string.Equals(AssistantName(), name, StringComparison.OrdinalIgnoreCase)) names.Clear();
            if (!names.Contains(low)) names.Insert(0, low);
            Set("assistant_name", name);
            Set("wake_names", new JsonArray(names.Select(n => (JsonNode)n!).ToArray()));
            NameHint.Text = Lang.F("Str_NameSaved", name);
        }

        // ---------------- model page

        static string GuideUrl() => Lang.T(
            "https://github.com/carbonumbrella/sayso/blob/main/docs/ИНСТРУКЦИЯ.md",
            "https://github.com/carbonumbrella/sayso#readme");
        const string GeminiUrl = "https://generativelanguage.googleapis.com/v1beta/openai", GeminiModel = "gemini-3.5-flash-lite";
        bool _gemmaHere;

        void ModelFields()
        {
            bool external = ProvServer.IsChecked == true || ProvCloud.IsChecked == true;
            ServerFields.Visibility = external ? Visibility.Visible : Visibility.Collapsed;
            GeminiKeyBtn.Visibility = ProvCloud.IsChecked == true ? Visibility.Visible : Visibility.Collapsed;
            NpuFields.Visibility = ProvNpu.IsChecked == true ? Visibility.Visible : Visibility.Collapsed;
            GemmaState.Text = _gemmaHere ? Lang.S("Str_GemmaHere") : Lang.S("Str_GemmaMissing");
            GemmaGet.Visibility = _gemmaHere ? Visibility.Collapsed : Visibility.Visible;
            ProvHint.Text = ProvNone.IsChecked == true ? (OfflineSwitch.IsChecked == true  // offline + no model: commands only
                    ? Lang.S("Str_ProvNoneOffline")
                    : Lang.S("Str_ProvNoneOnline"))
                : ProvNpu.IsChecked == true ? Lang.S("Str_ProvNpuHint")
                : ProvServer.IsChecked == true ? Lang.S("Str_ProvServerHint")
                : Lang.S("Str_ProvCloudHint");
            if (ProvServer.IsChecked == true && (string.IsNullOrWhiteSpace(UrlBox.Text) || UrlBox.Text.Contains(":8081")))
                UrlBox.Text = "http://127.0.0.1:11434";
            if (ProvCloud.IsChecked == true && (string.IsNullOrWhiteSpace(UrlBox.Text) || UrlBox.Text.Contains("127.0.0.1")))
            {
                UrlBox.Text = GeminiUrl;
                if (string.IsNullOrWhiteSpace(ModelBox.Text)) ModelBox.Text = GeminiModel;
            }
        }

        /// <summary>"Локально" on every PC (on a CPU it is slow, the hint says so); the NPU option only where there is
        /// one. Also: is Gemma downloaded.</summary>
        async Task DetectNpu()
        {
            var hw = await Task.Run(() => Stack.Cli("hw"));
            var m = await Task.Run(() => Stack.Cli("models"));
            _gemmaHere = (bool?)m["gemma"] == true; SpeakGate();
            LlmDevNpu.Visibility = (bool?)hw["npu"] == true ? Visibility.Visible : Visibility.Collapsed;
            string dev = (string?)Read()["llm_device"] ?? "auto";
            (dev == "NPU" ? LlmDevNpu : dev == "GPU" ? LlmDevGpu : dev == "CPU" ? LlmDevCpu : LlmDevAuto).IsChecked = true;
            ModelFields();
        }

        /// <summary>Where the local Gemma runs; a loaded one is reloaded on the new device.</summary>
        void ChooseLlmDevice(string dev)
        {
            Set("llm_device", dev);
            if (!App.GemmaLoaded && !Stack.GemmaWanted) return;
            GemmaState.Text = Lang.S("Str_GemmaReloading");
            Task.Run(() => { AppRef.SetGemma(false); System.Threading.Thread.Sleep(1500); AppRef.SetGemma(true); });
        }

        async Task GetGemma()
        {
            string token = HfTokenBox.Password.Trim();
            if (token.Length == 0) { GemmaState.Text = Lang.S("Str_PasteHfToken"); return; }
            GemmaGetBtn.IsEnabled = false;
            GemmaState.Text = Lang.S("Str_GemmaDl");
            var progress = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
            progress.Tick += (_, _) => { if (ReadProgress("gemma") is { } p) GemmaState.Text = Lang.F("Str_GemmaDlProg", p); };
            progress.Start();
            _gemmaBusy = true;
            var r = await Task.Run(() => Stack.Cli("gemma-download", token, 3 * 3600 * 1000));
            _gemmaBusy = false;
            progress.Stop();
            HfTokenBox.Password = "";  // (greys the button again: a new try needs the token pasted again)
            if (r["error"] is { } err) { GemmaState.Text = Lang.F("Str_NotDownloaded", err); return; }
            _gemmaHere = true;
            ModelFields();
        }

        string ProviderKey() => ProvNone.IsChecked == true ? "none" : ProvServer.IsChecked == true ? "server"
                              : ProvCloud.IsChecked == true ? "cloud" : "npu";

        void SaveModel()
        {
            string prov = ProviderKey();
            string url = prov == "npu" ? "http://127.0.0.1:8081" : UrlBox.Text.Trim();
            Set("llm", new JsonObject { ["provider"] = prov, ["url"] = url, ["model"] = prov == "npu" ? "" : ModelBox.Text.Trim() });
            if (KeyBox.Password.Length > 0)
            {
                var r = Stack.Cli("secret llm_api_key", KeyBox.Password);
                KeyBox.Password = "";
                if (r["error"] is { } err) { ModelStatus.Text = Lang.F("Str_KeyNotSaved", err); return; }
            }
            bool unlocked = !AssistantOn;
            Set("assistant", true);  // a dictation-only install gets the assistant once a variant is chosen here
            Gate();
            ShowModelNow();
            ModelStatus.Text = Lang.S("Str_Saved") + (unlocked ? Lang.S("Str_AssistantOnAdded") : "") +
                               (prov == "npu" ? Lang.S("Str_GemmaToggleHint") : "");
            if (prov != "npu" && Stack.GemmaWanted) Task.Run(() => AppRef.SetGemma(false));  // free the NPU memory
        }

        /// <summary>The saved variant as a green "✓ Подключено: …" box (grey for "Без модели"), so the tab shows what
        /// works now, not only the draft choice of the segment.</summary>
        /// <summary>"Отвечать голосом" (speak_answers): the voice controls are greyed while it is off. In the
        /// commands-only setup (offline and no model in use: gemma_agent.bare) there is never a voice, the switch says so.</summary>
        void SpeakGate()
        {
            var s = Read();
            string prov = (string?)(s["llm"] as JsonObject)?["provider"] ?? "none";
            bool commandsOnly = (bool?)s["offline"] == true && !(prov == "npu" && _gemmaHere && Stack.GemmaWanted);
            bool on = !commandsOnly && (bool?)s["speak_answers"] != false;
            SpeakSwitch.IsEnabled = !commandsOnly;
            SpeakSwitch.IsChecked = on;
            SpeakHint.Text = on ? Lang.S("Str_SpeakHintOn") : Lang.S("Str_SpeakHintOff");  // why it is greyed: the "?"
            foreach (var c in new Control[] { VoiceBox, VoiceTestBtn, RateSlider, VolumeSlider })
            {
                c.IsEnabled = on;
                c.Opacity = on ? 1 : 0.45;  // the sliders' own template does not grey out
            }
            RateText.Opacity = VolumeText.Opacity = on ? 1 : 0.45;
            bool cmd = (bool?)s["speak_commands"] == true;
            SpeakCmdSwitch.IsEnabled = on;
            SpeakCmdSwitch.IsChecked = on && cmd;
            SpeakCmdHint.Text = !on ? Lang.S("Str_SpeakCmdNeedVoice") : cmd ? Lang.S("Str_SpeakCmdOn") : Lang.S("Str_SpeakCmdOff");
        }

        void ShowModelNow()
        {
            SpeakGate();  // offline or the model just changed: commands-only may have started or ended
            var s = Read();
            var llm = s["llm"] as JsonObject ?? new JsonObject();
            string prov = (string?)llm["provider"] ?? "none", model = (string?)llm["model"] ?? "";
            bool blocked = (bool?)s["offline"] == true && prov is "cloud" or "server";  // offline mode turns them off
            bool on = prov != "none" && AssistantOn && !blocked;
            string dev = ((string?)s["llm_device"] ?? "auto") switch { "NPU" => "NPU", "GPU" => Lang.T("видеокарта", "GPU"), "CPU" => Lang.T("процессор", "CPU"), _ => Lang.T("авто", "auto") };
            ModelNow.Text = !AssistantOn ? Lang.S("Str_ModelAssistantOff")
                : blocked ? (prov == "cloud" ? Lang.S("Str_ModelCloudBlocked") : Lang.S("Str_ModelServerBlocked")) + Lang.S("Str_ModelOfflineSuffix")
                : prov == "cloud" ? Lang.F("Str_ModelCloudOn", model.Length > 0 ? model : Lang.S("Str_ModelUnnamed"))
                : prov == "server" ? Lang.F("Str_ModelServerOn", model.Length > 0 ? model : (string?)llm["url"] ?? "")
                : prov == "npu" ? Lang.F("Str_ModelNpuOn", dev, App.GemmaLoaded ? Lang.S("Str_GemmaLoaded") : Stack.GemmaWanted ? Lang.S("Str_GemmaLoading") : Lang.S("Str_GemmaUnloaded"))
                : Lang.S("Str_ModelNone");
            var green = System.Windows.Media.Color.FromRgb(0x3F, 0xB9, 0x6E);
            ModelNow.Foreground = on ? new System.Windows.Media.SolidColorBrush(green) : (System.Windows.Media.Brush)FindResource("Sub");
            ModelNowBox.BorderBrush = on ? new System.Windows.Media.SolidColorBrush(green) : (System.Windows.Media.Brush)FindResource("Border");
            ModelNowBox.Background = on ? new System.Windows.Media.SolidColorBrush(System.Windows.Media.Color.FromArgb(0x22, 0x3F, 0xB9, 0x6E))
                                        : (System.Windows.Media.Brush)FindResource("Card");
        }

        /// <summary>"Полностью офлайн": the network variants (cloud, own server) are greyed and cannot be picked; a draft
        /// on one of them moves to "Без модели". The saved choice is kept and works again when offline is off.</summary>
        void OfflineGate()
        {
            bool off = OfflineSwitch.IsChecked == true;
            foreach (var rb in new[] { ProvServer, ProvCloud })
            {
                rb.IsEnabled = !off;
                rb.ToolTip = off ? Lang.S("Str_OfflineDisabledTip") : null;
            }
            if (off && (ProvServer.IsChecked == true || ProvCloud.IsChecked == true))
            {
                ProvNone.IsChecked = true;
                ModelFields();
            }
        }

        async Task TestModel()
        {
            SaveModel();
            ModelStatus.Text = Lang.S("Str_AskingModel");
            var r = await Task.Run(() => Stack.Cli("llm-test", null, 120000));
            ModelStatus.Text = r["error"] is { } err ? Lang.F("Str_NoReply", err) : Lang.F("Str_RepliedIn", r["seconds"]!, r["text"]!);
            Toast(r["error"] is null ? Lang.F("Str_ModelWorksIn", r["seconds"]!) : ModelStatus.Text, r["error"] is null);
        }

        async Task SetCity()
        {
            string city = CityBox.Text.Trim();
            if (city.Length == 0) return;
            CityBtn.IsEnabled = false;
            CityNow.Text = Lang.S("Str_Searching");
            var r = await Task.Run(() => Stack.Cli("location " + Stack.Quote(city)));
            CityNow.Text = (string?)r["text"] ?? Lang.F("Str_Failed", r["error"]!);
            CityBtn.IsEnabled = true;
        }

        static string CurrentCity()
        {
            try
            {
                var j = JsonNode.Parse(File.ReadAllText(Stack.LocationFile))!;
                return $"{j["name"]}, {j["country"]}";
            }
            catch { return Lang.S("Str_CityNotSet"); }
        }

        // ---------------- telegram page

        /// <summary>A result the user must not miss ("Проверить"): a card over the window for a few seconds.</summary>
        void Toast(string text, bool ok)
        {
            var body = new TextBlock { Text = (ok ? "✓  " : "✕  ") + text, TextWrapping = TextWrapping.Wrap, MaxWidth = 460, FontSize = 15,
                                       Foreground = System.Windows.Media.Brushes.White };
            var card = new Border { CornerRadius = new CornerRadius(14), Padding = new Thickness(20, 14, 20, 14), Child = body,
                Background = new System.Windows.Media.SolidColorBrush(ok ? System.Windows.Media.Color.FromRgb(0x2E, 0x7D, 0x4F)
                                                                         : System.Windows.Media.Color.FromRgb(0xA8, 0x3A, 0x3A)),
                Effect = new System.Windows.Media.Effects.DropShadowEffect { BlurRadius = 18, ShadowDepth = 3, Opacity = 0.4 } };
            var pop = new System.Windows.Controls.Primitives.Popup { Child = card, AllowsTransparency = true, PlacementTarget = this,
                Placement = System.Windows.Controls.Primitives.PlacementMode.Center, StaysOpen = true, IsOpen = true };
            card.MouseLeftButtonUp += (_, _) => pop.IsOpen = false;
            var t = new DispatcherTimer { Interval = TimeSpan.FromSeconds(ok ? 3 : 6) };
            t.Tick += (_, _) => { t.Stop(); pop.IsOpen = false; };
            t.Start();
        }

        async Task TgLink()
        {
            string token = TgTokenBox.Password.Trim(), chat = TgChatBox.Text.Trim();
            if (chat.Length > 0 && !long.TryParse(chat, out _)) { TgStatus.Text = Lang.S("Str_ChatIdNum"); return; }
            if (token.Length == 0 && chat.Length == 0) { TgStatus.Text = Lang.S("Str_PasteBotToken"); return; }
            if (token.Length > 0 && token.Length < 20) { TgStatus.Text = Lang.S("Str_BadBotToken"); return; }
            if (chat.Length > 0)  // a known chat id: nothing to wait for
            {
                if (token.Length > 0)
                {
                    var s = await Task.Run(() => Stack.Cli("secret telegram_token", token));
                    if (s["error"] is { } e) { TgStatus.Text = Lang.F("Str_TokenNotSaved", e); return; }
                    TgTokenBox.Password = "";
                }
                Set("telegram_chat_id", long.Parse(chat));
                TgStatus.Text = Lang.F("Str_ChatSaved", chat);
                Toast(TgStatus.Text, true);
                return;
            }
            TgStatus.Text = Lang.S("Str_TgWaiting");
            var r = await Task.Run(() => Stack.Cli("tg-link " + Stack.Quote(token)));
            TgTokenBox.Password = "";
            if (r["chat_id"] is { } id) TgChatBox.Text = id.ToString();
            TgStatus.Text = r["error"] is { } err ? Lang.F("Str_Failed", err)
                : r["chat_id"] is null ? Lang.S("Str_TgNoMsg")
                : Lang.F("Str_TgLinked", r["name"]!, r["chat_id"]!);
            Toast(TgStatus.Text, r["error"] is null && r["chat_id"] is not null);
        }

        // ---------------- commands page (JSON file, same format as commands.py)

        sealed record Act(string Do, string Title, string Arg, string ArgTitle);
        static Act[] GetActions() => new Act[]
        {
            new("open_app", Lang.S("Str_ActOpenApp"), "app", Lang.S("Str_ArgApp")),
            new("open_url", Lang.S("Str_ActOpenUrl"), "url", Lang.S("Str_ArgUrl")),
            new("open_folder", Lang.S("Str_ActOpenFolder"), "path", Lang.S("Str_ArgFolder")),
            new("hotkey", Lang.S("Str_ActHotkey"), "keys", Lang.S("Str_ArgKeys")),
            new("type_text", Lang.S("Str_ActTypeText"), "text", Lang.S("Str_ArgText")),
            new("webhook", Lang.S("Str_ActWebhook"), "url", Lang.S("Str_ArgWebhook")),
            new("script", Lang.S("Str_ActScript"), "command", Lang.S("Str_ArgScript")),
            new("say", Lang.S("Str_ActSay"), "reply", Lang.S("Str_ArgNone")),
        };
        List<JsonObject> _cmds = new();

        static string CmdFile()
        {
            string lang = (string?)Read()["language"] ?? "auto";
            if (lang == "auto") lang = Lang.IsRu ? "ru" : "en";
            return Path.Combine(Stack.UserCommandsDir, lang + ".json");
        }

        void CmdFill()
        {
            _cmds.Clear();
            try { _cmds = JsonNode.Parse(File.ReadAllText(CmdFile()))!.AsArray().OfType<JsonObject>().Select(o => (JsonObject)o.DeepClone()).ToList(); }
            catch { }
            var actions = GetActions();
            int sel = CmdList.SelectedIndex;
            CmdList.ItemsSource = _cmds.Select(c =>
            {
                string say = (c["say"] as JsonArray)?.FirstOrDefault()?.ToString() ?? "?";
                string act = actions.FirstOrDefault(a => a.Do == (string?)c["do"])?.Title ?? (string?)c["do"] ?? "";
                return $"{say}\n   {act}";
            }).ToList();
            CmdList.SelectedIndex = _cmds.Count == 0 ? -1 : Math.Clamp(sel, 0, _cmds.Count - 1);
        }

        void CmdShow()
        {
            int i = CmdList.SelectedIndex;
            if (i < 0 || i >= _cmds.Count) return;
            var c = _cmds[i];
            var actions = GetActions();
            CmdSay.Text = string.Join("\n", (c["say"] as JsonArray)?.Select(x => x?.ToString()) ?? Array.Empty<string>());
            int a = Math.Max(0, Array.FindIndex(actions, x => x.Do == (string?)c["do"]));
            CmdDo.SelectedIndex = a;
            CmdArg.Text = actions[a].Arg == "reply" ? "" : (string?)c[actions[a].Arg] ?? "";
            CmdReply.Text = (string?)c["reply"] ?? "";
            CmdStatus.Text = "";
        }

        void CmdSave()
        {
            int i = CmdList.SelectedIndex;
            var actions = GetActions();
            if (i < 0 || CmdDo.SelectedIndex < 0) { CmdStatus.Text = Lang.S("Str_CmdPick"); return; }
            var phrases = CmdSay.Text.Split('\n').Select(x => x.Trim()).Where(x => x.Length > 0).ToArray();
            if (phrases.Length == 0) { CmdStatus.Text = Lang.S("Str_CmdNeedPhrase"); return; }
            var act = actions[CmdDo.SelectedIndex];
            var c = new JsonObject { ["say"] = new JsonArray(phrases.Select(p => (JsonNode)p!).ToArray()), ["do"] = act.Do };
            if (act.Arg != "reply") c[act.Arg] = CmdArg.Text.Trim();
            if (CmdReply.Text.Trim().Length > 0) c["reply"] = CmdReply.Text.Trim();
            _cmds[i] = c;
            CmdWrite();
            CmdFill();
            CmdStatus.Text = Lang.S("Str_CmdSaved");
        }

        void CmdWrite()
        {
            Directory.CreateDirectory(Stack.UserCommandsDir);
            var arr = new JsonArray(_cmds.Select(c => (JsonNode)c.DeepClone()).ToArray());
            File.WriteAllText(CmdFile(), arr.ToJsonString(Pretty));
        }

        async Task CmdTest()
        {
            string phrase = CmdTestBox.Text.Trim();
            if (phrase.Length == 0) return;
            var r = await Task.Run(() => Stack.Cli("match " + Stack.Quote(phrase)));
            CmdStatus.Text = r["command"] is JsonObject c
                ? Lang.F("Str_CmdMatch", (c["say"] as JsonArray)?.FirstOrDefault()?.ToString() ?? "") + ((string?)r["tail"] is { Length: > 0 } t ? Lang.F("Str_CmdMatchTail", t) : "")
                : Lang.S("Str_CmdNoMatch");
        }

        // ---------------- plugins page

        void PlugFill()
        {
            var disabled = (Read()["plugins_disabled"] as JsonArray)?.Select(x => (string)x!).ToHashSet() ?? new HashSet<string>();
            var rows = new List<FrameworkElement>();
            foreach (var (dir, kind) in new[] { (Stack.BuiltinPluginsDir, Lang.S("Str_PlugBuiltin")), (Stack.UserPluginsDir, Lang.S("Str_PlugUser")) })
            {
                if (!Directory.Exists(dir)) continue;
                foreach (string f in Directory.GetFiles(dir, "*.py").OrderBy(x => x))
                {
                    string name = Path.GetFileNameWithoutExtension(f);
                    if (name.StartsWith("_")) continue;
                    // ABOUT_EN / ABOUT in the plugin is its user-facing description; else its first comment line
                    var lines = File.ReadAllLines(f);
                    string? aboutEn = lines.Select(l => System.Text.RegularExpressions.Regex.Match(l, "^ABOUT_EN\\s*=\\s*\"(.*)\""))
                                           .FirstOrDefault(m => m.Success)?.Groups[1].Value;
                    string? aboutRu = lines.Select(l => System.Text.RegularExpressions.Regex.Match(l, "^ABOUT\\s*=\\s*\"(.*)\""))
                                           .FirstOrDefault(m => m.Success)?.Groups[1].Value;
                    string about = (!Lang.IsRu ? aboutEn : null) ?? aboutRu ?? lines.FirstOrDefault()?.TrimStart('#', ' ') ?? "";
                    var sw = new CheckBox { Style = (Style)FindResource("Switch"), IsChecked = !disabled.Contains(name),
                                            HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Center };
                    sw.Click += (_, _) => TogglePlugin(name, sw.IsChecked == true);
                    var text = new StackPanel { Margin = new Thickness(0, 0, 60, 0) };
                    text.Children.Add(new TextBlock { Text = $"{name}  ·  {kind}", FontWeight = FontWeights.SemiBold });
                    var sub = new TextBlock { Text = about, FontSize = 12, TextWrapping = TextWrapping.Wrap };
                    sub.SetResourceReference(TextBlock.ForegroundProperty, "Sub");
                    text.Children.Add(sub);
                    var g = new Grid { Margin = new Thickness(0, 2, 0, 2), Width = 780 };
                    g.Children.Add(text);
                    g.Children.Add(sw);
                    rows.Add(g);
                }
            }
            if (rows.Count == 0) rows.Add(new TextBlock { Text = Lang.S("Str_NoPlugins") });
            PlugList.ItemsSource = rows;
        }

        static void TogglePlugin(string name, bool on)
        {
            var list = (Read()["plugins_disabled"] as JsonArray)?.Select(x => (string)x!).ToList() ?? new List<string>();
            list.Remove(name);
            if (!on) list.Add(name);
            Set("plugins_disabled", new JsonArray(list.Select(x => (JsonNode)x!).ToArray()));
        }

        // ---------------- system page

        bool _sysLoaded;

        async void LoadSysPage()
        {
            if (_sysLoaded) return;
            _sysLoaded = true;
            var r = await Task.Run(() => Stack.Cli("hw"));
            _hasNpu = (bool?)r["npu"] == true;
            _autoDevice = (string?)r["recommend"] ?? (_hasNpu ? "NPU" : "CPU");
            // "NPU, видеокарта Arc 140V, процессор": the GPU's own name goes next to it, without the (R)(TM)(16GB) noise
            var found = (r["openvino"] as JsonArray)?.Select(x => (string)x!).ToList() ?? new List<string>();
            string gpu = System.Text.RegularExpressions.Regex.Replace((string?)r["gpu"] ?? "", @"\((R|TM|\d+GB|iGPU|dGPU)\)|Intel|GPU", "").Trim();
            gpu = System.Text.RegularExpressions.Regex.Replace(gpu, @"\s+", " ");
            var names = new List<string>();
            if (found.Contains("NPU")) names.Add("NPU");
            if (found.Any(d => d.StartsWith("GPU"))) names.Add(gpu.Length > 0 ? Lang.T($"видеокарта {gpu}", $"GPU {gpu}") : Lang.T("видеокарта", "GPU"));
            names.Add(Lang.T("процессор", "CPU"));
            string rec = (string?)r["recommend"] switch { "NPU" => "NPU", "GPU" => Lang.T("видеокарта", "GPU"), _ => Lang.T("процессор", "CPU") };
            HwText.Text = r["error"] is { } err ? Lang.F("Str_HwFailed", err)
                : Lang.F("Str_HwFound", string.Join(", ", names), rec);
            _ = FillModels();
        }

        // ---------------- assistant on/off (dictation-only install)

        static bool AssistantOn => (bool?)Read()["assistant"] != false;

        /// <summary>Settings "dictation_log" (default on): dictate.log keeps the recognized text and events.</summary>
        public static bool DictationLogOn => (bool?)Read()["dictation_log"] != false;

        /// <summary>Dictation only: everything that needs the assistant is greyed, the banner on "Основное" says how to
        /// turn it on. The "Модель" tab stays open: choosing a variant there turns the assistant on.</summary>
        void Gate()
        {
            bool on = AssistantOn;
            MinimalBanner.Visibility = on ? Visibility.Collapsed : Visibility.Visible;
            foreach (UIElement e in new UIElement[] { ListenRow, GemmaRow, HotkeyGemma, NameSection, FollowLabel, FollowRow, VoiceSection, TabTg, TabCmd, TabPlug })
            {
                e.IsEnabled = on;
                e.Opacity = on ? 1 : 0.45;
            }
            if (!on && (TabTg.IsChecked == true || TabCmd.IsChecked == true || TabPlug.IsChecked == true)) TabMain.IsChecked = true;
        }

        // ---------------- speech models (system page)

        bool _hasNpu, _modelBusy;
        string _autoDevice = "CPU";  // "Авто" by hardware only (NPU, then an Intel GPU, then the CPU), never by models
        JsonObject _models = new();

        /// <summary>The device dictation runs on now (stt_state.json), else what the hardware check recommends.</summary>
        string RunningDevice() => (string?)(_models["state"] as JsonObject)?["device"] ?? (_hasNpu ? "NPU" : "CPU");

        /// <summary>The catalog key a model needs on a device: the same rule as voice_settings.whisper_key.</summary>
        static string SttKey(string size, string device)
        {
            if (size == "turbo") return device == "NPU" ? "turbo-npu" : "turbo";
            return "gigaam-v4";
        }

        static (string Key, string Title, string ShortTitle, string Note)[] GetModelCatalog() => new[]
        {
            ("gigaam-v4", Lang.S("Str_ModGigaamTitle"), Lang.S("Str_ModGigaamShort"), Lang.S("Str_ModGigaamNote")),
            ("turbo", Lang.S("Str_ModTurboTitle"), Lang.S("Str_ModTurboShort"), Lang.S("Str_ModTurboNote")),
            ("turbo-npu", Lang.S("Str_ModTurboNpuTitle"), Lang.S("Str_ModTurboShort"), Lang.S("Str_ModTurboNpuNote")),
            ("gemma", Lang.S("Str_ModGemmaTitle"), "Gemma 3 4B", Lang.S("Str_ModGemmaNote")),
        };

        async Task FillModels()
        {
            var m = await Task.Run(() => Stack.Cli("models"));
            if (m["error"] is { } err) { ModelsStatus.Text = Lang.F("Str_ModelsReadErr", err); return; }
            _models = m;
            var info = m["info"] as JsonObject ?? new JsonObject();
            string preparing = (string?)(m["state"] as JsonObject)?["preparing"] ?? "";
            ModelRows.Children.Clear();
            foreach (var (key, title, _, note) in GetModelCatalog())
            {
                if (info[key] is not JsonObject mi) continue;
                if (key == "turbo-npu" && !_hasNpu && (bool?)mi["installed"] != true) continue;
                bool installed = (bool?)mi["installed"] == true, active = (bool?)mi["active"] == true;
                if (ModelRows.Children.Count > 0) ModelRows.Children.Add(new Border { Height = 1, Background = (System.Windows.Media.Brush)FindResource("Border") });
                var row = new Grid { Margin = new Thickness(0, 8, 0, 8) };
                row.ColumnDefinitions.Add(new ColumnDefinition());
                row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
                var texts = new StackPanel { Margin = new Thickness(0, 0, 10, 0) };
                texts.Children.Add(new TextBlock { Text = title, FontWeight = FontWeights.SemiBold, TextWrapping = TextWrapping.Wrap });
                string state = !installed ? Lang.S("Str_ModNotDl") : preparing == key ? Lang.S("Str_ModPrepNpu") : active ? Lang.S("Str_ModActive") : Lang.S("Str_ModDl");
                var sub = new TextBlock { Text = $"{FormatMb((int?)mi["mb"] ?? 0)}, {state}. {char.ToUpper(note[0]) + note[1..]}", FontSize = 12, TextWrapping = TextWrapping.Wrap };
                sub.SetResourceReference(TextBlock.ForegroundProperty, "Sub");
                texts.Children.Add(sub);
                row.Children.Add(texts);
                var btns = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
                string k = key, dir = (string?)mi["dir"] ?? "";
                int mb = (int?)mi["mb"] ?? 0;
                if (installed && k != "gemma" && preparing != k)
                {
                    var useBtn = new Button { Style = (Style)FindResource("Flat"), Height = 30, FontSize = 12,
                                              Content = active ? Lang.S("Str_Selected") : Lang.S("Str_Select"),
                                              Margin = new Thickness(0, 0, 6, 0),
                                              IsEnabled = !active && !_modelBusy && !_restarting };
                    string size = k == "turbo-npu" ? "turbo" : k;
                    useBtn.Click += async (_, _) => await SwitchStt(size, null);
                    btns.Children.Add(useBtn);
                }
                var btn = new Button { Style = (Style)FindResource("Flat"), Height = 30, FontSize = 12, VerticalAlignment = VerticalAlignment.Center,
                                       Content = installed ? Lang.S("Str_Delete") : Lang.S("Str_Download"), IsEnabled = !_modelBusy && !active && preparing != key };
                if (active) btn.ToolTip = Lang.S("Str_ModActiveTip");
                _modelBtn[key] = btn;
                btn.Click += async (_, _) =>
                {
                    if (installed) await RemoveModel(k, title);
                    else if (k == "gemma") { TabModel.IsChecked = true; ProvNpu.IsChecked = true; ModelFields(); }
                    else await DownloadModel(k, dir, mb);
                };
                btns.Children.Add(btn);
                Grid.SetColumn(btns, 1);
                row.Children.Add(btns);
                ModelRows.Children.Add(row);
            }
        }

        // one style with the other texts ("0.8 ГБ", "3.3 ГБ"): decimal point, 1 ГБ = 1000 МБ as the catalog sizes are given
        static string FormatMb(int mb) => mb >= 1000
            ? (mb / 1000.0).ToString("0.0", System.Globalization.CultureInfo.InvariantCulture) + " " + Lang.S("Str_GB")
            : $"{mb} {Lang.S("Str_MB")}";

        async Task<bool> DownloadModel(string key, string dir, int mb)
        {
            if (_modelBusy) return false;
            _modelBusy = true;
            string path = Path.Combine(Stack.Dir, dir);
            var progress = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
            progress.Tick += (_, _) =>
            {
                string p = ReadProgress(key) ?? Lang.F("Str_MbOf", DirMb(path), mb);
                ModelsStatus.Text = Lang.F("Str_DlBg", p);
                if (_modelBtn.TryGetValue(key, out var b)) b.Content = p.Split(',')[0];  // "37%" right on the row
            };
            ModelsStatus.Text = Lang.S("Str_Downloading");
            await FillModels();
            if (_modelBtn.TryGetValue(key, out var first)) first.Content = "0%";
            progress.Start();
            var r = await Task.Run(() => Stack.Cli("download " + key, null, 3 * 3600 * 1000));
            progress.Stop();
            _modelBusy = false;
            bool ok = r["error"] is null;
            ModelsStatus.Text = ok ? Lang.S("Str_ModDone") : Lang.F("Str_ModDlFail", r["error"]!);
            await FillModels();
            return ok;
        }

        async Task RemoveModel(string key, string title)
        {
            if (_modelBusy) return;
            _modelBusy = true;
            ModelsStatus.Text = Lang.S("Str_Deleting");
            var r = await Task.Run(() => Stack.Cli("remove " + key));
            _modelBusy = false;
            ModelsStatus.Text = r["error"] is { } err ? Lang.F("Str_NotDeleted", err) : Lang.F("Str_Deleted", title);
            if (key == "gemma") _gemmaHere = r["error"] is not null;
            await FillModels();
        }

        (string Size, string Device, string Key)? _sttAsk;  // the switch waiting for its model

        /// <summary>A new speech model size or device. Only when the model for that pair is downloaded does it switch;
        /// otherwise the choice goes back and a question offers the download (dictation would silently fall back to
        /// another model). "Авто" resolves the device by hardware only (_autoDevice), so a downloaded GPU model never
        /// moves it off the NPU.</summary>
        async Task SwitchStt(string? size, string? device)
        {
            var s = Read();
            size ??= (string?)s["stt_model"] ?? "auto";
            device ??= (string?)s["stt_device"] ?? "auto";
            if (_models["info"] is null) await FillModels();
            string key = SttKey(size, device == "auto" ? _autoDevice : device);
            if (_models["info"]?[key] is JsonObject mi && (bool?)mi["installed"] != true)
            {
                ShowSttChoice();  // the radio buttons back to what runs now
                string where = (device == "auto" ? _autoDevice : device) switch { "GPU" => Lang.T("видеокарты", "GPU"), "CPU" => Lang.T("процессора", "CPU"), _ => "NPU" };
                var cat = GetModelCatalog().FirstOrDefault(m => m.Key == key);
                string title = cat.ShortTitle ?? key;
                SttAskText.Text = Lang.F("Str_SttNeedModel", where, title, (int?)mi["mb"] ?? 0);
                _sttAsk = (size, device, key);
                SttAsk.Visibility = Visibility.Visible;
                return;
            }
            SttAskClose();
            await ApplyStt(size, device, key);
        }

        async Task ApplyStt(string size, string device, string key)
        {
            Set("stt_model", size);
            Set("stt_device", device);
            ShowSttChoice();
            await RestartAndWait(SysStatus);
            await FillModels();
        }

        async Task SttAskDownload()
        {
            if (_sttAsk is not { } a || _models["info"]?[a.Key] is not JsonObject mi) return;
            SttAsk.Visibility = Visibility.Collapsed;
            if (await DownloadModel(a.Key, (string?)mi["dir"] ?? "", (int?)mi["mb"] ?? 0)) await ApplyStt(a.Size, a.Device, a.Key);
            _sttAsk = null;
        }

        void SttAskClose()
        {
            _sttAsk = null;
            SttAsk.Visibility = Visibility.Collapsed;
        }

        /// <summary>What dictation really runs, from stt_state.json (dictate.py), in words: no folder names, and the
        /// "готовится" note only while the NPU build of the accurate model is being compiled.</summary>
        string SttStateText(JsonNode state)
        {
            static string Where(string? d) => d switch { "GPU" => Lang.T("видеокарте", "GPU"), "CPU" => Lang.T("процессоре", "CPU"), _ => "NPU" };
            static string Model(string? dir) => (dir ?? "").Contains("gigaam") ? "GigaAM v4" : "Whisper turbo";
            string dev = (string?)state["device"] ?? "", model = (string?)state["model"] ?? "";
            if ((string?)state["error"] == "no_model")
                return Lang.F("Str_SttNoModel", dev == "GPU" ? Lang.T("видеокарты", "GPU") : dev == "CPU" ? Lang.T("процессора", "CPU") : "NPU");
            if ((string?)state["preparing"] == "turbo-npu")
                return Lang.S("Str_SttPrepWait");
            string chosen = (string?)Read()["stt_device"] ?? "auto";
            string moved = chosen != "auto" && chosen != dev ? Lang.F("Str_SttMoved", Where(chosen)) : "";
            return Lang.F("Str_SttReady", Model(model), Where(dev), moved);
        }

        /// <summary>The device radio button from the saved settings.</summary>
        void ShowSttChoice()
        {
            var s = Read();
            string dev = (string?)s["stt_device"] ?? "auto";
            (dev == "NPU" ? DevNpu : dev == "GPU" ? DevGpu : dev == "CPU" ? DevCpu : DevAuto).IsChecked = true;
        }

        bool _restarting;

        /// <summary>Restart dictation and show that it is not working meanwhile: a ticking "Перезапускаю…" until dictate.py
        /// writes stt_state.json with the model it loaded (up to 2 min), the device choices locked.</summary>
        async Task RestartAndWait(TextBlock status)
        {
            if (_restarting) return;
            _restarting = true;
            var locked = new UIElement[] { DevAuto, DevNpu, DevGpu, DevCpu };
            foreach (var e in locked) e.IsEnabled = false;
            string file = Path.Combine(Stack.Dir, "stt_state.json");
            DateTime since = DateTime.Now;
            AppRef.RestartDictationSoon();
            string[] spin = { "◐", "◓", "◑", "◒" };
            int i = 0;
            JsonNode? state = null;
            while ((DateTime.Now - since).TotalSeconds < 120)
            {
                status.Text = Lang.F("Str_SttRestarting", spin[i++ % 4], (int)(DateTime.Now - since).TotalSeconds);
                await Task.Delay(500);
                try
                {
                    if (File.Exists(file) && File.GetLastWriteTime(file) > since) { state = JsonNode.Parse(File.ReadAllText(file)); break; }
                }
                catch { }
            }
            foreach (var e in locked) e.IsEnabled = true;
            _restarting = false;
            status.Text = state is null ? Lang.S("Str_SttTimeout") : SttStateText(state);
        }

        // ---------------- program folders (system page): settings "app_folders", searched by "открой …"

        static List<string> AppFolders() => (Read()["app_folders"] as JsonArray)?.Select(x => (string)x!).ToList() ?? new List<string>();

        async Task FillAppFolders()
        {
            var folders = AppFolders();
            AppFolderRows.Children.Clear();
            if (folders.Count == 0)
            {
                var none = new TextBlock { Text = Lang.S("Str_NoAppFolders"), FontSize = 12, Margin = new Thickness(0, 8, 0, 8), TextWrapping = TextWrapping.Wrap };
                none.SetResourceReference(TextBlock.ForegroundProperty, "Sub");
                AppFolderRows.Children.Add(none);
                return;
            }
            var r = await Task.Run(() => Stack.Cli("folder-apps"));
            foreach (string folder in folders)
            {
                if (AppFolderRows.Children.Count > 0) AppFolderRows.Children.Add(new Border { Height = 1, Background = (System.Windows.Media.Brush)FindResource("Border") });
                var info = r[folder] as JsonObject;
                int n = (int?)info?["count"] ?? 0;
                var names = (info?["names"] as JsonArray)?.Select(x => (string)x!).ToList() ?? new List<string>();
                string sub = info == null ? Lang.S("Str_FolderUnreadable") : (bool?)info["exists"] == false ? Lang.S("Str_FolderMissing")
                    : n == 0 ? Lang.S("Str_FolderNoApps") : $"{n} {Plural(n)}: {string.Join(", ", names.Take(6))}{(n > 6 ? "…" : "")}\n{Lang.S("Str_TapToSeeAll")}";
                var row = new Grid { Margin = new Thickness(0, 8, 0, 8) };
                row.ColumnDefinitions.Add(new ColumnDefinition());
                row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
                var texts = new StackPanel { Margin = new Thickness(0, 0, 10, 0) };
                texts.Children.Add(new TextBlock { Text = folder, FontWeight = FontWeights.SemiBold, TextWrapping = TextWrapping.Wrap });
                var s = new TextBlock { Text = sub, FontSize = 12, TextWrapping = TextWrapping.Wrap };
                s.SetResourceReference(TextBlock.ForegroundProperty, "Sub");
                texts.Children.Add(s);
                var remove = new Button { Content = Lang.S("Str_Remove"), Style = (Style)FindResource("Flat"), Height = 30, FontSize = 12, VerticalAlignment = VerticalAlignment.Center };
                string f = folder;
                remove.Click += async (_, _) =>
                {
                    Set("app_folders", new JsonArray(AppFolders().Where(x => x != f).Select(x => (JsonNode)x!).ToArray()));
                    AppFoldersStatus.Text = Lang.F("Str_RemovedFolder", f);
                    await FillAppFolders();
                };
                Grid.SetColumn(remove, 1);
                row.Children.Add(texts); row.Children.Add(remove);
                if (names.Count > 0)  // a tap on the folder: every name "открой …" knows from it
                {
                    texts.Background = System.Windows.Media.Brushes.Transparent;  // the whole text area takes the tap
                    texts.Cursor = Cursors.Hand;
                    texts.MouseLeftButtonUp += (_, _) => ShowFolderApps(texts, f, names);
                }
                AppFolderRows.Children.Add(row);
            }
        }

        /// <summary>All program names found in a folder, in a card under the row, scrolled when long.</summary>
        void ShowFolderApps(FrameworkElement anchor, string folder, List<string> names)
        {
            var list = new StackPanel();
            var head = new TextBlock { Text = Lang.F("Str_FolderAppsHead", names.Count), FontWeight = FontWeights.SemiBold,
                                       Margin = new Thickness(0, 0, 0, 6), TextWrapping = TextWrapping.Wrap };
            list.Children.Add(head);
            foreach (var n in names.Distinct().OrderBy(x => x, StringComparer.CurrentCultureIgnoreCase))
                list.Children.Add(new TextBlock { Text = "•  " + n, Margin = new Thickness(0, 2, 0, 2), TextWrapping = TextWrapping.Wrap });
            var scroll = new ScrollViewer { Content = list, MaxHeight = 360, VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
                                            PanningMode = PanningMode.VerticalOnly };
            var card = new Border { CornerRadius = new CornerRadius(12), Padding = new Thickness(14, 10, 8, 12), BorderThickness = new Thickness(1),
                Width = Math.Max(280, anchor.ActualWidth), Child = scroll,
                Background = (System.Windows.Media.Brush)FindResource("Card"), BorderBrush = (System.Windows.Media.Brush)FindResource("Border"),
                Effect = new System.Windows.Media.Effects.DropShadowEffect { BlurRadius = 16, ShadowDepth = 3, Opacity = 0.35 } };
            // the popup is its own tree: brushes are copied, not referenced
            foreach (TextBlock t in list.Children) t.Foreground = (System.Windows.Media.Brush)FindResource("Fg");
            new System.Windows.Controls.Primitives.Popup { Child = card, PlacementTarget = anchor, AllowsTransparency = true, StaysOpen = false,
                Placement = System.Windows.Controls.Primitives.PlacementMode.Bottom, IsOpen = true };
        }

        static string Plural(int n)
        {
            if (!Lang.IsRu) return n == 1 ? "app" : "apps";
            return n % 10 == 1 && n % 100 != 11 ? "программа"
                : n % 10 is >= 2 and <= 4 && (n % 100 < 12 || n % 100 > 14) ? "программы" : "программ";
        }

        async Task AddAppFolder()
        {
            var dlg = new Microsoft.Win32.OpenFolderDialog { Title = Lang.S("Str_PickAppFolder") };
            if (dlg.ShowDialog(this) != true) return;
            var list = AppFolders();
            if (list.Any(x => string.Equals(x, dlg.FolderName, StringComparison.OrdinalIgnoreCase)))
            {
                AppFoldersStatus.Text = Lang.S("Str_FolderExists");
                return;
            }
            list.Add(dlg.FolderName);
            Set("app_folders", new JsonArray(list.Select(x => (JsonNode)x!).ToArray()));
            AppFoldersStatus.Text = Lang.S("Str_FolderAdded");
            await FillAppFolders();
        }

        readonly Dictionary<string, Button> _modelBtn = new();

        /// <summary>"37%, 290 из 789 МБ" from download_progress.json (sayso_cli writes it every second), or null.</summary>
        static string? ReadProgress(string key)
        {
            try
            {
                var j = JsonNode.Parse(File.ReadAllText(Path.Combine(Stack.Dir, "download_progress.json")))!;
                if ((string?)j["key"] != key) return null;
                int mb = (int?)j["mb"] ?? 0, total = Math.Max(1, (int?)j["total"] ?? 1);
                return $"{Math.Min(99, mb * 100 / total)}%, {Lang.F("Str_MbOf", mb, total)}";
            }
            catch { return null; }
        }

        static long DirMb(string dir)
        {
            try { return Directory.EnumerateFiles(dir, "*", SearchOption.AllDirectories).Sum(f => new FileInfo(f).Length) / (1 << 20); }
            catch { return 0; }
        }

        void Export()
        {
            string dest = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Desktop), $"SaySo-settings-{DateTime.Now:yyyy-MM-dd}.zip");
            try
            {
                if (File.Exists(dest)) File.Delete(dest);
                using var zip = ZipFile.Open(dest, ZipArchiveMode.Create);
                foreach (string f in Directory.GetFiles(Stack.UserDir, "*", SearchOption.AllDirectories))
                {
                    if (f.EndsWith("secrets.bin") || f.EndsWith(".tmp")) continue;  // secrets are bound to this PC
                    zip.CreateEntryFromFile(f, Path.GetRelativePath(Stack.UserDir, f));
                }
                MoreStatus.Text = Lang.F("Str_Exported", Path.GetFileName(dest));
            }
            catch (Exception e) { MoreStatus.Text = Lang.F("Str_Failed", e.Message); }
        }

        void Import()
        {
            var dlg = new Microsoft.Win32.OpenFileDialog { Filter = Lang.S("Str_ImportFilter") };
            if (dlg.ShowDialog(this) != true) return;
            try
            {
                using var zip = ZipFile.OpenRead(dlg.FileName);
                foreach (var e in zip.Entries)
                {
                    if (e.FullName.EndsWith("/") || e.FullName.Contains("..")) continue;
                    string path = Path.Combine(Stack.UserDir, e.FullName);
                    Directory.CreateDirectory(Path.GetDirectoryName(path)!);
                    e.ExtractToFile(path, true);
                }
                Lang.Apply(Resources);
                RefreshLanguage();
                AppRef.RefreshTrayTexts();
                _voiceLoaded = false;
                Reload();
                AppRef.RestartDictationSoon();
                MoreStatus.Text = Lang.S("Str_Imported");
            }
            catch (Exception e) { MoreStatus.Text = Lang.F("Str_Failed", e.Message); }
        }

        async Task Diagnostics()
        {
            MoreStatus.Text = Lang.S("Str_Collecting");
            string dest = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Desktop), $"SaySo-report-{DateTime.Now:yyyy-MM-dd-HHmm}.zip");
            var hw = await Task.Run(() => Stack.Cli("hw"));
            try
            {
                using var zip = ZipFile.Open(dest, ZipArchiveMode.Create);
                foreach (string log in new[] { "dictate.log", "dictate.prev.log", "sayso.log", "hotkey_helper.log", "npu_server.log" })
                {
                    string p = Path.Combine(Stack.Dir, log);
                    if (!File.Exists(p)) continue;
                    using var fs = new FileStream(p, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
                    using var w = zip.CreateEntry(log).Open();
                    fs.CopyTo(w);
                }
                if (File.Exists(Stack.SettingsFile)) zip.CreateEntryFromFile(Stack.SettingsFile, "settings.json");
                using (var w = new StreamWriter(zip.CreateEntry("hardware.json").Open())) w.Write(hw.ToJsonString());
                using (var w = new StreamWriter(zip.CreateEntry("system.txt").Open()))
                    w.Write($"SaySo {typeof(App).Assembly.GetName().Version}\nWindows {Environment.OSVersion}\n" +
                            $"App {Stack.Dir}\nUser data {Stack.UserDir}\n");
                MoreStatus.Text = Lang.F("Str_ReportReady", Path.GetFileName(dest));
            }
            catch (Exception e) { MoreStatus.Text = Lang.F("Str_Failed", e.Message); }
        }

        /// <summary>Update check against a small JSON {"version": "x.y.z", "url": "..."} (settings "update_url").
        /// Empty until SaySo is published.</summary>
        const string RepoUrl = "https://github.com/carbonumbrella/sayso";
        string _updatePage = "";

        /// <summary>The newest release on GitHub (pre-releases count: every SaySo release is a beta) against this build.
        /// Nothing is downloaded here: a newer one shows a button that opens its page.</summary>
        async Task CheckUpdate()
        {
            UpdateBtn.IsEnabled = false;
            UpdateStatus.Text = Lang.S("Str_Checking");
            try
            {
                using var http = new HttpClient { Timeout = TimeSpan.FromSeconds(10) };
                http.DefaultRequestHeaders.UserAgent.ParseAdd("SaySo-update-check");  // GitHub's API refuses requests without one
                var all = JsonNode.Parse(await http.GetStringAsync("https://api.github.com/repos/carbonumbrella/sayso/releases?per_page=10"))!.AsArray();
                var mine = typeof(App).Assembly.GetName().Version!;
                Version best = new(0, 0); string page = "";
                foreach (var r in all)
                {
                    if ((bool?)r?["draft"] == true) continue;
                    if (Version.TryParse(((string?)r?["tag_name"] ?? "").TrimStart('v'), out var v) && v > best) { best = v; page = (string?)r?["html_url"] ?? ""; }
                }
                bool newer = best > new Version(mine.Major, mine.Minor, mine.Build);
                _updatePage = newer ? page : "";
                UpdateGetBtn.Visibility = newer ? Visibility.Visible : Visibility.Collapsed;
                UpdateGetBtn.Content = Lang.F("Str_DownloadVer", best);
                UpdateStatus.Text = newer ? Lang.F("Str_NewerFound", best)
                    : best.Major + best.Minor + best.Build == 0 ? Lang.S("Str_NoReleases") : Lang.F("Str_LatestVer", mine.ToString(3));
                Toast(UpdateStatus.Text.Split('.')[0], true);
            }
            catch (Exception e) { UpdateStatus.Text = Lang.F("Str_CheckFailed", e.Message); }
            finally { UpdateBtn.IsEnabled = true; }
        }
    }
}
