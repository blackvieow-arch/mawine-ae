#!/usr/bin/env python3
"""watcherX — следит за новыми заявками каталога mawine-ae и пишет уведомления в Telegram/лог.

Читает ту же SQLite-базу, что и server.py (только SELECT), поэтому ничего не ломает и почти не ест RAM.
Отслеживает:
  * новые прошивки со статусом pending (ждут модерации);
  * новые темы и ответы на форуме.

Переменные окружения:
  DATA_DIR       каталог с catalog.db (по умолчанию ../data от скрипта)
  DB_PATH        путь к catalog.db (перекрывает DATA_DIR)
  STATE_FILE     файл состояния (по умолчанию DATA_DIR/watcherx_state.json)
  LOG_FILE       файл лога (по умолчанию DATA_DIR/watcherx.log)
  POLL_SECONDS   период опроса, сек (по умолчанию 20)
  ADMIN_TOKEN    токен для ссылки на модерацию (необязательно)
  ADMIN_URL      базовый URL (по умолчанию https://mawine-ae.duckdns.org)
  TG_BOT_TOKEN   токен Telegram-бота от @BotFather (если пусто — только лог)
  TG_CHAT_ID     chat_id получателя/канала; можно несколько через запятую
  TG_THREAD_ID   id темы в супергруппе (необязательно)
  QUIET_FIRST    "1" — при первом запуске не присылать уже существующие pending/темы (по умолчанию 1)
"""
import json
import os
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(HERE, "data"))
DB_PATH = os.environ.get("DB_PATH", os.path.join(DATA_DIR, "catalog.db"))
STATE_FILE = os.environ.get("STATE_FILE", os.path.join(DATA_DIR, "watcherx_state.json"))
LOG_FILE = os.environ.get("LOG_FILE", os.path.join(DATA_DIR, "watcherx.log"))
POLL_SECONDS = int(os.environ.get("POLL_SECONDS", "20"))
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
ADMIN_URL = os.environ.get("ADMIN_URL", "https://mawine-ae.duckdns.org").rstrip("/")
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
TG_CHAT_IDS = [x.strip() for x in os.environ.get("TG_CHAT_ID", "").split(",") if x.strip()]
TG_THREAD_ID = os.environ.get("TG_THREAD_ID", "").strip()
QUIET_FIRST = os.environ.get("QUIET_FIRST", "1") != "0"


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    print(line, flush=True)


def db():
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def save_state(st):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


def fmt_size(n):
    n = float(n or 0)
    for u in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or u == "ГБ":
            return (f"{int(n)} {u}" if u == "Б" else f"{n:.1f} {u}")
        n /= 1024.0
    return f"{n:.1f} ГБ"


def send_telegram(text):
    if not TG_BOT_TOKEN or not TG_CHAT_IDS:
        log("TG не настроен, сообщение только в лог: " + text.replace("\n", " | "))
        return True
    ok = True
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    for chat in TG_CHAT_IDS:
        payload = {
            "chat_id": chat,
            "text": text,
            "disable_web_page_preview": True,
        }
        if TG_THREAD_ID:
            try:
                payload["message_thread_id"] = int(TG_THREAD_ID)
            except ValueError:
                pass
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                body = r.read().decode("utf-8", "replace")
                if '"ok":true' not in body.replace(" ", ""):
                    log(f"TG ответ: {body[:200]}")
                    ok = False
        except Exception as e:
            log(f"TG ошибка для {chat}: {e}")
            ok = False
    return ok


def admin_link():
    if ADMIN_TOKEN:
        return f"{ADMIN_URL}/admin?token={urllib.parse.quote(ADMIN_TOKEN)}"
    return f"{ADMIN_URL}/admin"


def initial_state(con):
    st = {
        "pending_seen": [],
        "last_topic_id": 0,
        "last_post_id": 0,
    }
    try:
        st["last_topic_id"] = con.execute("SELECT COALESCE(MAX(id),0) FROM topics").fetchone()[0]
        st["last_post_id"] = con.execute("SELECT COALESCE(MAX(id),0) FROM posts").fetchone()[0]
        if QUIET_FIRST:
            st["pending_seen"] = [r["id"] for r in con.execute("SELECT id FROM roms WHERE status='pending'")]
        else:
            st["pending_seen"] = []
    except sqlite3.Error:
        pass
    return st


def poll(con, st, first=False):
    changed = False
    # 1) новые pending-прошивки
    try:
        rows = con.execute(
            "SELECT * FROM roms WHERE status='pending' ORDER BY created_at").fetchall()
    except sqlite3.Error:
        rows = []
    seen = set(st.get("pending_seen", []))
    added = []
    for r in rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        changed = True
        if first and QUIET_FIRST:
            continue
        meta = []
        if r["device"]:
            meta.append(r["device"])
        if r["android_version"]:
            meta.append("Android " + r["android_version"])
        if r["rom_version"]:
            meta.append(r["rom_version"])
        meta.append(fmt_size(r["size"]))
        if r["submitted_by"]:
            meta.append("залил: " + r["submitted_by"])
        text = (f"📦 Новая заявка на прошивку\n{r['name']}\n" + " · ".join(meta) +
                (f"\n{r['notes']}" if r["notes"] else "") +
                f"\n\n✅ Модерация: {admin_link()}")
        added.append((r["id"], text))
    # порядок уведомлений — по createdAt
    for _id, text in added:
        send_telegram(text)
    if changed:
        st["pending_seen"] = sorted(seen)

    # 2) новые темы форума
    try:
        trows = con.execute(
            "SELECT t.id, t.title, t.body, t.created_at, u.username FROM topics t JOIN users u ON u.id=t.user_id "
            "WHERE t.id > ? ORDER BY t.id", (st.get("last_topic_id", 0),)).fetchall()
    except sqlite3.Error:
        trows = []
    for t in trows:
        st["last_topic_id"] = max(st.get("last_topic_id", 0), t["id"])
        changed = True
        if first and QUIET_FIRST:
            continue
        body = (t["body"] or "").replace("\n", " ")[:200]
        text = (f"💬 Новая тема на форуме\n{t['title']}\nавтор: {t['username']}\n{body}\n\n"
                f"🔗 {ADMIN_URL}/forum/t/{t['id']}")
        send_telegram(text)

    # 3) новые ответы в темах
    try:
        prows = con.execute(
            "SELECT p.id, p.topic_id, p.body, p.created_at, u.username, t.title "
            "FROM posts p JOIN users u ON u.id=p.user_id JOIN topics t ON t.id=p.topic_id "
            "WHERE p.id > ? ORDER BY p.id", (st.get("last_post_id", 0),)).fetchall()
    except sqlite3.Error:
        prows = []
    for p in prows:
        st["last_post_id"] = max(st.get("last_post_id", 0), p["id"])
        changed = True
        if first and QUIET_FIRST:
            continue
        body = (p["body"] or "").replace("\n", " ")[:200]
        text = (f"💬 Ответ в теме «{p['title']}»\nот {p['username']}: {body}\n\n"
                f"🔗 {ADMIN_URL}/forum/t/{p['topic_id']}")
        send_telegram(text)
    return changed


def main():
    if not os.path.isfile(DB_PATH):
        log(f"watcherX: база не найдена: {DB_PATH}")
        return 2
    st = load_state()
    con = db()
    try:
        first = st is None
        if first:
            st = initial_state(con)
            save_state(st)
            log(f"watcherX запущен, первый запуск: pending={len(st.get('pending_seen', []))}, "
                f"last_topic={st.get('last_topic_id')}, last_post={st.get('last_post_id')}, "
                f"tg={'on' if TG_BOT_TOKEN and TG_CHAT_IDS else 'off'}")
        else:
            log(f"watcherX запущен: pending={len(st.get('pending_seen', []))}, "
                f"last_topic={st.get('last_topic_id')}, last_post={st.get('last_post_id')}, "
                f"tg={'on' if TG_BOT_TOKEN and TG_CHAT_IDS else 'off'}")
        while True:
            try:
                changed = poll(con, st, first=False)
                if changed:
                    save_state(st)
            except sqlite3.OperationalError as e:
                # база может быть временно занята/пересоздана
                log(f"watcherX: ошибка БД: {e}")
            except Exception as e:
                log(f"watcherX: ошибка: {e}")
            time.sleep(max(5, POLL_SECONDS))
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
