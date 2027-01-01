#!/usr/bin/env python3
"""mawine-ae ROM catalog + forum — single-file server for a tiny VPS (Python 3 stdlib only).

Endpoints:
  GET  /                    catalog + upload web UI (drag & drop)
  GET  /api/roms            JSON catalog of approved ROMs
  POST /api/roms?name=..&device=..&android_version=..&rom_version=..&submitted_by=..&notes=..&filename=..
                            request body = raw firmware file (streamed to disk)
  GET  /files/<id>          download (supports Range)
  GET  /forum               forum: topics list, login/register, new topic
  GET  /forum/t/<id>        topic page + replies
  POST /forum/login | /forum/register | /forum/logout | /forum/new | /forum/reply | /forum/delete_topic
  GET  /admin?token=TOKEN   moderation UI (pending / approved / all)
  POST /admin/action        token, id, action=approve|pending|delete
  GET  /health              {"ok":true}

Environment:
  PORT (80)                 main listen port
  EXTRA_PORTS ("8080")      comma-separated additional listen ports (same app/DB)
  DATA_DIR (./data)         SQLite database and uploaded files
  ADMIN_TOKEN               required to open /admin and auto-approve uploads
  MAX_UPLOAD_MB (2048)      maximum size of one firmware
  MAX_TOTAL_GB (50)         refuse uploads when less free space than this + file size
  BASE_URL (http://host)    public URL used in download_url fields (empty = from Host header)
"""
import hashlib
import hmac
import html
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import sqlite3
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "80"))
EXTRA_PORTS = [int(x) for x in os.environ.get("EXTRA_PORTS", "8080").split(",") if x.strip().isdigit()]
DATA_DIR = os.path.abspath(os.environ.get("DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")))
FILES_DIR = os.path.join(DATA_DIR, "files")
DB_PATH = os.path.join(DATA_DIR, "catalog.db")
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
MAX_UPLOAD = int(float(os.environ.get("MAX_UPLOAD_MB", "2048")) * 1024 * 1024)
MAX_TOTAL = int(float(os.environ.get("MAX_TOTAL_GB", "50")) * 1024 * 1024 * 1024)
BASE_URL = os.environ.get("BASE_URL", "").rstrip("/")
HTTPS_PORT = int(os.environ.get("HTTPS_PORT", "443"))
TLS_CERT = os.environ.get("TLS_CERT", "")
TLS_KEY = os.environ.get("TLS_KEY", "")
ACME_DIR = os.path.abspath(os.environ.get("ACME_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "acme")))
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
GOOGLE_REDIRECT_URI = os.environ.get("GOOGLE_REDIRECT_URI", "https://mawine-ae.duckdns.org/auth/google/callback").strip()
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
def google_enabled():
    return bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)
CHUNK = 256 * 1024
UPLOAD_SLOTS = threading.BoundedSemaphore(2)  # a weak VPS should not write 10 files at once

os.makedirs(FILES_DIR, exist_ok=True)


# ----------------------------------------------------------------------------- database

def db():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("""CREATE TABLE IF NOT EXISTS roms (
        id TEXT PRIMARY KEY,
        filename TEXT NOT NULL,
        stored_name TEXT NOT NULL,
        size INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        name TEXT NOT NULL,
        device TEXT NOT NULL,
        android_version TEXT NOT NULL DEFAULT '',
        rom_version TEXT NOT NULL DEFAULT '',
        submitted_by TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        created_at INTEGER NOT NULL,
        downloads INTEGER NOT NULL DEFAULT 0
    )""")
    con.execute("""CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        salt TEXT NOT NULL,
        pass_hash TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        is_admin INTEGER NOT NULL DEFAULT 0
    )""")
    con.execute("""CREATE TABLE IF NOT EXISTS sessions (
        token TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        created_at INTEGER NOT NULL
    )""")
    con.execute("""CREATE TABLE IF NOT EXISTS topics (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        body TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    )""")
    con.execute("""CREATE TABLE IF NOT EXISTS posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        topic_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        body TEXT NOT NULL,
        created_at INTEGER NOT NULL
    )""")
    for col in ("google_sub TEXT", "email TEXT"):
        try:
            con.execute("ALTER TABLE users ADD COLUMN " + col)
        except sqlite3.OperationalError:
            pass
    con.commit()
    return con


def sanitize_filename(name):
    name = os.path.basename((name or "firmware.zip").replace("\\", "/"))
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip() or "firmware.zip"
    return name[:180]


def text_arg(q, key, default="", limit=2000):
    v = (q.get(key, [default])[0] or default).strip()
    return v[:limit]


def file_path(stored_name):
    return os.path.join(FILES_DIR, stored_name)


def public_base(handler):
    if BASE_URL:
        return BASE_URL
    host = handler.headers.get("Host") or f"127.0.0.1:{PORT}"
    return "http://" + host


def row_json(r, handler):
    return {
        "id": r["id"],
        "name": r["name"],
        "device": r["device"],
        "android_version": r["android_version"],
        "rom_version": r["rom_version"],
        "submitted_by": r["submitted_by"],
        "notes": r["notes"],
        "filename": r["filename"],
        "file_size_bytes": r["size"],
        "sha256": r["sha256"],
        "download_url": public_base(handler) + "/files/" + r["id"],
        "created_at": r["created_at"],
        "downloads": r["downloads"],
    }


def esc(s):
    return html.escape(str(s if s is not None else ""), quote=True)


def fmt_size(n):
    n = float(n or 0)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            return (f"{int(n)} {unit}" if unit == "Б" else f"{n:.1f} {unit}")
        n /= 1024.0


def fmt_time(ts):
    try:
        return time.strftime("%d.%m.%Y %H:%M", time.localtime(int(ts)))
    except Exception:
        return ""


def hash_password(password, salt=None):
    if salt is None:
        salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 120000).hex()
    return salt, h


def verify_password(password, salt, expected):
    _, h = hash_password(password, salt)
    return hmac.compare_digest(h, expected)


# ----------------------------------------------------------------------------- HTML: shared CSS

BASE_CSS = r"""
:root{color-scheme:dark}*{box-sizing:border-box}body{margin:0;background:#0e1117;color:#e6edf3;font:15px/1.5 system-ui,Segoe UI,Roboto,sans-serif}
a{color:#58a6ff;text-decoration:none}a:hover{text-decoration:underline}
header{padding:18px 18px 4px;max-width:1050px;margin:auto}
.nav{display:flex;align-items:center;gap:18px;flex-wrap:wrap}
.brand{font-size:24px;font-weight:800;color:#e6edf3;letter-spacing:-.3px}
.nav a.lnk{color:#c9d1d9;font-weight:600;font-size:15px;padding:4px 2px}
.nav a.lnk:hover{color:#58a6ff;text-decoration:none}
.nav .sp{flex:1}
main{max-width:1050px;margin:auto;padding:12px 18px 50px}
h1{margin:6px 0 4px;font-size:26px}
h2{font-size:20px;margin:18px 0 8px}
.muted{color:#8b949e}.small{font-size:13px}
input,textarea,select,button{font:inherit;color:inherit;background:#161b22;border:1px solid #30363d;border-radius:8px;padding:9px 11px}
input[type=text],input[type=password],input[type=url],select{width:100%}
textarea{width:100%;min-height:90px;resize:vertical}
button{cursor:pointer;background:#238636;border-color:#2ea043;font-weight:600}
button.sec{background:#21262d;border-color:#30363d;font-weight:500}
button.danger{background:#5c1f1f;border-color:#8b2c2c}
button:disabled{opacity:.5;cursor:default}
button:hover:not(:disabled){filter:brightness(1.12)}
.bar{display:flex;gap:10px;flex-wrap:wrap;margin:14px 0 8px;align-items:center}
.card{background:#161b22;border:1px solid #30363d;border-radius:12px;padding:14px 16px;margin:10px 0}
.card h3{margin:0 0 6px;font-size:17px}
.meta{color:#8b949e;font-size:13px;display:flex;gap:12px;flex-wrap:wrap}
.meta b{color:#c9d1d9;font-weight:500}
.notes{white-space:pre-wrap;margin-top:6px;color:#c9d1d9}
.dl{display:inline-block;margin-top:9px;padding:8px 13px;background:#1f6feb;color:#fff;border-radius:8px;font-weight:600}
.dl:hover{text-decoration:none;filter:brightness(1.1)}
fieldset{border:1px solid #30363d;border-radius:14px;padding:16px;margin:18px 0;background:#11151c}
legend{padding:0 6px;font-weight:700}
label{display:block;font-size:13px;color:#8b949e;margin-bottom:4px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
@media(max-width:650px){.grid{grid-template-columns:1fr}}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.progress{height:8px;background:#21262d;border-radius:5px;overflow:hidden;margin-top:10px;display:none}
.progress>i{display:block;height:100%;width:0;background:#2ea043;transition:width .15s}
.drop{border:2px dashed #30363d;border-radius:12px;padding:16px;text-align:center;cursor:pointer;margin-bottom:10px;transition:.15s;background:#0d1117}
.drop.over{border-color:#2ea043;background:#12261b}
.drop b{color:#e6edf3}.drop .fname{color:#7ee787;font-weight:700;margin-top:6px;word-break:break-all}
.hint{font-size:12px;color:#8b949e;margin-top:6px}
.flash{padding:10px 14px;border-radius:10px;margin:10px 0;font-weight:600}
.flash.ok{background:#12331f;border:1px solid #2ea043;color:#7ee787}
.flash.err{background:#3b1414;border:1px solid #b62324;color:#ffa198}
.post{border-left:3px solid #30363d;padding:2px 0 2px 14px;margin:14px 0}
.post .who{font-weight:700;color:#e6edf3}.post .when{color:#8b949e;font-size:12px;margin-left:8px}
.post .txt{white-space:pre-wrap;margin-top:6px;color:#d6dde5}
.topicrow{display:block;background:#161b22;border:1px solid #30363d;border-radius:12px;padding:12px 14px;margin:8px 0;color:inherit}
.topicrow:hover{border-color:#58a6ff;text-decoration:none}
.topicrow .t{font-weight:700;font-size:16px;color:#e6edf3}
.inline{display:inline}
.pager a{color:#8b949e}
"""


def google_btn_html():
    if not google_enabled():
        return ""
    return ('<div class="card" style="text-align:center">'
            '<a class="dl" style="background:#fff;color:#1f1f1f;display:block" href="/auth/google">Войти через Google</a>'
            '</div>')


def nav_html(user):
    if user:
        right = f'<span class="muted small">@{esc(user["username"])}</span> <form class="inline" method="post" action="/forum/logout"><button class="sec" style="padding:4px 10px">Выйти</button></form>'
    else:
        right = '<a class="lnk" href="/forum/login">Войти</a> <a class="lnk" href="/forum/register">Регистрация</a>'
    return f'''<header><div class="nav">
<span class="brand">mawine-ae</span>
<a class="lnk" href="/">Каталог прошивок</a>
<a class="lnk" href="/forum">Форум</a>
<span class="sp"></span>
{right}
</div></header>'''


# ----------------------------------------------------------------------------- catalog page

INDEX_HTML = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>mawine-ae — каталог прошивок</title>
<style>__CSS__</style></head><body>
__NAV__
<main>
  <h1>Каталог прошивок</h1>
  <p class="muted">Ссылки на прошивки Android. Загруженные файлы проходят проверку перед публикацией.</p>

  <div class="bar">
    <input id="q" type="text" placeholder="Поиск: название, устройство, Android…" autocomplete="off" style="flex:1;min-width:220px">
  </div>
  <div id="list"><p class="muted">Загрузка каталога…</p></div>

  __LOGIN_GATE__
  <fieldset id="uploadBox"__UPLOAD_STYLE__>
    <legend>Залить прошивку</legend>
    <p class="hint" style="margin:0 0 8px">Загружаете как <b>__UPLOADER__</b></p>
    <form id="upf">
      <div class="drop" id="drop">
        <div><b>Перетащи файл сюда</b> или нажми, чтобы выбрать</div>
        <div class="hint">ZIP / TAR.MD5 / IMG / 7Z / RAR — до 2 ГБ</div>
        <div class="fname" id="fname"></div>
      </div>
      <input type="file" id="file" name="file" style="display:none">
      <div class="grid">
        <div><label>Название прошивки *</label><input name="name" id="f_name" type="text" required maxlength="120" placeholder="Samsung GT-I9500 · TouchWiz"></div>
        <div><label>Устройство *</label><input name="device" id="f_device" type="text" required maxlength="120" placeholder="Samsung GT-I9500"></div>
        <div><label>Версия Android</label><input name="android_version" type="text" maxlength="60" placeholder="5.0.1"></div>
        <div><label>Версия/сборка ROM</label><input name="rom_version" type="text" maxlength="60" placeholder="XXUHOA7"></div>
        <div><label>&nbsp;</label><div class="muted small" id="fsize">Файл не выбран</div></div>
      </div>
      <div style="margin-top:10px"><label>Заметки</label><textarea name="notes" maxlength="1000" placeholder="Что внутри, как проверялась, ссылка на источник…"></textarea></div>
      <div class="row" style="margin-top:12px">
        <button id="upbtn" type="submit">Загрузить</button>
        <span id="upstate" class="muted"></span>
      </div>
      <div id="prog" class="progress"><i></i></div>
    </form>
    <p class="hint">Файл попадёт в каталог после одобрения администратором. Не заливайте чужие платные/проприетарные прошивки без прав.</p>
  </fieldset>
</main>
<script>
const listEl = document.getElementById('list'), qEl = document.getElementById('q');
let ROMS = [];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmtSize = n => { n=Number(n)||0; const u=['Б','КБ','МБ','ГБ']; let i=0; while(n>=1024&&i<3){n/=1024;i++} return n.toFixed(i?1:0)+' '+u[i]; };
function render(){
  const q = qEl.value.trim().toLowerCase();
  const rows = ROMS.filter(r => !q || [r.name,r.device,r.android_version,r.rom_version,r.notes,r.submitted_by].join(' ').toLowerCase().includes(q));
  if (!rows.length) { listEl.innerHTML = '<p class="muted">Прошивок пока нет.</p>'; return; }
  listEl.innerHTML = rows.map(r => `<div class="card"><h3>${esc(r.name)}</h3>
    <div class="meta"><span><b>${esc(r.device)}</b></span>${r.android_version?`<span>Android <b>${esc(r.android_version)}</b></span>`:''}${r.rom_version?`<span>Сборка <b>${esc(r.rom_version)}</b></span>`:''}<span>${fmtSize(r.file_size_bytes)}</span>${r.submitted_by?`<span>залил: <b>${esc(r.submitted_by)}</b></span>`:''}${r.downloads?`<span>↓ ${r.downloads}</span>`:''}</div>
    ${r.notes?`<div class="notes">${esc(r.notes)}</div>`:''}
    <a class="dl" href="${esc(r.download_url)}">Скачать .zip / прошивку</a></div>`).join('');
}
async function load(){
  try {
    const r = await fetch('/api/roms', {cache:'no-store'});
    if (!r.ok) throw new Error('HTTP '+r.status);
    ROMS = (await r.json()).roms || [];
    render();
  } catch(e){ listEl.innerHTML = '<p class="muted">Не удалось загрузить каталог: '+esc(e.message)+'</p>'; }
}
qEl.addEventListener('input', render);

const fileInput = document.getElementById('file'), drop = document.getElementById('drop'), fname = document.getElementById('fname'), fsize = document.getElementById('fsize');
const f_name = document.getElementById('f_name'), f_device = document.getElementById('f_device');
function setFile(f){
  if (!f) { fname.textContent=''; fsize.textContent='Файл не выбран'; fileInput.value=''; return; }
  fname.textContent = f.name; fsize.textContent = fmtSize(f.size);
  if (!f_name.value.trim()) f_name.value = f.name.replace(/\.(zip|tar\.md5|tar\.gz|tar|img|7z|rar)$/i,'');
}
drop.addEventListener('click', () => fileInput.click());
fileInput.addEventListener('change', () => setFile(fileInput.files[0]));
['dragenter','dragover'].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add('over'); }));
['dragleave','drop'].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove('over'); }));
drop.addEventListener('drop', e => {
  if (e.dataTransfer.files && e.dataTransfer.files[0]) {
    const dt = new DataTransfer(); dt.items.add(e.dataTransfer.files[0]); fileInput.files = dt.files; setFile(e.dataTransfer.files[0]);
  }
});

document.getElementById('upf').addEventListener('submit', ev => {
  ev.preventDefault();
  const f = ev.target, file = fileInput.files[0];
  const st = document.getElementById('upstate');
  if (!file) { st.textContent = 'Сначала выберите файл прошивки'; return; }
  const p = new URLSearchParams();
  for (const k of ['name','device','android_version','rom_version','notes']) p.set(k, f[k].value.trim());
  p.set('filename', file.name);
  const btn = document.getElementById('upbtn'), pr = document.getElementById('prog'), bar = pr.querySelector('i');
  const xhr = new XMLHttpRequest();
  xhr.open('POST', '/api/roms?' + p.toString());
  xhr.setRequestHeader('Content-Type', 'application/octet-stream');
  btn.disabled = true; st.textContent = 'Загрузка…'; pr.style.display = 'block'; bar.style.width = '0%';
  const t0 = Date.now();
  xhr.upload.onprogress = e => {
    if (e.lengthComputable) {
      const pc = Math.min(100, Math.round(e.loaded*100/e.total)); bar.style.width = pc + '%';
      const sec = Math.max(0.1, (Date.now()-t0)/1000), sp = e.loaded/sec;
      const eta = sp > 0 ? Math.max(0, Math.round((e.total-e.loaded)/sp)) : 0;
      st.textContent = pc + '%  ' + fmtSize(e.loaded) + ' / ' + fmtSize(e.total) + '  ·  ' + fmtSize(sp) + '/с  ·  осталось ' + eta + ' с';
    }
  };
  xhr.onload = () => {
    btn.disabled = false;
    let d = {}; try { d = JSON.parse(xhr.responseText); } catch(_) {}
    if (xhr.status === 201) {
      st.textContent = d.status === 'approved' ? 'Опубликовано!' : 'Загружено! Ждёт проверки администратором.';
      f.reset(); setFile(null); bar.style.width = '100%'; load();
    } else { pr.style.display = 'none'; st.textContent = 'Ошибка: ' + (d.error || ('HTTP ' + xhr.status)); }
  };
  xhr.onerror = () => { btn.disabled = false; pr.style.display = 'none'; st.textContent = 'Ошибка сети'; };
  xhr.send(file);
});
load();
</script></body></html>
"""


def catalog_page(user):
    if user:
        gate = ""
        style = ""
        uploader = esc(user["username"])
    else:
        gate = ('<div class="card"><b>Загрузка прошивок доступна только зарегистрированным пользователям.</b>'
                '<div style="margin-top:10px"><a class="dl" href="/forum/login">Войти</a> '
                '<a class="dl" style="background:#21262d" href="/forum/register">Регистрация</a></div></div>')
        style = ' style="display:none"'
        uploader = ""
    return (INDEX_HTML.replace("__CSS__", BASE_CSS).replace("__NAV__", nav_html(user))
            .replace("__LOGIN_GATE__", gate).replace("__UPLOAD_STYLE__", style)
            .replace("__UPLOADER__", uploader))


# ----------------------------------------------------------------------------- admin page

ADMIN_HTML = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>mawine-ae — модерация</title><style>__CSS__</style></head><body>
__NAV__
<main>
<h1>Модерация каталога</h1>
<p><a href="/admin?token=__TOKEN__">← обновить</a> · <a href="/forum?token=__TOKEN__">форум</a></p>
__ROWS__
</main></body></html>"""


# ----------------------------------------------------------------------------- forum pages

FORUM_HTML = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>mawine-ae — форум</title><style>__CSS__</style></head><body>
__NAV__
<main>
<h1>Форум</h1>
<p class="muted">Обсуждаем прошивки, эмулятор и старый Android.</p>
__FLASH__
__NEWTOPIC__
__TOPICS__
</main></body></html>"""

LOGIN_HTML = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>mawine-ae — вход</title><style>__CSS__</style></head><body>
__NAV__
<main style="max-width:460px">
<h1>Вход</h1>
__FLASH__
<form method="post" action="/forum/login" class="card">
  <label>Имя пользователя</label><input type="text" name="username" required maxlength="32" autocomplete="username">
  <label style="margin-top:10px">Пароль</label><input type="password" name="password" required maxlength="128" autocomplete="current-password">
  <div style="margin-top:14px"><button type="submit">Войти</button> <a href="/forum/register" style="margin-left:10px">Регистрация</a></div>
</form>
__GOOGLE_BTN__
</main></body></html>"""

REGISTER_HTML = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>mawine-ae — регистрация</title><style>__CSS__</style></head><body>
__NAV__
<main style="max-width:460px">
<h1>Регистрация</h1>
__FLASH__
<form method="post" action="/forum/register" class="card">
  <label>Имя пользователя (3–20 символов: буквы, цифры, _ -)</label><input type="text" name="username" required maxlength="20" autocomplete="username">
  <label style="margin-top:10px">Пароль (минимум 6 символов)</label><input type="password" name="password" required maxlength="128" autocomplete="new-password">
  <label style="margin-top:10px">Пароль ещё раз</label><input type="password" name="password2" required maxlength="128" autocomplete="new-password">
  <input type="text" name="website" value="" style="display:none" tabindex="-1" autocomplete="off">
  <div style="margin-top:14px"><button type="submit">Создать аккаунт</button> <a href="/forum/login" style="margin-left:10px">Вход</a></div>
</form>
__GOOGLE_BTN__
</main></body></html>"""

TOPIC_HTML = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__ — mawine-ae форум</title><style>__CSS__</style></head><body>
__NAV__
<main>
<p><a href="/forum">← все темы</a></p>
<h1>__TITLE__</h1>
__FLASH__
__POSTS__
__REPLY__
</main></body></html>"""


def get_cookie_user(handler):
    raw = handler.headers.get("Cookie")
    if not raw:
        return None
    c = SimpleCookie()
    try:
        c.load(raw)
    except Exception:
        return None
    m = c.get("sid")
    if not m:
        return None
    token = m.value
    con = db()
    try:
        r = con.execute("""SELECT u.id, u.username, u.is_admin FROM sessions s JOIN users u ON u.id=s.user_id
                           WHERE s.token=? AND s.created_at > ?""", (token, int(time.time()) - 30 * 86400)).fetchone()
        return dict(r) if r else None
    finally:
        con.close()


def flash_html(handler):
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(handler.path).query)
    msg = q.get("msg", [""])[0]
    err = q.get("err", [""])[0]
    out = ""
    if msg:
        out += f'<div class="flash ok">{esc(msg)}</div>'
    if err:
        out += f'<div class="flash err">{esc(err)}</div>'
    return out


def render_forum(handler, user):
    token = urllib.parse.parse_qs(urllib.parse.urlsplit(handler.path).query).get("token", [""])[0]
    if ADMIN_TOKEN and token == ADMIN_TOKEN:
        user = {"id": 0, "username": "admin", "is_admin": 1, "admin_token": token}
    con = db()
    try:
        rows = con.execute("""SELECT t.id, t.title, t.created_at, t.updated_at, u.username,
                              (SELECT COUNT(*) FROM posts p WHERE p.topic_id=t.id) AS replies
                              FROM topics t JOIN users u ON u.id=t.user_id ORDER BY t.updated_at DESC LIMIT 200""").fetchall()
    finally:
        con.close()
    if user:
        newtopic = f'''<fieldset><legend>Новая тема</legend>
<form method="post" action="/forum/new">
  <label>Заголовок</label><input type="text" name="title" required maxlength="140" placeholder="О чём поговорим?">
  <label style="margin-top:8px">Сообщение</label><textarea name="body" required maxlength="8000"></textarea>
  <div style="margin-top:10px"><button type="submit">Создать тему</button></div>
</form></fieldset>'''
    else:
        newtopic = '<p class="muted">Чтобы создать тему, <a href="/forum/login">войдите</a> или <a href="/forum/register">зарегистрируйтесь</a>.</p>'
    if rows:
        items = []
        for r in rows:
            items.append(f'''<a class="topicrow" href="/forum/t/{r['id']}">
<div class="t">{esc(r['title'])}</div>
<div class="meta"><span>автор: <b>{esc(r['username'])}</b></span><span>ответов: {r['replies']}</span><span>{fmt_time(r['updated_at'])}</span></div>
</a>''')
        topics = "\n".join(items)
    else:
        topics = '<p class="muted">Тем пока нет — создайте первую!</p>'
    return FORUM_HTML.replace("__CSS__", BASE_CSS).replace("__NAV__", nav_html(user)) \
        .replace("__FLASH__", flash_html(handler)).replace("__NEWTOPIC__", newtopic).replace("__TOPICS__", topics)


def render_topic(handler, user, tid):
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(handler.path).query)
    token = q.get("token", [""])[0]
    is_admin = bool(ADMIN_TOKEN and token == ADMIN_TOKEN)
    if is_admin:
        user = {"id": 0, "username": "admin", "is_admin": 1, "admin_token": token}
    con = db()
    try:
        t = con.execute("SELECT t.*, u.username FROM topics t JOIN users u ON u.id=t.user_id WHERE t.id=?", (tid,)).fetchone()
        if not t:
            return None
        posts = con.execute("SELECT p.*, u.username FROM posts p JOIN users u ON u.id=p.user_id WHERE p.topic_id=? ORDER BY p.id", (tid,)).fetchall()
    finally:
        con.close()
    parts = [f'''<div class="post"><span class="who">{esc(t['username'])}</span><span class="when">{fmt_time(t['created_at'])}</span>
<div class="txt">{esc(t['body'])}</div></div>''']
    for p in posts:
        parts.append(f'''<div class="post"><span class="who">{esc(p['username'])}</span><span class="when">{fmt_time(p['created_at'])}</span>
<div class="txt">{esc(p['body'])}</div></div>''')
    posts_html = "\n".join(parts)
    if user:
        reply = f'''<fieldset><legend>Ответить</legend>
<form method="post" action="/forum/reply">
  <input type="hidden" name="topic_id" value="{tid}">
  <textarea name="body" required maxlength="8000" placeholder="Ваш ответ…"></textarea>
  <div style="margin-top:10px"><button type="submit">Отправить</button></div>
</form></fieldset>'''
    else:
        reply = '<p class="muted"><a href="/forum/login">Войдите</a>, чтобы ответить.</p>'
    if is_admin or (user and user.get("username") == t["username"]):
        del_form = f'''<form method="post" action="/forum/delete_topic" onsubmit="return confirm('Удалить тему?')" style="margin-top:10px">
<input type="hidden" name="topic_id" value="{tid}"><input type="hidden" name="token" value="{esc(token)}">
<button class="danger">Удалить тему</button></form>'''
    else:
        del_form = ""
    return TOPIC_HTML.replace("__CSS__", BASE_CSS).replace("__NAV__", nav_html(user)) \
        .replace("__TITLE__", esc(t["title"])).replace("__FLASH__", flash_html(handler)).replace("__POSTS__", posts_html) \
        .replace("__REPLY__", reply + del_form)


PRIVACY_HTML = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>mawine-ae — политика конфиденциальности</title><style>__CSS__</style></head><body>
__NAV__
<main style="max-width:820px">
<h1>Политика конфиденциальности</h1>
<p class="muted">Сервис mawine-ae (каталог прошивок и форум) — некоммерческий проект сообщества.</p>
<h2>Какие данные мы храним</h2>
<ul>
<li><b>Аккаунт:</b> имя пользователя, при входе через Google — email, имя и идентификатор Google-аккаунта (sub). Пароль при обычной регистрации хранится только в виде хэша (PBKDF2).</li>
<li><b>Сессия:</b> случайный токен в cookie <code>sid</code> (HttpOnly, SameSite=Lax, 30 дней).</li>
<li><b>Ваш контент:</b> темы и ответы на форуме, загруженные прошивки и их описание (название, устройство, версия, ник автора, заметки).</li>
<li><b>Технические логи:</b> IP-адрес и время запросов в журнале веб-сервера — для диагностики и защиты от злоупотреблений.</li>
</ul>
<h2>Как используются данные</h2>
<ul>
<li>только для работы каталога, форума, входа и уведомлений администратору о новых заявках;</li>
<li>мы не продаём и не передаём данные третьим лицам, кроме случаев, предусмотренных законом;</li>
<li>вход через Google использует OAuth (мы не получаем ваш пароль Google).</li>
</ul>
<h2>Удаление</h2>
<p>Чтобы удалить аккаунт, темы или загруженные файлы — напишите администратору в Telegram <a href="https://t.me/mawineae">@mawineae</a>.</p>
<h2>Контакты</h2>
<p>Telegram: <a href="https://t.me/mawineae">@mawineae</a> · GitHub: <a href="https://github.com/blackvieow-arch/mawine-ae">blackvieow-arch/mawine-ae</a></p>
<p class="muted">Дата последнего обновления: 02.01.2027.</p>
</main></body></html>"""


# ----------------------------------------------------------------------------- HTTP handler

class DualServer(ThreadingHTTPServer):
    """Один сокет на IPv4+IPv6 (:: с IPV6_V6ONLY=0): IPv4-клиенты приходят как v4-mapped."""
    address_family = socket.AF_INET6

    def server_bind(self):
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except OSError:
            pass
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    server_version = "MawineCatalog/2.0"
    protocol_version = "HTTP/1.1"

    def setup(self):
        try:
            self.request.settimeout(30)
        except Exception:
            pass
        super().setup()

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def send_json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def send_html(self, code, html_text, cookie=None):
        data = html_text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def send_error_json(self, code, msg):
        self.send_json(code, {"error": msg})

    def redirect(self, path, cookie=None):
        self.send_response(302)
        self.send_header("Location", path)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def read_form(self, limit=128 * 1024):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > limit:
            return None
        raw = self.rfile.read(length).decode("utf-8", "replace")
        return urllib.parse.parse_qs(raw)

    # ------------------------------------------------------------------ GET

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path.rstrip("/") or "/"
        user = get_cookie_user(self)
        if path == "/":
            return self.send_html(200, catalog_page(user))
        if path == "/health":
            return self.send_json(200, {"ok": True})
        if path in ("/privacy", "/privacy/"):
            return self.send_html(200, PRIVACY_HTML.replace("__CSS__", BASE_CSS).replace("__NAV__", nav_html(user)))
        if path.startswith("/.well-known/acme-challenge/"):
            tok = path[len("/.well-known/acme-challenge/"):]
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", tok):
                return self.send_error_json(404, "not found")
            fp = os.path.join(ACME_DIR, ".well-known", "acme-challenge", tok)
            if not os.path.isfile(fp):
                fp = os.path.join(ACME_DIR, tok)
            if not os.path.isfile(fp):
                return self.send_error_json(404, "not found")
            try:
                data = open(fp, "rb").read()
            except OSError:
                return self.send_error_json(404, "not found")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/roms":
            con = db()
            try:
                rows = con.execute("SELECT * FROM roms WHERE status='approved' ORDER BY created_at DESC").fetchall()
                return self.send_json(200, {"roms": [row_json(r, self) for r in rows]})
            finally:
                con.close()
        if path.startswith("/files/"):
            rid = path[len("/files/"):]
            if not re.fullmatch(r"[0-9a-f-]{36}", rid):
                return self.send_error_json(404, "not found")
            return self.serve_file(rid)
        if path == "/admin":
            token = q.get("token", [""])[0]
            if not ADMIN_TOKEN or token != ADMIN_TOKEN:
                return self.send_error_json(403, "bad token")
            return self.send_html(200, self.admin_page(token))
        if path == "/forum":
            return self.send_html(200, render_forum(self, user))
        if path.startswith("/forum/t/"):
            m = re.fullmatch(r"/forum/t/(\d+)", path)
            if not m:
                return self.send_html(404, "<h1>404</h1>")
            page = render_topic(self, user, int(m.group(1)))
            if page is None:
                return self.send_html(404, "<h1>Тема не найдена</h1>")
            return self.send_html(200, page)
        if path == "/auth/google":
            return self.google_login_start()
        if path == "/auth/google/callback":
            return self.google_login_callback(q)
        if path == "/forum/login":
            if user:
                return self.redirect("/forum")
            return self.send_html(200, LOGIN_HTML.replace("__CSS__", BASE_CSS).replace("__NAV__", nav_html(user)).replace("__FLASH__", flash_html(self)).replace("__GOOGLE_BTN__", google_btn_html()))
        if path == "/forum/register":
            if user:
                return self.redirect("/forum")
            return self.send_html(200, REGISTER_HTML.replace("__CSS__", BASE_CSS).replace("__NAV__", nav_html(user)).replace("__FLASH__", flash_html(self)).replace("__GOOGLE_BTN__", google_btn_html()))
        return self.send_error_json(404, "not found")

    def admin_page(self, token):
        con = db()
        try:
            rows = con.execute("SELECT * FROM roms ORDER BY created_at DESC").fetchall()
            topics = con.execute("""SELECT t.id, t.title, t.created_at, u.username,
                                    (SELECT COUNT(*) FROM posts p WHERE p.topic_id=t.id) AS replies
                                    FROM topics t JOIN users u ON u.id=t.user_id ORDER BY t.updated_at DESC LIMIT 100""").fetchall()
            users = con.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        finally:
            con.close()
        out = []
        if not rows:
            out.append("<p>Прошивок нет.</p>")
        else:
            out.append(f'<h2>Прошивки: {len(rows)}</h2>')
            for r in rows:
                rj = row_json(r, self)
                st = r["status"]
                btns = []
                if st != "approved":
                    btns.append('<form method="post" action="/admin/action"><input type="hidden" name="token" value="%s"><input type="hidden" name="id" value="%s"><input type="hidden" name="action" value="approve"><button class="ok">Одобрить</button></form>' % (esc(token), esc(r["id"])))
                if st != "pending":
                    btns.append('<form method="post" action="/admin/action"><input type="hidden" name="token" value="%s"><input type="hidden" name="id" value="%s"><input type="hidden" name="action" value="pending"><button class="sec">Скрыть</button></form>' % (esc(token), esc(r["id"])))
                btns.append('<form method="post" action="/admin/action" onsubmit="return confirm(\'Удалить файл?\')"><input type="hidden" name="token" value="%s"><input type="hidden" name="id" value="%s"><input type="hidden" name="action" value="delete"><button class="danger">Удалить</button></form>' % (esc(token), esc(r["id"])))
                out.append('<div class="card"><b>%s</b> <span class="meta">[%s] · %s · %s · %s · %s</span><div class="meta">%s · %s · sha256 %s</div>%s<div style="margin-top:8px">%s <a href="%s">файл</a></div></div>' % (
                    esc(r["name"]), esc(st), esc(r["device"]),
                    esc(r["android_version"] or "—"), esc(r["rom_version"] or "—"),
                    esc(r["submitted_by"] or "—"), esc(r["filename"]),
                    esc(fmt_size(r["size"])), esc(r["sha256"]),
                    ('<div class="notes">%s</div>' % esc(r["notes"])) if r["notes"] else "",
                    "".join(btns), esc(rj["download_url"])))
        out.append(f'<h2>Форум: пользователей {users}, тем {len(topics)}</h2>')
        if not topics:
            out.append("<p>Тем нет.</p>")
        for t in topics:
            out.append('<div class="card row" style="justify-content:space-between"><span><a href="/forum/t/%d"><b>%s</b></a> <span class="meta">%s · ответов %d · %s</span></span><form method="post" action="/forum/delete_topic" onsubmit="return confirm(\'Удалить тему?\')"><input type="hidden" name="token" value="%s"><input type="hidden" name="topic_id" value="%d"><button class="danger">Удалить</button></form></div>' % (
                t["id"], esc(t["title"]), esc(t["username"]), t["replies"], fmt_time(t["created_at"]), esc(token), t["id"]))
        return ADMIN_HTML.replace("__CSS__", BASE_CSS).replace("__NAV__", nav_html(None)).replace("__TOKEN__", esc(token)).replace("__ROWS__", "\n".join(out))

    # ------------------------------------------------------------------ POST

    def do_POST(self):
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path.rstrip("/") or "/"
        if path == "/api/roms":
            return self.upload(q)
        if path == "/admin/action":
            return self.admin_action()
        if path == "/forum/login":
            return self.forum_login()
        if path == "/forum/register":
            return self.forum_register()
        if path == "/forum/logout":
            return self.forum_logout()
        if path == "/forum/new":
            return self.forum_new_topic()
        if path == "/forum/reply":
            return self.forum_reply()
        if path == "/forum/delete_topic":
            return self.forum_delete_topic()
        return self.send_error_json(404, "not found")

    def google_login_start(self):
        if not google_enabled():
            return self.redirect("/forum/login?err=" + urllib.parse.quote("Вход через Google не настроен"))
        state = secrets.token_urlsafe(24)
        params = urllib.parse.urlencode({
            "client_id": GOOGLE_CLIENT_ID,
            "redirect_uri": GOOGLE_REDIRECT_URI,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "prompt": "select_account",
        })
        url = GOOGLE_AUTH_URL + "?" + params
        secure = "; Secure" if GOOGLE_REDIRECT_URI.startswith("https://") else ""
        self.redirect(url, cookie=f"gstate={state}; Path=/; HttpOnly; SameSite=Lax; Max-Age=600{secure}")

    def google_login_callback(self, q):
        if not google_enabled():
            return self.redirect("/forum/login?err=" + urllib.parse.quote("Вход через Google не настроен"))
        if q.get("error"):
            return self.redirect("/forum/login?err=" + urllib.parse.quote("Google: " + q.get("error", [""])[0]))
        code = q.get("code", [""])[0]
        state = q.get("state", [""])[0]
        if not code or not state:
            return self.redirect("/forum/login?err=" + urllib.parse.quote("Google: нет кода авторизации"))
        # проверяем state из cookie
        cookie_state = ""
        raw = self.headers.get("Cookie")
        if raw:
            c = SimpleCookie()
            try:
                c.load(raw)
                if c.get("gstate"):
                    cookie_state = c["gstate"].value
            except Exception:
                pass
        if not cookie_state or not hmac.compare_digest(cookie_state, state):
            return self.redirect("/forum/login?err=" + urllib.parse.quote("Google: неверный state, попробуйте ещё раз"))
        try:
            body = urllib.parse.urlencode({
                "code": code,
                "client_id": GOOGLE_CLIENT_ID,
                "client_secret": GOOGLE_CLIENT_SECRET,
                "redirect_uri": GOOGLE_REDIRECT_URI,
                "grant_type": "authorization_code",
            }).encode("utf-8")
            req = urllib.request.Request(GOOGLE_TOKEN_URL, data=body,
                                         headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "mawine-ae/1.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                tok = json.loads(r.read().decode("utf-8", "replace"))
            access = tok.get("access_token")
            if not access:
                raise RuntimeError("нет access_token")
            req2 = urllib.request.Request(GOOGLE_USERINFO_URL,
                                          headers={"Authorization": "Bearer " + access, "User-Agent": "mawine-ae/1.0"})
            with urllib.request.urlopen(req2, timeout=20) as r:
                info = json.loads(r.read().decode("utf-8", "replace"))
            sub = str(info.get("sub") or "")
            email = str(info.get("email") or "").strip()
            verified = info.get("email_verified") is True or str(info.get("email_verified")).lower() == "true"
            if not sub or not email:
                raise RuntimeError("Google не вернул sub/email")
            if not verified:
                raise RuntimeError("email в Google не подтверждён")
        except Exception as e:
            return self.redirect("/forum/login?err=" + urllib.parse.quote("Google: " + str(e)[:120]))
        con = db()
        try:
            row = con.execute("SELECT * FROM users WHERE google_sub=?", (sub,)).fetchone()
            uid = row["id"] if row else None
            if uid is None:
                # если такой email уже есть у обычного аккаунта — привязываем Google к нему
                row = con.execute("SELECT * FROM users WHERE email=? COLLATE NOCASE", (email,)).fetchone()
                if row:
                    uid = row["id"]
                    con.execute("UPDATE users SET google_sub=? WHERE id=?", (sub, uid))
                else:
                    base = re.sub(r"[^A-Za-z0-9_\-]", "", email.split("@")[0])[:16] or "user"
                    if len(base) < 3:
                        base = "user" + base
                    name = base
                    n = 1
                    while con.execute("SELECT 1 FROM users WHERE username=?", (name,)).fetchone():
                        name = (base[:15] + str(n))[:20]
                        n += 1
                    salt, ph = hash_password(secrets.token_urlsafe(24))
                    cur = con.execute("INSERT INTO users(username, salt, pass_hash, created_at, google_sub, email) VALUES(?,?,?,?,?,?)",
                                      (name, salt, "!" + ph, int(time.time()), sub, email))
                    uid = cur.lastrowid
            else:
                con.execute("UPDATE users SET email=? WHERE id=?", (email, uid))
            token = secrets.token_urlsafe(32)
            con.execute("INSERT INTO sessions(token, user_id, created_at) VALUES(?,?,?)", (token, uid, int(time.time())))
            con.commit()
        finally:
            con.close()
        secure = "; Secure" if GOOGLE_REDIRECT_URI.startswith("https://") else ""
        return self.redirect("/forum?msg=" + urllib.parse.quote("Вы вошли через Google"),
                             cookie=f"sid={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={30*86400}{secure}")

    def forum_login(self):
        form = self.read_form()
        if form is None:
            return self.redirect("/forum/login?err=" + urllib.parse.quote("Неверная форма"))
        username = (form.get("username", [""])[0]).strip()
        password = form.get("password", [""])[0]
        con = db()
        try:
            r = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if not r or not verify_password(password, r["salt"], r["pass_hash"]):
                return self.redirect("/forum/login?err=" + urllib.parse.quote("Неверное имя или пароль"))
            token = secrets.token_urlsafe(32)
            con.execute("INSERT INTO sessions(token, user_id, created_at) VALUES(?,?,?)", (token, r["id"], int(time.time())))
            con.commit()
        finally:
            con.close()
        return self.redirect("/forum", cookie=f"sid={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={30*86400}")

    def forum_register(self):
        form = self.read_form()
        if form is None:
            return self.redirect("/forum/register?err=" + urllib.parse.quote("Неверная форма"))
        username = (form.get("username", [""])[0]).strip()
        password = form.get("password", [""])[0]
        password2 = form.get("password2", [""])[0]
        if (form.get("website", [""])[0] or "").strip():
            return self.redirect("/forum/register?err=" + urllib.parse.quote("Регистрация отклонена"))
        if not re.fullmatch(r"[A-Za-z0-9_\-]{3,20}", username):
            return self.redirect("/forum/register?err=" + urllib.parse.quote("Имя: 3–20 символов (буквы, цифры, _ -)"))
        if len(password) < 6:
            return self.redirect("/forum/register?err=" + urllib.parse.quote("Пароль минимум 6 символов"))
        if password != password2:
            return self.redirect("/forum/register?err=" + urllib.parse.quote("Пароли не совпадают"))
        salt, ph = hash_password(password)
        con = db()
        try:
            try:
                cur = con.execute("INSERT INTO users(username, salt, pass_hash, created_at) VALUES(?,?,?,?)",
                                  (username, salt, ph, int(time.time())))
            except sqlite3.IntegrityError:
                return self.redirect("/forum/register?err=" + urllib.parse.quote("Такое имя уже занято"))
            uid = cur.lastrowid
            token = secrets.token_urlsafe(32)
            con.execute("INSERT INTO sessions(token, user_id, created_at) VALUES(?,?,?)", (token, uid, int(time.time())))
            con.commit()
        finally:
            con.close()
        return self.redirect("/forum", cookie=f"sid={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={30*86400}")

    def forum_logout(self):
        user = get_cookie_user(self)
        if user:
            raw = self.headers.get("Cookie", "")
            c = SimpleCookie()
            try:
                c.load(raw)
                if c.get("sid"):
                    con = db()
                    try:
                        con.execute("DELETE FROM sessions WHERE token=?", (c["sid"].value,))
                        con.commit()
                    finally:
                        con.close()
            except Exception:
                pass
        return self.redirect("/forum", cookie="sid=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0")

    def forum_new_topic(self):
        user = get_cookie_user(self)
        if not user:
            return self.redirect("/forum/login?err=" + urllib.parse.quote("Сначала войдите"))
        form = self.read_form()
        if form is None:
            return self.redirect("/forum?err=" + urllib.parse.quote("Неверная форма"))
        title = (form.get("title", [""])[0]).strip()
        body = (form.get("body", [""])[0]).strip()
        if not title or not body:
            return self.redirect("/forum?err=" + urllib.parse.quote("Нужны заголовок и сообщение"))
        if len(title) > 140 or len(body) > 8000:
            return self.redirect("/forum?err=" + urllib.parse.quote("Слишком длинно"))
        con = db()
        try:
            # rate limit: не чаще одной темы в 10 секунд с аккаунта
            last = con.execute("SELECT created_at FROM topics WHERE user_id=? ORDER BY id DESC LIMIT 1", (user["id"],)).fetchone()
            if last and int(time.time()) - last["created_at"] < 10:
                return self.redirect("/forum?err=" + urllib.parse.quote("Слишком часто, подождите немного"))
            now = int(time.time())
            cur = con.execute("INSERT INTO topics(title, body, user_id, created_at, updated_at) VALUES(?,?,?,?,?)",
                              (title, body, user["id"], now, now))
            con.commit()
            tid = cur.lastrowid
        finally:
            con.close()
        return self.redirect(f"/forum/t/{tid}")

    def forum_reply(self):
        user = get_cookie_user(self)
        if not user:
            return self.redirect("/forum/login?err=" + urllib.parse.quote("Сначала войдите"))
        form = self.read_form()
        if form is None:
            return self.redirect("/forum?err=" + urllib.parse.quote("Неверная форма"))
        try:
            tid = int(form.get("topic_id", ["0"])[0])
        except ValueError:
            tid = 0
        body = (form.get("body", [""])[0]).strip()
        if not tid or not body:
            return self.redirect("/forum?err=" + urllib.parse.quote("Пустой ответ"))
        if len(body) > 8000:
            return self.redirect(f"/forum/t/{tid}?err=" + urllib.parse.quote("Слишком длинно"))
        con = db()
        try:
            t = con.execute("SELECT id FROM topics WHERE id=?", (tid,)).fetchone()
            if not t:
                return self.redirect("/forum?err=" + urllib.parse.quote("Тема не найдена"))
            last = con.execute("SELECT created_at FROM posts WHERE user_id=? ORDER BY id DESC LIMIT 1", (user["id"],)).fetchone()
            if last and int(time.time()) - last["created_at"] < 3:
                return self.redirect(f"/forum/t/{tid}?err=" + urllib.parse.quote("Слишком часто, подождите пару секунд"))
            now = int(time.time())
            con.execute("INSERT INTO posts(topic_id, user_id, body, created_at) VALUES(?,?,?,?)", (tid, user["id"], body, now))
            con.execute("UPDATE topics SET updated_at=? WHERE id=?", (now, tid))
            con.commit()
        finally:
            con.close()
        return self.redirect(f"/forum/t/{tid}")

    def forum_delete_topic(self):
        form = self.read_form()
        if form is None:
            return self.send_error_json(400, "bad form")
        token = form.get("token", [""])[0]
        try:
            tid = int(form.get("topic_id", ["0"])[0])
        except ValueError:
            tid = 0
        user = get_cookie_user(self)
        con = db()
        try:
            t = con.execute("SELECT t.*, u.username FROM topics t JOIN users u ON u.id=t.user_id WHERE t.id=?", (tid,)).fetchone()
            if not t:
                return self.redirect("/forum?err=" + urllib.parse.quote("Тема не найдена"))
            admin_ok = bool(ADMIN_TOKEN and token == ADMIN_TOKEN)
            owner_ok = bool(user and (user["is_admin"] or user["username"] == t["username"]))
            if not (admin_ok or owner_ok):
                return self.send_error_json(403, "forbidden")
            con.execute("DELETE FROM posts WHERE topic_id=?", (tid,))
            con.execute("DELETE FROM topics WHERE id=?", (tid,))
            con.commit()
        finally:
            con.close()
        return self.redirect("/forum?msg=" + urllib.parse.quote("Тема удалена"))

    # ------------------------------------------------------------------ uploads / files / admin

    def upload(self, q):
        admin_tok = text_arg(q, "admin_token", "", 200) or (self.headers.get("X-Admin-Token") or "")
        is_admin = bool(ADMIN_TOKEN and admin_tok == ADMIN_TOKEN)
        user = None if is_admin else get_cookie_user(self)
        if not is_admin and not user:
            self.close_connection = True
            return self.send_error_json(401, "войдите или зарегистрируйтесь, чтобы загружать прошивки")
        if not UPLOAD_SLOTS.acquire(blocking=False):
            self.close_connection = True
            return self.send_error_json(429, "too many uploads, try again later")
        tmp = None
        con = None
        try:
            name = text_arg(q, "name", "")
            device = text_arg(q, "device", "")
            if not name or not device:
                return self.send_error_json(400, "name and device are required")
            filename = sanitize_filename(text_arg(q, "filename", "firmware.zip", 200))
            status = "approved" if is_admin else "pending"
            submitted_by = "admin" if is_admin else user["username"]
            ctype = (self.headers.get("Content-Type") or "").lower()
            if ctype.startswith("multipart/"):
                return self.send_error_json(415, "send the file as the raw request body (application/octet-stream)")
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self.send_error_json(411, "Content-Length is required")
            if length <= 0:
                return self.send_error_json(400, "empty file")
            if length > MAX_UPLOAD:
                return self.send_error_json(413, "file is larger than MAX_UPLOAD_MB")
            if shutil.disk_usage(DATA_DIR).free < length + 64 * 1024 * 1024:
                return self.send_error_json(507, "not enough disk space on the server")
            rid = str(uuid.uuid4())
            stored = rid + ".bin"
            tmp = file_path(stored + ".part")
            h = hashlib.sha256()
            got = 0
            t0 = time.time()
            with open(tmp, "wb") as f:
                while got < length:
                    chunk = self.rfile.read(min(CHUNK, length - got))
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    got += len(chunk)
            if got != length:
                os.unlink(tmp); tmp = None
                return self.send_error_json(400, "upload interrupted")
            os.replace(tmp, file_path(stored)); tmp = None
            con = db()
            con.execute("""INSERT INTO roms(id, filename, stored_name, size, sha256, name, device,
                           android_version, rom_version, submitted_by, notes, status, created_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (rid, filename, stored, length, h.hexdigest(), name, device,
                         text_arg(q, "android_version", "", 60), text_arg(q, "rom_version", "", 60),
                         submitted_by, text_arg(q, "notes", "", 1000),
                         status, int(time.time())))
            con.commit()
            r = con.execute("SELECT * FROM roms WHERE id=?", (rid,)).fetchone()
            return self.send_json(201, {"status": status, "rom": row_json(r, self), "upload_seconds": round(time.time() - t0, 1)})
        except Exception as e:
            if tmp and os.path.exists(tmp):
                try: os.unlink(tmp)
                except OSError: pass
            self.log_message("upload error: %r", e)
            return self.send_error_json(500, "internal error")
        finally:
            if con: con.close()
            UPLOAD_SLOTS.release()

    def admin_action(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 8192:
            return self.send_error_json(400, "bad form")
        form = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        token = form.get("token", [""])[0]
        if not ADMIN_TOKEN or token != ADMIN_TOKEN:
            return self.send_error_json(403, "bad token")
        rid = form.get("id", [""])[0]
        action = form.get("action", [""])[0]
        con = db()
        try:
            r = con.execute("SELECT * FROM roms WHERE id=?", (rid,)).fetchone()
            if not r:
                return self.send_error_json(404, "not found")
            if action == "delete":
                con.execute("DELETE FROM roms WHERE id=?", (rid,))
                con.commit()
                for suffix in ("", ".part"):
                    p = file_path(r["stored_name"] + suffix)
                    if os.path.exists(p):
                        try: os.unlink(p)
                        except OSError: pass
            elif action in ("approve", "pending"):
                con.execute("UPDATE roms SET status=? WHERE id=?", ("approved" if action == "approve" else "pending", rid))
                con.commit()
            else:
                return self.send_error_json(400, "unknown action")
        finally:
            con.close()
        return self.redirect("/admin?token=" + urllib.parse.quote(token))

    def serve_file(self, rid):
        con = db()
        try:
            r = con.execute("SELECT * FROM roms WHERE id=? AND status='approved'", (rid,)).fetchone()
        finally:
            con.close()
        if not r:
            return self.send_error_json(404, "not found")
        path = file_path(r["stored_name"])
        if not os.path.isfile(path):
            return self.send_error_json(404, "file missing")
        size = os.path.getsize(path)
        start, end = 0, size - 1
        status = 200
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
            if m:
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                elif m.group(2):
                    n = int(m.group(2))
                    start = max(0, size - n)
                    end = size - 1
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, size - 1)
                status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % r["filename"].replace('"', "'"))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(CHUNK, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        if status == 200:
            con = db()
            try:
                con.execute("UPDATE roms SET downloads=downloads+1 WHERE id=?", (rid,))
                con.commit()
            finally:
                con.close()


def main():
    db().close()
    servers = []
    ports = [PORT] + [p for p in EXTRA_PORTS if p != PORT]
    tls_ctx = None
    if TLS_CERT and TLS_KEY and os.path.isfile(TLS_CERT) and os.path.isfile(TLS_KEY):
        try:
            tls_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls_ctx.load_cert_chain(TLS_CERT, TLS_KEY)
            ports.append(HTTPS_PORT)
        except Exception as e:
            print(f"TLS disabled: {e}", flush=True)
            tls_ctx = None
    for port in ports:
        try:
            srv = DualServer(("::", port), Handler)
            srv.daemon_threads = True
            if tls_ctx is not None and port == HTTPS_PORT:
                # handshake is done lazily in the per-connection thread (not in accept()): a client
                # that connects and sends no ClientHello must not freeze the whole HTTPS listener
                srv.socket = tls_ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
            servers.append(srv)
            print(f"mawine catalog on :{port}{' (https)' if tls_ctx is not None and port == HTTPS_PORT else ''}", flush=True)
        except Exception as e:
            print(f"cannot listen on :{port}: {e}", flush=True)
    print(f"data={DATA_DIR}, max upload={MAX_UPLOAD // 1048576} MB, admin={'yes' if ADMIN_TOKEN else 'NO (set ADMIN_TOKEN!)'}", flush=True)
    for srv in servers[1:]:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    if not servers:
        raise SystemExit("no listen ports")
    servers[0].serve_forever()


if __name__ == "__main__":
    main()
