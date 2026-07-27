"""کمک‌تابع‌های ذخیره‌سازی امن و اتمیک فایل‌های JSON محلی."""

import json
import os
import tempfile


def atomic_write_json(path: str, data) -> None:
    """
    JSON را ابتدا کنار فایل مقصد می‌نویسد و سپس با os.replace جایگزین می‌کند.

    در نتیجه قطع برق یا پایان ناگهانی پردازش، فایل اصلی را نیمه‌نوشته باقی
    نمی‌گذارد. روی سیستم‌های غیر ویندوزی نیز مجوز فایل تا حد امکان محدود
    می‌شود؛ در ویندوز کنترل دسترسی از ACL پوشهٔ نصب پیروی می‌کند.
    """
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=os.path.basename(path) + ".",
        suffix=".tmp",
        dir=parent,
        text=True,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.flush()
            os.fsync(output.fileno())
        try:
            os.chmod(temporary_path, 0o600)
        except OSError:
            pass
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            try:
                os.remove(temporary_path)
            except OSError:
                pass
