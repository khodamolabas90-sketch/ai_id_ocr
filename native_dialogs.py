"""
باز کردن دیالوگ‌های بومی ویندوز/مک/لینوکس برای انتخاب پوشه یا مسیر ذخیره فایل،
با استفاده از tkinter (که به‌صورت پیش‌فرض همراه پایتون نصب می‌شود).
چون این دیالوگ‌ها روی همان سیستم کاربر (به‌صورت محلی) باز می‌شوند، هیچ داده‌ای
به بیرون ارسال نمی‌شود.
"""
import os
import sys
import threading

from PIL import Image, UnidentifiedImageError

_dialog_lock = threading.Lock()
_SAFE_VIEWER_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif",
    ".tif", ".tiff", ".heic", ".heif", ".hif",
}


def choose_folder(initial_dir: str = None) -> str:
    import tkinter as tk
    from tkinter import filedialog

    with _dialog_lock:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            path = filedialog.askdirectory(initialdir=initial_dir or None)
        finally:
            root.destroy()
        return path or ""


def choose_excel_save_path(initial_dir: str = None, initial_file: str = "database.xlsx") -> str:
    import tkinter as tk
    from tkinter import filedialog

    with _dialog_lock:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            path = filedialog.asksaveasfilename(
                initialdir=initial_dir or None,
                initialfile=initial_file,
                defaultextension=".xlsx",
                filetypes=[("Excel files", "*.xlsx")],
            )
        finally:
            root.destroy()
        return path or ""


def choose_json_file(initial_dir: str = None) -> str:
    """فایل JSON کلاینت Desktop OAuth را با دیالوگ بومی انتخاب می‌کند."""
    import tkinter as tk
    from tkinter import filedialog

    with _dialog_lock:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            path = filedialog.askopenfilename(
                initialdir=initial_dir or None,
                filetypes=[
                    ("JSON files", "*.json"),
                    ("All files", "*.*"),
                ],
            )
        finally:
            root.destroy()
        return path or ""


def open_with_default_app(path: str):
    """فایل را روی ویندوز با برنامهٔ پیش‌فرض سیستم باز می‌کند."""
    absolute_path = os.path.abspath(path)
    if not os.path.isfile(absolute_path):
        raise FileNotFoundError("فایل تصویر پیدا نشد.")
    extension = os.path.splitext(absolute_path)[1].lower()
    if extension not in _SAFE_VIEWER_EXTENSIONS:
        raise ValueError("برای امنیت فقط فایل‌های تصویری قابل بازکردن هستند.")
    try:
        with Image.open(absolute_path) as image:
            image.verify()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError("فایل انتخاب‌شده یک تصویر معتبر نیست.") from exc
    if sys.platform != "win32":
        raise RuntimeError(
            "باز کردن مستقیم Photo Viewer فقط وقتی برنامه روی ویندوز اجرا شود در دسترس است."
        )
    os.startfile(os.path.normpath(absolute_path))
