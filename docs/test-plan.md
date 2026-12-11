# План тестов RetroDroid

## Nexus 4 (4.4.4, AOSP, API 19)
- Импортирован: `occam-ktu84p-factory-...tgz.tar`.
- Ожидание: после загрузки экран горит, рабочий стол AOSP.
- Что смотреть: нет ли чёрного экрана после «Загрузка …»; статус-бар и часы обновляются.
- Лог: `Журнал → Хост` и `Гость (logcat)`; при чёрном экране — проверить, идёт ли время/анимация.
- Фикс 0.1.7: после boot отправляются MENU+HOME (пробуждение).

## Samsung GT-I9100 (2.3.3, TouchWiz, API 10)
- Настройки образа: legacy-движок ON, RAM 1024, GPU ON, JIT OFF.
- Ожидание: TouchWiz-лончер, меню приложений.
- Известно: лончер падал на GL-ошибке (KK-движок); на legacy — нестабильность binder
  (`Package manager has died`), вибро отключено в настройках гостя.
- Что смотреть: работает ли лончер ≥1 мин; не появляется ли «Sorry!».

## Samsung GT-I9500 (5.0.1, TouchWiz, API 21)
- Ожидание: проходит `Waiting for service Exynos.HWCService` (починено), но далее
  system_server падает на `WindowManagerService == null`.
- Что смотреть: дошло ли до загрузочного экрана; в host-логе — есть ли `aemu-standin`.

## Xiaomi Redmi 1S (MIUI V8, 4.4.2)
- Не тестировалось. При 137 смотреть: хостовый LMK, гостевой LMK, system_server, OOM.

## Сбор логов без файлов
- `⋮ → Журнал → Хост` — события движка.
- `⋮ → Журнал → Гость (logcat) → экспорт` — полный лог гостя (в 0.1.5+).
- По adb (debug): `adb exec-out run-as dev.retrodroid cat files/images/<id>/root/dev/log/main`.
