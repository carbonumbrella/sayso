[English](README.md) | [Русский](README_RU.md)

> **[Скачать инсталлятор (EXE)](https://github.com/carbonumbrella/sayso/releases/download/v0.3.17/SaySo-Setup-0.3.17.exe)** | **[Все релизы и файлы](https://github.com/carbonumbrella/sayso/releases)**

# SaySo

[![release](https://img.shields.io/github/v/release/carbonumbrella/sayso?include_prereleases&label=release)](https://github.com/carbonumbrella/sayso/releases)

**[Скачать последнюю версию](https://github.com/carbonumbrella/sayso/releases)**

Голосовой помощник для Windows: диктовка в любое окно и голосовые команды. Помощника зовут Сэйсо, имя можно сменить. Речь распознаётся прямо на компьютере (Whisper через OpenVINO, лучше всего на Intel NPU), без облака.

- **Диктовка:** держите кнопку, говорите, отпустите, и текст появится там, где курсор. Можно всё на одной кнопке: коротко нажать для команды, держать для диктовки. Пока диктуете, его можно править голосом: «удали» (последний кусок), «удали слово», «удали всё», «новая строка», «замени … на …».
- **Команды:**
  - звук, яркость, программы и игры;
  - поиск файлов по всему диску, скриншоты;
  - Телеграм, погода, курсы валют, таймеры и напоминания.
- **Разговор:** «давай поговорим», если подключена языковая модель (подойдёт бесплатный Gemini).
- **Свои команды и плагины.**
- **MSI Claw:** мощность, вентиляторы, режимы, оверлей и пауза игры голосом через [ClawTweaks](https://github.com/enterTheVoidCode/ClawTweaksCenter). Задние кнопки M1 и M2 SaySo назначает сам: диктовка и команда, и в профилях игр тоже. Подсветка стиков через [ClawAmbilight](https://github.com/carbonumbrella/claw-ambilight). Работает и в режиме Xbox.

## Как выглядит

| | |
|---|---|
| ![Основное](docs/screenshots/main.png) | ![Голос](docs/screenshots/voice.png) |
| ![Распознавание](docs/screenshots/recognition.png) | ![Свои команды](docs/screenshots/commands.png) |
| ![Плагины](docs/screenshots/plugins.png) | ![Мастер первого запуска](docs/screenshots/wizard.png) |

![Что умеет](docs/screenshots/skills.png)

На MSI Claw в портретной ориентации окно перестраивается в одну колонку: [пример](docs/screenshots/main-claw.png).

## Документация

- [Подробная инструкция](docs/ИНСТРУКЦИЯ.md): установка, настройка, все функции, решение проблем.
- [Все возможности списком](docs/ВОЗМОЖНОСТИ.md).

## Установка

Скачайте `SaySo-Setup-<версия>.exe` из [Releases](../../releases) и запустите. Нужна Windows 11 x64. Установщик сам поставит Python, пакеты и модель распознавания речи под ваше железо (NPU, видеокарта или процессор). Можно поставить только диктовку и выбрать модель распознавания. Python и модель скачиваются при установке, возможно, для скачивания потребуется VPN.

## Связанные проекты

- [ClawAmbilight](https://github.com/carbonumbrella/claw-ambilight): подсветка стиков MSI Claw по картинке на экране. SaySo управляет ей голосом.

## Сборка из исходников

- **Что нужно:** .NET 10 SDK и Inno Setup 6.
- **Как собрать:** запустите `build.cmd`. Получится `publish\installer\SaySo-Setup-<версия>.exe`.
- **Где что лежит:**
  - `src\`: программа в трее (C#, WPF);
  - `python\`: распознавание речи, команды и плагины;
  - `installer\`: установщик.

## Лицензия

MIT, см. [LICENSE](LICENSE).
