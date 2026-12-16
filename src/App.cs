// SaySo: tray app of the voice assistant (was ClawVoice). Supervises the Python stack (dictate.py, npu_server.py),
// shows the on-screen messages (UDP 47330, was ClawOverlay.exe) and the confirmation dialog (UDP 47331, was
// confirm.ps1), and gives one menu for dictation, wake listening, Gemma load/unload and settings.
using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;
using Microsoft.Win32;
using Forms = System.Windows.Forms;

namespace ClawVoice
{
    public sealed class App : Application
    {
        const string Dictate = "dictate.py", Server = "npu_server.py";
        const int OverlayPort = 47330, ConfirmPort = 47331;
        public const string QuitEvent = "Local\\SaySo.Quit", ShowEvent = "Local\\SaySo.Show";

        Forms.NotifyIcon _tray = null!;
        OverlayWindow _overlay = null!;
        SettingsWindow? _settings;
        readonly DispatcherTimer _watch = new() { Interval = TimeSpan.FromSeconds(10) };  // one WMI scan per tick
        volatile bool _dictationWanted = true;
        readonly object _dictationLock = new();
        bool _restartingDictation;
        CancellationTokenSource? _dictationRestart;
        ConfirmWindow? _dictationRecovery;
        public bool DictationWanted => _dictationWanted;
        public static volatile bool DictationRunning, GemmaLoaded;  // last supervisor scan, for the Settings window
        int _dictateRestarts;
        DateTime _serverStartedAt = DateTime.MinValue;
        static volatile string _status = "";
        bool _brokenShown;
        Mutex? _overlayMutex;

        [STAThread]
        public static void Main(string[] args)
        {
            if (Array.IndexOf(args, "--quit") >= 0)
            {
                if (EventWaitHandle.TryOpenExisting(QuitEvent, out var q)) q.Set();
                return;
            }
            int ri = Array.IndexOf(args, "--render");  // --render <tab> <png>: a settings page to PNG, no window
            if (ri >= 0 && ri + 2 < args.Length)
            {
                string? forceLang = Array.IndexOf(args, "--ru") >= 0 ? "ru" : Array.IndexOf(args, "--en") >= 0 ? "en" : null;
                RenderPage(args[ri + 1], args[ri + 2], forceLang);
                return;
            }
            int ai = Array.IndexOf(args, "--set-autostart");  // --set-autostart on|off: the installer, no window
            if (ai >= 0 && ai + 1 < args.Length) { Autostart.Apply(args[ai + 1] == "on"); return; }
            string? command = Command(args);  // --dictation on|off, --gemma on|off (Desktop bats)
            using var mutex = new Mutex(true, "Local\\SaySo", out bool first);
            if (!first)  // already running: forward the command, or open its settings
            {
                if (Array.IndexOf(args, Autostart.Arg) >= 0) return;
                Responsive.AllowForeground();
                if (EventWaitHandle.TryOpenExisting(command != null ? "Local\\SaySo." + command : ShowEvent, out var s)) s.Set();
                return;
            }
            var app = new App { ShutdownMode = ShutdownMode.OnExplicitShutdown };
            app.Resources.MergedDictionaries.Add(new ResourceDictionary { Source = new Uri("pack://application:,,,/SaySo;component/Theme.xaml") });
            Theme.Apply(app.Resources);
            Lang.Apply(app.Resources);
            SystemEvents.UserPreferenceChanged += (_, e) => app.Dispatcher.BeginInvoke(() =>
            {
                Theme.Apply(app.Resources);
                if (e.Category == UserPreferenceCategory.Locale || Lang.Preference == "auto")
                {
                    if (Lang.Apply(app.Resources))
                    {
                        app.RefreshTrayTexts();
                        app._settings?.RefreshLanguage();
                    }
                }
            });
            app.Startup += (_, _) =>
            {
                app.Start(Array.IndexOf(args, "--settings") >= 0);
                if (command != null) app.Exec(command);
            };
            app.Run();
        }

        /// <summary>Visual check without showing anything: lays out one settings tab (or the trainer) offscreen
        /// and saves it as a PNG.</summary>
        static void RenderPage(string tab, string png, string? forceLang = null)
        {
            var app = new App { ShutdownMode = ShutdownMode.OnExplicitShutdown };
            // no app.Run() here: without this context the pages' awaits resume on the thread pool and throw
            SynchronizationContext.SetSynchronizationContext(new System.Windows.Threading.DispatcherSynchronizationContext());
            app.Resources.MergedDictionaries.Add(new ResourceDictionary { Source = new Uri("pack://application:,,,/SaySo;component/Theme.xaml") });
            Theme.Apply(app.Resources);
            Lang.Apply(app.Resources, forceLang);
            if (tab == "skill-cards") { RenderCards(png); return; }  // png is a folder here: card-01.png, ...
            Window w;
            bool narrow = tab.EndsWith(":narrow");  // "main:narrow": the portrait Claw layout, 690 DIP wide
            tab = tab.Replace(":narrow", "");
            if (tab == "trainer") w = new TrainerWindow();
            else if (tab.StartsWith("wizard")) { var z = new WizardWindow(); if (tab.Length > 6) z.GoTo(tab[6] - '0'); w = z; }  // wizard0..4
            else if (tab == "skills") { var c = new CommandsWindow(); c.Width = narrow ? 690 : 1180; c.Relayout(c.Width); w = c; }
            else
            {
                var s = new SettingsWindow(); s.Reload(); s.ShowTab(tab); w = s;
                if (narrow) { Responsive.Preview(s, true, s.TabsGrid); s.Width = 690; }
            }
            // let the async parts (models list, hardware, mics) arrive before the picture is taken
            var frame = new System.Windows.Threading.DispatcherFrame();
            var wait = new System.Windows.Threading.DispatcherTimer { Interval = TimeSpan.FromSeconds(6) };
            wait.Tick += (_, _) => { wait.Stop(); frame.Continue = false; };
            wait.Start();
            System.Windows.Threading.Dispatcher.PushFrame(frame);
            var root = (FrameworkElement)w.Content;
            w.Content = null;
            var holder = new Border { Background = System.Windows.Media.Brushes.DimGray, Child = root, Width = w.Width };
            holder.SetResourceReference(System.Windows.Documents.TextElement.ForegroundProperty, "Fg");
            holder.Measure(new System.Windows.Size(w.Width, double.PositiveInfinity));
            holder.Arrange(new System.Windows.Rect(holder.DesiredSize));
            holder.UpdateLayout();
            var bmp = new System.Windows.Media.Imaging.RenderTargetBitmap((int)holder.ActualWidth, (int)holder.ActualHeight, 96, 96,
                                                                          System.Windows.Media.PixelFormats.Pbgra32);
            bmp.Render(holder);
            var enc = new System.Windows.Media.Imaging.PngBitmapEncoder();
            enc.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(bmp));
            using var fs = File.Create(png);
            enc.Save(fs);
        }

        /// <summary>Every "Что умеет" card as its own PNG (2x scale, window background around it) into `dir`.</summary>
        static void RenderCards(string dir)
        {
            Directory.CreateDirectory(dir);
            var c = new CommandsWindow();
            int i = 0;
            foreach (var card in new System.Collections.Generic.List<Border>(c.Cards))
            {
                (card.Parent as Panel)?.Children.Remove(card);
                var holder = new Border { Padding = new Thickness(12, 12, 12, 0), Child = card, Width = 420 };
                holder.SetResourceReference(Border.BackgroundProperty, "Bg");
                holder.SetResourceReference(System.Windows.Documents.TextElement.ForegroundProperty, "Fg");
                holder.SetValue(System.Windows.Documents.TextElement.FontFamilyProperty, new System.Windows.Media.FontFamily("Segoe UI Variable Text, Segoe UI"));
                holder.SetValue(System.Windows.Documents.TextElement.FontSizeProperty, 14.0);
                holder.Measure(new System.Windows.Size(420, double.PositiveInfinity));
                holder.Arrange(new System.Windows.Rect(holder.DesiredSize));
                holder.UpdateLayout();
                var bmp = new System.Windows.Media.Imaging.RenderTargetBitmap((int)(holder.ActualWidth * 2), (int)(holder.ActualHeight * 2), 192, 192,
                                                                              System.Windows.Media.PixelFormats.Pbgra32);
                bmp.Render(holder);
                var enc = new System.Windows.Media.Imaging.PngBitmapEncoder();
                enc.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(bmp));
                using var fs = File.Create(Path.Combine(dir, $"card-{++i:00}.png"));
                enc.Save(fs);
                holder.Child = null;
            }
        }

        void Start(bool showSettings)
        {
            // hold the old overlay's mutex: dictate.py then never launches ClawOverlay.exe next to us
            _overlayMutex = new Mutex(true, "Local\\ClawOverlay", out bool ownOverlay);
            if (!ownOverlay) Log.Write("ClawOverlay.exe is running: stop it to free UDP 47330");
            _overlay = new OverlayWindow();
            _overlay.Prewarm();
            new Thread(ListenOverlay) { IsBackground = true, Name = "overlay-udp" }.Start();
            new Thread(ListenConfirm) { IsBackground = true, Name = "confirm-udp" }.Start();

            _tray = new Forms.NotifyIcon { Icon = MakeIcon(), Text = "SaySo", Visible = true };
            _tray.MouseClick += (_, e) => { if (e.Button == Forms.MouseButtons.Left) ShowSettings(); };
            _tray.ContextMenuStrip = BuildMenu();

            var show = new EventWaitHandle(false, EventResetMode.AutoReset, ShowEvent);
            new Thread(() => { while (show.WaitOne()) Dispatcher.Invoke(ShowSettings); }) { IsBackground = true }.Start();
            var quit = new EventWaitHandle(false, EventResetMode.AutoReset, QuitEvent);
            new Thread(() =>
            {
                quit.WaitOne();
                Dispatcher.BeginInvoke(() => Exit(stopStack: false));
                Thread.Sleep(2000);  // a busy or stuck UI thread must not keep the old exe alive during an update
                Environment.Exit(0);
            }) { IsBackground = true }.Start();

            foreach (string c in Commands)
            {
                var ev = new EventWaitHandle(false, EventResetMode.AutoReset, "Local\\SaySo." + c);
                string cmd = c;
                new Thread(() => { while (ev.WaitOne()) Exec(cmd); }) { IsBackground = true }.Start();
            }
            _watch.Tick += (_, _) => Task.Run(Supervise);
            _watch.Start();
            Task.Run(Supervise);
            Log.Write("SaySo started");
            TrimSoon(30000);
            // the logon task starts the helper by itself; this covers a start after "Выход". At once: dictate.py
            // looks for the helper right after loading Whisper (~10 s) and takes the keys itself if it is not there
            Task.Run(Hotkeys.EnsureRunning);
            Task.Run(Autostart.Migrate);  // schtasks takes ~0.2 s
            if (showSettings) ShowSettings();
            if (SettingsWindow.Read()["setup_done"] is null) new WizardWindow().Show();  // first start after installing
        }

        // ---------------- supervisor: keeps the Python stack in the wanted state

        void Supervise()
        {
            try
            {
                if (!Stack.PythonHealthy())  // starting it would only pop the launcher's error box again and again
                {
                    _status = Lang.T("Установка повреждена: запустите установщик SaySo ещё раз",
                                     "Installation is damaged: please run the SaySo installer again");
                    if (!_brokenShown)
                    {
                        _brokenShown = true;
                        Log.Write("the app's Python is broken: nothing started");
                        Dispatcher.Invoke(() => _tray.ShowBalloonTip(15000, "SaySo",
                            Lang.T("Установка повреждена. Запустите установщик SaySo ещё раз, он всё починит.",
                                   "Installation is damaged. Run the SaySo installer again to repair it."), Forms.ToolTipIcon.Error));
                    }
                    return;
                }
                var py = Stack.PythonCommandLines();
                bool dictate = Stack.Has(py, Dictate);
                lock (_dictationLock)
                {
                    if (!_restartingDictation && _dictationWanted && !dictate)
                    {
                        if (_dictateRestarts++ < 5) Stack.Start(Dictate);  // crash loop guard: 5 tries, then the menu
                        else if (_dictateRestarts == 7) Log.Write("dictation keeps failing: restart it from the menu");
                    }
                    else if (dictate && !_restartingDictation) _dictateRestarts = 0;
                    if (_restartingDictation) dictate = false;
                }

                bool server = Stack.Has(py, Server);
                // Gemma: start when wanted (replaces the Startup shortcut); give a fresh start 3 min to load
                if (Stack.GemmaWanted && !server && DateTime.Now - _serverStartedAt > TimeSpan.FromMinutes(3))
                {
                    _serverStartedAt = DateTime.Now;
                    Stack.Start(Server);
                }
                bool ready = server && Stack.GemmaReady();
                DictationRunning = dictate; GemmaLoaded = ready;
                _status = Lang.T(
                    $"Диктовка: {(dictate ? "работает" : _dictationWanted ? "запускается" : "выключена")} · " +
                    $"слушание: {(Stack.Listening ? "вкл" : "выкл")} · " +
                    $"Gemma: {(ready ? "загружена" : Stack.GemmaWanted ? "загружается" : "выгружена")}",
                    $"Dictation: {(dictate ? "running" : _dictationWanted ? "starting" : "off")} · " +
                    $"wake listening: {(Stack.Listening ? "on" : "off")} · " +
                    $"Gemma: {(ready ? "loaded" : Stack.GemmaWanted ? "loading" : "unloaded")}");
            }
            catch (Exception e) { Log.Write("supervise: " + e.Message); }
        }

        public static string StatusLine() => _status;

        [System.Runtime.InteropServices.DllImport("kernel32.dll")]
        static extern bool SetProcessWorkingSetSize(IntPtr process, IntPtr min, IntPtr max);

        System.Threading.Timer? _trim;

        /// <summary>A few seconds after start or after a window closes: collect and hand the working set back to
        /// Windows. A tray app that sits idle all day does not need the settings pages' memory in RAM.</summary>
        public void TrimSoon(int ms = 5000)
        {
            _trim?.Dispose();
            _trim = new System.Threading.Timer(_ => Dispatcher.BeginInvoke(() =>
            {
                if (_settings?.IsVisible == true) return;
                System.Runtime.GCSettings.LargeObjectHeapCompactionMode = System.Runtime.GCLargeObjectHeapCompactionMode.CompactOnce;
                GC.Collect(2, GCCollectionMode.Forced, true, true);
                GC.WaitForPendingFinalizers();
                SetProcessWorkingSetSize(System.Diagnostics.Process.GetCurrentProcess().Handle, -1, -1);
            }), null, ms, Timeout.Infinite);
        }

        static readonly string[] Commands = { "dictation-on", "dictation-off", "gemma-on", "gemma-off" };

        static string? Command(string[] args)
        {
            for (int i = 0; i + 1 < args.Length; i++)
                if (args[i] is "--dictation" or "--gemma" && args[i + 1] is "on" or "off")
                    return args[i].TrimStart('-') + "-" + args[i + 1];
            return null;
        }

        void Exec(string command) => Task.Run(() =>
        {
            Log.Write("command " + command);
            if (command.StartsWith("dictation")) SetDictation(command.EndsWith("on"));
            else SetGemma(command.EndsWith("on"));
        });

        public void SetDictation(bool on)
        {
            lock (_dictationLock)
            {
                _dictationWanted = on;
                _dictateRestarts = 0;
                if (!on)
                {
                    _dictationRestart?.Cancel();
                    Stack.Stop(Dictate);
                    Dispatcher.BeginInvoke(() => _dictationRecovery?.Close());
                }
                else if (!_restartingDictation) Stack.Start(Dictate);
            }
            Supervise();
        }

        System.Threading.Timer? _restart;

        public void RestartDictationSoon()
        {
            _restart?.Dispose();
            _restart = new System.Threading.Timer(_ =>
            {
                lock (_dictationLock)
                {
                    if (!_dictationWanted || _restartingDictation) return;
                    Stack.Stop(Dictate);
                    Thread.Sleep(800);
                    Stack.Start(Dictate);
                }
            }, null, 1500, Timeout.Infinite);
        }

        async Task RestartDictation()
        {
            using var cancel = new CancellationTokenSource();
            lock (_dictationLock)
            {
                if (_restartingDictation) return;
                _restartingDictation = true;
                _dictationRestart = cancel;
                _dictationWanted = true;
                _dictateRestarts = 0;
            }

            string temp = Path.Combine(Stack.UserDir, $"dictation-ready-{Guid.NewGuid():N}");
            string marker = Path.Combine(temp, "status");
            string result = "";
            try
            {
                Directory.CreateDirectory(temp);
                lock (_dictationLock)
                {
                    cancel.Token.ThrowIfCancellationRequested();
                    Stack.Stop(Dictate);
                }
                await Task.Delay(800, cancel.Token).ConfigureAwait(false);
                System.Diagnostics.Process? process;
                lock (_dictationLock)
                {
                    cancel.Token.ThrowIfCancellationRequested();
                    process = Stack.Start(Dictate, marker);
                }
                var time = System.Diagnostics.Stopwatch.StartNew();
                while (process != null && time.Elapsed < TimeSpan.FromMinutes(2))
                {
                    lock (_dictationLock)
                    {
                        cancel.Token.ThrowIfCancellationRequested();
                        if (process.HasExited) break;
                    }
                    try { result = File.ReadAllText(marker); }
                    catch (IOException) { }
                    if (result is "ready" or "mic-unavailable") break;
                    await Task.Delay(250, cancel.Token).ConfigureAwait(false);
                }
                await Dispatcher.InvokeAsync(() =>
                {
                    lock (_dictationLock)
                    {
                        if (!_dictationWanted || cancel.IsCancellationRequested) return;
                        bool ready = result == "ready" && process is { HasExited: false };
                        Log.Write("dictation restart: " + (ready ? "ready" : result == "mic-unavailable" ? result : "readiness unconfirmed"));
                        _overlay.ShowMessage(new Msg
                        {
                            Kind = "info", Ms = ready ? 2500 : 6000,
                            Title = Lang.T("Диктовка", "Dictation"),
                            Text = ready ? Lang.T("Диктовка готова", "Dictation is ready")
                                : result == "mic-unavailable"
                                    ? Lang.T("После перезапуска микрофон не передал сигнал.", "No microphone signal after restart.")
                                    : Lang.T("Не удалось подтвердить готовность диктовки.", "Could not confirm dictation is ready.")
                        });
                    }
                }).Task.ConfigureAwait(false);
            }
            catch (OperationCanceledException) { }
            catch (Exception e)
            {
                Log.Write("dictation restart: " + e.Message);
                Dispatcher.BeginInvoke(() => _overlay.ShowMessage(new Msg
                {
                    Kind = "info", Ms = 6000, Title = Lang.T("Диктовка", "Dictation"),
                    Text = Lang.T("Не удалось перезапустить диктовку.", "Could not restart dictation.")
                }));
            }
            finally
            {
                try { Directory.Delete(temp, recursive: true); }
                catch (DirectoryNotFoundException) { }
                catch (Exception e) when (e is IOException or UnauthorizedAccessException)
                { Log.Write("dictation readiness file: " + e.Message); }
                lock (_dictationLock)
                {
                    _dictationRestart = null;
                    _restartingDictation = false;
                }
                Supervise();
            }
        }

        void ShowDictationRecovery()
        {
            lock (_dictationLock)
                if (!_dictationWanted || _restartingDictation || _dictationRecovery != null) return;
            var popup = new ConfirmWindow(new ConfirmRequest
            {
                Title = Lang.T("Речь не распознана", "Speech not recognized"),
                Message = Lang.T("SaySo не распознал три фразы подряд. Во время перезапуска диктовка будет временно недоступна.",
                    "SaySo did not recognize three phrases in a row. Dictation will be temporarily unavailable during the restart."),
                Ok = Lang.T("Перезапустить диктовку", "Restart dictation"),
                Cancel = Lang.T("Позже", "Not now"),
                Danger = false
            }, persistent: true);
            _dictationRecovery = popup;
            popup.Closed += (_, _) =>
            {
                _dictationRecovery = null;
                if (popup.Yes) _ = Task.Run(RestartDictation);
            };
            popup.Show();
        }

        TrainerWindow? _trainer;

        public void ShowTrainer()
        {
            if (_trainer == null || !_trainer.IsLoaded)
            {
                _trainer = new TrainerWindow();
                _trainer.Closed += (_, _) => TrimSoon();
            }
            _trainer.Show();
            _trainer.Activate();
        }

        public void SetGemma(bool on)
        {
            Stack.GemmaWanted = on;
            if (on) { _serverStartedAt = DateTime.Now; Stack.Start(Server); }
            else Stack.Stop(Server);
            Dispatcher.BeginInvoke(() => _overlay.ShowMessage(new Msg { Kind = "info", Title = "Gemma",
                Text = on ? Lang.T("Загружаю, это секунд десять", "Loading, takes about ten seconds")
                          : Lang.T("Выгружена, память свободна. Простые команды работают", "Unloaded, memory freed. Built-in commands work") }));
            Supervise();
        }

        // ---------------- tray menu

        Forms.ToolStripMenuItem? _tStatus, _tDict, _tListen, _tGemma, _tSettings, _tAmbi, _tCmds, _tLog, _tRestart, _tExit;

        public void RefreshTrayTexts()
        {
            if (_tDict != null) _tDict.Text = Lang.T("Диктовка и голосовые команды", "Dictation & voice commands");
            if (_tRestart != null) _tRestart.Text = Lang.T("Перезапустить диктовку", "Restart dictation");
            if (_tListen != null) _tListen.Text = Lang.T("Откликаться на имя", "Wake word listening");
            if (_tGemma != null) _tGemma.Text = Lang.T("Gemma загружена", "Gemma loaded");
            if (_tSettings != null) _tSettings.Text = Lang.T("Настройки…", "Settings...");
            if (_tAmbi != null) _tAmbi.Text = Lang.T("Подсветка…", "Ambilight...");
            if (_tCmds != null) _tCmds.Text = Lang.T("Список команд", "Commands list");
            if (_tLog != null) _tLog.Text = Lang.T("Журнал диктовки", "Dictation log");
            if (_tExit != null) _tExit.Text = Lang.T("Выход (выгрузить помощника)", "Exit (unload assistant)");
        }

        Forms.ContextMenuStrip BuildMenu()
        {
            var m = new Forms.ContextMenuStrip { Renderer = new MenuRenderer(), ShowImageMargin = false, ShowCheckMargin = true,
                Font = new Font("Segoe UI", 10f) };
            _tStatus = new Forms.ToolStripMenuItem { Enabled = false };
            _tDict = new Forms.ToolStripMenuItem();
            _tDict.Click += (_, _) => Task.Run(() => SetDictation(!_dictationWanted));
            _tRestart = new Forms.ToolStripMenuItem();
            _tRestart.Click += (_, _) =>
            {
                _dictationRecovery?.Close();
                _ = Task.Run(RestartDictation);
            };
            _tListen = new Forms.ToolStripMenuItem();
            _tListen.Click += (_, _) => { Stack.Listening = !Stack.Listening; Task.Run(Supervise); };
            _tGemma = new Forms.ToolStripMenuItem();
            _tGemma.Click += (_, _) => Task.Run(() => SetGemma(!Stack.GemmaWanted));
            m.Items.Add(_tStatus);
            m.Items.Add(new Forms.ToolStripSeparator());
            m.Items.Add(_tDict);
            m.Items.Add(_tListen);
            m.Items.Add(_tGemma);
            m.Items.Add(new Forms.ToolStripSeparator());
            _tSettings = new Forms.ToolStripMenuItem("", null, (_, _) => ShowSettings());
            m.Items.Add(_tSettings);
            if (AmbilightInstalled)
            {
                _tAmbi = new Forms.ToolStripMenuItem("", null, (_, _) => OpenAmbilight());
                m.Items.Add(_tAmbi);
            }
            _tCmds = new Forms.ToolStripMenuItem("", null, (_, _) => ShowCommands());
            m.Items.Add(_tCmds);
            _tLog = new Forms.ToolStripMenuItem("", null, (_, _) => Stack.Open(Stack.DictateLog));
            m.Items.Add(_tLog);
            m.Items.Add(_tRestart);
            m.Items.Add(new Forms.ToolStripSeparator());
            _tExit = new Forms.ToolStripMenuItem("", null, (_, _) => Exit(stopStack: true));
            m.Items.Add(_tExit);
            RefreshTrayTexts();
            m.Opening += (_, _) =>
            {
                RefreshTrayTexts();
                _tStatus.Text = string.IsNullOrEmpty(_status) ? Lang.T("Проверяю…", "Checking...") : _status.Replace(" · ", "\n");
                _tDict.Checked = _dictationWanted;
                _tListen.Checked = Stack.Listening;
                _tGemma.Checked = Stack.GemmaWanted;
                _tLog.Enabled = SettingsWindow.DictationLogOn;
            };
            return m;
        }

        void ShowSettings()
        {
            if (_settings == null)
            {
                _settings = new SettingsWindow();
                _settings.IsVisibleChanged += (_, e) => { if (!(bool)e.NewValue) TrimSoon(); };
                _settings.Closed += (_, _) => { _settings = null; TrimSoon(); };
            }
            _settings.Reload();
            Responsive.BringToFront(_settings);
        }

        public void ShowCommands()
        {
            var w = new CommandsWindow();
            w.Closed += (_, _) => TrimSoon();
            w.Show();
            w.Activate();
        }

        static string AmbilightExe => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            @"Programs\ClawAmbilight\ClawAmbilight.exe");

        public static bool AmbilightInstalled => File.Exists(AmbilightExe);

        public static void OpenAmbilight()
        {
            string exe = AmbilightExe;
            if (File.Exists(exe)) Stack.Open(exe);  // a second start of ClawAmbilight shows its window
        }

        void Exit(bool stopStack)
        {
            _watch.Stop();
            if (stopStack)  // everything out of memory: dictation (its mic and PowerShell helpers end with it), Gemma, hotkeys
            {
                Stack.Stop(Dictate); Stack.Stop(Server);
                Hotkeys.Quit();
            }
            _tray.Visible = false;
            _tray.Dispose();
            Shutdown();
        }

        // ---------------- UDP: overlay messages and confirmation requests

        void ListenOverlay()
        {
            try
            {
                using var udp = new UdpClient(new IPEndPoint(IPAddress.Loopback, OverlayPort));
                var any = new IPEndPoint(IPAddress.Any, 0);
                var opts = new JsonSerializerOptions { PropertyNameCaseInsensitive = true };
                while (true)
                {
                    try
                    {
                        var msg = JsonSerializer.Deserialize<Msg>(Encoding.UTF8.GetString(udp.Receive(ref any)), opts);
                        if (msg?.Kind == "dictation-recovery") Dispatcher.BeginInvoke(ShowDictationRecovery);
                        else if (msg != null) Dispatcher.BeginInvoke(() => _overlay.ShowMessage(msg));
                    }
                    catch (SocketException) { throw; }
                    catch { /* bad datagram */ }
                }
            }
            catch (Exception e) { Log.Write("overlay port: " + e.Message); }
        }

        /// <summary>gemma_agent.confirm(): JSON request, we answer {"ack":1} at once (so it does not fall back
        /// to confirm.ps1), then {"yes":true|false} when the dialog closes.</summary>
        void ListenConfirm()
        {
            try
            {
                using var udp = new UdpClient(new IPEndPoint(IPAddress.Loopback, ConfirmPort));
                var opts = new JsonSerializerOptions { PropertyNameCaseInsensitive = true };
                while (true)
                {
                    var from = new IPEndPoint(IPAddress.Any, 0);
                    byte[] data;
                    try { data = udp.Receive(ref from); } catch (SocketException) { throw; } catch { continue; }
                    ConfirmRequest? req;
                    try { req = JsonSerializer.Deserialize<ConfirmRequest>(Encoding.UTF8.GetString(data), opts); } catch { continue; }
                    if (req == null) continue;
                    var reply = from;
                    udp.Send(Encoding.UTF8.GetBytes("{\"ack\":1}"), reply);
                    Dispatcher.BeginInvoke(() =>
                    {
                        var w = new ConfirmWindow(req);
                        w.Closed += (_, _) =>
                        {
                            try { udp.Send(Encoding.UTF8.GetBytes(w.Yes ? "{\"yes\":true}" : "{\"yes\":false}"), reply); }
                            catch (Exception e) { Log.Write("confirm reply: " + e.Message); }
                            Log.Write($"confirm '{req.Title}': {(w.Yes ? "yes" : "no")}");
                        };
                        w.Show();
                    });
                }
            }
            catch (Exception e) { Log.Write("confirm port: " + e.Message); }
        }

        // ---------------- icon: a mic in the accent color

        static Icon MakeIcon()
        {
            try  // the exe's own app.ico (same picture as the taskbar), drawn fallback below
            {
                var own = Icon.ExtractAssociatedIcon(Environment.ProcessPath!);
                if (own != null) return new Icon(own, Forms.SystemInformation.SmallIconSize);
            }
            catch { }
            using var bmp = new Bitmap(32, 32);
            using (var g = Graphics.FromImage(bmp))
            {
                g.SmoothingMode = SmoothingMode.AntiAlias;
                using var bg = new SolidBrush(Color.FromArgb(62, 123, 250));
                g.FillEllipse(bg, 1, 1, 30, 30);
                using var w = new SolidBrush(Color.White);
                using var pen = new Pen(Color.White, 2.4f);
                g.FillRectangle(w, 13, 7, 6, 11);
                g.FillEllipse(w, 13, 4, 6, 6);
                g.FillEllipse(w, 13, 15, 6, 6);
                g.DrawArc(pen, 9, 9, 14, 13, 0, 180);
                g.DrawLine(pen, 16, 22, 16, 26);
                g.DrawLine(pen, 12, 26, 20, 26);
            }
            return Icon.FromHandle(bmp.GetHicon());
        }
    }

    /// <summary>Rounded, theme-colored tray menu (the stock WinForms menu looks like Windows 7).</summary>
    sealed class MenuRenderer : Forms.ToolStripProfessionalRenderer
    {
        static Color C(string hex) => ColorTranslator.FromHtml(hex);
        static bool L => Theme.Light;
        static Color Bg => L ? C("#F7F7F8") : C("#202024");
        static Color Fg => L ? C("#1B1B1F") : C("#F3F3F5");
        static Color Sub => L ? C("#6B6B73") : C("#A4A4AE");
        static Color Hover => L ? C("#E8E8ED") : C("#34343B");

        public MenuRenderer() : base(new Colors()) { RoundedEdges = true; }

        protected override void OnRenderToolStripBackground(Forms.ToolStripRenderEventArgs e)
        {
            using var b = new SolidBrush(Bg);
            e.Graphics.FillRectangle(b, e.AffectedBounds);
        }
        protected override void OnRenderToolStripBorder(Forms.ToolStripRenderEventArgs e)
        {
            using var p = new Pen(L ? C("#E3E3E8") : C("#38383F"));
            e.Graphics.DrawRectangle(p, 0, 0, e.AffectedBounds.Width - 1, e.AffectedBounds.Height - 1);
        }
        protected override void OnRenderMenuItemBackground(Forms.ToolStripItemRenderEventArgs e)
        {
            var r = new Rectangle(4, 1, e.Item.Width - 8, e.Item.Height - 2);
            using var b = new SolidBrush(e.Item.Selected && e.Item.Enabled ? Hover : Bg);
            using var path = Round(r, 6);
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            e.Graphics.FillPath(b, path);
        }
        protected override void OnRenderItemText(Forms.ToolStripItemTextRenderEventArgs e)
        {
            e.TextColor = e.Item.Enabled ? Fg : Sub;
            base.OnRenderItemText(e);
        }
        protected override void OnRenderItemCheck(Forms.ToolStripItemImageRenderEventArgs e)
        {
            var r = e.ImageRectangle;
            using var p = new Pen(C("#3E7BFA"), 2f);
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            e.Graphics.DrawLines(p, new[] { new System.Drawing.Point(r.Left + 3, r.Top + r.Height / 2), new System.Drawing.Point(r.Left + r.Width / 2 - 1, r.Bottom - 4),
                                            new System.Drawing.Point(r.Right - 3, r.Top + 4) });
        }
        protected override void OnRenderSeparator(Forms.ToolStripSeparatorRenderEventArgs e)
        {
            using var p = new Pen(L ? C("#E3E3E8") : C("#38383F"));
            int y = e.Item.Height / 2;
            e.Graphics.DrawLine(p, 10, y, e.Item.Width - 10, y);
        }
        static GraphicsPath Round(Rectangle r, int rad)
        {
            var g = new GraphicsPath();
            g.AddArc(r.X, r.Y, rad * 2, rad * 2, 180, 90);
            g.AddArc(r.Right - rad * 2, r.Y, rad * 2, rad * 2, 270, 90);
            g.AddArc(r.Right - rad * 2, r.Bottom - rad * 2, rad * 2, rad * 2, 0, 90);
            g.AddArc(r.X, r.Bottom - rad * 2, rad * 2, rad * 2, 90, 90);
            g.CloseFigure();
            return g;
        }
        sealed class Colors : Forms.ProfessionalColorTable
        {
            public override Color ToolStripDropDownBackground => Bg;
            public override Color ImageMarginGradientBegin => Bg;
            public override Color ImageMarginGradientMiddle => Bg;
            public override Color ImageMarginGradientEnd => Bg;
        }
    }

    /// <summary>Autostart = the logon task "SaySo" (see LogonTask: the Run key waits for the desktop in Xbox mode).
    /// The Run key is only a fallback when the task cannot be created, and old Run entries are migrated.</summary>
    static class Autostart
    {
        const string Key = @"Software\Microsoft\Windows\CurrentVersion\Run", Name = "SaySo";
        public const string Arg = "--autostart";  // a second copy started by it stays silent (no settings window)

        static bool InRun()
        {
            using var k = Registry.CurrentUser.OpenSubKey(Key);
            return k?.GetValue(Name) != null || k?.GetValue("ClawVoice") != null;
        }

        public static bool IsSet() => LogonTask.Exists(Name) || InRun();

        /// <summary>At every start: an old Run entry (also the ClawVoice one) becomes the task; an existing task is
        /// re-created so it follows the exe if the app moved.</summary>
        public static void Migrate()
        {
            try { if (IsSet()) Apply(true); }
            catch (Exception e) { Log.Write("autostart migrate: " + e.Message); }
        }

        public static void Apply(bool on)
        {
            try
            {
                bool task = on && LogonTask.Create(Name, Environment.ProcessPath!, Arg, "SaySo voice assistant (tray)");
                if (on && !task) Log.Write("autostart: logon task failed, using the Run key");
                if (!task) LogonTask.Delete(Name);
                using var k = Registry.CurrentUser.OpenSubKey(Key, true);
                if (k == null) return;
                if (on && !task) k.SetValue(Name, $"\"{Environment.ProcessPath}\"");
                else if (k.GetValue(Name) != null) k.DeleteValue(Name);
                if (k.GetValue("ClawVoice") != null) k.DeleteValue("ClawVoice");
            }
            catch (Exception e) { Log.Write("autostart: " + e.Message); }
        }
    }
}
