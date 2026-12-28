# mawine-ae Desktop (Linux PoC)

Desktop-порт mawine-ae: запуск образов Android-прошивок на Linux x86_64 с собственным
QEMU 8.2.4, собственным binder-демоном (`mawine-binderd`) и графическим интерфейсом на PyQt6.

**Статус:** PoC работает — Samsung Galaxy S5 mini (SM-G800F, Android 6.0.1, TouchWiz)
загружается на Linux до экрана блокировки за ~45 секунд, `sys.boot_completed=1`,
работает ввод мышью (тап и свайп — разблокировка до рабочего стола), кнопки устройства, снимается скриншот.

![S5 mini на Linux](https://raw.githubusercontent.com/blackvieow-arch/mawine-ae/main/docs/assets/linux-s5mini.png)

## Что входит

- `gui.py` — GUI: список образов (папку можно добавить кнопкой или перетащить в окно), запуск/остановка, живой экран, тач мышью, кнопки
  Назад/Домой/Недавние/Питание/громкость, скриншоты, журнал.
- `runner.py` — запуск образа: property-сервер, logd-приёмник, vold/lmkd-заглушки,
  RIL-заглушка (`aemu-ril`), запуск сервисов, `dhd.owners`, сервер ввода.
- `mawine-desktop` — лаунчер (автоматически заходит в `unshare -Urpfm --propagation unchanged --mount-proc`).
- `binderd/` — исходник своего binder-демона под протокол `sb00` (QEMU `guest_binder`).
- `gueststubs/RilStub.java` — гостевая RIL-заглушка (класс `app.aemu.stub.RilStub`).
- Бинарники в релизе `linux-mawine-ae`: `bin/qemu-arm` (наш QEMU 8.2.4 x86_64 static PIE),
  `bin/mawine-binderd`, `bin/mawine-run`, `aemu-stubs.jar`.

## CLI (headless)

Можно запускать образ без GUI из `runner.py` (обязательно внутри `unshare` из-за PID namespace):

```bash
unshare -Urpfm --propagation unchanged --mount-proc \
  python3 runner.py 5k3e6c --timeout 150 --shot shot.png
```

`--shot PNG` ждёт `sys.boot_completed`/`dev.bootcomplete`/`boot.sfbootcomplete=1`, сохраняет кадр из `fb0`
(RGB565 → PNG, только стандартная библиотека) и мягко останавливает ВМ. Без `--shot` раннер просто
работает `--timeout` секунд (для отладки).

## Требования

- Linux x86_64 (проверено на Fedora, KDE Wayland);
- Python 3.10+ и PyQt6 (`python3 -m pip install PyQt6` или системный пакет);
- утилита `unshare` (util-linux) — нужна для PID namespace (см. ниже);
- подготовленный образ Android в `images/<id>/` (`image.json` + `root/`).
  В релиз образы не входят (весят гигабайты).

## Запуск из релиза

1. Скачать `mawine-linux-poc-linux-mawine-ae.tar.gz` из
   [Releases → linux-mawine-ae](https://github.com/blackvieow-arch/mawine-ae/releases/tag/linux-mawine-ae).
2. Распаковать, положить подготовленный образ в `images/<id>/` (или нажать в GUI
   «Добавить образ…» и указать папку с `image.json`).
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

- Samsung SM-G800F (S5 mini), Android 6.0.1 TouchWiz: локскрин, `sys.boot_completed=1`
  за ~43–47 с, SystemUI/Launcher, RIL-заглушка (`telephony connected`).
- GUI end-to-end: запуск из GUI, получение кадра, определение загрузки, остановка.
- Тач-ввод: свайп по локскрину разблокирует S5 mini до рабочего стола (TouchWiz Launcher).

## Ограничения PoC

- Импорт прошивок (zip/tar/raw) в desktop-версии пока не перенесён из Android-приложения:
  GUI умеет подключать уже подготовленный каталог образа.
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

## Лицензия

GPL-3.0-or-later, как и основной проект mawine-ae (см. `LICENSE` в корне репозитория).
