[English](README.md) | [Русский](README_RU.md)

> **[Download Latest Installer (EXE Asset)](https://github.com/carbonumbrella/sayso/releases/download/v0.3.17/SaySo-Setup-0.3.17.exe)** | **[Release Notes & Files](https://github.com/carbonumbrella/sayso/releases)**

# SaySo

[![release](https://img.shields.io/github/v/release/carbonumbrella/sayso?include_prereleases&label=release)](https://github.com/carbonumbrella/sayso/releases)

Local voice assistant and universal dictation engine for Windows: push-to-talk dictation into any focused window and fast voice command execution. Speech recognition runs 100% locally on your machine via OpenVINO Whisper (optimized for Intel NPU), requiring zero cloud connection.

## Key Capabilities

- **Universal Dictation:** Hold a key or controller paddle, speak, and release: transcribed text inserts directly at the active text cursor. You can use a single button: tap for voice command, hold for dictation. Supports on-the-fly voice editing: "delete" (last chunk), "delete word", "delete all", "new line", "replace X with Y".
- **System & Utility Commands:**
  - Volume, display brightness, app and game launching;
  - System-wide file search across local drives, instant screenshots;
  - Telegram integration, weather, currency rates, timers, and voice reminders.
- **Conversational AI:** "Let's talk" activates conversational mode when linked with a local or cloud language model (such as free Gemini API or local Ollama).
- **Custom Scripts & Plugins:** Modular architecture allowing custom user skills in Python.
- **MSI Claw Handheld Integration:** Voice control for TDP power limits, fan speeds, performance modes, and in-game pause via [ClawTweaks](https://github.com/enterTheVoidCode/ClawTweaks). Rear M1 and M2 paddles can be bound directly to SaySo dictation or commands, including per-game controller profiles and Xbox controller mode. Stick lighting controlled via [ClawAmbilight](https://github.com/carbonumbrella/claw-ambilight).

## Interface

| | |
|---|---|
| ![Main](docs/screenshots/main.png) | ![Voice](docs/screenshots/voice.png) |
| ![Recognition](docs/screenshots/recognition.png) | ![Commands](docs/screenshots/commands.png) |
| ![Plugins](docs/screenshots/plugins.png) | ![Setup Wizard](docs/screenshots/wizard.png) |

![Skills](docs/screenshots/skills.png)

On MSI Claw handheld screens in portrait orientation, the UI automatically reorganizes into a single column layout: [example](docs/screenshots/main-claw.png).

## Installation

Download `SaySo-Setup-<version>.exe` from [Releases](https://github.com/carbonumbrella/sayso/releases) and run the installer. Requires Windows 11 x64. The installer automatically configures the Python runtime, required packages, and downloads the Whisper speech model optimized for your hardware (Intel NPU, GPU, or CPU).

## Related Projects

- [ClawAmbilight](https://github.com/carbonumbrella/claw-ambilight): Real-time analog stick Ambilight for MSI Claw based on screen pixels. Controlled via SaySo voice commands.
- [MSI Claw Suite](https://github.com/carbonumbrella/msi-claw-suite): Complete knowledge base and portal for MSI Claw.

## Building from Source

- **Prerequisites:** .NET 10 SDK and Inno Setup 6.
- **Build Command:** Run `build.cmd` to generate `publish\installer\SaySo-Setup-<version>.exe`.
- **Repository Layout:**
  - `src\`: Tray application UI (C#, WPF);
  - `python\`: Speech recognition engine, command dispatcher, and plugin subsystem;
  - `installer\`: Inno Setup installer script.

## License

MIT License, see [LICENSE](LICENSE).
