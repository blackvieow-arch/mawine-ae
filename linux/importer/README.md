# mawine-import — JVM-порт импортёра прошивок

Командная обёртка для Linux-десктопа вокруг **того же** кода импорта, что в Android-приложении:
`Importer`, `Analyzer`, `Formats`, `BootImage`, `Ext4Reader`, `ErofsImage`, `SparseSource`, `TransferList`,
`StorageList`, `RecoveryImage`, `PropArea`, `InitPlan`, `TreeFixer.sanitize()/fixup()`. Android-специфичные
классы (`Context`, `Os`, `StatFs`, `AssetManager`, `SQLiteDatabase`, …) заменены маленькими шимами в `src/`.

## Использование

```bash
bin/mawine-import --images-dir /path/to/images firmware.zip
# PROGRESS 42   Extracting: ...
# LOG ...
# IMAGE_ID=abc123
# IMAGE_DIR=/path/to/images/abc123
```

После импорта `image.json` сохраняется с настройками рабочего стола (`gpu=false, hwui=false, audio=false`),
затем выполняется `TreeFixer.sanitize()` (внутри `Importer.import`) и `TreeFixer.fixup()` (подготовка дерева
к первому запуску). Флаг `--no-fixup` отключает второй шаг.

## Сборка

```bash
./build.sh /prefix   # -> /prefix/bin/mawine-import, /prefix/importer/{mawine-import.jar,lib/,assets/}
```

Нужны JDK 17+, Python 3, Kotlin 2.2 (`kotlin-compiler-embeddable` и зависимости в кэше Gradle) и jar-зависимости
проекта (`commons-compress`, `commons-io`, `commons-lang3`, `junrar`, `brotli`, `xz`, `slf4j`, `org.json`).

## Что поддерживается

Всё, что умеет Android-импортёр: ZIP (CWM/TWRP, factory, вложенные архивы), TAR/TAR.MD5 (Samsung Odin/TouchWiz),
`system.img` ext2/3/4/sparse/EROFS/F2FS, `super.img`, `system.new.dat(.br)` + `transfer.list`, PAC (Spreadtrum),
SIN (Sony), TWRP-бэкапы `.win`, готовые rootfs tar.gz/xz/bz2, 7z, RAR4 (RAR5 — только ошибка с просьбой
перепаковать). Ограничение PoC — Linux-раннер пока проверен на 32-битных ARM-образах.

## Отличие от Android-версии

- Ассеты `engines.idx`/`blobs` собираются из `app/src/main/assets/engines/{common,gb,kk}` (только 32-битные
  движки; 64-битные `n64-*` не входят — они весят ~470 МБ и десктопному arm32 QEMU не нужны).
- `WebView64`, `AudioOut`, `PropService`, `InputService` — заглушки: импорт их не вызывает.
- SQLite-заглушка использует CLI `sqlite3` (нужна только для `TreeFixer.noScreenSleep()`, при импорте не вызывается).
