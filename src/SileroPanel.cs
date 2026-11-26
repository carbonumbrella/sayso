using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Management;
using System.Net.Http;
using System.Text;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows;

namespace ClawVoice
{
    /// <summary>The Silero voice on the "Голос" tab: download, load into memory / unload, device, and the Silero
    /// voices in the common voice list. The Python side (sayso_cli tts-*, gemma_agent.ensure_tts, tts_server.py on
    /// :47345) does the work; the state is tts\installed.txt, voice_state.txt and the server's /health.</summary>
    public partial class SettingsWindow
    {
        public const string SileroPrefix = "Silero: ";
        static readonly (string Key, string Name)[] SileroVoices =
            { ("xenia", "Ксения"), ("kseniya", "Ксения 2"), ("baya", "Бая"), ("aidar", "Айдар"), ("eugene", "Евгений") };
        static readonly HttpClient SileroHttp = new() { Timeout = TimeSpan.FromSeconds(30) };
        static string TtsDir => Path.Combine(Stack.Dir, "tts");
        static string VoiceStateFile => Path.Combine(Stack.Dir, "voice_state.txt");
        static bool SileroInstalled => File.Exists(Path.Combine(TtsDir, "installed.txt"));
        static string SileroBuild { get { try { return File.ReadAllText(Path.Combine(TtsDir, "installed.txt")).Trim(); } catch { return ""; } } }
        static bool SileroWanted { get { try { return File.ReadAllText(VoiceStateFile).Trim() == "on"; } catch { return false; } } }
        bool _sileroBusy, _sileroReady;
        string _sileroDev = "";
        static bool? _nvidia;

        static bool HasNvidia()
        {
            if (_nvidia is bool b) return b;
            try
            {
                using var q = new ManagementObjectSearcher("SELECT Name FROM Win32_VideoController");
                _nvidia = q.Get().Cast<ManagementObject>().Any(o => (o["Name"] as string ?? "").Contains("NVIDIA", StringComparison.OrdinalIgnoreCase));
            }
            catch { _nvidia = false; }
            return _nvidia.Value;
        }

        void InitSilero()
        {
            SileroMainBtn.Click += (_, _) => SileroMain();
            SileroRemoveBtn.Click += async (_, _) =>
            {
                if (_sileroBusy) return;
                _sileroBusy = true;
                SileroStatus.Text = "Удаляю…";
                var r = await Task.Run(() => Stack.Cli("tts-remove"));
                _sileroBusy = false;
                if (r["error"] != null) SileroHint.Text = "Не удалось: " + (string?)r["error"];
                _voiceLoaded = false;
                LoadVoicePage();
                SileroRefresh();
            };
            SileroDevice.SelectionChanged += (_, _) =>
            {
                if (_loading || SileroDevice.SelectedIndex < 0) return;
                Set("tts_device", SileroDevice.SelectedIndex == 1 ? "cuda" : "cpu");
                SileroRefresh();
            };
            _tick.Tick += (_, _) => { if (PageVoice.IsVisible) SileroRefresh(); };
        }

        string WantedBuild => SileroDevice.SelectedIndex == 1 ? "cuda" : "cpu";

        /// <summary>The Silero entries of the common voice list (only once downloaded).</summary>
        static IEnumerable<string> SileroItems() =>
            SileroInstalled ? SileroVoices.Select(v => SileroPrefix + v.Name) : Enumerable.Empty<string>();

        static string? SileroKey(string item) =>
            item.StartsWith(SileroPrefix) ? SileroVoices.FirstOrDefault(v => SileroPrefix + v.Name == item).Key : null;

        static string SileroItemFor(string key) =>
            SileroPrefix + (SileroVoices.FirstOrDefault(v => v.Key == key).Name ?? "Ксения");

        /// <summary>A voice picked in the list: a Silero voice turns the engine to Silero (and loads it), a Windows
        /// voice only switches the engine back. The model stays in memory: "Выгрузить из памяти" frees it.</summary>
        void VoicePicked(string item, bool systemDefault)
        {
            var key = SileroKey(item);
            if (key != null)
            {
                Set("tts_engine", "silero");
                Set("silero_voice", key);
                if (!SileroWanted) _ = SileroLoad(true);
            }
            else
            {
                Set("tts_engine", "windows");
                Set("tts_voice", systemDefault ? "" : item);
            }
            SileroRefresh();
        }

        async Task SileroLoad(bool on)
        {
            _sileroBusy = true;
            SileroStatus.Text = on ? "Загружаю в память…" : "Выгружаю…";
            var r = await Task.Run(() => Stack.Cli("tts-load " + (on ? "on" : "off")));
            _sileroBusy = false;
            if (r["error"] != null) SileroHint.Text = "Не удалось: " + (string?)r["error"];
            SileroRefresh();
        }

        async void SileroMain()
        {
            if (_sileroBusy) return;
            if (!SileroInstalled || SileroBuild != WantedBuild)
            {
                _sileroBusy = true;
                string build = WantedBuild;
                SileroMainBtn.IsEnabled = SileroRemoveBtn.IsEnabled = false;
                var r = await Task.Run(() => Stack.Cli("tts-install " + build, timeoutMs: 3600000));
                _sileroBusy = false;
                SileroMainBtn.IsEnabled = SileroRemoveBtn.IsEnabled = true;
                if (r["error"] != null) { SileroHint.Text = "Не удалось: " + (string?)r["error"]; SileroRefresh(); return; }
                _voiceLoaded = false;
                LoadVoicePage();  // the Silero voices join the list
                SileroRefresh();
                return;
            }
            await SileroLoad(!SileroWanted);
            if (!SileroWanted) Set("tts_engine", "windows");  // unloaded: the Windows voice speaks
            _voiceLoaded = false;
            LoadVoicePage();
        }

        async void SileroRefresh()
        {
            if (_sileroBusy)
            {
                var p = ReadProgress("silero");
                if (p != null) SileroStatus.Text = "Скачиваю: " + p;
                return;
            }
            bool installed = SileroInstalled, wanted = SileroWanted;
            if (installed && wanted)
            {
                try
                {
                    var h = JsonNode.Parse(await SileroHttp.GetStringAsync("http://127.0.0.1:47345/health"))!;
                    _sileroReady = (bool?)h["ready"] == true;
                    _sileroDev = (string?)h["device"] ?? "";
                }
                catch { _sileroReady = false; }
            }
            else _sileroReady = false;

            bool was = _loading;
            _loading = true;  // (also called from LoadVoicePage while it fills the lists)
            bool nv = HasNvidia();
            SileroDevice.ItemsSource = nv ? new List<string> { "Процессор", "Видеокарта NVIDIA" } : new List<string> { "Процессор" };
            SileroDevice.SelectedIndex = nv && (string?)Read()["tts_device"] == "cuda" ? 1 : 0;
            SileroDevice.IsEnabled = nv;
            _loading = was;

            bool engine = (string?)Read()["tts_engine"] == "silero";
            string dev = _sileroDev == "cuda" ? "видеокарта" : "процессор";
            if (!installed)
            {
                SileroStatus.Text = "Не скачан";
                SileroHint.Text = "Скачивается около " + (WantedBuild == "cuda" ? "2.9 ГБ" : "1.1 ГБ") + ". Потом голоса Silero появятся в списке слева";
                SileroMainBtn.Content = "Скачать";
            }
            else if (SileroBuild != WantedBuild)
            {
                SileroStatus.Text = "Скачан для " + (SileroBuild == "cuda" ? "видеокарты" : "процессора");
                SileroHint.Text = "Для другого устройства нужна своя сборка";
                SileroMainBtn.Content = "Скачать для " + (WantedBuild == "cuda" ? "видеокарты (2.9 ГБ)" : "процессора (1.1 ГБ)");
            }
            else if (!wanted)
            {
                SileroStatus.Text = "Скачан, не загружен";
                SileroHint.Text = "Память свободна. Помощник говорит голосом Windows";
                SileroMainBtn.Content = "Загрузить в память";
            }
            else
            {
                SileroStatus.Text = _sileroReady ? $"Загружен, {dev}" : "Загружается…";
                SileroHint.Text = !engine ? "Сейчас выбран голос Windows, модель ждёт в памяти"
                    : "Отвечает голосом Silero. На батарее говорит голосом Windows";
                SileroMainBtn.Content = "Выгрузить из памяти";
            }
            SileroRemoveBtn.Visibility = installed ? Visibility.Visible : Visibility.Collapsed;
        }

        /// <summary>"Послушать" for a Silero voice: the loaded server writes a wav, played here.</summary>
        async void SileroPreview(string key, int rate, int volume, string text)
        {
            if (!_sileroReady)
            {
                SileroHint.Text = SileroWanted ? "Модель ещё загружается, попробуйте через несколько секунд" : "Сначала загрузите модель в память";
                if (!SileroWanted) _ = SileroLoad(true);
                return;
            }
            try
            {
                string path = Path.Combine(Path.GetTempPath(), $"sayso_preview_{Environment.TickCount}.wav");
                var body = new JsonObject { ["text"] = text, ["speaker"] = key, ["rate"] = rate, ["volume"] = volume, ["path"] = path };
                var resp = await SileroHttp.PostAsync("http://127.0.0.1:47345/synth",
                    new StringContent(body.ToJsonString(), Encoding.UTF8, "application/json"));
                if (!resp.IsSuccessStatusCode) { SileroHint.Text = "Не получилось озвучить"; return; }
                using var player = new System.Media.SoundPlayer(path);
                await Task.Run(() => player.PlaySync());
                try { File.Delete(path); } catch { }
            }
            catch (Exception e) { Log.Write("silero preview: " + e.Message); }
        }
    }
}
