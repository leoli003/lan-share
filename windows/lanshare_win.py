#!/usr/bin/env python3
"""lan-share Windows client (stdlib + tkinter, no third-party deps).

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
import tkinter as tk
import traceback
import urllib.parse
from tkinter import filedialog, messagebox, ttk

APP_NAME = "LanShare"
try:
    from _ver import VERSION  # single source of truth, bumped per release
except Exception:  # pragma: no cover - only if the module is missing
    VERSION = "1.2"

# Server addresses, tried in order.  LAN first, EasyTier second.
SERVERS = ["192.168.1.88:8090", "10.91.66.88:8090"]
PROBE_TIMEOUT = 1.5
CHUNK = 512 * 1024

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
    # Redirect std handles to DEVNULL: a windowed (console-less) exe has no valid
    # std handles, and if cmd inherits them it can fail before running the batch.
    subprocess.Popen(
        ["cmd", "/c", bat],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation,
        close_fds=True,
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


# ---------------------------------------------------------------- GUI --------
class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.client = Client()
        self.items: list[dict] = []
        self.by_iid: dict[str, dict] = {}
        self.busy = False
        self._refreshing = False
        self._last_version = ""

        self._apply_theme(root)
        root.title(f"{APP_NAME} {VERSION}")
        root.geometry("900x580")
        root.minsize(700, 440)

        header = ttk.Frame(root, padding=(20, 16, 20, 4))
        header.pack(fill="x")
        ttk.Label(header, text="LanShare", style="Title.TLabel").pack(side="left")
        self.btn_refresh = ttk.Button(header, text="刷新", style="Accent.TButton", command=self.refresh)
        self.btn_refresh.pack(side="right")
        self.btn_update = ttk.Button(header, text="更新", command=self.on_check_update)
        self.btn_update.pack(side="right", padx=(0, 8))

        sb = ttk.Frame(root, padding=(20, 0, 20, 10))
        sb.pack(fill="x")
        self.status = tk.StringVar(value="正在查找服务端…")
        ttk.Label(sb, textvariable=self.status, style="Sub.TLabel").pack(side="left")

        wrap = ttk.Frame(root, padding=(14, 0, 14, 6))
        wrap.pack(fill="both", expand=True)
        cols = ("kind", "name", "size", "time", "src")
        self.tree = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="browse")
        for cid, text, width, anchor in (
            ("kind", "类型", 60, "center"),
            ("name", "名称", 450, "w"),
            ("size", "大小", 96, "e"),
            ("time", "时间", 120, "center"),
            ("src", "来源", 70, "center"),
        ):
            self.tree.heading(cid, text=text)
            self.tree.column(cid, width=width, anchor=anchor, stretch=(cid == "name"))
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda e: self.on_download())

        btns = ttk.Frame(root, padding=(14, 6, 14, 4))
        btns.pack(fill="x")
        ttk.Button(btns, text="上传文件", style="Accent.TButton", command=self.on_upload).pack(side="left")
        ttk.Button(btns, text="新建文字", command=self.on_new_text).pack(side="left", padx=8)
        ttk.Button(btns, text="下载 / 查看", command=self.on_download).pack(side="left")
        ttk.Button(btns, text="复制文字", command=self.on_copy_text).pack(side="left", padx=8)
        ttk.Button(btns, text="删除", style="Danger.TButton", command=self.on_delete).pack(side="left")

        ttk.Label(root, text="把文件直接拖到 LanShare.exe 图标上即可上传 · 双击条目下载 / 查看",
                  style="Sub.TLabel", padding=(20, 0, 20, 12)).pack(fill="x")

        self.refresh()
        self.root.after(5000, self._auto_refresh)
        self.root.after(1500, self._auto_check_update)
        self.root.after(60, self._dark_titlebar)

    def _dark_titlebar(self):
        try:
            import ctypes
            self.root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            v = ctypes.c_int(1)
            for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (new / legacy)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
        except Exception:
            pass

    def _apply_theme(self, root):
        C_BG, C_CARD, C_TEXT, C_SUB, C_ACCENT = "#0E1116", "#171C24", "#EAF0F8", "#8A94A6", "#5B8CFF"
        root.configure(bg=C_BG)
        s = ttk.Style(root)
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass
        base = ("Segoe UI", 10)
        s.configure(".", background=C_BG, foreground=C_TEXT, font=base)
        s.configure("TFrame", background=C_BG)
        s.configure("TLabel", background=C_BG, foreground=C_TEXT, font=base)
        s.configure("Title.TLabel", background=C_BG, foreground=C_TEXT, font=("Segoe UI Semibold", 20))
        s.configure("Sub.TLabel", background=C_BG, foreground=C_SUB, font=("Segoe UI", 9))
        s.configure("TButton", background=C_CARD, foreground=C_TEXT, borderwidth=0,
                    focusthickness=0, focuscolor=C_CARD, padding=(14, 8), font=base)
        s.map("TButton", background=[("active", "#222A36"), ("pressed", "#2A333F")])
        s.configure("Accent.TButton", background=C_ACCENT, foreground="#0E1116", borderwidth=0,
                    focusthickness=0, focuscolor=C_ACCENT, padding=(16, 8),
                    font=("Segoe UI Semibold", 10))
        s.map("Accent.TButton", background=[("active", "#7AA0FF"), ("pressed", "#4A7BEE")],
              foreground=[("active", "#0E1116"), ("pressed", "#0E1116")])
        s.configure("Treeview", background=C_CARD, fieldbackground=C_CARD, foreground=C_TEXT,
                    rowheight=36, borderwidth=0, font=base)
        s.map("Treeview", background=[("selected", C_ACCENT)], foreground=[("selected", "#0E1116")])
        s.configure("Treeview.Heading", background="#12161C", foreground="#9AA6B8", relief="flat",
                    font=("Segoe UI", 9, "bold"), padding=(8, 9))
        s.map("Treeview.Heading", background=[("active", "#1B212B")])
        s.configure("Vertical.TScrollbar", background=C_CARD, troughcolor=C_BG,
                    borderwidth=0, arrowcolor=C_SUB)
        s.configure("TScrollbar", background=C_CARD, troughcolor=C_BG, bordercolor=C_BG,
                    darkcolor=C_CARD, lightcolor=C_CARD, arrowcolor=C_SUB, relief="flat")
        s.map("TScrollbar", background=[("active", "#222A36")])
        s.configure("Danger.TButton", background=C_CARD, foreground="#FF6B6B", borderwidth=0,
                    focusthickness=0, focuscolor=C_CARD, padding=(14, 8), font=base)
        s.map("Danger.TButton", background=[("active", "#3A2328"), ("pressed", "#4A2A31")],
              foreground=[("active", "#FF8A8A")])

    # -- helpers ----------------------------------------------------------
    def _set_status(self, text: str):
        self.status.set(text)

    def _selected(self) -> dict | None:
        sel = self.tree.selection()
        if not sel:
            return None
        return self.by_iid.get(sel[0])

    def _render(self, items: list[dict]):
        self.items = items
        sig = "|".join(f"{i['id']}:{i['created_at']}" for i in items)
        if sig == self._last_version:
            return
        self._last_version = sig
        sel_id = None
        cur = self._selected()
        if cur:
            sel_id = cur["id"]
        self.tree.delete(*self.tree.get_children())
        self.by_iid.clear()
        for it in items:
            iid = self.tree.insert("", "end", values=(
                "文字" if it["kind"] == "text" else "文件",
                ("📝 " if it["kind"] == "text" else "📄 ") + it["name"],
                human_size(it.get("size")),
                fmt_time(it["created_at"]),
                it.get("src") or "",
            ))
            self.by_iid[iid] = it
            if sel_id and it["id"] == sel_id:
                self.tree.selection_set(iid)

    def _auto_refresh(self):
        if not self.busy:
            self.refresh(silent=True)
        self.root.after(5000, self._auto_refresh)

    # -- self-update -------------------------------------------------------
    def _auto_check_update(self):
        def work():
            try:
                info = self.client.version_info()
            except Exception as exc:  # noqa: BLE001
                log(f"update check failed: {exc}")
                return
            w = (info or {}).get("windows") or {}
            if w.get("version") and is_newer(w["version"], VERSION):
                self.root.after(0, lambda: self._show_update_available(w))
        threading.Thread(target=work, daemon=True).start()

    def on_check_update(self):
        if self.busy:
            messagebox.showinfo(APP_NAME, "正在处理其它任务，请稍候")
            return
        self._set_status("正在检查更新…")

        def work():
            try:
                info = self.client.version_info()
            except Exception as exc:  # noqa: BLE001
                self.root.after(0, lambda e=exc: messagebox.showerror(APP_NAME, f"检查更新失败：{e}"))
                return
            w = (info or {}).get("windows") or {}
            if not w.get("version"):
                self.root.after(0, lambda: self._set_status("服务端未发布 Windows 版本"))
                return
            if is_newer(w["version"], VERSION):
                self.root.after(0, lambda: self._prompt_update(w))
            else:
                self.root.after(0, lambda: (
                    self._set_status(f"已是最新版本 {VERSION}"),
                    messagebox.showinfo(APP_NAME, f"当前已是最新版本 {VERSION}")))

        threading.Thread(target=work, daemon=True).start()

    def _show_update_available(self, w: dict):
        self._set_status(f"发现新版本 {w['version']}（当前 {VERSION}）")
        self.btn_update.configure(text=f"升级到 {w['version']}")

    def _prompt_update(self, w: dict):
        notes = (w.get("notes") or "").strip()
        msg = f"发现新版本 {w['version']}（当前 {VERSION}）。"
        if notes:
            msg += f"\n\n{notes}"
        msg += "\n\n现在下载并升级？程序会自动重启。"
        self._show_update_available(w)
        if messagebox.askyesno(APP_NAME, msg):
            self._do_update(w)

    def _do_update(self, w: dict):
        self.busy = True
        self._set_status(f"正在下载新版本 {w['version']}…")

        def work():
            try:
                def prog(done, total):
                    pct = 100.0 * done / total if total else 0.0
                    self.root.after(0, lambda: self._set_status(f"正在下载 {w['version']}  {pct:.0f}%"))
                tmp = download_and_verify(self.client, w, prog)
            except Exception as exc:  # noqa: BLE001
                self.busy = False
                self.root.after(0, lambda e=exc: messagebox.showerror(APP_NAME, f"下载失败：{e}"))
                return
            self.root.after(0, lambda: self._finish_update(tmp, w))

        threading.Thread(target=work, daemon=True).start()

    def _finish_update(self, tmp: str, w: dict):
        if not getattr(sys, "frozen", False):
            self.busy = False
            messagebox.showinfo(APP_NAME, f"已下载到：\n{tmp}\n\n（源码模式不会自动替换；打包成 exe 后即可自升级）")
            return
        messagebox.showinfo(APP_NAME, f"新版本 {w['version']} 已下载并通过校验，程序即将重启完成升级。")

        def go():
            if self_replace(tmp):
                os._exit(0)
            else:
                self.busy = False
                messagebox.showerror(APP_NAME, "无法自动替换（需以打包后的 exe 运行）")

        self.root.after(300, go)

    # -- actions ----------------------------------------------------------
    def refresh(self, silent: bool = False):
        if self._refreshing:
            return
        self._refreshing = True

        def work():
            try:
                if not self.client.health():
                    raise ServerError("服务端无法访问")
                items = self.client.list_items()
                self.root.after(0, lambda: self._refresh_done(items, None))
            except Exception as exc:  # noqa: BLE001
                self.root.after(0, lambda e=exc: self._refresh_done(None, e))

        threading.Thread(target=work, daemon=True).start()
        if not silent:
            self._set_status("正在查找服务端…")

    def _refresh_done(self, items, err):
        self._refreshing = False
        if err is not None:
            self._set_status(f"未连接：{err}")
            return
        self._render(items)
        self._set_status(f"已连接 {self.client.base}  ·  {len(items)} 条")

    def on_upload(self):
        paths = filedialog.askopenfilenames(title="选择要上传的文件")
        if not paths:
            return
        self._upload_paths(list(paths))

    def _upload_paths(self, paths: list[str]):
        if self.busy:
            messagebox.showinfo(APP_NAME, "正在处理上一个任务，请稍候")
            return
        self.busy = True
        self._set_status(f"正在上传 {len(paths)} 个文件…")

        def work():
            ok, fail = 0, []
            for p in paths:
                try:
                    self.client.upload_file(p)
                    ok += 1
                except Exception as exc:  # noqa: BLE001
                    log(f"upload failed {p}: {exc}")
                    fail.append(f"{os.path.basename(p)}：{exc}")
            self.root.after(0, lambda: self._upload_done(ok, fail))

        threading.Thread(target=work, daemon=True).start()

    def _upload_done(self, ok: int, fail: list[str]):
        self.busy = False
        if fail:
            messagebox.showwarning(APP_NAME, f"成功 {ok} 个，失败 {len(fail)} 个：\n\n" + "\n".join(fail[:6]))
        else:
            self._set_status(f"已上传 {ok} 个文件")
        self.refresh(silent=True)

    def on_new_text(self):
        win = tk.Toplevel(self.root)
        win.title("新建文字")
        win.geometry("520x360")
        win.transient(self.root)
        ttk.Label(win, text="标题（可选）").pack(anchor="w", padx=10, pady=(10, 2))
        title_var = tk.StringVar()
        ttk.Entry(win, textvariable=title_var).pack(fill="x", padx=10)
        ttk.Label(win, text="内容").pack(anchor="w", padx=10, pady=(8, 2))
        box = tk.Text(win, wrap="word")
        box.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        def submit():
            text = box.get("1.0", "end").strip()
            if not text:
                messagebox.showinfo(APP_NAME, "内容不能为空", parent=win)
                return
            title = title_var.get().strip()
            win.destroy()

            def work():
                try:
                    self.client.add_text(text, title)
                    self.root.after(0, lambda: (self._set_status("已新建文字"), self.refresh(silent=True)))
                except Exception as exc:  # noqa: BLE001
                    self.root.after(0, lambda e=exc: messagebox.showerror(APP_NAME, f"发送失败：{e}"))

            threading.Thread(target=work, daemon=True).start()

        row = ttk.Frame(win)
        row.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Button(row, text="发送", command=submit).pack(side="right")
        ttk.Button(row, text="取消", command=win.destroy).pack(side="right", padx=6)

    def on_copy_text(self):
        it = self._selected()
        if not it:
            messagebox.showinfo(APP_NAME, "先选中一条")
            return
        if it["kind"] != "text":
            messagebox.showinfo(APP_NAME, "这条不是文字，无法复制内容")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(it.get("text") or "")
        self.root.update_idletasks()
        self._set_status("已复制文字到剪贴板")

    def on_download(self):
        it = self._selected()
        if not it:
            messagebox.showinfo(APP_NAME, "先选中一条")
            return
        if it["kind"] == "text":
            self._show_text(it)
            return
        downloads = os.path.join(os.path.expanduser("~"), "Downloads")
        os.makedirs(downloads, exist_ok=True)
        default = os.path.join(downloads, it["name"])
        dest = filedialog.asksaveasfilename(initialdir=downloads, initialfile=it["name"],
                                            title="保存到")
        if not dest:
            return
        self._set_status(f"正在下载 {it['name']}…")

        def work():
            try:
                self.client.download_item(it["id"], dest)
                self.root.after(0, lambda: self._set_status(f"已保存到 {dest}"))
            except Exception as exc:  # noqa: BLE001
                self.root.after(0, lambda e=exc: messagebox.showerror(APP_NAME, f"下载失败：{e}"))

        threading.Thread(target=work, daemon=True).start()

    def _show_text(self, it: dict):
        win = tk.Toplevel(self.root)
        win.title(it["name"])
        win.geometry("620x480")
        win.configure(bg="#0E1116")
        win.transient(self.root)
        text = it.get("text") or ""
        box = tk.Text(win, wrap="word", bg="#171C24", fg="#EAF0F8", insertbackground="#EAF0F8",
                      relief="flat", padx=14, pady=12, font=("Segoe UI", 11))
        box.insert("1.0", text)
        box.configure(state="disabled")
        box.pack(fill="both", expand=True, padx=12, pady=(12, 8))

        def copy():
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.root.update_idletasks()
            self._set_status("已复制文字到剪贴板")

        row = ttk.Frame(win, padding=(12, 0, 12, 12))
        row.pack(fill="x")
        ttk.Button(row, text="复制", style="Accent.TButton", command=copy).pack(side="right")
        ttk.Button(row, text="关闭", command=win.destroy).pack(side="right", padx=8)

    def on_delete(self):
        it = self._selected()
        if not it:
            messagebox.showinfo(APP_NAME, "先选中一条")
            return
        if not messagebox.askyesno(APP_NAME, f"确定删除「{it['name']}」？\n删除后其他设备也将看不到。"):
            return

        def work():
            try:
                self.client.delete_item(it["id"])
                self.root.after(0, lambda: (self._set_status("已删除"), self.refresh(silent=True)))
            except Exception as exc:  # noqa: BLE001
                self.root.after(0, lambda e=exc: messagebox.showerror(APP_NAME, f"删除失败：{e}"))

        threading.Thread(target=work, daemon=True).start()


# ------------------------------------------------------- drag-drop upload -----
def run_upload_mode(paths: list[str]):
    """Tiny progress window, uploads every file, then exits."""
    root = tk.Tk()
    root.title(f"{APP_NAME} 上传")
    root.geometry("420x140")
    root.resizable(False, False)
    var = tk.StringVar(value="准备上传…")
    ttk.Label(root, textvariable=var, padding=12).pack(anchor="w")
    bar = ttk.Progressbar(root, maximum=100)
    bar.pack(fill="x", padx=12, pady=(0, 12))

    n_ok = [0]
    failures: list[str] = []

    def work():
        client = Client()
        for idx, path in enumerate(paths, 1):
            name = os.path.basename(path)
            if os.path.isdir(path):
                failures.append(f"{name}：不支持文件夹")
                continue
            try:
                def prog(done, total, i=idx, n=name):
                    pct = 100.0 * done / total if total else 100.0
                    root.after(0, lambda: (var.set(f"[{i}/{len(paths)}] 上传 {n}  {pct:.0f}%"),
                                            bar.configure(value=pct)))
                client.upload_file(path, progress=prog)
                n_ok[0] += 1
            except Exception as exc:  # noqa: BLE001
                log(f"drag upload failed {path}: {exc}")
                failures.append(f"{name}：{exc}")
        root.after(0, finish)

    def finish():
        if failures:
            var.set(f"完成 {n_ok[0]} 个，失败 {len(failures)} 个")
            messagebox.showwarning(APP_NAME, "失败：\n\n" + "\n".join(failures[:8]))
        else:
            var.set(f"已上传 {n_ok[0]} 个文件")
        root.after(1200, root.destroy)

    threading.Thread(target=work, daemon=True).start()
    root.mainloop()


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
        if argv:
            run_upload_mode(argv)
        else:
            root = tk.Tk()
            App(root)
            root.mainloop()
    except Exception:  # noqa: BLE001
        log("FATAL " + traceback.format_exc())
        try:
            messagebox.showerror(APP_NAME, traceback.format_exc()[-800:])
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
