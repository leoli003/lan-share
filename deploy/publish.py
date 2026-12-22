#!/usr/bin/env python3
"""Publish client builds for LAN self-update.

Copies the given Windows exe and/or Android apk into the dist/ tree and writes
dist/manifest.json, which the server serves via:
    GET /api/version
    GET /download/windows
    GET /download/android

Usage:
    python3 deploy/publish.py --windows windows/dist/LanShare.exe \
                              --android android/app/build/outputs/apk/release/app-release.apk

Versions default to windows/_ver.py and the APK's own versionCode/versionName
(read with aapt). Override with --windows-version / --android-version /
--android-version-code when needed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def win_version() -> str:
    try:
        with open(os.path.join(ROOT, "windows", "_ver.py"), encoding="utf-8") as fh:
            m = re.search(r"VERSION\s*=\s*[\"']([^\"']+)", fh.read())
            if m:
                return m.group(1)
    except OSError:
        pass
    return "0.0"


def apk_version(apk: str) -> tuple[str | None, int | None]:
    """Read versionName/versionCode from an APK with aapt, if available."""
    android = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    aapts = []
    if android:
        bt = os.path.join(android, "build-tools")
        if os.path.isdir(bt):
            for d in sorted(os.listdir(bt), reverse=True):
                cand = os.path.join(bt, d, "aapt")
                if os.path.isfile(cand):
                    aapts.append(cand)
    for aapt in aapts:
        try:
            out = subprocess.run([aapt, "dump", "badging", apk],
                                 capture_output=True, text=True, timeout=30).stdout
            vc = re.search(r"versionCode='(\d+)'", out)
            vn = re.search(r"versionName='([^']*)'", out)
            if vc:
                return (vn.group(1) if vn else None, int(vc.group(1)))
        except Exception:  # noqa: BLE001
            pass
    return (None, None)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="publish client builds for self-update")
    ap.add_argument("--windows", help="path to LanShare.exe")
    ap.add_argument("--android", help="path to app-release.apk")
    ap.add_argument("--windows-version")
    ap.add_argument("--android-version")
    ap.add_argument("--android-version-code", type=int)
    ap.add_argument("--windows-notes", default="")
    ap.add_argument("--android-notes", default="")
    ap.add_argument("--dist-dir", default=os.path.join(ROOT, "dist"))
    args = ap.parse_args(argv)

    dist = os.path.abspath(args.dist_dir)
    os.makedirs(dist, exist_ok=True)
    manifest = {"generated_at": int(time.time()), "windows": None, "android": None}
    try:
        with open(os.path.join(dist, "manifest.json"), encoding="utf-8") as fh:
            prev = json.load(fh)
        manifest["windows"] = prev.get("windows")
        manifest["android"] = prev.get("android")
    except (OSError, ValueError):
        pass

    if args.windows:
        src = os.path.abspath(args.windows)
        if not os.path.isfile(src):
            print("no such file:", src, file=sys.stderr)
            return 2
        version = args.windows_version or win_version()
        out_dir = os.path.join(dist, "windows")
        os.makedirs(out_dir, exist_ok=True)
        dst = os.path.join(out_dir, "LanShare.exe")
        shutil.copy2(src, dst)
        manifest["windows"] = {
            "version": version,
            "file": "windows/LanShare.exe",
            "size": os.path.getsize(dst),
            "sha256": sha256(dst),
            "notes": args.windows_notes,
            "published_at": int(time.time()),
        }
        print(f"windows {version} -> {dst} ({manifest['windows']['size']} bytes)")

    if args.android:
        src = os.path.abspath(args.android)
        if not os.path.isfile(src):
            print("no such file:", src, file=sys.stderr)
            return 2
        vn, vc = apk_version(src)
        version = args.android_version or vn or "0.0"
        code = args.android_version_code if args.android_version_code is not None else (vc or 0)
        out_dir = os.path.join(dist, "android")
        os.makedirs(out_dir, exist_ok=True)
        dst = os.path.join(out_dir, "lan-share.apk")
        shutil.copy2(src, dst)
        manifest["android"] = {
            "version": version,
            "versionCode": int(code),
            "file": "android/lan-share.apk",
            "size": os.path.getsize(dst),
            "sha256": sha256(dst),
            "notes": args.android_notes,
            "published_at": int(time.time()),
        }
        print(f"android {version} (code {code}) -> {dst} ({manifest['android']['size']} bytes)")

    manifest["generated_at"] = int(time.time())
    out = os.path.join(dist, "manifest.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
    print("wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
