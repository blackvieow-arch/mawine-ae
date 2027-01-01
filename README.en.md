# mawine-ae

[🇷🇺 Русский](README.md) · **🇬🇧 English**

[![Telegram](https://img.shields.io/badge/Telegram-@mawineae-26A5E4?style=for-the-badge&logo=telegram&logoColor=white)](https://t.me/mawineae)
[![Website](https://img.shields.io/badge/site-mawine--ae.duckdns.org-111?style=for-the-badge&logo=googlechrome&logoColor=white)](https://mawine-ae.duckdns.org)
[![Forum](https://img.shields.io/badge/forum-mawine--ae.duckdns.org%2Fforum-FF6D00?style=for-the-badge&logo=discourse&logoColor=white)](https://mawine-ae.duckdns.org/forum)

An emulator of old Android firmware for a modern phone: stock TouchWiz, MIUI, HTC Sense,
AOSP and even **Android 1.5–1.6** boot right on the device — no root, no PC. A fork of
[AEmulator](https://github.com/uxazu/AEmulator) (GPL-3.0) with our own fixes and branding.

News, tested firmware and help — on Telegram: **[@mawineae](https://t.me/mawineae)**.

The package is still called `dev.retrodroid` (legacy name) so existing images and data survive
the rename. It installs alongside the original AEmulator.

## What works

- **Android 1.6 Donut (SDK)** — boots to the lock screen and home screen in ~12 s; touch works
  (patched old `EventHub`/`libui`, old sensors HAL, executable `libpixelflinger` code).
- **Samsung GT-I9500, TouchWiz 5.0.1** — boots to lock screen and home; Samsung launcher,
  Settings, keyboard and APK install work.
- **Google Nexus 5X, AOSP 6.0.1 (64-bit, N64)** — boots to home, **sound works**, everything
  except the camera (a fix may come later); requires GPU off.
- **Nexus 4, AOSP 4.4.4** — home screen and apps work.
- **Xiaomi Redmi 1S, MIUI 8 (4.4.2)** — works completely.
- **Samsung GT-I9100, TouchWiz 2.3.3** — boots, but binder is unstable, some windows are
  blank, no sound.
- **Linux Desktop PoC** — S5 mini SM-G800F (6.0.1, TouchWiz) boots to the lock screen on a
  Linux PC in ~45 s, a mouse swipe opens the home screen; full firmware import
  (ZIP/TAR/TAR.MD5/system.img/…) and unpack directory settings (own QEMU + binderd + PyQt6 GUI
  + JVM importer port): [linux/README.md](linux/README.md), build in
  [Releases → linux-mawine-ae](https://github.com/blackvieow-arch/mawine-ae/releases/tag/linux-mawine-ae).

32-bit Samsung 6.0.1 (SM-G900F) is blocked by binder 6.0 in the old engine — for 6.0 use
64-bit firmware (N64), see Nexus 5X.
Full table of tested firmware and settings: [docs/firmware.md](docs/firmware.md).

## Firmware catalog and forum

- **Built-in catalog**: server-side list of firmware, search, cards, download with progress
  and sha256 check, auto-import as a new machine. The “Upload firmware” button opens the web
  form with drag & drop.
- **Proxy fallback**: if the direct catalog address is unreachable, requests are retried
  through the proxy configured in settings (`socks5://user:pass@host:port` or `http://…`).
- **Website**: [`https://mawine-ae.duckdns.org`](https://mawine-ae.duckdns.org) — catalog
  (upload/download, moderation) and a **forum** (registration, topics, replies).
- **Self-hosted server** for the catalog and forum: [catalog/README.md](catalog/README.md) —
  a single dependency-free Python file (SQLite + files).

## Features

- **Sensors**: 8 sensors (accelerometer, magnetic field, gyroscope, light, pressure, proximity,
  humidity, ambient temperature) plus manual overrides via “⋮ → Sensors” in a running VM.
- **CPU cores**, boot music, `.aetheme` skins, navigation bar, screen recording, VNC, guest
  ADB, scripts (calls/SMS/battery), SIM/carrier, battery status.
- **16 KB ELF alignment** for native libraries (Android 15+ / newer).
- **Import** of many formats: ZIP/TAR/MD5, `.img`, sparse, YAFFS2, Samsung Odin, Google factory,
  TWRP/CWM, `.pac`, `.sbf` and more.

## Download

- Latest version: [Releases](https://github.com/blackvieow-arch/mawine-ae/releases/latest).
- Archive of old versions **0.1.0–0.2.6** (19 APKs, ~1.4 GB):
  [archive](https://github.com/blackvieow-arch/mawine-ae/releases/tag/archive).
- **Linux Desktop PoC** (x86_64, GUI, own binderd/QEMU):
  [linux-mawine-ae](https://github.com/blackvieow-arch/mawine-ae/releases/tag/linux-mawine-ae),
  details in [linux/README.md](linux/README.md).

## Building

Requires JDK 21 and Android SDK 36 (no NDK needed — native binaries live in `jniLibs`).

```bash
JAVA_HOME=/path/to/jdk21 ./gradlew :app:assembleStandardDebug
# app/build/outputs/apk/standard/debug/app-standard-debug.apk
```

CI: `.github/workflows/build.yml` builds a debug APK on every push.

## Differences from AEmulator

- **Android 1.5–2.2**: old split sensors HAL (`control`/`data`), `libui.so` patch (touch on old
  `EventHub`), `cacheflush()` → `mprotect` for `libpixelflinger`, `debuggerd` startup.
- `consumerir` is disabled on Android 5.0/6.0 — otherwise Samsung system_server crashes on
  “FEATURE_CONSUMER_IR present, but no IR HAL loaded”.
- Samsung 5.x: unpacking of `*.odex.xz` and links in `data/dalvik-cache/arm`.
- `Exynos.HWCService` stand-in for 5.0.
- Guest `nfc` service — Samsung Settings no longer crashes on a null adapter.
- Samsung 6.0: AT demultiplexer stubs (DDEXE/Rmc) and audio service stubs.
- Automatic Simple Keyboard install after the first boot (on Samsung 5.0 — set as default and
  the crashing SamsungIME disabled).
- RAM-based LMK, screen wake-up, detailed logs and import diagnostics.
- Firmware catalog, forum, proxy fallback, 8 sensors with manual values, 16 KB libraries.
- Own name and look.

Details: [FORK.md](FORK.md), [CHANGELOG.md](CHANGELOG.md), `docs/`.


## How to add your result

1. Import the firmware and boot it to the home screen / setup wizard.
2. Note: device, exact build (e.g. `I9500XXUHOD4`), Android version, skin, image settings (GPU/RAM/legacy), what works and what crashes.
3. Send the result:
   - **Forum**: [mawine-ae.duckdns.org/forum](https://mawine-ae.duckdns.org/forum) — create a topic (paste logs as text or a link);
   - **GitHub Issues**: [github.com/blackvieow-arch/mawine-ae/issues](https://github.com/blackvieow-arch/mawine-ae/issues) — attach `run/aemu.log` and the guest log as files;
   - **Telegram**: [@mawineae](https://t.me/mawineae).

## License and credits

The project is distributed under **GPL-3.0**, same as AEmulator. Sources must remain available
when the APK is distributed.

- [AEmulator](https://github.com/uxazu/AEmulator) — engine and native components (GPL-3.0).
- [SENSES](https://github.com/Istratii-tech/SENSES) — the base of AEmulator.
- [Simple Keyboard](https://github.com/rkkr/simple-keyboard) — guest keyboard (GPL-3.0),
  shipped as an APK in `app/src/main/assets/engines/common/SimpleKeyboard.apk`.

See [NOTICE](NOTICE).
