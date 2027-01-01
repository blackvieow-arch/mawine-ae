#!/usr/bin/env python3
"""mawine-ae Desktop — Linux PoC GUI.

Own Qt (PyQt6) frontend around runner.py: lists images, boots the selected
Android tree on our QEMU + mawine-binderd stack, streams the guest framebuffer,
forwards mouse touches and hardware buttons, saves screenshots.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback

# The guest bionic (Android 4.4–6) stores a mutex owner tid in 16 bits and
# deadlocks when host PIDs exceed 65535. Re-exec ourselves in a private PID
# (+ user, + mount with fresh /proc) namespace.
if not os.environ.get("MAWINE_IN_NS"):
    here = os.path.abspath(__file__)
    os.environ["MAWINE_IN_NS"] = "1"
    try:
        os.execvp("unshare", ["unshare", "-Urpfm", "--propagation", "unchanged", "--mount-proc", sys.executable, here] + sys.argv[1:])
    except Exception as e:
        sys.stderr.write(f"unshare failed: {e}\n")
        # fall through; might still work if pids happen to be small

from PyQt6.QtCore import Qt, QObject, QTimer, QPoint, QUrl, pyqtSignal
from PyQt6.QtGui import QImage, QPixmap, QPainter, QColor, QFont, QKeySequence, QShortcut, QDesktopServices
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QLabel, QPushButton, QListWidget,
    QListWidgetItem, QVBoxLayout, QHBoxLayout, QGridLayout, QSplitter,
    QPlainTextEdit, QFileDialog, QMessageBox, QFrame, QSizePolicy,
    QDialog, QDialogButtonBox, QLineEdit, QFormLayout, QProgressBar,
)

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_IMAGES_DIR = os.path.join(ROOT_DIR, "images")
SHOTS_DIR = os.path.join(ROOT_DIR, "screenshots")
SETTINGS_FILE = os.path.join(ROOT_DIR, "settings.json")
IMPORT_BIN = os.path.join(ROOT_DIR, "bin", "mawine-import")
sys.path.insert(0, ROOT_DIR)
import runner as runner_mod  # noqa: E402
import catalog_client  # noqa: E402


def load_settings():
    data = {"images_dir": DEFAULT_IMAGES_DIR}
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            got = json.load(f)
        if isinstance(got, dict):
            data.update(got)
    except Exception:
        pass
    return data


def save_settings(data):
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SETTINGS_FILE)


def resolve_images_dir(settings):
    p = os.environ.get("MAWINE_IMAGES_DIR") or settings.get("images_dir") or DEFAULT_IMAGES_DIR
    p = os.path.expanduser(str(p))
    if not os.path.isabs(p):
        p = os.path.join(ROOT_DIR, p)
    return os.path.abspath(p)


class Options:
    binder_verbose = False
    binderd_verbose = False
    check_alive = False


class Bridge(QObject):
    logLine = pyqtSignal(str)
    propChanged = pyqtSignal(str, str)
    finished = pyqtSignal()
    error = pyqtSignal(str)
    started = pyqtSignal()
    importProgress = pyqtSignal(int, str)
    importDone = pyqtSignal(str)
    importFailed = pyqtSignal(str)
    importCancelled = pyqtSignal()


class ImportWorker(threading.Thread):
    """Runs bin/mawine-import (JVM port of the Android Importer/Analyzer/TreeFixer) in a subprocess."""
    def __init__(self, images_dir, archive, bridge):
        super().__init__(daemon=True)
        self.images_dir = images_dir
        self.archive = archive
        self.bridge = bridge
        self.proc = None
        self.cancel = False

    def run(self):
        out = []
        try:
            cmd = [IMPORT_BIN, "--images-dir", self.images_dir, self.archive]
            self.bridge.logLine.emit("Импорт: " + os.path.basename(self.archive))
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                                         errors="replace", bufsize=1)
            image_id = None
            for raw in self.proc.stdout:
                line = raw.rstrip("\n")
                out.append(line)
                if self.cancel:
                    try: self.proc.terminate()
                    except Exception: pass
                    break
                if line.startswith("PROGRESS "):
                    rest = line[len("PROGRESS "):]
                    pct, _, msg = rest.partition("\t")
                    try: n = int(pct)
                    except ValueError: n = 0
                    self.bridge.importProgress.emit(n, msg)
                elif line.startswith("LOG "):
                    self.bridge.logLine.emit("импорт: " + line[4:])
                elif line.startswith("IMAGE_ID="):
                    image_id = line.split("=", 1)[1].strip()
                    self.bridge.importProgress.emit(100, "Готово")
            rc = self.proc.wait()
            if self.cancel:
                self.bridge.importCancelled.emit()
            elif rc == 0 and image_id:
                self.bridge.importDone.emit(image_id)
            else:
                tail = "\n".join(out[-40:]) or f"mawine-import завершился с кодом {rc}"
                self.bridge.importFailed.emit(tail)
        except Exception:
            if self.cancel:
                self.bridge.importCancelled.emit()
            else:
                self.bridge.importFailed.emit(traceback.format_exc())


class SettingsDialog(QDialog):
    def __init__(self, parent, images_dir, catalog_url="", catalog_proxy=""):
        super().__init__(parent)
        self.setWindowTitle("Настройки")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)
        title = QLabel("Настройки mawine-ae Desktop")
        title.setStyleSheet("font-weight: 700; font-size: 15px;")
        lay.addWidget(title)
        form = QFormLayout()
        form.setSpacing(8)
        self.edit = QLineEdit(images_dir)
        self.edit.setPlaceholderText(DEFAULT_IMAGES_DIR)
        browse = QPushButton("Обзор…")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.edit, 1)
        row.addWidget(browse)
        form.addRow("Папка образов и распаковки:", row)
        self.cat_url = QLineEdit(catalog_url)
        self.cat_url.setPlaceholderText(catalog_client.DEFAULT_URL)
        form.addRow("Адрес каталога прошивок:", self.cat_url)
        self.cat_proxy = QLineEdit(catalog_proxy)
        self.cat_proxy.setPlaceholderText("socks5://user:pass@host:port, socks5://… (можно несколько через запятую)")
        form.addRow("Прокси для каталога:", self.cat_proxy)
        lay.addLayout(form)
        note = QLabel("Сюда распаковываются новые прошивки (ZIP/TAR/TAR.MD5/system.img/…) "
                      "и отсюда же берутся готовые образы (image.json + root/). "
                      "Если прямой адрес каталога недоступен, запросы пойдут через прокси (список через запятую; "
                      "при скачивании — параллельно через все прокси).")
        note.setWordWrap(True)
        note.setObjectName("subtitle")
        lay.addWidget(note)
        self.error = QLabel("")
        self.error.setStyleSheet("color: #ff9d9d;")
        self.error.setWordWrap(True)
        lay.addWidget(self.error)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok = bb.button(QDialogButtonBox.StandardButton.Ok)
        ok.setText("Сохранить")
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Выберите папку для образов и прошивок",
                                             os.path.expanduser(self.edit.text().strip() or DEFAULT_IMAGES_DIR))
        if d:
            self.edit.setText(d)

    def _accept(self):
        p = self.edit.text().strip()
        if not p:
            self.error.setText("Укажите путь к папке.")
            return
        p = os.path.abspath(os.path.expanduser(p))
        try:
            os.makedirs(p, exist_ok=True)
            if not os.path.isdir(p):
                self.error.setText("Это не папка.")
                return
            probe = os.path.join(p, ".mawine-write-test")
            with open(probe, "w") as f: f.write("ok")
            os.unlink(probe)
        except Exception as e:
            self.error.setText(f"Нет доступа на запись в эту папку: {e}")
            return
        self.edit.setText(p)
        self.accept()

    def path(self):
        return os.path.abspath(os.path.expanduser(self.edit.text().strip()))

    def catalog_url(self):
        return self.cat_url.text().strip()

    def catalog_proxy(self):
        return self.cat_proxy.text().strip()


class Backend(threading.Thread):
    def __init__(self, img_dir, bridge):
        super().__init__(daemon=True)
        self.img_dir = img_dir
        self.bridge = bridge
        self.runner = None
        self.opts = Options()
        self.opts.binder_verbose = False
        self.opts.binderd_verbose = False
        self.opts.check_alive = False

    def run(self):
        r = None
        try:
            try:
                _meta = json.load(open(os.path.join(self.img_dir, "image.json"), encoding="utf-8"))
            except Exception:
                _meta = {}
            if _meta.get("engine") == "n64" or _meta.get("abi") == "arm64-v8a":
                import n64_runner
                r = n64_runner.N64Runner(self.img_dir, self.opts)
            else:
                r = runner_mod.Runner(self.img_dir, self.opts)
            self.runner = r
            r.log_cb = lambda m: self.bridge.logLine.emit(m)
            r.prop_cb = lambda k, v: self.bridge.propChanged.emit(k, v)
            self.bridge.started.emit()
            r.run_boot(timeout=None)
        except Exception:
            self.bridge.error.emit(traceback.format_exc())
        finally:
            if r is not None:
                try:
                    r.cleanup()
                except Exception:
                    pass
            self.bridge.finished.emit()


class ScreenView(QWidget):
    touchDown = pyqtSignal(int, int)
    touchMove = pyqtSignal(int, int)
    touchUp = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setMinimumSize(300, 500)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.img = None
        self.guest_w = 540
        self.guest_h = 960
        self.active = False
        self._down = False
        self._img_rect = None

    def set_frame(self, img: QImage, gw: int, gh: int):
        self.img = img
        self.guest_w = gw
        self.guest_h = gh
        self.update()

    def set_active(self, on: bool):
        self.active = on
        if not on:
            self._down = False
            self.img = None
        self.update()

    def _calc_rect(self):
        w, h = self.width(), self.height()
        if self.guest_w <= 0 or self.guest_h <= 0:
            return None
        scale = min(w / self.guest_w, h / self.guest_h)
        sw = int(self.guest_w * scale)
        sh = int(self.guest_h * scale)
        x = (w - sw) // 2
        y = (h - sh) // 2
        return (x, y, sw, sh)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0b0d12"))
        rect = self._calc_rect()
        if rect is None:
            return
        x, y, sw, sh = rect
        if self.img is not None and self.active:
            pm = QPixmap.fromImage(self.img).scaled(
                sw, sh, Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.FastTransformation)
            p.drawPixmap(x, y, pm)
            # subtle phone border
            p.setPen(QColor("#2a3140"))
            p.drawRect(x - 1, y - 1, sw + 2, sh + 2)
        else:
            p.fillRect(x, y, sw, sh, QColor("#12151d"))
            p.setPen(QColor("#5a6478"))
            f = QFont()
            f.setPointSize(13)
            p.setFont(f)
            p.drawText(x, y, sw, sh, Qt.AlignmentFlag.AlignCenter,
                       "Образ не запущен\n\nВыберите образ слева и нажмите «Запустить»")
            p.setPen(QColor("#2a3140"))
            p.drawRect(x - 1, y - 1, sw + 2, sh + 2)
        p.end()

    def _to_guest(self, pos: QPoint):
        rect = self._calc_rect()
        if not rect:
            return None
        x, y, sw, sh = rect
        if not (x <= pos.x() < x + sw and y <= pos.y() < y + sh):
            return None
        gx = int((pos.x() - x) * self.guest_w / sw)
        gy = int((pos.y() - y) * self.guest_h / sh)
        gx = max(0, min(self.guest_w - 1, gx))
        gy = max(0, min(self.guest_h - 1, gy))
        return gx, gy

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton and self.active:
            g = self._to_guest(ev.position().toPoint())
            if g:
                self._down = True
                self.touchDown.emit(g[0], g[1])
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._down and self.active:
            g = self._to_guest(ev.position().toPoint())
            if g:
                self.touchMove.emit(g[0], g[1])
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if self._down and ev.button() == Qt.MouseButton.LeftButton:
            self._down = False
            self.touchUp.emit()
        super().mouseReleaseEvent(ev)


STYLE = """
QMainWindow, QWidget { background: #151821; color: #e7ecf5; font-size: 13px; }
QGroupBox, QFrame#panel { background: #1c2130; border: 1px solid #2a3145; border-radius: 10px; }
QLabel#title { font-size: 20px; font-weight: 700; color: #ffffff; }
QLabel#subtitle { color: #8b96ad; font-size: 12px; }
QLabel#badge { border-radius: 8px; padding: 5px 10px; font-weight: 600; background: #262c3d; color: #9fb0cc; }
QLabel#badge[state="running"] { background: #23334f; color: #9ec2ff; }
QLabel#badge[state="booted"] { background: #1d3a2c; color: #8df0b4; }
QListWidget { background: #121622; border: 1px solid #2a3145; border-radius: 8px; padding: 5px; outline: none; }
QListWidget::item { padding: 9px 8px; border-radius: 6px; margin: 2px 0; }
QListWidget::item:selected { background: #2b416a; color: #ffffff; }
QListWidget::item:hover { background: #222a3d; }
QPushButton { background: #262e42; color: #e7ecf5; border: 1px solid #35405a; border-radius: 8px; padding: 8px 12px; font-weight: 600; }
QPushButton:hover { background: #303b54; }
QPushButton:pressed { background: #202739; }
QPushButton:disabled { color: #5d677c; background: #1d2230; border-color: #262d3d; }
QPushButton#startBtn { background: #275c48; border-color: #32765d; color: #eafff4; }
QPushButton#startBtn:hover { background: #2f7057; }
QPushButton#startBtn:disabled { background: #1d2230; color: #5d677c; border-color: #262d3d; }
QPushButton#stopBtn { background: #5b2b34; border-color: #7c3945; color: #ffecef; }
QPushButton#stopBtn:hover { background: #703541; }
QPushButton#stopBtn:disabled { background: #1d2230; color: #5d677c; border-color: #262d3d; }
QPlainTextEdit { background: #0f121a; border: 1px solid #2a3145; border-radius: 8px; color: #aab6cc; font-family: monospace; font-size: 11px; }
QLabel#info { color: #9fb0cc; font-size: 12px; }
"""


class CatalogBridge(QObject):
    romsLoaded = pyqtSignal(list)
    fetchFailed = pyqtSignal(str)
    progress = pyqtSignal(int, int)
    downloadDone = pyqtSignal(str)
    downloadFailed = pyqtSignal(str)


def fmt_size(n):
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        n = 0.0
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            return f"{int(n)} {unit}" if unit == "Б" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} ГБ"


class CatalogDialog(QDialog):
    """Каталог прошивок mawine-ae: список с сервера, поиск, скачивание (с прокси-фолбэком)."""
    def __init__(self, parent, base_url, proxy_string, on_downloaded):
        super().__init__(parent)
        self.setWindowTitle("Каталог прошивок — mawine-ae")
        self.setMinimumSize(720, 560)
        self.base_url = base_url
        self.proxy_string = proxy_string
        self.on_downloaded = on_downloaded
        self.roms = []
        self.dl_cancel = False
        self.dl_running = False
        self.fetch_running = False
        self.bridge = CatalogBridge(self)
        self.bridge.romsLoaded.connect(self._on_roms)
        self.bridge.fetchFailed.connect(self._on_fetch_failed)
        self.bridge.progress.connect(self._on_progress)
        self.bridge.downloadDone.connect(self._on_download_done)
        self.bridge.downloadFailed.connect(self._on_download_failed)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)
        head = QHBoxLayout()
        title = QLabel("Каталог прошивок")
        title.setStyleSheet("font-weight: 700; font-size: 16px;")
        head.addWidget(title, 1)
        self.site_btn = QPushButton("Открыть сайт")
        self.site_btn.clicked.connect(self._open_site)
        head.addWidget(self.site_btn)
        lay.addLayout(head)
        sub = QLabel(f"{base_url}" + (f" · прокси: {proxy_string}" if proxy_string else " · без прокси (напрямую)"))
        sub.setObjectName("subtitle")
        sub.setWordWrap(True)
        lay.addWidget(sub)

        search_row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск: название, устройство, Android…")
        self.search.textChanged.connect(self._apply_filter)
        self.refresh_btn = QPushButton("Обновить")
        self.refresh_btn.clicked.connect(self.reload)
        search_row.addWidget(self.search, 1)
        search_row.addWidget(self.refresh_btn)
        lay.addLayout(search_row)

        self.listw = QListWidget()
        self.listw.currentItemChanged.connect(self._on_select)
        self.listw.itemDoubleClicked.connect(lambda _: self._download_selected())
        lay.addWidget(self.listw, 1)

        self.notes = QLabel("")
        self.notes.setWordWrap(True)
        self.notes.setObjectName("subtitle")
        self.notes.setMinimumHeight(36)
        lay.addWidget(self.notes)

        self.status = QLabel("")
        self.status.setObjectName("subtitle")
        lay.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        lay.addWidget(self.progress)

        btns = QHBoxLayout()
        self.dl_btn = QPushButton("Скачать")
        self.dl_btn.setObjectName("startBtn")
        self.dl_btn.clicked.connect(self._download_selected)
        self.dl_btn.setEnabled(False)
        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.setObjectName("stopBtn")
        self.cancel_btn.clicked.connect(self._cancel_download)
        self.cancel_btn.setVisible(False)
        close_btn = QPushButton("Закрыть")
        close_btn.clicked.connect(self.reject)
        btns.addWidget(self.dl_btn)
        btns.addWidget(self.cancel_btn)
        btns.addStretch(1)
        btns.addWidget(close_btn)
        lay.addLayout(btns)

        self.reload()

    def _client(self):
        return catalog_client.CatalogClient(self.base_url, self.proxy_string)

    def _open_site(self):
        QDesktopServices.openUrl(QUrl(self.base_url or catalog_client.DEFAULT_URL))

    def reload(self):
        if self.fetch_running or self.dl_running:
            return
        self.fetch_running = True
        self.refresh_btn.setEnabled(False)
        self.dl_btn.setEnabled(False)
        self.status.setText("Загрузка каталога…")
        self.listw.clear()
        self.notes.setText("")

        def work():
            try:
                roms = self._client().fetch_roms()
            except Exception as e:
                self.bridge.fetchFailed.emit(str(e))
                return
            self.bridge.romsLoaded.emit(roms)

        threading.Thread(target=work, daemon=True).start()

    def _on_roms(self, roms):
        self.fetch_running = False
        self.refresh_btn.setEnabled(True)
        self.roms = roms
        self.status.setText("" if roms else "В каталоге пока нет прошивок.")
        self._apply_filter()

    def _on_fetch_failed(self, text):
        self.fetch_running = False
        self.refresh_btn.setEnabled(True)
        self.status.setText("")
        self.notes.setText("")
        # попробуем показать полный текст ошибки в подсказке/сообщении
        self.listw.addItem("Не удалось загрузить каталог: " + text)
        self.status.setText("Не удалось загрузить каталог")

    def _apply_filter(self):
        q = self.search.text().strip().lower()
        self.listw.blockSignals(True)
        self.listw.clear()
        for r in self.roms:
            hay = " ".join(str(r.get(k, "")) for k in ("name", "device", "android_version", "rom_version", "notes", "submitted_by")).lower()
            if q and q not in hay:
                continue
            r = r
            meta = []
            if r.get("device"):
                meta.append(r["device"])
            if r.get("android_version"):
                meta.append("Android " + r["android_version"])
            if r.get("rom_version"):
                meta.append(str(r["rom_version"]))
            if r.get("file_size_bytes"):
                meta.append(fmt_size(r["file_size_bytes"]))
            if r.get("downloads"):
                meta.append("↓ %s" % r["downloads"])
            if r.get("submitted_by"):
                meta.append("залил: " + r["submitted_by"])
            item = QListWidgetItem(str(r.get("name") or r.get("filename") or "?") + "\n" + " · ".join(meta))
            item.setData(Qt.ItemDataRole.UserRole, r)
            self.listw.addItem(item)
        self.listw.blockSignals(False)
        if self.listw.count() > 0:
            self.listw.setCurrentRow(0)
        else:
            self.notes.setText("")
            self.dl_btn.setEnabled(False)

    def _on_select(self, item, _prev):
        if item is None or item.data(Qt.ItemDataRole.UserRole) is None:
            self.notes.setText("")
            self.dl_btn.setEnabled(False)
            return
        r = item.data(Qt.ItemDataRole.UserRole)
        self.notes.setText(str(r.get("notes") or ""))
        self.dl_btn.setEnabled(not self.dl_running)

    def _download_selected(self):
        if self.dl_running or self.fetch_running:
            return
        item = self.listw.currentItem()
        if item is None:
            return
        rom = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(rom, dict):
            return
        self.dl_running = True
        self.dl_cancel = False
        self.dl_btn.setEnabled(False)
        self.refresh_btn.setEnabled(False)
        self.cancel_btn.setVisible(True)
        self.progress.setVisible(True)
        self.progress.setValue(0)
        self.status.setText("Скачивание…")
        parent = self.parent()
        images_dir = getattr(parent, "images_dir", DEFAULT_IMAGES_DIR)
        dl_dir = os.path.join(images_dir, "downloads")

        def work():
            try:
                path = self._client().download(
                    rom, dl_dir,
                    on_progress=lambda done, total: self.bridge.progress.emit(int(done), int(total)),
                    cancel=lambda: self.dl_cancel,
                )
            except RuntimeError as e:
                if self.dl_cancel or "cancelled" in str(e).lower():
                    self.bridge.downloadFailed.emit("__cancelled__")
                else:
                    self.bridge.downloadFailed.emit(str(e))
                return
            except Exception as e:
                self.bridge.downloadFailed.emit(str(e))
                return
            self.bridge.downloadDone.emit(path)

        threading.Thread(target=work, daemon=True).start()

    def _cancel_download(self):
        if self.dl_running:
            self.dl_cancel = True
            self.cancel_btn.setEnabled(False)
            self.status.setText("Отмена…")

    def _reset_dl_ui(self):
        self.dl_running = False
        self.cancel_btn.setVisible(False)
        self.cancel_btn.setEnabled(True)
        self.progress.setVisible(False)
        self.refresh_btn.setEnabled(True)
        self.dl_btn.setEnabled(self.listw.currentItem() is not None and not self.fetch_running)

    def _on_progress(self, done, total):
        if not self.dl_running:
            return
        if total > 0:
            self.progress.setValue(int(min(1000, done * 1000 / total)))
            self.status.setText(f"Скачивание… {fmt_size(done)} / {fmt_size(total)}")
        else:
            self.status.setText(f"Скачивание… {fmt_size(done)}")

    def _on_download_done(self, path):
        self._reset_dl_ui()
        self.status.setText("Скачано, запускаю импорт…")
        try:
            if self.on_downloaded:
                self.on_downloaded(path)
        finally:
            self.accept()

    def _on_download_failed(self, text):
        self._reset_dl_ui()
        if self.dl_cancel or text == "__cancelled__":
            self.status.setText("Скачивание отменено")
        else:
            self.status.setText("Ошибка: " + text[:200])
            QMessageBox.warning(self, "mawine-ae Desktop", "Не удалось скачать прошивку:\n" + text[:1500])

    def reject(self):
        if self.dl_running:
            self._cancel_download()
            return
        super().reject()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("mawine-ae Desktop PoC")
        self.resize(1140, 820)
        self.bridge = Bridge()
        self.backend = None
        self.runner = None
        self.importer = None
        self.importing = False
        self.settings = load_settings()
        self.images_dir = resolve_images_dir(self.settings)
        try:
            os.makedirs(self.images_dir, exist_ok=True)
        except Exception:
            pass
        self.current_dir = None
        self.booted = False
        self.start_ts = None
        self.last_frame = None
        self.img_w = 540
        self.img_h = 960
        self._fb_hashes = [None, None]
        self._fb_page = 0
        self._fb_geom = None

        self._build_ui()
        self._connect_bridge()
        self.refresh_images()
        self.setAcceptDrops(True)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(90)

        QShortcut(QKeySequence("Ctrl+Q"), self, activated=self.close)
        QShortcut(QKeySequence("F5"), self, activated=self.refresh_images)
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self.save_screenshot)

    # ------------------------------------------------------------- UI
    def _panel(self):
        f = QFrame()
        f.setObjectName("panel")
        return f

    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(12)

        # left column
        left = QWidget()
        left.setFixedWidth(340)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(10)

        title = QLabel("mawine-ae")
        title.setObjectName("title")
        sub = QLabel("Linux Desktop PoC · QEMU + mawine-binderd")
        sub.setObjectName("subtitle")
        lv.addWidget(title)
        lv.addWidget(sub)

        img_panel = self._panel()
        ipv = QVBoxLayout(img_panel)
        ipv.setContentsMargins(12, 12, 12, 12)
        ipv.setSpacing(8)
        lab = QLabel("Образы Android")
        lab.setStyleSheet("font-weight: 700;")
        ipv.addWidget(lab)
        self.image_list = QListWidget()
        self.image_list.setMinimumHeight(110)
        self.image_list.currentItemChanged.connect(self._on_image_selected)
        self.image_list.itemDoubleClicked.connect(lambda _: self.start_vm())
        ipv.addWidget(self.image_list)
        row = QHBoxLayout()
        self.refresh_btn = QPushButton("Обновить")
        self.refresh_btn.clicked.connect(self.refresh_images)
        self.add_btn = QPushButton("Добавить образ…")
        self.add_btn.clicked.connect(lambda: self.add_image_dir())
        row.addWidget(self.refresh_btn)
        row.addWidget(self.add_btn)
        ipv.addLayout(row)
        self.catalog_btn = QPushButton("Каталог прошивок…")
        self.catalog_btn.clicked.connect(self.open_catalog)
        ipv.addWidget(self.catalog_btn)
        row_imp = QHBoxLayout()
        self.import_btn = QPushButton("Импорт прошивки…")
        self.import_btn.clicked.connect(lambda: self.import_firmware())
        self.settings_btn = QPushButton("Настройки…")
        self.settings_btn.clicked.connect(self.open_settings)
        row_imp.addWidget(self.import_btn, 1)
        row_imp.addWidget(self.settings_btn)
        ipv.addLayout(row_imp)
        self.info_label = QLabel("")
        self.info_label.setObjectName("info")
        self.info_label.setWordWrap(True)
        ipv.addWidget(self.info_label)
        lv.addWidget(img_panel)

        ctrl = self._panel()
        cv = QVBoxLayout(ctrl)
        cv.setContentsMargins(12, 12, 12, 12)
        cv.setSpacing(8)
        row2 = QHBoxLayout()
        self.start_btn = QPushButton("Запустить")
        self.start_btn.setObjectName("startBtn")
        self.start_btn.clicked.connect(self.start_vm)
        self.stop_btn = QPushButton("Остановить")
        self.stop_btn.setObjectName("stopBtn")
        self.stop_btn.clicked.connect(self.stop_vm)
        self.stop_btn.setEnabled(False)
        row2.addWidget(self.start_btn)
        row2.addWidget(self.stop_btn)
        cv.addLayout(row2)

        self.badge = QLabel("Остановлено")
        self.badge.setObjectName("badge")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cv.addWidget(self.badge)

        keys_lab = QLabel("Кнопки устройства")
        keys_lab.setStyleSheet("font-weight: 700; margin-top: 4px;")
        cv.addWidget(keys_lab)
        g = QGridLayout()
        g.setSpacing(6)
        for text, code, col, row in [
            ("◀ Назад", 158, 0, 0), ("⌂ Домой", 102, 1, 0),
            ("☰ Недавние", 580, 2, 0),
            ("⏻ Питание", 116, 0, 1), ("🔉 −", 114, 1, 1), ("🔊 +", 115, 2, 1),
        ]:
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, c=code: self.send_key(c))
            g.addWidget(b, row, col)
        cv.addLayout(g)

        row3 = QHBoxLayout()
        self.shot_btn = QPushButton("Скриншот… (Ctrl+S)")
        self.shot_btn.clicked.connect(self.save_screenshot)
        self.shot_btn.setEnabled(False)
        row3.addWidget(self.shot_btn)
        cv.addLayout(row3)
        lv.addWidget(ctrl)

        log_lab = QLabel("Журнал")
        log_lab.setStyleSheet("font-weight: 700;")
        lv.addWidget(log_lab)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(1200)
        self.log_view.setMinimumHeight(60)
        lv.addWidget(self.log_view, 1)
        outer.addWidget(left)

        # right: screen
        right = self._panel()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(14, 14, 14, 14)
        self.screen = ScreenView()
        self.screen.touchDown.connect(self._touch_down)
        self.screen.touchMove.connect(self._touch_move)
        self.screen.touchUp.connect(self._touch_up)
        rv.addWidget(self.screen, 1)
        outer.addWidget(right, 1)

    def _connect_bridge(self):
        self.bridge.logLine.connect(self.append_log)
        self.bridge.propChanged.connect(self._on_prop)
        self.bridge.finished.connect(self._on_backend_finished)
        self.bridge.error.connect(self._on_backend_error)
        self.bridge.started.connect(self._on_backend_started)
        self.bridge.importProgress.connect(self._on_import_progress)
        self.bridge.importDone.connect(self._on_import_done)
        self.bridge.importFailed.connect(self._on_import_failed)
        self.bridge.importCancelled.connect(self._on_import_cancelled)

    # ------------------------------------------------------------- images
    def refresh_images(self):
        cur = self.current_dir
        self.image_list.blockSignals(True)
        self.image_list.clear()
        items = []
        if os.path.isdir(self.images_dir):
            for name in sorted(os.listdir(self.images_dir)):
                d = os.path.join(self.images_dir, name)
                mf = os.path.join(d, "image.json")
                if not os.path.isfile(mf):
                    continue
                try:
                    meta = json.load(open(mf, encoding="utf-8"))
                except Exception:
                    continue
                text = meta.get("name") or meta.get("id") or name
                api = meta.get("api", "?")
                rel = meta.get("release") or ""
                label = f"{text}\nAndroid {api} · {rel} · {meta.get('abi', '')}".rstrip(" ·")
                it = QListWidgetItem(label)
                it.setData(Qt.ItemDataRole.UserRole, d)
                self.image_list.addItem(it)
                items.append((it, d))
        self.image_list.blockSignals(False)
        if items:
            sel = 0
            if cur:
                for i, (_, d) in enumerate(items):
                    if os.path.realpath(d) == os.path.realpath(cur):
                        sel = i
                        break
            self.image_list.setCurrentRow(sel)
            self._on_image_selected(self.image_list.currentItem(), None)
        else:
            self.current_dir = None
            self.info_label.setText(
                f"Нет образов в папке:\n{self.images_dir}\n\n"
                "Нажмите «Импортировать прошивку…» или перетащите готовую папку с image.json и root/ в окно.")
            self.start_btn.setEnabled(False)

    def _on_image_selected(self, item, _prev):
        if item is None:
            return
        d = item.data(Qt.ItemDataRole.UserRole)
        if self.backend is not None and self.backend.is_alive():
            return
        self.current_dir = d
        try:
            meta = json.load(open(os.path.join(d, "image.json"), encoding="utf-8"))
            s = meta.get("settings", {})
            self.img_w = int(s.get("width", 540))
            self.img_h = int(s.get("height", 960))
            self.info_label.setText(
                f"ID: {meta.get('id','?')}\n"
                f"Экран: {self.img_w}×{self.img_h} · {meta.get('abi','?')}\n"
                f"Движок: {meta.get('engine','?')} · API {meta.get('api','?')}\n"
                f"Папка образов: {self.images_dir}\nОбраз: {d}")
            self.start_btn.setEnabled(True)
        except Exception as e:
            self.info_label.setText(f"Ошибка image.json: {e}")
            self.start_btn.setEnabled(False)

    def dragEnterEvent(self, ev):
        if any(os.path.isdir(u.toLocalFile()) for u in ev.mimeData().urls()):
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        for u in ev.mimeData().urls():
            d = u.toLocalFile()
            if os.path.isdir(d):
                ev.acceptProposedAction()
                self.add_image_dir(d)
                break

    def add_image_dir(self, d=None):
        if not isinstance(d, str):
            d = QFileDialog.getExistingDirectory(self, "Выберите папку образа (с image.json)")
        if not d:
            return
        mf = os.path.join(d, "image.json")
        if not os.path.isfile(mf):
            QMessageBox.information(
                self, "mawine-ae Desktop",
                "В выбранной папке нет image.json.\n\n"
                "Сейчас GUI работает с уже подготовленными образами (каталог image.json + root/).\n"
                "Импорт прошивок zip/tar из Android-версии будет добавлен следующим шагом.")
            return
        try:
            meta = json.load(open(mf, encoding="utf-8"))
            iid = meta.get("id") or os.path.basename(d.rstrip("/"))
            os.makedirs(self.images_dir, exist_ok=True)
            dst = os.path.join(self.images_dir, iid)
            if os.path.realpath(dst) != os.path.realpath(d):
                if os.path.lexists(dst):
                    # already another image with same id
                    dst = os.path.join(self.images_dir, iid + "_" + time.strftime("%H%M%S"))
                os.symlink(os.path.abspath(d), dst)
            self.current_dir = dst
            self.refresh_images()
            QMessageBox.information(self, "mawine-ae Desktop", f"Образ добавлен: {iid}\n{dst}")
        except Exception as e:
            QMessageBox.warning(self, "mawine-ae Desktop", f"Не удалось добавить образ:\n{e}")

    def open_settings(self):
        if self.importing or (self.backend is not None and self.backend.is_alive()):
            return
        dlg = SettingsDialog(self, self.images_dir, self.settings.get("catalog_url", ""), self.settings.get("catalog_proxy", ""))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        p = dlg.path()
        self.settings["images_dir"] = p
        self.settings["catalog_url"] = dlg.catalog_url()
        self.settings["catalog_proxy"] = dlg.catalog_proxy()
        try:
            save_settings(self.settings)
        except Exception as e:
            QMessageBox.warning(self, "mawine-ae Desktop", f"Не удалось сохранить настройки:\n{e}")
            return
        changed = os.path.realpath(p) != os.path.realpath(self.images_dir)
        self.images_dir = p
        try:
            os.makedirs(self.images_dir, exist_ok=True)
        except Exception:
            pass
        if changed:
            self.current_dir = None
            self.refresh_images()
        self.append_log(f"Папка образов: {self.images_dir}")

    def open_catalog(self):
        if self.importing or (self.backend is not None and self.backend.is_alive()):
            return
        base_url = self.settings.get("catalog_url", "") or catalog_client.DEFAULT_URL
        proxy = self.settings.get("catalog_proxy", "")
        dlg = CatalogDialog(self, base_url, proxy, on_downloaded=lambda p: self.import_firmware(path=p))
        dlg.exec()

    def import_firmware(self, path=None):
        if self.importing:
            if self.importer is not None:
                self.importer.cancel = True
                if self.importer.proc is not None:
                    try: self.importer.proc.terminate()
                    except Exception: pass
                self.badge.setText("Отмена импорта…")
                self.import_btn.setEnabled(False)
            return
        if self.backend is not None and self.backend.is_alive():
            return
        if not path:
            start_dir = "/home/cat/Загрузки" if os.path.isdir("/home/cat/Загрузки") else os.path.expanduser("~/Загрузки")
            if not os.path.isdir(start_dir):
                start_dir = os.path.expanduser("~")
            path, _ = QFileDialog.getOpenFileName(
                self, "Выберите файл прошивки", start_dir,
                "Прошивки (*.zip *.tar *.md5 *.tar.md5 *.img *.ext4 *.gz *.xz *.bz2 *.7z *.pac *.sin *.rar *.win);;Все файлы (*)")
            if not path:
                return
        if not os.path.isfile(IMPORT_BIN):
            QMessageBox.critical(self, "mawine-ae Desktop",
                                 f"Не найден инструмент импорта:\n{IMPORT_BIN}\n\n"
                                 "Он входит в релизный архив linux-mawine-ae (папка importer/ и bin/mawine-import).")
            return
        try:
            os.makedirs(self.images_dir, exist_ok=True)
            sz = os.path.getsize(path)
            free = shutil.disk_usage(self.images_dir).free
            if free < sz * 2 + 256 * 1024 * 1024:
                ans = QMessageBox.question(
                    self, "mawine-ae Desktop",
                    f"Свободно {free // (1024*1024)} МБ, файл {sz // (1024*1024)} МБ.\n"
                    "Для распаковки может не хватить места. Продолжить?")
                if ans != QMessageBox.StandardButton.Yes:
                    return
        except Exception:
            pass
        self.importing = True
        self.log_view.clear()
        self.append_log(f"Импорт: {path}")
        self.append_log(f"Куда: {self.images_dir}")
        self.badge.setText("Импорт… 0%")
        self.badge.setProperty("state", "running")
        self._restyle(self.badge)
        try:
            self._import_before = set(os.listdir(self.images_dir))
        except Exception:
            self._import_before = set()
        for w in (self.start_btn, self.stop_btn, self.add_btn, self.settings_btn,
                  self.refresh_btn, self.image_list, self.catalog_btn):
            w.setEnabled(False)
        self.import_btn.setEnabled(True)
        self.import_btn.setText("Отменить импорт")
        self.importer = ImportWorker(self.images_dir, path, self.bridge)
        self.importer.start()

    def _on_import_progress(self, pct, msg):
        if not self.importing:
            return
        text = f"Импорт… {pct}%"
        if msg:
            text += f" · {msg}"
        if len(text) > 52:
            text = text[:49] + "…"
        self.badge.setText(text)

    def _finish_import_ui(self):
        self.importing = False
        self.importer = None
        self.start_btn.setEnabled(bool(self.current_dir))
        self.stop_btn.setEnabled(False)
        self.add_btn.setEnabled(True)
        self.import_btn.setEnabled(True)
        self.import_btn.setText("Импорт прошивки…")
        self.settings_btn.setEnabled(True)
        self.refresh_btn.setEnabled(True)
        self.image_list.setEnabled(True)
        self.catalog_btn.setEnabled(True)

    def _on_import_done(self, image_id):
        self._finish_import_ui()
        self.badge.setText("Импорт завершён")
        self.badge.setProperty("state", "booted")
        self._restyle(self.badge)
        self.current_dir = os.path.join(self.images_dir, image_id)
        self.refresh_images()
        self.append_log(f"Прошивка импортирована: {image_id}")
        QMessageBox.information(self, "mawine-ae Desktop",
                                f"Прошивка импортирована.\nID: {image_id}\nПапка: {self.current_dir}\n\n"
                                "Образ добавлен в список — можно запускать.")

    def _on_import_cancelled(self):
        self._finish_import_ui()
        self.badge.setText("Импорт отменён")
        self.badge.setProperty("state", "")
        self._restyle(self.badge)
        # remove partial images created by this cancelled import (only new directories)
        before = getattr(self, "_import_before", set())
        try:
            for n in os.listdir(self.images_dir):
                if n in before:
                    continue
                p = os.path.join(self.images_dir, n)
                if os.path.isdir(p) and not os.path.islink(p):
                    for root, dirs, files in os.walk(p):
                        try: os.chmod(root, 0o700)
                        except Exception: pass
                        for f in files:
                            try:
                                fp = os.path.join(root, f)
                                if not os.path.islink(fp): os.chmod(fp, 0o600)
                            except Exception: pass
                    shutil.rmtree(p, ignore_errors=True)
        except Exception:
            pass
        self.refresh_images()
        self.append_log("Импорт отменён, частичные файлы удалены.")

    def _on_import_failed(self, text):
        self._finish_import_ui()
        self.badge.setText("Ошибка импорта")
        self.badge.setProperty("state", "")
        self._restyle(self.badge)
        self.append_log("ОШИБКА ИМПОРТА:\n" + text)
        QMessageBox.critical(self, "mawine-ae Desktop", "Не удалось импортировать прошивку:\n" + text[-2500:])

    # ------------------------------------------------------------- VM control
    def start_vm(self):
        if self.backend is not None and self.backend.is_alive():
            return
        if not self.current_dir:
            return
        self.log_view.clear()
        self.booted = False
        self.start_ts = time.time()
        self.last_frame = None
        self.screen.set_active(True)
        self.screen.img = None
        self.badge.setText("Запуск…")
        self.badge.setProperty("state", "running")
        self._restyle(self.badge)
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.shot_btn.setEnabled(True)
        self.add_btn.setEnabled(False)
        self.import_btn.setEnabled(False)
        self.settings_btn.setEnabled(False)
        self.image_list.setEnabled(False)
        self.refresh_btn.setEnabled(False)
        self.backend = Backend(self.current_dir, self.bridge)
        self.backend.start()

    def stop_vm(self):
        if self.backend is None:
            return
        r = self.backend.runner
        if r is not None:
            r.stop_evt.set()
        self.badge.setText("Остановка…")
        self.badge.setProperty("state", "running")
        self._restyle(self.badge)
        self.stop_btn.setEnabled(False)

    def _on_backend_started(self):
        self.runner = self.backend.runner if self.backend else None

    def _on_backend_finished(self):
        self.runner = None
        self.booted = False
        self.screen.set_active(False)
        self.badge.setText("Остановлено")
        self.badge.setProperty("state", "")
        self._restyle(self.badge)
        self.start_btn.setEnabled(bool(self.current_dir))
        self.stop_btn.setEnabled(False)
        self.shot_btn.setEnabled(False)
        self.add_btn.setEnabled(True)
        self.import_btn.setEnabled(True)
        self.settings_btn.setEnabled(True)
        self.image_list.setEnabled(True)
        self.refresh_btn.setEnabled(True)

    def _on_backend_error(self, text):
        self.append_log("ОШИБКА:\n" + text)
        QMessageBox.critical(self, "mawine-ae Desktop", "Ошибка запуска:\n" + text[-2000:])

    def _restyle(self, w):
        w.style().unpolish(w)
        w.style().polish(w)

    # ------------------------------------------------------------- log/props/tick
    def append_log(self, line):
        self.log_view.appendPlainText(line)
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _on_prop(self, k, v):
        if k in ("sys.boot_completed", "dev.bootcomplete", "boot.sfbootcomplete") and v == "1":
            if not self.booted:
                self.booted = True
                dt = int(time.time() - self.start_ts) if self.start_ts else 0
                self.badge.setText(f"Система загружена · {dt} с")
                self.badge.setProperty("state", "booted")
                self._restyle(self.badge)

    def _tick(self):
        r = self.runner
        if r is None:
            return
        if not self.booted and self.start_ts and self.badge.text().startswith("Запуск"):
            self.badge.setText(f"Запуск… {int(time.time() - self.start_ts)} с")
        fb = os.path.join(r.root, "dev/graphics/fb0")
        try:
            # QEMU guest_fb.c publishes the actual pixel format chosen by the guest (fb.info);
            # without it keep the old defaults: N64 = RGBA8888, others = RGB565.
            bpp, fmt, stride = (4, 1, self.img_w * 4) if getattr(r, "n64", False) else (2, 0, self.img_w * 2)
            try:
                import struct
                with open(os.path.join(r.root, "dev/graphics/fb.info"), "rb") as f:
                    b = f.read(16)
                if len(b) == 16:
                    magic, ibpp, ifmt, istride = struct.unpack("<4I", b)
                    if magic == 0x4e494246 and ibpp in (16, 32):
                        bpp = ibpp // 8; fmt = ifmt; stride = istride or self.img_w * bpp
            except Exception:
                pass
            page_sz = stride * self.img_h
            geom = (bpp, fmt, stride)
            if geom != self._fb_geom:
                self._fb_geom = geom; self._fb_hashes = [None, None]; self._fb_page = 0
            with open(fb, "rb") as f:
                data = f.read(page_sz * 2)
            if len(data) < page_sz:
                return
            n_pages = len(data) // page_sz
            # Some guests (32-bit legacy framebuffers, recovery) draw into two pages and flip between them;
            # follow the page whose content changed most recently (the same rule as GuestScreen on Android).
            if not getattr(r, "n64", False) and n_pages >= 2:
                first = self._fb_hashes == [None, None]
                hashes = []; changed = []
                for pg in range(2):
                    chunk = data[pg * page_sz:(pg + 1) * page_sz]
                    h = 0
                    for i in range(0, page_sz - 4, 4096):
                        h = (h * 31 + int.from_bytes(chunk[i:i + 4], "little")) & 0xffffffffffffffff
                    hashes.append(h)
                    if self._fb_hashes[pg] != h:
                        changed.append(pg)
                if first:
                    z0 = any(data[:page_sz]); z1 = any(data[page_sz:2 * page_sz])
                    self._fb_page = 0 if z0 or not z1 else 1
                elif changed:
                    nz = [pg for pg in changed if any(data[pg * page_sz:(pg + 1) * page_sz])]
                    self._fb_page = (nz or changed)[-1]
                self._fb_hashes = hashes
                page = self._fb_page
            else:
                page = 0
            frame = data[page * page_sz:(page + 1) * page_sz]
            if any(frame):
                if bpp == 4:
                    qfmt = QImage.Format.Format_RGBA8888 if fmt != 2 else QImage.Format.Format_ARGB32
                else:
                    qfmt = QImage.Format.Format_RGB16
                img = QImage(frame, self.img_w, self.img_h, stride, qfmt).copy()
                self.last_frame = img
                self.screen.set_frame(img, self.img_w, self.img_h)
        except Exception:
            pass

    # ------------------------------------------------------------- input
    def _input(self):
        r = self.runner
        if r is None or r.input is None:
            return None
        return r.input

    def _touch_down(self, x, y):
        inp = self._input()
        if inp:
            try: inp.touch([(1, x, y)])
            except Exception: pass

    def _touch_move(self, x, y):
        inp = self._input()
        if inp:
            try: inp.touch([(1, x, y)])
            except Exception: pass

    def _touch_up(self):
        inp = self._input()
        if inp:
            try: inp.touch([])
            except Exception: pass

    def send_key(self, code):
        inp = self._input()
        if inp:
            try: inp.press(code)
            except Exception: pass

    # ------------------------------------------------------------- screenshot
    def save_screenshot(self):
        if self.last_frame is None:
            QMessageBox.information(self, "mawine-ae Desktop", "Кадр ещё не получен.")
            return
        os.makedirs(SHOTS_DIR, exist_ok=True)
        iid = os.path.basename(self.current_dir.rstrip("/")) if self.current_dir else "image"
        default = os.path.join(SHOTS_DIR, f"{iid}_{time.strftime('%Y%m%d_%H%M%S')}.png")
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить скриншот", default, "PNG (*.png)")
        if not path:
            return
        if not path.lower().endswith(".png"):
            path += ".png"
        if self.last_frame.save(path, "PNG"):
            self.append_log(f"Скриншот сохранён: {path}")
        else:
            QMessageBox.warning(self, "mawine-ae Desktop", "Не удалось сохранить скриншот.")

    # ------------------------------------------------------------- close
    def closeEvent(self, ev):
        if self.importer is not None and self.importer.is_alive():
            self.importer.cancel = True
            if self.importer.proc is not None:
                try: self.importer.proc.terminate()
                except Exception: pass
            self.importer.join(timeout=4)
        if self.backend is not None and self.backend.is_alive():
            r = self.backend.runner
            if r is not None:
                r.stop_evt.set()
            self.backend.join(timeout=6)
        ev.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("mawine-ae Desktop")
    app.setStyleSheet(STYLE)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
