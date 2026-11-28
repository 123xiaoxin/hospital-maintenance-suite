"""微信托盘提醒监测，读取已授权群的可见界面。不访问聊天数据库。"""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

from PIL import ImageGrab
from core import ChangeDetector, Store, DEFAULT_MENTION_NAMES

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "config.json"
if os.name == "nt":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except OSError:
        pass


def bridge(action):
    completed = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         str(ROOT / "uia_bridge.ps1"), "-Action", action, "-ConfigPath", str(CONFIG)],
        capture_output=True, encoding="utf-8-sig", errors="replace", timeout=25,
        creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        result = json.loads(completed.stdout.strip())
    except json.JSONDecodeError:
        raise RuntimeError("界面适配器未返回有效结果，请检查 PowerShell 和微信版本") from None
    if not result.get("ok"):
        raise RuntimeError(result.get("error", "界面读取失败"))
    return result


def icon_pixels(rect):
    # 只采样用户框选的图标，不保存屏幕截图；缩小图像减少单个像素噪声。
    image = ImageGrab.grab(bbox=tuple(rect)).convert("RGB").resize((24, 24))
    return tuple(image.tobytes())


class LastInput(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def idle_seconds():
    info = LastInput(ctypes.sizeof(LastInput), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return 0
    return ((ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xffffffff) / 1000


def emergency_stop():
    return all(ctypes.windll.user32.GetAsyncKeyState(k) & 0x8000 for k in (0x11, 0x12, 0x7B))


def session_locked():
    user32 = ctypes.windll.user32
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    handle = user32.OpenInputDesktop(0, False, 0x0100)
    if not handle:
        return True
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    user32.CloseDesktop(handle)
    return False

