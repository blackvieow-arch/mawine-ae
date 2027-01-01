# mawine-ae

**🇷🇺 Русский** · [🇬🇧 English](README.en.md)

[![Telegram](https://img.shields.io/badge/Telegram-@mawineae-26A5E4?style=for-the-badge&logo=telegram&logoColor=white)](https://t.me/mawineae)
[![Website](https://img.shields.io/badge/site-mawine--ae.duckdns.org-111?style=for-the-badge&logo=googlechrome&logoColor=white)](https://mawine-ae.duckdns.org)
[![Forum](https://img.shields.io/badge/forum-mawine--ae.duckdns.org%2Fforum-FF6D00?style=for-the-badge&logo=discourse&logoColor=white)](https://mawine-ae.duckdns.org/forum)

Эмулятор старых Android-прошивок для современного телефона: стоковые TouchWiz, MIUI,
HTC Sense, AOSP и даже **Android 1.5–1.6** запускаются прямо на устройстве, без root и без ПК.
Форк [AEmulator](https://github.com/uxazu/AEmulator) (GPL-3.0) с собственными исправлениями
и брендингом.

Новости, проверенные прошивки и помощь — в Telegram: **[@mawineae](https://t.me/mawineae)**.

Пакет называется `dev.retrodroid` (историческое имя), чтобы существующие образы и данные
не потерялись при переименовании. Ставится рядом с оригинальным AEmulator.

## Что уже работает

- **Android 1.6 Donut (SDK)** — загрузка до локскрина и рабочего стола за ~12 с, работает тач
  (патч старого `EventHub`/`libui`, старый HAL датчиков, исполняемый код `libpixelflinger`).
- **Samsung GT-I9500, TouchWiz 5.0.1** — загрузка до локскрина и рабочего стола,
  рабочий Samsung-лончер, Settings, клавиатура, установка APK.
- **Google Nexus 5X, AOSP 6.0.1 (64-бит, N64)** — загрузка до рабочего стола, **звук работает**, всё кроме камеры (в будущем возможен фикс);
  нужен GPU off.
- **Nexus 4, AOSP 4.4.4** — рабочий стол и приложения.
- **Xiaomi Redmi 1S, MIUI 8 (4.4.2)** — работает полностью.
- **Samsung GT-I9100, TouchWiz 2.3.3** — грузится, но нестабилен binder, часть окон белая, без звука.
- **Linux Desktop PoC** — S5 mini SM-G800F (6.0.1, TouchWiz) загружается на Linux-ПК до локскрина за ~45 с, свайп мышью открывает рабочий стол; **полноценный импорт прошивок** (ZIP/TAR/TAR.MD5/system.img/…) и настройки папки распаковки (собственный QEMU + binderd + PyQt6 GUI + JVM-порт импортёра): [linux/README.md](linux/README.md), сборка в [Releases → linux-mawine-ae](https://github.com/blackvieow-arch/mawine-ae/releases/tag/linux-mawine-ae).

32-битная Samsung 6.0.1 (SM-G900F) упирается в binder 6.0 старого движка — путь для 6.0
теперь через 64-битные прошивки (N64), см. Nexus 5X.
Полная таблица проверенных прошивок и настроек: [docs/firmware.md](docs/firmware.md).

## Каталог прошивок и форум

- **Встроенный каталог**: список прошивок с сервера, поиск, карточки, скачивание с прогрессом
  и проверкой sha256, автоимпорт в новую машину. Кнопка «Залить прошивку» открывает веб-форму
  с drag & drop.
- **Прокси-фолбэк**: если прямой адрес каталога недоступен, запросы автоматически повторяются
  через прокси из настроек (`socks5://user:pass@host:port` или `http://…`).
- **Сайт**: [`https://mawine-ae.duckdns.org`](https://mawine-ae.duckdns.org) — каталог
  (загрузка/скачивание, модерация) и **форум** (регистрация, темы, ответы).
- **Свой сервер** для каталога и форума: [catalog/README.md](catalog/README.md) — один
  Python-файл без зависимостей (SQLite + файлы).

## Возможности

- **Датчики**: 8 датчиков (акселерометр, магнитометр, гироскоп, свет, давление, приближение,
  влажность, температура) + ручные значения через меню «⋮ → Сенсоры» в работающей ВМ.
- **Ядра CPU**, музыка при загрузке, скины `.aetheme`, навигационная панель, запись экрана,
  VNC, гостевой ADB, скрипты (звонки/СМС/батарея), SIM/оператор, статус батареи.
- **16-КБ выравнивание** нативных библиотек (Android 15+ / новее).
- **Импорт** множества форматов: ZIP/TAR/MD5, `.img`, sparse, YAFFS2, Samsung Odin, Google
  factory, TWRP/CWM, `.pac`, `.sbf` и др.

## Скачать

- Актуальная версия: [Releases](https://github.com/blackvieow-arch/mawine-ae/releases/latest).
- Архив старых версий **0.1.0–0.2.6** (19 APK, ~1.4 ГБ):
  [archive](https://github.com/blackvieow-arch/mawine-ae/releases/tag/archive).
- **Linux Desktop PoC** (x86_64, GUI, свой binderd/QEMU): [linux-mawine-ae](https://github.com/blackvieow-arch/mawine-ae/releases/tag/linux-mawine-ae), подробности — [linux/README.md](linux/README.md).

## Сборка

Нужны JDK 21 и Android SDK 36 (NDK не требуется — нативные бинарники лежат в `jniLibs`).

```bash
JAVA_HOME=/path/to/jdk21 ./gradlew :app:assembleStandardDebug
# app/build/outputs/apk/standard/debug/app-standard-debug.apk
```

CI: `.github/workflows/build.yml` собирает debug APK на каждый push.

## Отличия от AEmulator

- **Android 1.5–2.2**: старый раздельный HAL датчиков (`control`/`data`), патч `libui.so`
  (тач на старом `EventHub`), `cacheflush()` → `mprotect` для `libpixelflinger`, запуск `debuggerd`.
- `consumerir` отключается на Android 5.0/6.0 — без этого Samsung system_server
  падает на «FEATURE_CONSUMER_IR present, but no IR HAL loaded».
- Samsung 5.x: распаковка `*.odex.xz` и ссылки в `data/dalvik-cache/arm`.
- Заглушка `Exynos.HWCService` для 5.0.
- Гостевая служба `nfc` — Samsung Settings не падает на null-адаптере.
- На Samsung 6.0: заглушки AT-демультиплексора (DDEXE/Rmc) и аудиослужб.
- Автоматическая установка Simple Keyboard после первой загрузки (на Samsung 5.0 —
  с назначением по умолчанию и отключением падающего SamsungIME).
- LMK по объёму RAM, пробуждение экрана, подробные журналы и диагностика импорта.
- Каталог прошивок, форум, прокси-фолбэк, 8 датчиков с ручными значениями, 16-КБ библиотеки.
- Своё имя и оформление.

Подробности: [FORK.md](FORK.md), [CHANGELOG.md](CHANGELOG.md), `docs/`.


## Как добавить свой результат

1. Импортируй прошивку и загрузи её до рабочего стола/мастера.
2. Запиши: устройство, точный билд (например, `I9500XXUHOD4`), Android, оболочку, настройки образа (GPU/RAM/legacy), что работает и что падает.
3. Пришли результат:
   - **форум**: [mawine-ae.duckdns.org/forum](https://mawine-ae.duckdns.org/forum) — создай тему (логи можно вставить текстом или ссылкой);
   - **GitHub Issues**: [github.com/blackvieow-arch/mawine-ae/issues](https://github.com/blackvieow-arch/mawine-ae/issues) — можно прикрепить файлы `run/aemu.log` и журнал гостя;
   - **Telegram**: [@mawineae](https://t.me/mawineae).

## Лицензия и благодарности

Проект распространяется под **GPL-3.0**, как и AEmulator. Исходники обязаны оставаться
доступными при распространении APK.

- [AEmulator](https://github.com/uxazu/AEmulator) — движок и нативные компоненты (GPL-3.0).
- [SENSES](https://github.com/Istratii-tech/SENSES) — основа AEmulator.
- [Simple Keyboard](https://github.com/rkkr/simple-keyboard) — клавиатура для гостя (GPL-3.0),
  поставляется как APK в `app/src/main/assets/engines/common/SimpleKeyboard.apk`.

См. [NOTICE](NOTICE).
