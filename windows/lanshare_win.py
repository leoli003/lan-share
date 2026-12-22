#!/usr/bin/env python3
"""lan-share Windows client (PySide6 / Qt for a modern dark UI).

Modes
  LanShare.exe                -> open the list window
  LanShare.exe <file> [...]   -> upload those files and exit (drag files onto the exe icon)

Talks to the lan-share server on one of the built-in LAN addresses and picks
whichever answers first (home LAN or EasyTier virtual network).
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse

from PySide6.QtCore import Qt, Signal, QTimer, QPoint, QPointF, QRectF
from PySide6.QtGui import QFont, QCursor, QAction, QColor, QPainter, QPen, QPolygonF, QIcon
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QFrame, QLineEdit, QTextEdit, QDialog, QMessageBox,
    QFileDialog, QProgressBar, QMenu,
)

APP_NAME = "LanShare"
try:
    from _ver import VERSION  # single source of truth, bumped per release
except Exception:  # pragma: no cover - only if the module is missing
    VERSION = "1.2"

# Server addresses, tried in order.  LAN first, EasyTier second.
SERVERS = ["192.168.1.88:8090", "10.91.66.88:8090"]
PROBE_TIMEOUT = 1.5
CHUNK = 512 * 1024

def resource_path(name: str) -> str:
    """Path to a bundled resource, works both from source and one-file exe."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


LOG_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "LanShare")
LOG_FILE = os.path.join(LOG_DIR, "client.log")


def log(msg: str):
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def human_size(n: float | None) -> str:
    if not n:
        return "-"
    x = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if x < 1024 or unit == "TB":
            return f"{x:.0f} {unit}" if unit == "B" else f"{x:.1f} {unit}"
        x /= 1024.0
    return "-"


def fmt_time(ts: float) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(ts))


class ServerError(Exception):
    pass


def _ver_tuple(v: str) -> tuple:
    parts = []
    for part in str(v).replace("-", ".").split("."):
        m = re.match(r"\d+", part)
        parts.append(int(m.group(0)) if m else 0)
    return tuple(parts) or (0,)


def is_newer(remote: str, local: str) -> bool:
    return _ver_tuple(remote) > _ver_tuple(local)


def download_and_verify(client: "Client", info: dict, progress=None) -> str:
    """Download the published Windows build and verify its sha256."""
    ver = str(info.get("version") or "0")
    tmp = os.path.join(tempfile.gettempdir(), f"LanShare-{ver}.exe")
    client.download_url("/download/windows", tmp, progress)
    want = (info.get("sha256") or "").lower()
    if want:
        h = hashlib.sha256()
        with open(tmp, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
        if h.hexdigest().lower() != want:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise ServerError("下载校验失败（sha256 不匹配）")
    return tmp


def self_replace(new_exe: str) -> bool:
    """Swap the running (frozen) exe for new_exe and relaunch it, then exit."""
    if not getattr(sys, "frozen", False):
        log("self_replace skipped: not running as a frozen exe")
        return False
    old_exe = os.path.abspath(sys.executable)
    bat = os.path.join(tempfile.gettempdir(), "lanshare_update.bat")
    script = (
        "@echo off\r\n"
        "setlocal\r\n"
        "ping -n 3 127.0.0.1 >nul\r\n"
        f'set "NEW={new_exe}"\r\n'
        f'set "OLD={old_exe}"\r\n'
        "for /l %%i in (1,1,60) do (\r\n"
        '  move /Y "%NEW%" "%OLD%" >nul 2>&1 && goto done\r\n'
        "  ping -n 2 127.0.0.1 >nul\r\n"
        ")\r\n"
        ":done\r\n"
        "ping -n 4 127.0.0.1 >nul\r\n"
        'start "" "%OLD%"\r\n'
        'del "%~f0"\r\n'
    )
    try:
        with open(bat, "w", encoding="mbcs", errors="replace", newline="") as fh:
            fh.write(script)
    except LookupError:
        with open(bat, "w", encoding="utf-8", errors="replace", newline="") as fh:
            fh.write(script)
    creation = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    # A onefile PyInstaller app exports _PYI_* variables that make a child process
    # reuse the parent's extraction dir.  These would be inherited by the relaunched
    # exe, which then looks in the old (already deleted) _MEI folder and dies with
    # "Failed to load Python DLL".  Strip them from the environment we spawn with.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("_PYI_")}
    # Redirect std handles to DEVNULL: a windowed (console-less) exe has no valid
    # std handles, and if cmd inherits them it can fail before running the batch.
    subprocess.Popen(
        ["cmd", "/c", bat],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation,
        close_fds=True,
        env=env,
    )
    log(f"self_replace: scheduled swap {new_exe} -> {old_exe}, exiting")
    return True


class Client:
    """Thin HTTP client that fails over between the built-in server addresses."""

    def __init__(self):
        self.base: str | None = None  # e.g. "192.168.1.88:8090"

    # -- low level ---------------------------------------------------------
    @staticmethod
    def _split(base: str):
        host, _, port = base.rpartition(":")
        return host, int(port)

    def _request(self, method: str, path: str, body: bytes | None = None,
                 headers: dict | None = None, timeout: float = 20.0):
        last = None
        candidates = [self.base] + [s for s in SERVERS if s != self.base] if self.base else list(SERVERS)
        for base in candidates:
            if not base:
                continue
            host, port = self._split(base)
            conn = None
            try:
                conn = http.client.HTTPConnection(host, port, timeout=timeout)
                conn.request(method, path, body=body, headers=headers or {})
                resp = conn.getresponse()
                data = resp.read()
                if resp.status >= 400:
                    raise ServerError(f"HTTP {resp.status}: {data[:200]!r}")
                self.base = base
                return json.loads(data.decode("utf-8")) if data else {}
            except ServerError:
                raise
            except Exception as exc:  # noqa: BLE001
                last = exc
                log(f"request {method} {path} via {base} failed: {exc}")
                continue
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        raise ServerError(f"无法连接服务端（{' / '.join(SERVERS)}）：{last}")

    # -- api ---------------------------------------------------------------
    def health(self, timeout: float = PROBE_TIMEOUT) -> bool:
        try:
            r = self._request("GET", "/api/health", timeout=timeout)
            return bool(r.get("ok"))
        except Exception:
            return False

    def list_items(self, limit: int = 200) -> list[dict]:
        r = self._request("GET", f"/api/items?limit={limit}")
        return r.get("items", [])

    def version_info(self, timeout: float = 5.0) -> dict:
        return self._request("GET", "/api/version", timeout=timeout)

    def download_url(self, path: str, dest_path: str, progress=None):
        """Stream any server path (e.g. /download/windows) into dest_path."""
        last = None
        bases = [self.base] if self.base else list(SERVERS)
        for base in bases:
            host, port = self._split(base)
            conn = None
            try:
                conn = http.client.HTTPConnection(host, port, timeout=120)
                conn.request("GET", path)
                resp = conn.getresponse()
                if resp.status >= 400:
                    raise ServerError(f"HTTP {resp.status}")
                total = int(resp.getheader("Content-Length") or 0)
                done = 0
                with open(dest_path, "wb") as fh:
                    while True:
                        block = resp.read(CHUNK)
                        if not block:
                            break
                        fh.write(block)
                        done += len(block)
                        if progress:
                            progress(done, total)
                self.base = base
                return dest_path
            except ServerError:
                raise
            except Exception as exc:  # noqa: BLE001
                last = exc
                log(f"download_url {path} via {base} failed: {exc}")
                continue
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        raise ServerError(f"下载失败：{last}")

    def upload_file(self, path: str, progress=None):
        """Single-shot streaming upload. progress(bytes_sent, total)."""
        name = os.path.basename(path)
        total = os.path.getsize(path)
        headers = {
            "Content-Length": str(total),
            "X-Filename": urllib.parse.quote(name, safe=""),
            "X-Src": "win",
            "Content-Type": "application/octet-stream",
        }
        last = None
        bases = [self.base] if self.base else list(SERVERS)
        for base in bases:
            host, port = self._split(base)
            conn = None
            try:
                conn = http.client.HTTPConnection(host, port, timeout=60)
                conn.putrequest("POST", "/api/upload", skip_accept_encoding=True)
                for k, v in headers.items():
                    conn.putheader(k, v)
                conn.endheaders()
                sent = 0
                with open(path, "rb") as fh:
                    while True:
                        block = fh.read(CHUNK)
                        if not block:
                            break
                        conn.send(block)
                        sent += len(block)
                        if progress:
                            progress(sent, total)
                resp = conn.getresponse()
                data = resp.read()
                if resp.status >= 400:
                    raise ServerError(f"HTTP {resp.status}: {data[:200]!r}")
                self.base = base
                return json.loads(data.decode("utf-8"))
            except ServerError:
                raise
            except Exception as exc:  # noqa: BLE001
                last = exc
                log(f"upload {name} via {base} failed: {exc}")
                continue
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        raise ServerError(f"上传失败：{last}")

    def delete_item(self, item_id: str):
        return self._request("DELETE", f"/api/items/{item_id}")

    def download_item(self, item_id: str, dest_path: str, progress=None):
        last = None
        bases = [self.base] if self.base else list(SERVERS)
        for base in bases:
            host, port = self._split(base)
            conn = None
            try:
                conn = http.client.HTTPConnection(host, port, timeout=60)
                conn.request("GET", f"/api/items/{item_id}/download")
                resp = conn.getresponse()
                if resp.status >= 400:
                    raise ServerError(f"HTTP {resp.status}")
                total = int(resp.getheader("Content-Length") or 0)
                done = 0
                with open(dest_path, "wb") as fh:
                    while True:
                        block = resp.read(CHUNK)
                        if not block:
                            break
                        fh.write(block)
                        done += len(block)
                        if progress:
                            progress(done, total)
                self.base = base
                return dest_path
            except ServerError:
                raise
            except Exception as exc:  # noqa: BLE001
                last = exc
                log(f"download {item_id} via {base} failed: {exc}")
                continue
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        raise ServerError(f"下载失败：{last}")

    def add_text(self, text: str, title: str = ""):
        payload = json.dumps({"text": text, "title": title, "src": "win"}).encode("utf-8")
        return self._request("POST", "/api/text", body=payload,
                             headers={"Content-Type": "application/json"})




# ============================================================== Qt UI ========

QSS = """
* { font-family: "Segoe UI", "Microsoft YaHei UI", "Segoe UI Emoji", sans-serif;
    font-size: 10.5pt; color: #EAF0F8; }
QWidget#root { background: #0E1116; }
QLabel { background: transparent; }
QLabel#title { font-size: 23pt; font-weight: 800; color: #F2F6FC; }
QLabel#sub { color: #8A94A6; font-size: 9.5pt; }
QLabel#hint { color: #5B6472; font-size: 9pt; }
QLabel#empty { color: #5B6472; font-size: 11pt; }
QLabel#dropbanner { background: #16223a; border: 1px dashed #5B8CFF;
    border-radius: 12px; padding: 16px; color: #A9C1FF; font-weight: 700; font-size: 11pt; }
QPushButton { background: #171C24; border: 1px solid #242C38; border-radius: 10px;
    padding: 7px 16px; color: #DCE3EE; }
QPushButton:hover { background: #202836; border-color: #2E3846; }
QPushButton:pressed { background: #151A22; }
QPushButton#accent { background: #5B8CFF; border: 1px solid #5B8CFF; color: #0B0F16; font-weight: 700; }
QPushButton#accent:hover { background: #7AA0FF; border-color: #7AA0FF; }
QPushButton#accent:pressed { background: #4A7BEE; }
QPushButton#danger { color: #FF6B6B; border-color: #33262B; }
QPushButton#danger:hover { background: #2A1B20; border-color: #5A2A33; color: #FF8A8A; }
QFrame#card { background: #171C24; border: 1px solid #242C38; border-radius: 14px; }
QFrame#card:hover { background: #1B2130; border-color: #313C4C; }
QFrame#card[selected="true"] { border: 1px solid #5B8CFF; background: #182134; }
QLabel#cardtitle { font-size: 11pt; font-weight: 600; color: #EAF0F8; }
QLabel#cardmeta { color: #8A94A6; font-size: 9pt; }
QLabel#chev { color: #4A5260; font-size: 18pt; }
QScrollArea { border: none; background: transparent; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #2A333F; border-radius: 5px; min-height: 32px; }
QScrollBar::handle:vertical:hover { background: #3A4655; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QLineEdit, QTextEdit { background: #10151C; border: 1px solid #242C38; border-radius: 8px;
    padding: 8px 10px; selection-background-color: #5B8CFF; selection-color: #0B0F16; }
QLineEdit:focus, QTextEdit:focus { border-color: #5B8CFF; }
QDialog { background: #0E1116; }
QMenu { background: #171C24; border: 1px solid #242C38; padding: 6px; }
QMenu::item { padding: 8px 22px; border-radius: 6px; }
QMenu::item:selected { background: #5B8CFF; color: #0B0F16; }
QProgressBar { background: #171C24; border: none; border-radius: 6px; height: 8px; }
QProgressBar::chunk { background: #5B8CFF; border-radius: 6px; }
QPushButton#tick { background: #10151C; border: 1px solid #334052; border-radius: 7px;
    padding: 0; color: #0B0F16; font-size: 9pt; font-weight: 700; }
QPushButton#tick:hover { border-color: #5B8CFF; }
QPushButton#tick:checked { background: #5B8CFF; border-color: #5B8CFF; color: #0B0F16; }
"""


def _dark_title(hwnd: int):
    try:
        import ctypes
        v = ctypes.c_int(1)
        for attr in (20, 19):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:
        pass


class DarkBox(QMessageBox):
    """Message box whose native title bar is dark too, matching the app."""

    def __init__(self, parent, icon, text: str):
        super().__init__(parent)
        self.setIcon(icon)
        self.setWindowTitle(APP_NAME)
        self.setText(text)

    def showEvent(self, e):
        super().showEvent(e)
        _dark_title(int(self.winId()))


def _message(parent, icon, text: str):
    box = DarkBox(parent, icon, text)
    box.addButton("确定", QMessageBox.AcceptRole)
    box.exec()


def _info(parent, text: str):
    _message(parent, QMessageBox.Information, text)


def _warn(parent, text: str):
    _message(parent, QMessageBox.Warning, text)


def _err(parent, text: str):
    _message(parent, QMessageBox.Critical, text)


def _confirm(parent, text: str) -> bool:
    box = DarkBox(parent, QMessageBox.Question, text)
    yes = box.addButton("确定", QMessageBox.AcceptRole)
    box.addButton("取消", QMessageBox.RejectRole)
    box.setDefaultButton(yes)
    box.exec()
    return box.clickedButton() is yes


def _meta(it: dict) -> str:
    parts = []
    if it.get("kind") == "text":
        parts.append("文字")
    else:
        parts.append(human_size(it.get("size")))
    parts.append(fmt_time(it.get("created_at") or 0))
    src = it.get("src") or ""
    if src:
        parts.append(src)
    return "  ·  ".join(parts)


class TickBox(QPushButton):
    """Small rounded checkbox drawn by hand (no glyph/font dependency)."""

    def __init__(self, checked: bool = False):
        super().__init__()
        self.setObjectName("tick")
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(24, 24)
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self.setStyleSheet("background: transparent; border: none;")
        self._hover = False

    def enterEvent(self, e):
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(1.5, 1.5, self.width() - 3, self.height() - 3)
        if self.isChecked():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#5B8CFF"))
            p.drawRoundedRect(r, 7, 7)
            pen = QPen(QColor("#0B0F16"), 2.4)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawPolyline(QPolygonF([QPointF(6.9, 12.5), QPointF(10.5, 16.1), QPointF(17.3, 8.5)]))
        else:
            p.setPen(QPen(QColor("#5B8CFF" if self._hover else "#334052"), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r, 7, 7)
        p.end()


class Card(QFrame):
    clicked = Signal(str)
    activated = Signal(str)
    context = Signal(str, object)
    toggled = Signal(str, bool)

    def __init__(self, it: dict, check_mode: bool = False, checked: bool = False):
        super().__init__()
        self.item = it
        self.setObjectName("card")
        self.setProperty("selected", False)
        self.setCursor(QCursor(Qt.PointingHandCursor))
        self.setMinimumHeight(66)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 12, 12, 12)
        lay.setSpacing(12)

        self.check = TickBox(checked)
        self.check.setVisible(check_mode)
        self.check.toggled.connect(lambda on: self.toggled.emit(self.item["id"], on))
        lay.addWidget(self.check)

        is_text = it.get("kind") == "text"
        badge = QLabel("📝" if is_text else "📄")
        badge.setFixedSize(44, 44)
        badge.setAlignment(Qt.AlignCenter)
        badge.setStyleSheet(
            "font-size:15pt; border-radius:12px; background:%s;"
            % ("#2A2350" if is_text else "#1C2A4A"))
        lay.addWidget(badge)

        col = QVBoxLayout()
        col.setSpacing(3)
        title = QLabel(it.get("name") or "(未命名)")
        title.setObjectName("cardtitle")
        meta = QLabel(_meta(it))
        meta.setObjectName("cardmeta")
        col.addWidget(title)
        col.addWidget(meta)
        lay.addLayout(col, 1)

        self.chev = QLabel("›")
        self.chev.setObjectName("chev")
        self.chev.setVisible(not check_mode)
        lay.addWidget(self.chev)

    def set_check_mode(self, on: bool, checked: bool | None = None):
        self.chev.setVisible(not on)
        self.check.blockSignals(True)
        if checked is not None:
            self.check.setChecked(checked)
        self.check.blockSignals(False)
        self.check.setVisible(on)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clicked.emit(self.item["id"])
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        self.activated.emit(self.item["id"])

    def contextMenuEvent(self, e):
        self.context.emit(self.item["id"], e.globalPos())


class MainWindow(QWidget):
    status_sig = Signal(str)
    items_sig = Signal(list)
    upload_done_sig = Signal(int, list)
    error_sig = Signal(str)
    info_sig = Signal(str)
    update_avail_sig = Signal(dict)
    update_done_sig = Signal(object, object)

    def __init__(self):
        super().__init__()
        self.client = Client()
        self.items: list[dict] = []
        self.cards: dict[str, Card] = {}
        self.selected_id = None
        self.select_mode = False
        self.checked: set[str] = set()
        self.busy = False
        self._refreshing = False
        self._last_sig = ""

        self.setObjectName("root")
        self.setWindowTitle(f"{APP_NAME} {VERSION}")
        self.resize(940, 620)
        self.setMinimumSize(720, 480)
        self.setAcceptDrops(True)
        self.setStyleSheet(QSS)

        self._build()

        self.status_sig.connect(self._set_status)
        self.items_sig.connect(self._on_items)
        self.upload_done_sig.connect(self._on_upload_done)
        self.error_sig.connect(lambda m: _err(self, m))
        self.info_sig.connect(lambda m: _info(self, m))
        self.update_avail_sig.connect(self._show_update_available)
        self.update_done_sig.connect(self._finish_update)

        QTimer.singleShot(0, self.refresh)
        QTimer.singleShot(700, self._dark_titlebar)
        QTimer.singleShot(1500, self._auto_check_update)
        self._timer = QTimer(self)
        self._timer.timeout.connect(lambda: self.refresh(silent=True))
        self._timer.start(5000)

    # -- build ------------------------------------------------------------
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 12)
        root.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        title = QLabel("LanShare")
        title.setObjectName("title")
        self.status = QLabel("正在查找服务端…")
        self.status.setObjectName("sub")
        tcol.addWidget(title)
        tcol.addWidget(self.status)
        hdr.addLayout(tcol)
        hdr.addStretch(1)
        self.btn_update = QPushButton("更新")
        self.btn_update.clicked.connect(self.on_check_update)
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.setObjectName("accent")
        self.btn_refresh.clicked.connect(lambda: self.refresh())
        hdr.addWidget(self.btn_update)
        hdr.addWidget(self.btn_refresh)
        root.addLayout(hdr)

        self.drop_banner = QLabel("松开鼠标即可上传到局域网")
        self.drop_banner.setObjectName("dropbanner")
        self.drop_banner.setAlignment(Qt.AlignCenter)
        self.drop_banner.hide()
        root.addWidget(self.drop_banner)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setAcceptDrops(False)
        holder = QWidget()
        holder.setAcceptDrops(False)
        self.listlay = QVBoxLayout(holder)
        self.listlay.setContentsMargins(2, 2, 2, 2)
        self.listlay.setSpacing(10)
        self.listlay.addStretch(1)
        scroll.setWidget(holder)
        root.addWidget(scroll, 1)

        brow = QHBoxLayout()
        brow.setSpacing(8)
        self.btn_upload = QPushButton("上传文件")
        self.btn_upload.setObjectName("accent")
        self.btn_upload.clicked.connect(self.on_upload)
        b_new = QPushButton("新建文字")
        b_new.clicked.connect(self.on_new_text)
        self.btn_dl = QPushButton("下载 / 查看")
        self.btn_dl.clicked.connect(self.on_download)
        self.btn_copy = QPushButton("复制文字")
        self.btn_copy.clicked.connect(self.on_copy_text)
        self.btn_sel = QPushButton("全选")
        self.btn_sel.clicked.connect(self.on_toggle_select_all)
        b_del = QPushButton("删除")
        b_del.setObjectName("danger")
        b_del.clicked.connect(self.on_delete)
        for b in (self.btn_upload, b_new, self.btn_dl, self.btn_copy, self.btn_sel, b_del):
            b.setMinimumHeight(36)
            b.setCursor(QCursor(Qt.PointingHandCursor))
            brow.addWidget(b)
        brow.addStretch(1)
        root.addLayout(brow)

        hint = QLabel("拖文件到窗口内即可上传 · 双击条目下载 / 查看 · 右键更多操作 · 点「全选」勾选批量删除")
        hint.setObjectName("hint")
        root.addWidget(hint)

    def _dark_titlebar(self):
        _dark_title(int(self.winId()))

    # -- drag & drop ------------------------------------------------------
    def dragEnterEvent(self, e):
        md = e.mimeData()
        if md.hasUrls() and any(u.isLocalFile() for u in md.urls()):
            e.acceptProposedAction()
            self.drop_banner.show()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self.drop_banner.hide()

    def dropEvent(self, e):
        self.drop_banner.hide()
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        files = [p for p in paths if os.path.isfile(p)]
        folders = [p for p in paths if os.path.isdir(p)]
        if not files and folders:
            _info(self, "暂不支持拖入文件夹，请拖文件。")
            return
        if files:
            self._upload_paths(files)
        e.acceptProposedAction()

    # -- helpers ----------------------------------------------------------
    def _set_status(self, text: str):
        self.status.setText(text)

    def _select(self, item_id):
        self.selected_id = item_id
        for cid, c in self.cards.items():
            c.setProperty("selected", cid == item_id)
            c.style().unpolish(c)
            c.style().polish(c)

    def _selected(self) -> dict | None:
        if not self.selected_id:
            return None
        for it in self.items:
            if it.get("id") == self.selected_id:
                return it
        return None

    # -- multi-select ------------------------------------------------------
    def _on_card_click(self, item_id):
        if self.select_mode:
            c = self.cards.get(item_id)
            if c is not None:
                c.check.toggle()
        else:
            self._select(item_id)

    def _on_card_toggled(self, item_id, on):
        if on:
            self.checked.add(item_id)
        else:
            self.checked.discard(item_id)
        self._update_select_status()

    def _update_select_status(self):
        if self.select_mode:
            self._set_status(f"已选 {len(self.checked)} / {len(self.items)} 条  ·  勾选后点「删除」")

    def on_toggle_select_all(self):
        if self.select_mode:
            self._exit_select_mode()
            return
        if not self.items:
            _info(self, "列表是空的")
            return
        self.select_mode = True
        self.checked = {it["id"] for it in self.items}
        self.btn_sel.setText("取消全选")
        for cid, c in self.cards.items():
            c.set_check_mode(True, cid in self.checked)
        self._update_select_status()

    def _exit_select_mode(self):
        self.select_mode = False
        self.checked.clear()
        self.btn_sel.setText("全选")
        for c in self.cards.values():
            c.set_check_mode(False, False)
        self._set_status(f"已连接 {self.client.base}   ·   {len(self.items)} 条")

    def _clear_cards(self):
        while self.listlay.count():
            item = self.listlay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self.cards.clear()

    def _render(self, items: list[dict]):
        self.items = items
        sig = "|".join(f"{i.get('id')}:{i.get('created_at')}" for i in items)
        if sig == self._last_sig:
            return
        self._last_sig = sig
        self._clear_cards()
        if not items:
            empty = QLabel("这里还空着 —— 拖文件进来，或点下方「上传文件 / 新建文字」")
            empty.setObjectName("empty")
            empty.setAlignment(Qt.AlignCenter)
            self.listlay.addWidget(empty)
            self.listlay.addStretch(1)
            return
        if self.select_mode:
            live = {i.get("id") for i in items}
            self.checked &= live
        for it in items:
            iid = it["id"]
            card = Card(it, check_mode=self.select_mode, checked=iid in self.checked)
            card.clicked.connect(self._on_card_click)
            card.toggled.connect(self._on_card_toggled)
            card.activated.connect(self._on_card_activated)
            card.context.connect(self._on_card_context)
            if iid == self.selected_id:
                card.setProperty("selected", True)
            self.cards[iid] = card
            self.listlay.addWidget(card)
        self.listlay.addStretch(1)
        self._update_select_status()

    def _on_card_activated(self, item_id):
        if self.select_mode:
            return
        self._select(item_id)
        self.on_download()

    def _on_card_context(self, item_id, gpos):
        self._select(item_id)
        it = self._selected()
        if not it:
            return
        menu = QMenu(self)
        if it.get("kind") == "text":
            a_copy = menu.addAction("复制文字")
            a_copy.triggered.connect(self.on_copy_text)
            a_view = menu.addAction("查看")
            a_view.triggered.connect(self.on_download)
        else:
            a_dl = menu.addAction("下载")
            a_dl.triggered.connect(self.on_download)
        menu.addSeparator()
        a_del = menu.addAction("删除")
        a_del.triggered.connect(self.on_delete)
        menu.exec(gpos)

    # -- list refresh -----------------------------------------------------
    def _on_items(self, items):
        self._refreshing = False
        self._render(items)
        if self.select_mode:
            self._update_select_status()
        else:
            self._set_status(f"已连接 {self.client.base}   ·   {len(items)} 条")

    def refresh(self, silent: bool = False):
        if self._refreshing:
            return
        self._refreshing = True
        if not silent:
            self._set_status("正在查找服务端…")

        def work():
            try:
                if not self.client.health():
                    raise ServerError("服务端无法访问")
                items = self.client.list_items()
                self.items_sig.emit(items)
            except Exception as exc:  # noqa: BLE001
                self._refreshing = False
                self.status_sig.emit(f"未连接：{exc}")

        threading.Thread(target=work, daemon=True).start()

    # -- upload -----------------------------------------------------------
    def on_upload(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "选择要上传的文件")
        if paths:
            self._upload_paths(paths)

    def _upload_paths(self, paths: list[str]):
        if self.busy:
            _info(self, "正在处理上一个任务，请稍候")
            return
        self.busy = True
        self._set_status(f"正在上传 {len(paths)} 个文件…")

        def work():
            ok, fail = 0, []
            for p in paths:
                name = os.path.basename(p)
                try:
                    self.client.upload_file(
                        p, progress=lambda d, t, n=name: self.status_sig.emit(
                            f"上传 {n}  {int(100 * d / t) if t else 0}%"))
                    ok += 1
                except Exception as exc:  # noqa: BLE001
                    log(f"upload failed {p}: {exc}")
                    fail.append(f"{name}：{exc}")
            self.upload_done_sig.emit(ok, fail)

        threading.Thread(target=work, daemon=True).start()

    def _on_upload_done(self, ok: int, fail: list):
        self.busy = False
        if fail:
            _warn(self, f"成功 {ok} 个，失败 {len(fail)} 个：\n\n" + "\n".join(fail[:6]))
        else:
            self._set_status(f"已上传 {ok} 个文件")
        self.refresh(silent=True)

    # -- new text ---------------------------------------------------------
    def on_new_text(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("新建文字")
        dlg.resize(560, 420)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(16, 16, 16, 16)
        v.setSpacing(8)
        v.addWidget(QLabel("标题（可选）"))
        title = QLineEdit()
        v.addWidget(title)
        v.addWidget(QLabel("内容"))
        body = QTextEdit()
        v.addWidget(body, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("取消")
        send = QPushButton("发送")
        send.setObjectName("accent")
        cancel.clicked.connect(dlg.reject)
        row.addWidget(cancel)
        row.addWidget(send)
        v.addLayout(row)

        def submit():
            text = body.toPlainText().strip()
            if not text:
                _info(dlg, "内容不能为空")
                return
            t = title.text().strip()
            dlg.accept()
            self._post_text(text, t)

        send.clicked.connect(submit)
        dlg.exec()

    def _post_text(self, text: str, title: str):
        self._set_status("正在发送文字…")

        def work():
            try:
                self.client.add_text(text, title)
                self.status_sig.emit("已新建文字")
                self.items_sig.emit(self.client.list_items())
            except Exception as exc:  # noqa: BLE001
                self.error_sig.emit(f"发送失败：{exc}")

        threading.Thread(target=work, daemon=True).start()

    # -- copy / download / delete ----------------------------------------
    def on_copy_text(self):
        it = self._selected()
        if not it:
            _info(self, "先在列表里选中一条")
            return
        if it.get("kind") != "text":
            _info(self, "这条不是文字，无法复制内容")
            return
        QApplication.clipboard().setText(it.get("text") or "")
        self._set_status("已复制文字到剪贴板")

    def on_download(self):
        it = self._selected()
        if not it:
            _info(self, "先在列表里选中一条")
            return
        if it.get("kind") == "text":
            self._show_text(it)
            return
        downloads = os.path.join(os.path.expanduser("~"), "Downloads")
        os.makedirs(downloads, exist_ok=True)
        dest, _ = QFileDialog.getSaveFileName(
            self, "保存到", os.path.join(downloads, it["name"]))
        if not dest:
            return
        self._set_status(f"正在下载 {it['name']}…")

        def work():
            try:
                self.client.download_item(it["id"], dest)
                self.status_sig.emit(f"已保存到 {dest}")
            except Exception as exc:  # noqa: BLE001
                self.error_sig.emit(f"下载失败：{exc}")

        threading.Thread(target=work, daemon=True).start()

    def _show_text(self, it: dict):
        dlg = QDialog(self)
        dlg.setWindowTitle(it.get("name") or "文字")
        dlg.resize(640, 500)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(16, 16, 16, 16)
        v.setSpacing(10)
        box = QTextEdit()
        box.setPlainText(it.get("text") or "")
        box.setReadOnly(True)
        v.addWidget(box, 1)
        row = QHBoxLayout()
        row.addStretch(1)

        def copy():
            QApplication.clipboard().setText(it.get("text") or "")
            self._set_status("已复制文字到剪贴板")

        close = QPushButton("关闭")
        cbtn = QPushButton("复制")
        cbtn.setObjectName("accent")
        close.clicked.connect(dlg.reject)
        cbtn.clicked.connect(copy)
        row.addWidget(close)
        row.addWidget(cbtn)
        v.addLayout(row)
        dlg.exec()

    def on_delete(self):
        if self.select_mode:
            ids = [it["id"] for it in self.items if it["id"] in self.checked]
            if not ids:
                _info(self, "没有勾选任何条目")
                return
            if not _confirm(self, f"确定删除选中的 {len(ids)} 条？\n将直接从服务器删除，其他设备也将看不到。"):
                return
            self._exit_select_mode()
            self._set_status(f"正在删除 {len(ids)} 条…")

            def work_many():
                done, fail = 0, []
                for iid in ids:
                    try:
                        self.client.delete_item(iid)
                        done += 1
                    except Exception as exc:  # noqa: BLE001
                        fail.append(f"{iid[:8]}：{exc}")
                self.status_sig.emit(f"已删除 {done} 条" + (f"，失败 {len(fail)} 条" if fail else ""))
                try:
                    self.items_sig.emit(self.client.list_items())
                except Exception:  # noqa: BLE001
                    pass
                if fail:
                    self.error_sig.emit("删除失败：\n" + "\n".join(fail[:6]))

            threading.Thread(target=work_many, daemon=True).start()
            return
        it = self._selected()
        if not it:
            _info(self, "先在列表里选中一条")
            return
        if not _confirm(self, f"确定删除「{it['name']}」？\n删除后其他设备也将看不到。"):
            return

        def work():
            try:
                self.client.delete_item(it["id"])
                self.status_sig.emit("已删除")
                self.items_sig.emit(self.client.list_items())
            except Exception as exc:  # noqa: BLE001
                self.error_sig.emit(f"删除失败：{exc}")

        threading.Thread(target=work, daemon=True).start()

    # -- self update ------------------------------------------------------
    def _auto_check_update(self):
        def work():
            try:
                info = self.client.version_info()
            except Exception as exc:  # noqa: BLE001
                log(f"update check failed: {exc}")
                return
            w = (info or {}).get("windows") or {}
            if w.get("version") and is_newer(w["version"], VERSION):
                self.update_avail_sig.emit(w)

        threading.Thread(target=work, daemon=True).start()

    def on_check_update(self):
        if self.busy:
            _info(self, "正在处理其它任务，请稍候")
            return
        self._set_status("正在检查更新…")

        def work():
            try:
                info = self.client.version_info()
            except Exception as exc:  # noqa: BLE001
                self.error_sig.emit(f"检查更新失败：{exc}")
                return
            w = (info or {}).get("windows") or {}
            if not w.get("version"):
                self.status_sig.emit("服务端未发布 Windows 版本")
                return
            if is_newer(w["version"], VERSION):
                self.update_avail_sig.emit(w)
            else:
                self.status_sig.emit(f"已是最新版本 {VERSION}")
                self.info_sig.emit(f"当前已是最新版本 {VERSION}")

        threading.Thread(target=work, daemon=True).start()

    def _show_update_available(self, w: dict):
        self._set_status(f"发现新版本 {w['version']}（当前 {VERSION}）")
        self.btn_update.setText(f"升级到 {w['version']}")
        notes = (w.get("notes") or "").strip()
        msg = f"发现新版本 {w['version']}（当前 {VERSION}）。"
        if notes:
            msg += f"\n\n{notes}"
        msg += "\n\n现在下载并升级？程序会自动重启。"
        log(f"update prompt available={w.get('version')}")
        if _confirm(self, msg):
            self._do_update(w)

    def _do_update(self, w: dict):
        if self.busy:
            return
        self.busy = True
        self._set_status(f"正在下载新版本 {w['version']}…")
        log(f"update start download {w.get('version')}")

        def work():
            try:
                def prog(done, total):
                    pct = 100.0 * done / total if total else 0.0
                    self.status_sig.emit(f"正在下载 {w['version']}  {pct:.0f}%")
                tmp = download_and_verify(self.client, w, prog)
            except Exception as exc:  # noqa: BLE001
                log(f"update download failed: {exc}")
                self.busy = False
                self.error_sig.emit(f"下载失败：{exc}")
                return
            self._update_tmp = tmp
            self._update_info = w
            log(f"update downloaded {w.get('version')} -> {tmp}")
            # Emit a signal (queued into the GUI thread) instead of
            # QTimer.singleShot: a QTimer created in this worker thread has
            # no event loop and would never fire.
            self.update_done_sig.emit(tmp, w)

        threading.Thread(target=work, daemon=True).start()

    def _finish_update(self, tmp: str, w: dict):
        log("update finish: applying")
        if not getattr(sys, "frozen", False):
            self.busy = False
            _info(self, f"已下载到：\n{tmp}\n\n（源码模式不会自动替换；打包成 exe 后即可自升级）")
            return
        _info(self, f"新版本 {w['version']} 已下载并通过校验，程序即将重启完成升级。")
        if self_replace(tmp):
            os._exit(0)
        self.busy = False
        _err(self, "无法自动替换（需以打包后的 exe 运行）")


class UploadWindow(QWidget):
    progress_sig = Signal(str, int)
    finished_sig = Signal(int, list)

    def __init__(self, paths: list[str]):
        super().__init__()
        self.paths = paths
        self.setObjectName("root")
        self.setStyleSheet(QSS)
        self.setWindowTitle(f"{APP_NAME} 上传")
        self.resize(460, 150)
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(10)
        self.lab = QLabel("准备上传…")
        self.lab.setObjectName("cardtitle")
        v.addWidget(self.lab)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        v.addWidget(self.bar)
        self.progress_sig.connect(self._on_prog)
        self.finished_sig.connect(self._on_done)
        threading.Thread(target=self._work, daemon=True).start()

    def _on_prog(self, text: str, pct: int):
        self.lab.setText(text)
        self.bar.setValue(pct)

    def _work(self):
        client = Client()
        ok, fail = 0, []
        for idx, p in enumerate(self.paths, 1):
            name = os.path.basename(p)
            if os.path.isdir(p):
                fail.append(f"{name}：不支持文件夹")
                continue
            try:
                self.client_upload(client, p, idx, name)
                ok += 1
            except Exception as exc:  # noqa: BLE001
                log(f"drag upload failed {p}: {exc}")
                fail.append(f"{name}：{exc}")
        self.finished_sig.emit(ok, fail)

    def client_upload(self, client: Client, p: str, idx: int, name: str):
        total_n = len(self.paths)

        def prog(done, total):
            pct = int(100 * done / total) if total else 100
            self.progress_sig.emit(f"[{idx}/{total_n}] 上传 {name}  {pct}%", pct)

        client.upload_file(p, progress=prog)

    def _on_done(self, ok: int, fail: list):
        if fail:
            self.lab.setText(f"完成 {ok} 个，失败 {len(fail)} 个")
            _warn(self, "失败：\n\n" + "\n".join(fail[:8]))
        else:
            self.lab.setText(f"已上传 {ok} 个文件")
        QTimer.singleShot(1200, QApplication.instance().quit)


def run_update_mode() -> int:
    """Headless: check the server, download+verify, self-replace. For testing/automation."""
    client = Client()
    try:
        info = client.version_info()
    except Exception as exc:  # noqa: BLE001
        log(f"update check failed: {exc}")
        print("check failed:", exc)
        return 2
    w = (info or {}).get("windows") or {}
    if not w.get("version"):
        log("no windows build published")
        print("no build published")
        return 0
    if not is_newer(w["version"], VERSION):
        log(f"already latest {VERSION}")
        print(f"up to date {VERSION}")
        return 0
    log(f"update available {w['version']} (current {VERSION})")
    print(f"update {VERSION} -> {w['version']}")
    try:
        tmp = download_and_verify(client, w, lambda d, t: log(f"download {d}/{t}"))
    except Exception as exc:  # noqa: BLE001
        log(f"download failed: {exc}")
        print("download failed:", exc)
        return 3
    if self_replace(tmp):
        os._exit(0)
    print("downloaded to", tmp)
    return 0


def main(argv: list[str]) -> int:
    log(f"启动 {APP_NAME} {VERSION}")
    try:
        if argv and argv[0] in ("--version", "-V"):
            print(f"{APP_NAME} {VERSION}")
            return 0
        if argv and argv[0] == "--update":
            return run_update_mode()
        app = QApplication(sys.argv)
        app.setStyle("Fusion")
        app.setStyleSheet(QSS)
        app.setApplicationName(APP_NAME)
        try:
            _ico = QIcon(resource_path("lanshare.ico"))
            if not _ico.isNull():
                app.setWindowIcon(_ico)
        except Exception:
            pass
        try:
            app.setFont(QFont("Segoe UI", 10))
        except Exception:
            pass
        if argv:
            win = UploadWindow(argv)
        else:
            win = MainWindow()
        win.show()
        return app.exec()
    except Exception:  # noqa: BLE001
        log("FATAL " + traceback.format_exc())
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
