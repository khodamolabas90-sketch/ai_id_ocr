"""
باز کردن دیالوگ‌های بومی ویندوز/مک/لینوکس برای انتخاب پوشه یا مسیر ذخیره فایل،
با استفاده از tkinter (که به‌صورت پیش‌فرض همراه پایتون نصب می‌شود).
چون این دیالوگ‌ها روی همان سیستم کاربر (به‌صورت محلی) باز می‌شوند، هیچ داده‌ای
به بیرون ارسال نمی‌شود.
"""
import threading

_dialog_lock = threading.Lock()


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
