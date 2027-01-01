# mawine-ae ROM catalog + forum server

Лёгкий сервер каталога прошивок для слабого VPS: **один файл `server.py`, только стандартная библиотека Python 3**, SQLite + файлы на диске. Без pip, без nginx (можно поставить сверху), без Node/Go.

## Что умеет

- `GET /` — веб-каталог и форма загрузки прошивки (drag & drop файла, прогресс со скоростью/остатком, поиск).
- `GET /forum`, `/forum/t/<id>` — форум: регистрация/вход (PBKDF2, сессии в HttpOnly-cookie), темы и ответы, удаление темы автором или админом; модерация тем в `/admin`.
- `GET /api/roms` — JSON одобренных прошивок (для приложения):
  ```json
  {"roms":[{"id":"…","name":"…","device":"…","android_version":"5.0.1","rom_version":"…",
            "submitted_by":"…","notes":"…","filename":"fw.zip","file_size_bytes":123,
            "sha256":"…","download_url":"http://host/files/…","created_at":0,"downloads":0}]}
  ```
- `POST /api/roms?name=…&device=…&android_version=…&rom_version=…&submitted_by=…&notes=…&filename=…` — тело запроса = сырой файл прошивки (потоково пишется на диск, без буфера в памяти). Новые загрузки получают статус `pending` и появляются в каталоге только после одобрения (`admin_token=…` в query или заголовок `X-Admin-Token: …` — сразу `approved`).
- `GET /files/<id>` — скачивание (поддерживает `Range` для докачки/многопоточных загрузчиков, `Content-Disposition: attachment`).
- `GET /admin?token=TOKEN` — страница модерации: одобрить / скрыть / удалить (удаляет и файл).
- `GET /health` — `{"ok":true}`.

## Быстрый запуск на VPS

Нужен только `python3` (Ubuntu/Debian: `sudo apt install python3`).

```sh
sudo useradd -r -m -d /opt/mawine-catalog mawine
sudo -u mawine mkdir -p /opt/mawine-catalog/data
sudo cp server.py /opt/mawine-catalog/
sudo tee /etc/systemd/system/mawine-catalog.service >/dev/null <<'EOF'
[Unit]
Description=mawine-ae ROM catalog
After=network.target

[Service]
User=mawine
WorkingDirectory=/opt/mawine-catalog
ExecStart=/usr/bin/python3 /opt/mawine-catalog/server.py
Environment=PORT=8080
Environment=DATA_DIR=/opt/mawine-catalog/data
Environment=ADMIN_TOKEN=СЮДА_ДЛИННЫЙ_СЛУЧАЙНЫЙ_ТОКЕН
Environment=MAX_UPLOAD_MB=2048
Environment=MAX_TOTAL_GB=15
Environment=BASE_URL=http://ВАШ_IP_ИЛИ_ДОМЕН:8080
Restart=always
RestartSec=2
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now mawine-catalog
sudo ufw allow 8080/tcp   # если firewall включён
```

Сгенерировать токен:

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Проверка:

```sh
curl http://IP:8080/health
curl http://IP:8080/api/roms
curl -X POST --data-binary @fw.zip \
  'http://IP:8080/api/roms?name=Test&device=Phone&android_version=4.4.4&filename=fw.zip&submitted_by=me'
```

Открыть каталог: `http://IP:8080/`; модерация: `http://IP:8080/admin?token=ТОКЕН`.

## Переменные окружения

| Переменная | По умолчанию | Значение |
|---|---|---|
| `PORT` | `80` | основной порт |
| `EXTRA_PORTS` | `8080` | дополнительные порты через запятую (тот же сервер и БД) |
| `DATA_DIR` | `./data` | каталог для `catalog.db` и `files/` |
| `ADMIN_TOKEN` | — | обязательно задайте; без него модерация недоступна, все загрузки `pending` |
| `MAX_UPLOAD_MB` | `2048` | максимум размера одного файла |
| `MAX_TOTAL_GB` | `20` | не принимать загрузку, если свободно на диске меньше этого порога + размер файла |
| `BASE_URL` | из `Host` | публичный адрес для `download_url` (например `https://catalog.example.com`) |

## Ограничения слабого VPS

- одновременно пишутся максимум **2 загрузки** (остальные получают `429`);
- запись идёт кусками по 256 КБ, память почти не тратится;
- при обрыве/ошибке временный `.part` удаляется;
- перед приёмом проверяется `Content-Length`, размер и свободное место;
- новые файлы не видны в `GET /api/roms`, пока их не одобрят в `/admin`.

## HTTPS / домен

Если есть домен, проще всего поставить Caddy или nginx перед `127.0.0.1:8080` и включить HTTPS; тогда в `BASE_URL` указать `https://домен`, а порт 8080 наружу не открывать. Для теста по IP можно оставить HTTP.

## Что не делает

- Не проверяет вирусы/права на прошивки — это делает модератор в `/admin`.
- Не хранит версии/отзывы/скриншоты — только метаданные карточки и файл.
- Не отдаёт `pending`-файлы в `/files/`.


## watcherX — уведомления о новых заявках

`watcherx.py` — отдельный лёгкий демон (stdlib, только чтение SQLite): следит за новыми
`pending`-прошивками, новыми темами и ответами форума и шлёт уведомления в Telegram
(или просто пишет в `data/watcherx.log`, если Telegram не настроен).

Установка рядом с сервером: положить `watcherx.py` в `/opt/mawine-catalog/`, скопировать
`watcherx.service` в `/etc/systemd/system/`, создать `/etc/default/watcherx` с переменными
`ADMIN_TOKEN`, `TG_BOT_TOKEN` (токен бота от @BotFather), `TG_CHAT_ID` (chat_id от @userinfobot,
можно несколько через запятую), при необходимости `TG_THREAD_ID`. Затем
`chmod 600 /etc/default/watcherx`, `chown mawine:mawine /opt/mawine-catalog/watcherx.py`,
`systemctl daemon-reload && systemctl enable --now watcherx`.

Состояние (какие заявки/темы уже отправлены) хранится в `data/watcherx_state.json`;
при первом запуске существующие заявки не спамятся (`QUIET_FIRST=1`). Лог — `data/watcherx.log`.
