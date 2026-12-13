"""A single isolated Tk process owns each Windows common dialog and its event loop."""
from __future__ import annotations

import json
import os
import subprocess
import sys


def available():
    if os.name != "nt":
        return False
    try:
        import ctypes
        import tkinter
        return bool(tkinter.TkVersion and ctypes.windll.user32.GetShellWindow())
    except (ImportError, OSError, AttributeError):
        return False


def dialog(kind, options):
    from patchvis.domain.errors import AppError
    try:
        result = subprocess.run(
            [sys.executable, "-I", __file__], input=json.dumps([kind, options]).encode("ascii"),
            capture_output=True, check=True, timeout=300,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise AppError("picker_unavailable", "Local dialog unavailable or timed out. Browse allowed folders.", 503) from exc


def _show(kind, options):
    import tkinter as tk
    from tkinter import filedialog, messagebox

    window = tk.Tk()
    window.withdraw()
    window.attributes("-topmost", True)
    try:
        if kind == "directory":
            folder = filedialog.askdirectory(parent=window, title="PatchVis · 打开目录", mustexist=True)
            return [folder] if folder else []
        if kind == "files":
            paths = filedialog.askopenfilenames(
                parent=window, title="PatchVis · 选择一张切片，可同时选择同目录的 H5",
                filetypes=[("WSI / H5", tuple("*" + ext for ext in options))],
            )
            return list(paths)
        if kind == "confirm":
            return messagebox.askyesno(
                title="PatchVis · 允许本次访问？", parent=window, default="no",
                message=f"允许本机 PatchVis 访问以下目录和全部子目录吗？\n\n{options}\n\n"
                        "本机服务的所有客户端都能浏览、读取该范围内的数据，并可另存 H5。"
                        "授权在本机后端关闭时失效。",
            )
        raise ValueError("Unknown dialog")
    finally:
        window.destroy()


if __name__ == "__main__":
    print(json.dumps(_show(*json.load(sys.stdin))))
