#!/usr/bin/env python3
"""mawine-ae Desktop — Linux PoC GUI.

Own Qt (PyQt6) frontend around runner.py: lists images, boots the selected
Android tree on our QEMU + mawine-binderd stack, streams the guest framebuffer,
forwards mouse touches and hardware buttons, saves screenshots.
"""
import json
import os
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

from PyQt6.QtCore import Qt, QObject, QTimer, QPoint, pyqtSignal
from PyQt6.QtGui import QImage, QPixmap, QPainter, QColor, QFont, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QLabel, QPushButton, QListWidget,
    QListWidgetItem, QVBoxLayout, QHBoxLayout, QGridLayout, QSplitter,
    QPlainTextEdit, QFileDialog, QMessageBox, QFrame, QSizePolicy,
)

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
IMAGES_DIR = os.path.join(ROOT_DIR, "images")
SHOTS_DIR = os.path.join(ROOT_DIR, "screenshots")
sys.path.insert(0, ROOT_DIR)
import runner as runner_mod  # noqa: E402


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


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("mawine-ae Desktop PoC")
        self.resize(1120, 780)
        self.bridge = Bridge()
        self.backend = None
        self.runner = None
        self.current_dir = None
        self.booted = False
        self.start_ts = None
        self.last_frame = None
        self.img_w = 540
        self.img_h = 960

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
        left.setFixedWidth(330)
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
        self.image_list.setMinimumHeight(130)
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

    # ------------------------------------------------------------- images
    def refresh_images(self):
        cur = self.current_dir
        self.image_list.blockSignals(True)
        self.image_list.clear()
        items = []
        if os.path.isdir(IMAGES_DIR):
            for name in sorted(os.listdir(IMAGES_DIR)):
                d = os.path.join(IMAGES_DIR, name)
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
            self.info_label.setText("Нет образов. Нажмите «Добавить образ…» или перетащите папку с image.json и root/ в окно.")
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
                f"Папка: {d}")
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
            os.makedirs(IMAGES_DIR, exist_ok=True)
            dst = os.path.join(IMAGES_DIR, iid)
            if os.path.realpath(dst) != os.path.realpath(d):
                if os.path.lexists(dst):
                    # already another image with same id
                    dst = os.path.join(IMAGES_DIR, iid + "_" + time.strftime("%H%M%S"))
                os.symlink(os.path.abspath(d), dst)
            self.current_dir = dst
            self.refresh_images()
            QMessageBox.information(self, "mawine-ae Desktop", f"Образ добавлен: {iid}\n{dst}")
        except Exception as e:
            QMessageBox.warning(self, "mawine-ae Desktop", f"Не удалось добавить образ:\n{e}")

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
            with open(fb, "rb") as f:
                data = f.read(self.img_w * self.img_h * 2)
            if len(data) == self.img_w * self.img_h * 2 and any(data):
                img = QImage(data, self.img_w, self.img_h, self.img_w * 2, QImage.Format.Format_RGB16).copy()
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
