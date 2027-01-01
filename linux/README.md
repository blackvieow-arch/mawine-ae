# mawine-ae Desktop (Linux PoC)

Desktop-порт mawine-ae: запуск образов Android-прошивок на Linux x86_64 с собственным
QEMU 8.2.4, собственным binder-демоном (`mawine-binderd`) и графическим интерфейсом на PyQt6.

**Статус:** PoC работает — Samsung Galaxy S5 mini (SM-G800F, Android 6.0.1, TouchWiz)
загружается на Linux до экрана блокировки за ~45 секунд, `sys.boot_completed=1`,
работает ввод мышью (тап и свайп — разблокировка до рабочего стола), кнопки устройства, снимается скриншот.
**Android 1.6 Donut (SDK)** импортируется новым импортёром и загружается на Linux до рабочего стола
(обои, поиск Google, Dialer/Contacts/Browser) за ~25–30 секунд — с фиксами старого HAL датчиков,
`libui` touch и `cacheflush` → `mprotect`. 64-битный N64-раннер (`qemu-aarch64` + `libaemu64_37.so` +
`libbinderd64_37.so`) доводит Android 17 GSI arm64 до `sys.boot_completed=1`.

![Android 1.6 на Linux](https://raw.githubusercontent.com/blackvieow-arch/mawine-ae/main/docs/assets/linux-a16.png)
![S5 mini на Linux](https://raw.githubusercontent.com/blackvieow-arch/mawine-ae/main/docs/assets/linux-s5mini.png)

## Что входит

- `gui.py` — GUI: список образов, **импорт прошивок** (ZIP/TAR/TAR.MD5/system.img/… — как в Android-версии),
  **настройки** с выбором папки для распаковки и хранения образов, запуск/остановка, живой экран, тач мышью,
  кнопки Назад/Домой/Недавние/Питание/громкость, скриншоты, журнал. Папку готового образа можно перетащить в окно.
- `catalog_client.py` — клиент каталога прошивок (stdlib): список с `https://mawine-ae.duckdns.org/api/roms`,
  скачивание с progress/sha256, фолбэк через прокси из настроек (список SOCKS5/HTTP через запятую,
  параллельное скачивание кусками через несколько прокси). В GUI — кнопка **«Каталог прошивок…»**
  (поиск, карточки, «Скачать» → автоимпорт) и поля адреса/прокси в «Настройках…».
- `runner.py` — запуск образа: property-сервер, logd-приёмник, vold/lmkd-заглушки,
  RIL-заглушка (`aemu-ril`), запуск сервисов, `dhd.owners`, сервер ввода.
- `mawine-desktop` — лаунчер (автоматически заходит в `unshare -Urpfm --propagation unchanged --mount-proc`).
- `binderd/` — исходник своего binder-демона под протокол `sb00` (QEMU `guest_binder`).
- `importer/` — JVM-порт импортёра из Android-приложения (`Importer`, `Analyzer`, `TreeFixer.fixup`):
  исходники шимов/CLI (`src/`), `build.sh`, готовый `importer/` в релизе; обёртка `bin/mawine-import`.
- `gueststubs/RilStub.java` — гостевая RIL-заглушка (класс `app.aemu.stub.RilStub`).
- Бинарники в релизе `linux-mawine-ae`: `bin/qemu-arm` (наш QEMU 8.2.4 x86_64 static PIE),
  `bin/mawine-binderd`, `bin/mawine-run`, `aemu-stubs.jar`.

## CLI

Импорт прошивки без GUI:

```bash
./bin/mawine-import --images-dir /путь/к/образам firmware.zip
# -> IMAGE_ID=xxxxxx, IMAGE_DIR=/путь/к/образам/xxxxxx
```

Запуск образа без GUI из `runner.py` (обязательно внутри `unshare` из-за PID namespace):

```bash
unshare -Urpfm --propagation unchanged --mount-proc \
  python3 runner.py 5k3e6c --timeout 150 --shot shot.png
# или по пути к папке образа / с явным --images-dir:
unshare -Urpfm --propagation unchanged --mount-proc \
  python3 runner.py /путь/к/образам/xxxxxx --timeout 150 --shot shot.png
```

`--shot PNG` ждёт `sys.boot_completed`/`dev.bootcomplete`/`boot.sfbootcomplete=1`, сохраняет кадр из `fb0`
(RGB565 → PNG, только стандартная библиотека) и мягко останавливает ВМ. Без `--shot` раннер просто
работает `--timeout` секунд (для отладки).

## Требования

- Linux x86_64 (проверено на Fedora, KDE Wayland);
- Python 3.10+ и PyQt6 (`python3 -m pip install PyQt6` или системный пакет);
- Java 17+ (JRE достаточно) — для встроенного импортёра прошивок из `importer/`;
- утилита `unshare` (util-linux) — нужна для PID namespace (см. ниже);
- образы Android (`images/<id>/`: `image.json` + `root/`). Их можно импортировать из прошивки прямо в GUI
  или указать уже готовую папку. В релиз образы не входят (весят гигабайты).

## Запуск из релиза

1. Скачать `mawine-linux-poc-x86_64.tar.gz` из
   [Releases → linux-mawine-ae](https://github.com/blackvieow-arch/mawine-ae/releases/tag/linux-mawine-ae).
2. Распаковать. Нажать в GUI **«Импорт прошивки…»** и выбрать архив/образ (ZIP, TAR, TAR.MD5, `system.img`,
   `system.new.dat`, PAC, SIN, 7z, RAR и т.д. — тот же набор, что в Android-версии). Либо положить готовый
   образ в `images/<id>/`, нажать «Добавить образ…» или перетащить папку в окно.
   В «Настройки…» можно выбрать другую папку, куда будут распаковываться прошивки и откуда берутся образы
   (сохраняется в `settings.json` рядом с GUI; переменная `MAWINE_IMAGES_DIR` перекрывает её).
3. Запустить:

```bash
./mawine-desktop
```

Лаунчер сам выполняет `unshare -Urpfm --propagation unchanged --mount-proc`: без отдельного PID namespace
bionic в Android 4.4–6 хранит tid владельца мьютекса в 16 битах и зависает, когда
PID процессов на хосте превышают 65535.

## Важно для существующего образа S5 mini

Если образ готовился старой версией стенда, положите новый `aemu-stubs.jar` в
`images/<id>/root/system/framework/aemu-stubs.jar` — в нём есть `RilStub`, без него
телефония не подключится к `/dev/socket/rild`. Образ S5 mini из нашего теста уже
содержит этот jar.

## Что проверено

- **Android 1.6 Donut (SDK)**: импорт `android16-sdk.zip` новым импортёром (в логе `libc: cacheflush()
  marks generated code executable`, `libui: touchscreen class enabled`, `framebuffer 480x800`),
  загрузка до рабочего стола за ~25–30 с (`dev.bootcomplete=1`), скриншот выше.
- Samsung SM-G800F (S5 mini), Android 6.0.1 TouchWiz: локскрин, `sys.boot_completed=1`
  за ~43–47 с, SystemUI/Launcher, RIL-заглушка (`telephony connected`).
- **Каталог прошивок в GUI**: список с `https://mawine-ae.duckdns.org`, поиск, скачивание (проверено:
  Android 1.6 SDK 62 МБ через два SOCKS5-прокси параллельно ~9.6 с на ПК) и автоимпорт.
- Импорт прошивок на Linux: ZIP Samsung SM-G800F 6.0.1 (2.0 ГБ дерева, 2498 файлов, 60 `.odex` сохранены,
  метаданные совпали с эталонным образом), Biftor SlimKat 4.4.4, путь с пробелами/кириллицей; после импорта
  выставляются настройки рабочего стола (`gpu=false, hwui=false, audio=false`) и выполняется `TreeFixer.fixup()`.
- GUI-импорт в отдельном потоке с прогрессом, выбор папки в «Настройках…».
- GUI end-to-end: запуск из GUI, получение кадра, определение загрузки, остановка.
- Тач-ввод: свайп по локскрину разблокирует S5 mini до рабочего стола (TouchWiz Launcher).

## Ограничения PoC

- Импорт 64-битных прошивок и Android 7+ перенесён из Android-кода, но на Linux-раннере проверены
  только 32-битные образы (сам QEMU x86_64 в PoC — arm32).
- Первая загрузка свежеимпортированной прошивки может быть долгой (dexopt/dalvik-cache), как и на телефоне.
- Звук на десктопе пока не выводится, камера/датчики — заглушки.
- Образы с 64-битными гостевыми процессами и Android 7+ на десктопе ещё не проверялись.
- `mawine-run` (обёртка `dhdrun.c`) ставит seccomp-фильтр: `chown/fchown/lchown/fchownat`
  возвращают `EPERM`, чтобы `installd` корректно работал внутри user namespace.

## Сборка из исходников

```bash
gcc -O2 -o bin/mawine-binderd binderd/binderd.c
gcc -O2 -o bin/mawine-run native/hostjni/dhdrun.c   # из корня репозитория
```

`bin/qemu-arm` — собственный статический QEMU 8.2.4 x86_64; в репозитории лежат
патчи/механизмы гостевого binder/фреймбуфера/ввода в `linux/` и `native/`.
`aemu-stubs.jar` собирается из `native/gueststubs` скриптом `build.sh`.

Импортёр (JVM) пересобирается из `linux/importer` (нужны JDK 17+, Kotlin 2.2 в кэше Gradle и зависимости
проекта в `~/.gradle/caches`):

```bash
cd linux/importer && ./build.sh /путь/куда/установить   # создаёт bin/mawine-import + importer/
```

Он компилирует оригинальные `app/src/main/java/app/aemu/importer/*.kt` и нужные классы `app.aemu.core`
вместе с тонкими JVM-шимами `android.*` (см. `linux/importer/src/`) и кладёт ассеты `engines/{kk,gb,common}`
в `importer/assets` (≈2 МБ). `mawine-import` печатает `PROGRESS …`, `LOG …`, `IMAGE_ID=…`, `IMAGE_DIR=…`.

## Лицензия

GPL-3.0-or-later, как и основной проект mawine-ae (см. `LICENSE` в корне репозитория).
