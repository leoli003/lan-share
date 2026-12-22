#!/usr/bin/env python3
"""lan-share server: tiny LAN file/text drop service. Python stdlib only.

Endpoints
  GET    /api/health                      -> {"ok": true, ...}
  GET    /api/items[?limit=N]             -> {"items":[...]}  newest first
  POST   /api/upload                      -> single-shot file upload (X-Filename header)
  POST   /api/uploads                     -> start a chunked upload  {name,size,mime,src}
  PUT    /api/uploads/<id>?offset=N       -> append one chunk (raw body)
  POST   /api/uploads/<id>/complete       -> finalise chunked upload -> item
  DELETE /api/uploads/<id>                -> abort chunked upload
  POST   /api/text                        -> {"text": "...", "title": "..."}
  GET    /api/items/<id>/download         -> raw file bytes
  DELETE /api/items/<id>                  -> {"ok": true}
  GET    /api/version                     -> client version manifest (Windows/Android)
  GET    /download/<windows|android>      -> current client build (Range-capable)

No authentication by design: it is a LAN-only, single-user drop box.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sqlite3
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

VERSION = "1.5"
READ_BLOCK = 256 * 1024
MAX_JSON_BODY = 8 * 1024 * 1024  # text notes: generous but bounded
DEFAULT_CHUNK = 4 * 1024 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id         TEXT PRIMARY KEY,
  kind       TEXT NOT NULL,
  name       TEXT NOT NULL,
  size       INTEGER NOT NULL DEFAULT 0,
  mime       TEXT,
  text       TEXT,
  src        TEXT,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS items_created ON items (created_at DESC);
CREATE TABLE IF NOT EXISTS uploads (
  id         TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  size       INTEGER NOT NULL DEFAULT 0,
  mime       TEXT,
  src        TEXT,
  received   INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL
);
"""

SAFE_NAME = re.compile(r"[^\w.\-()\[\] \u4e00-\u9fff]+")


def clean_name(name: str) -> str:
    """Keep a human filename but strip anything that looks like a path."""
    name = (name or "").replace("\\", "/").split("/")[-1].strip()
    name = SAFE_NAME.sub("_", name)
    name = name.strip(". ") or "unnamed"
    return name[:200]


def new_id() -> str:
    return uuid.uuid4().hex[:16]


class Store:
    """SQLite index + files on disk. One connection, guarded by a lock."""

    def __init__(self, data_dir: str, dist_dir: str | None = None):
        self.data_dir = os.path.abspath(data_dir)
        self.dist_dir = os.path.abspath(dist_dir) if dist_dir else os.path.abspath(
            os.path.join(self.data_dir, "..", "dist"))
        self.files_dir = os.path.join(self.data_dir, "files")
        self.tmp_dir = os.path.join(self.data_dir, "tmp")
        os.makedirs(self.files_dir, exist_ok=True)
        os.makedirs(self.tmp_dir, exist_ok=True)
        self.db_path = os.path.join(self.data_dir, "share.db")
        self.lock = threading.Lock()
        self.db = sqlite3.connect(self.db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock:
            self.db.executescript(SCHEMA)
            self.db.commit()
        self._cleanup_stale_uploads()

    # -- housekeeping -----------------------------------------------------
    def _cleanup_stale_uploads(self, max_age: float = 24 * 3600):
        cutoff = time.time() - max_age
        with self.lock:
            rows = self.db.execute(
                "SELECT id FROM uploads WHERE created_at < ?", (cutoff,)
            ).fetchall()
            for r in rows:
                self.db.execute("DELETE FROM uploads WHERE id = ?", (r["id"],))
                try:
                    os.remove(os.path.join(self.tmp_dir, r["id"] + ".part"))
                except OSError:
                    pass
            self.db.commit()

    # -- client builds / self-update --------------------------------------
    def read_manifest(self) -> dict:
        """Read dist/manifest.json (written by deploy/publish.py) if present."""
        path = os.path.join(self.dist_dir, "manifest.json")
        try:
            with open(path, "rb") as fh:
                data = json.loads(fh.read().decode("utf-8"))
        except (OSError, ValueError):
            data = {"windows": None, "android": None}
        data.setdefault("windows", None)
        data.setdefault("android", None)
        return data

    def dist_file(self, platform: str) -> tuple[str, str] | None:
        """(abs_path, download_filename) for a platform listed in the manifest."""
        entry = self.read_manifest().get(platform)
        if not isinstance(entry, dict) or not entry.get("file"):
            return None
        rel = str(entry["file"]).replace("\\", "/")
        full = os.path.abspath(os.path.join(self.dist_dir, rel))
        root = os.path.abspath(self.dist_dir) + os.sep
        if not full.startswith(root) or not os.path.isfile(full):
            return None
        return full, os.path.basename(full)

    # -- items ------------------------------------------------------------
    def add_item(self, *, kind: str, name: str, size: int, mime: str | None,
                 text: str | None, src: str | None, item_id: str | None = None) -> dict:
        item_id = item_id or new_id()
        now = time.time()
        with self.lock:
            self.db.execute(
                "INSERT INTO items (id, kind, name, size, mime, text, src, created_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (item_id, kind, name, size, mime, text, src, now),
            )
            self.db.commit()
            row = self.db.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return dict(row)

    def list_items(self, limit: int = 200) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM items ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def get_item(self, item_id: str) -> dict | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return dict(row) if row else None

    def delete_item(self, item_id: str) -> bool:
        item = self.get_item(item_id)
        if not item:
            return False
        with self.lock:
            self.db.execute("DELETE FROM items WHERE id = ?", (item_id,))
            self.db.commit()
        if item["kind"] == "file":
            try:
                os.remove(self.file_path(item_id))
            except OSError:
                pass
        return True

    def file_path(self, item_id: str) -> str:
        return os.path.join(self.files_dir, item_id)

    # -- chunked uploads ---------------------------------------------------
    def begin_upload(self, name: str, size: int, mime: str | None, src: str | None) -> dict:
        up_id = new_id()
        now = time.time()
        with self.lock:
            self.db.execute(
                "INSERT INTO uploads (id, name, size, mime, src, received, created_at)"
                " VALUES (?,?,?,?,?,0,?)",
                (up_id, name, size, mime, src, now),
            )
            self.db.commit()
        open(os.path.join(self.tmp_dir, up_id + ".part"), "wb").close()
        return {"id": up_id, "chunk_size": DEFAULT_CHUNK}

    def get_upload(self, up_id: str) -> dict | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM uploads WHERE id = ?", (up_id,)).fetchone()
        return dict(row) if row else None

    def append_chunk(self, up_id: str, offset: int, data: bytes) -> int:
        """Append data at offset; returns total received. Raises ValueError on mismatch."""
        with self.lock:
            row = self.db.execute("SELECT received FROM uploads WHERE id = ?", (up_id,)).fetchone()
            if not row:
                raise KeyError(up_id)
            if offset != row["received"]:
                raise ValueError(f"offset {offset} != received {row['received']}")
            part = os.path.join(self.tmp_dir, up_id + ".part")
            with open(part, "r+b") as fh:
                fh.seek(offset)
                fh.write(data)
            total = offset + len(data)
            self.db.execute("UPDATE uploads SET received = ? WHERE id = ?", (total, up_id))
            self.db.commit()
        return total

    def complete_upload(self, up_id: str) -> dict:
        up = self.get_upload(up_id)
        if not up:
            raise KeyError(up_id)
        part = os.path.join(self.tmp_dir, up_id + ".part")
        final = self.file_path(up_id)
        os.replace(part, final)
        with self.lock:
            self.db.execute("DELETE FROM uploads WHERE id = ?", (up_id,))
            self.db.commit()
        return self.add_item(kind="file", name=up["name"], size=up["received"],
                             mime=up["mime"], text=None, src=up["src"], item_id=up_id)

    def abort_upload(self, up_id: str) -> bool:
        up = self.get_upload(up_id)
        if not up:
            return False
        with self.lock:
            self.db.execute("DELETE FROM uploads WHERE id = ?", (up_id,))
            self.db.commit()
        try:
            os.remove(os.path.join(self.tmp_dir, up_id + ".part"))
        except OSError:
            pass
        return True


class Handler(BaseHTTPRequestHandler):
    server_version = "lan-share/" + VERSION
    protocol_version = "HTTP/1.1"
    timeout = 600  # seconds idle per connection; big uploads arrive continuously

    # injected by make_server
    store: Store

    # -- utils ------------------------------------------------------------
    def _json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _err(self, code: int, msg: str):
        self._json(code, {"ok": False, "error": msg})

    def _read_json(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_JSON_BODY:
            raise ValueError("bad body size")
        raw = self.rfile.read(n)
        return json.loads(raw.decode("utf-8") or "{}")

    def _log(self, code: int):
        sys.stdout.write(
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} {self.client_address[0]} "
            f"{self.command} {self.path} {code}\n"
        )
        sys.stdout.flush()

    # -- routing ----------------------------------------------------------
    def do_GET(self):
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        try:
            if parsed.path == "/api/health":
                return self._json(200, {"ok": True, "name": "lan-share", "version": VERSION})
            if parts == ["api", "items"]:
                limit = 200
                qs = parsed.query
                m = re.search(r"(?:^|&)limit=(\d+)", qs)
                if m:
                    limit = max(1, min(1000, int(m.group(1))))
                items = self.store.list_items(limit)
                return self._json(200, {"items": items})
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "items" and parts[3] == "download":
                return self._download(parts[2])
            if parsed.path == "/api/version":
                man = self.store.read_manifest()
                man["ok"] = True
                man["server_version"] = VERSION
                return self._json(200, man)
            if len(parts) == 2 and parts[0] == "download":
                return self._serve_dist(parts[1])
            return self._err(404, "not found")
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001
            self._err(500, f"{type(exc).__name__}: {exc}")

    def _download(self, item_id: str):
        item = self.store.get_item(item_id)
        if not item or item["kind"] != "file":
            return self._err(404, "no such file")
        path = self.store.file_path(item_id)
        if not os.path.isfile(path):
            return self._err(404, "file missing on disk")
        size = os.path.getsize(path)
        mime = item.get("mime") or mimetypes.guess_type(item["name"])[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition",
                         "attachment; filename*=UTF-8''" + _quote(item["name"]))
        self.end_headers()
        with open(path, "rb") as fh:
            while True:
                block = fh.read(READ_BLOCK)
                if not block:
                    break
                self.wfile.write(block)

    def _serve_dist(self, platform: str):
        got = self.store.dist_file(platform)
        if not got:
            return self._err(404, "no published build for " + platform)
        path, name = got
        size = os.path.getsize(path)
        start, end = 0, size - 1
        partial = False
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
                partial = True
        if start >= size or start > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        length = end - start + 1
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + _quote(name))
        self.end_headers()
        with open(path, "rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                block = fh.read(min(READ_BLOCK, remaining))
                if not block:
                    break
                self.wfile.write(block)
                remaining -= len(block)

    def do_POST(self):
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        try:
            if parsed.path == "/api/upload":
                return self._single_upload()
            if parts == ["api", "uploads"]:
                return self._begin_upload()
            if len(parts) == 4 and parts[:2] == ["api", "uploads"] and parts[3] == "complete":
                return self._complete_upload(parts[2])
            if parsed.path == "/api/text":
                return self._add_text()
            return self._err(404, "not found")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except KeyError:
            self._err(404, "no such upload")
        except Exception as exc:  # noqa: BLE001
            self._err(500, f"{type(exc).__name__}: {exc}")

    def do_PUT(self):
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        try:
            if len(parts) == 3 and parts[:2] == ["api", "uploads"]:
                return self._put_chunk(parts[2], parsed.query)
            return self._err(404, "not found")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except KeyError:
            self._err(404, "no such upload")
        except ValueError as exc:
            self._err(409, str(exc))
        except Exception as exc:  # noqa: BLE001
            self._err(500, f"{type(exc).__name__}: {exc}")

    def do_DELETE(self):
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        try:
            if len(parts) == 3 and parts[:2] == ["api", "items"]:
                ok = self.store.delete_item(parts[2])
                return self._json(200 if ok else 404, {"ok": ok})
            if len(parts) == 3 and parts[:2] == ["api", "uploads"]:
                ok = self.store.abort_upload(parts[2])
                return self._json(200 if ok else 404, {"ok": ok})
            return self._err(404, "not found")
        except Exception as exc:  # noqa: BLE001
            self._err(500, f"{type(exc).__name__}: {exc}")

    # -- handlers -----------------------------------------------------------
    def _single_upload(self):
        """Raw body upload: filename in X-Filename (percent-encoded), optional X-Src."""
        name = clean_name(unquote(self.headers.get("X-Filename") or "unnamed"))
        src = (self.headers.get("X-Src") or "api")[:32]
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._err(400, "bad Content-Length")
        mime = self.headers.get("Content-Type") or ""
        if not mime or mime.startswith("application/x-www-form-urlencoded"):
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        item_id = new_id()
        final = self.store.file_path(item_id)
        try:
            with open(final, "wb") as fh:
                remaining = length
                while remaining > 0:
                    block = self.rfile.read(min(READ_BLOCK, remaining))
                    if not block:
                        break
                    fh.write(block)
                    remaining -= len(block)
        except Exception:
            try:
                os.remove(final)
            except OSError:
                pass
            raise
        if remaining != 0:
            try:
                os.remove(final)
            except OSError:
                pass
            return self._err(400, "incomplete body")
        item = self.store.add_item(kind="file", name=name, size=length, mime=mime,
                                   text=None, src=src, item_id=item_id)
        self._json(201, {"ok": True, "item": item})

    def _begin_upload(self):
        body = self._read_json()
        name = clean_name(str(body.get("name") or "unnamed"))
        size = int(body.get("size") or 0)
        mime = body.get("mime") or mimetypes.guess_type(name)[0]
        src = str(body.get("src") or "api")[:32]
        info = self.store.begin_upload(name, size, mime, src)
        self._json(201, {"ok": True, **info})

    def _put_chunk(self, up_id: str, query: str):
        m = re.search(r"(?:^|&)offset=(\d+)", query)
        if not m:
            return self._err(400, "offset required")
        offset = int(m.group(1))
        length = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(length) if length > 0 else b""
        if length > 0 and len(data) != length:
            return self._err(400, "incomplete body")
        total = self.store.append_chunk(up_id, offset, data)
        self._json(200, {"ok": True, "received": total})

    def _complete_upload(self, up_id: str):
        item = self.store.complete_upload(up_id)
        self._json(201, {"ok": True, "item": item})

    def _add_text(self):
        body = self._read_json()
        text = str(body.get("text") or "").strip()
        if not text:
            return self._err(400, "empty text")
        if len(text) > MAX_JSON_BODY:
            return self._err(413, "text too long")
        title = str(body.get("title") or "").strip() or text.splitlines()[0][:60]
        item = self.store.add_item(kind="text", name=clean_name(title)[:120], size=len(text.encode()),
                                   mime="text/plain", text=text,
                                   src=str(body.get("src") or "api")[:32])
        self._json(201, {"ok": True, "item": item})

    # quieter logging: one line per request handled above
    def log_message(self, format, *args):  # noqa: D401,A002
        pass


def _quote(name: str) -> str:
    from urllib.parse import quote
    return quote(name, safe="")


def make_server(host: str, port: int, data_dir: str, dist_dir: str | None = None) -> ThreadingHTTPServer:
    store = Store(data_dir, dist_dir)
    handler = type("BoundHandler", (Handler,), {"store": store})
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    return srv


def main(argv=None) -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="lan-share server")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=int(os.environ.get("LANSHARE_PORT", 8090)))
    ap.add_argument("--data-dir",
                    default=os.environ.get("LANSHARE_DATA", os.path.join(here, "..", "data")))
    ap.add_argument("--dist-dir",
                    default=os.environ.get("LANSHARE_DIST", os.path.join(here, "..", "dist")))
    args = ap.parse_args(argv)

    srv = make_server(args.host, args.port, args.data_dir, args.dist_dir)
    print(f"lan-share {VERSION} listening on {args.host}:{args.port} "
          f"data={os.path.abspath(args.data_dir)} dist={os.path.abspath(args.dist_dir)}",
          flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("bye", flush=True)
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
