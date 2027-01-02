# Проверенные прошивки

Статусы:

- ✅ работает — доходит до рабочего стола/мастера настройки;
- 🟡 частично — грузится, но есть известные проблемы;
- ❌ не грузится — известный блокер;
- ❔ не проверяли.

«Работает» здесь значит «система дошла до рабочего стола», а не «все функции живы»:
звук, камера, датчики и мобильная сеть проверяются отдельно.

## Наши тесты

| Устройство | Android | Оболочка | Движок | Настройки | Статус | Что известно |
|---|---|---|---|---|---|---|
| Google Nexus 4 (occam, KTU84P) | 4.4.4 | AOSP | KK | GPU off, RAM авто | ✅ | рабочий стол и приложения; звук/камера не проверялись |
| Android 1.6 Donut SDK (Generic sdk, r03) | 1.6 | AOSP | GB/KK (API 4) | GPU off, звук off | ✅ | локскрин и рабочий стол за ~12 с, тач работает (патч `libui.so`, одиночное касание), старый HAL датчиков; проверено на Redmi (Android 17) |
| Samsung GT-I9500 (I9500XXUHOD4) | 5.0.1 | TouchWiz | KK | GPU off, RAM 2048, звук off | ✅ | локскрин, рабочий стол, дровер, Settings, клавиатура. Нужны: `consumerir` off, заглушка `nfc`, Simple Keyboard вместо SamsungIME, «Звук» off (иначе AudioFlinger вешает загрузку) |
| Xiaomi Redmi 1S (HM2014011) | 4.4.2 | MIUI V8 | KK | GPU off, RAM 1024 | ✅ | прошивка полностью работает (проверено до рабочего стола); образ удалён для места, прошивка протестирована |
| Samsung GT-I9100 (I9100XEKE1) | 2.3.3 | TouchWiz | legacy (2.x) | GPU on, RAM 1024 | 🟡 | грузится до TouchWiz, но binder нестабилен: часть приложений падает или показывает белый экран (legacy GL), звука нет; Settings открывается через меню |
| Google Nexus 5X (bullhead, MTC20F) | 6.0.1 | AOSP | N64 | GPU off, звук on | ✅ | загружается с первого раза до рабочего стола; **звук работает** (32-битный HAL fmt64 для mediaserver); с GPU on чёрный экран, с GPU off картинка есть, но менее плавно; камера не работает (в будущем возможно фикс) |
| Samsung SM-G800F (G800FXXU1CQA1) | 6.0.1 | TouchWiz | KK + QEMU 8.2.4 / Linux PoC | GPU off, hwui off | ✅ | Linux Desktop PoC: полный импорт прошивки (SM-G800F zip импортирован на Linux, метаданные совпали), загрузка до локскрина и `sys.boot_completed=1` за ~45 с, свайп мышью открывает рабочий стол TouchWiz (свой binderd, RIL-заглушка); в APK 0.2.31 — после прогрева dexopt-кэша |
| vivo S3 (PD1110) | 2.3.5 | — | KK | GPU off | ✅ | загружается до рабочего стола; экран 32bpp/BGRA (двойная страница fb0), импорт ZIP и запуск в GUI/на Redmi |
| Samsung GT-I9190 (I9190XXSCQA4) | 4.4.2 | TouchWiz | KK | GPU off, hwui off, audio on | ✅ | загружается до рабочего стола (в т.ч. с 16-КБ ELF-фиксом), фирменный ZIP |
| HTC One M7 (`HTC_One_M7_4.4.2_Sense5.5_rootfs.tar`) | 4.4.2 | HTC Sense 5.5 | KK + QEMU 8.2.4 / Linux PoC | GPU off, hwui off, звук off | ✅ | Linux Desktop PoC: импортирован из rootfs.tar новым импортёром и **запустился с первой попытки**, загрузка до рабочего стола **~83 с**; Sense-лончер с часами/погодой (скрин `htc_one_launcher.png`), 2153 МБ дерево |
| Samsung SM-G900F (G900FXXS1CQD1) | 6.0.1 | TouchWiz | KK (32-бит) | GPU on | ❌ | импорт уже с `boot.img`; system_server стартует, но `mediaserver` падает в binder 6.0, `AudioService` висит в `muteMicrophone`. Нужен N64-движок (64-битная прошивка) или новый binderd |

## Ориентир по апстриму AEmulator

Официальный список AEmulator 0.0.0.3 (это **не наши** тесты, но полезный ориентир):

| Устройство | Android | Оболочка | Статус у апстрима |
|---|---|---|---|
| HTC Desire HD | 2.3.3 | HTC Sense | ✅ works |
| HTC One M7 | 4.4.2 | Sense 5.5 | ✅ works |
| Galaxy Nexus (takju) | 4.3 | AOSP | ✅ works, звук |
| Nexus 4 (occam) | 4.4.4 | AOSP | ✅ works, звук |
| Galaxy S II (I9100) | 2.3.3 | TouchWiz | ✅ works (диалог Bluetooth) |
| Galaxy S III (I9300) | 4.3 | TouchWiz | 🟡 partly — нет звука |
| Redmi 1S (HM2014011) | 4.4.2 | MIUI 8 | 🟡 partly — нет звука |

## Что ещё можно попробовать

- 64-битные 5.0–7 (N64-движок): Nexus 5X — ✅ проверен (6.0.1); Galaxy S6/S7, HTC One M9, Sony Z5, LG G4 — не тестировались.
- GSI/AOSP 8–17 — движок поддерживает API до 37, но у нас нет проверок.
- HTC/Sony/LG 6.0 обычно капризнее Samsung: свои службы, HAL и форматы прошивок (KDZ/FTF/RUU).

## Как добавить свой результат

1. Импортируй прошивку и загрузи её до рабочего стола/мастера.
2. Запиши: устройство, точный билд (например, `I9500XXUHOD4`), Android, оболочку,
   настройки образа (GPU/RAM/legacy), что работает и что падает.
3. Пришли результат и, если что-то не так, лог `run/aemu.log` и журнал гостя:
   - **форум** — https://mawine-ae.duckdns.org/forum (создай тему; логи можно вставить текстом или ссылкой);
   - **GitHub Issues** — https://github.com/blackvieow-arch/mawine-ae/issues (можно прикрепить файлы логов);
   - **Telegram** — https://t.me/mawineae.
