# mawine-ae

[![Telegram](https://img.shields.io/badge/Telegram-@mawineae-26A5E4?style=for-the-badge&logo=telegram&logoColor=white)](https://t.me/mawineae)

Эмулятор старых Android-прошивок для современного телефона: стоковые TouchWiz, MIUI,
HTC Sense и AOSP запускаются прямо на устройстве, без root и без ПК. Форк
[AEmulator](https://github.com/uxazu/AEmulator) (GPL-3.0) с собственными исправлениями
и брендингом.

Новости, проверенные прошивки и помощь — в Telegram: **[@mawineae](https://t.me/mawineae)**.

Пакет называется `dev.retrodroid` (историческое имя), чтобы существующие образы и данные
не потерялись при переименовании. Ставится рядом с оригинальным AEmulator.

## Что уже работает

- **Samsung GT-I9500, TouchWiz 5.0.1** — загрузка до локскрина и рабочего стола,
  рабочий Samsung-лончер, Settings, клавиатура, установка APK.
- **Google Nexus 5X, AOSP 6.0.1 (64-бит, N64)** — загрузка до рабочего стола, **звук работает**, всё кроме камеры (в будущем возможен фикс);
  нужен GPU off.
- **Nexus 4, AOSP 4.4.4** — рабочий стол и приложения.
- **Xiaomi Redmi 1S, MIUI 8 (4.4.2)** — работает полностью.
- **Samsung GT-I9100, TouchWiz 2.3.3** — грузится, но нестабилен binder, часть окон белая, без звука.
- **Linux Desktop PoC (новое)** — S5 mini SM-G800F (6.0.1, TouchWiz) загружается на Linux-ПК до локскрина за ~45 с, свайп мышью открывает рабочий стол; **полноценный импорт прошивок** (ZIP/TAR/TAR.MD5/system.img/…) и настройки папки распаковки (собственный QEMU + binderd + PyQt6 GUI + JVM-порт импортёра): [linux/README.md](linux/README.md), сборка в [Releases → linux-mawine-ae](https://github.com/blackvieow-arch/mawine-ae/releases/tag/linux-mawine-ae).

32-битная Samsung 6.0.1 (SM-G900F) упирается в binder 6.0 старого движка — путь для 6.0
теперь через 64-битные прошивки (N64), см. Nexus 5X.
Полная таблица проверенных прошивок и настроек: [docs/firmware.md](docs/firmware.md).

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

- `consumerir` отключается на Android 5.0/6.0 — без этого Samsung system_server
  падает на «FEATURE_CONSUMER_IR present, but no IR HAL loaded».
- Samsung 5.x: распаковка `*.odex.xz` и ссылки в `data/dalvik-cache/arm`.
- Заглушка `Exynos.HWCService` для 5.0.
- Гостевая служба `nfc` — Samsung Settings не падает на null-адаптере.
- На Samsung 6.0: заглушки AT-демультиплексора (DDEXE/Rmc) и аудиослужб.
- Автоматическая установка Simple Keyboard после первой загрузки (на Samsung 5.0 —
  с назначением по умолчанию и отключением падающего SamsungIME).
- LMK по объёму RAM, пробуждение экрана, подробные журналы и диагностика импорта.
- Своё имя и оформление.

Подробности: [FORK.md](FORK.md), [CHANGELOG.md](CHANGELOG.md), `docs/`.

## Лицензия и благодарности

Проект распространяется под **GPL-3.0**, как и AEmulator. Исходники обязаны оставаться
доступными при распространении APK.

- [AEmulator](https://github.com/uxazu/AEmulator) — движок и нативные компоненты (GPL-3.0).
- [SENSES](https://github.com/Istratii-tech/SENSES) — основа AEmulator.
- [Simple Keyboard](https://github.com/rkkr/simple-keyboard) — клавиатура для гостя (GPL-3.0),
  поставляется как APK в `app/src/main/assets/engines/common/SimpleKeyboard.apk`.

См. [NOTICE](NOTICE).
