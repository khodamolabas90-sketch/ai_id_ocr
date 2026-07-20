"""
مدیریت تنظیمات برنامه: کلید API هر سرویس هوش مصنوعی، پروایدر فعال،
اندازه دسته پردازش و کلید امنیتی نشست (Session Secret Key).
تنظیمات درون یک فایل JSON کنار فایل اجرایی ذخیره می‌شود.
"""
import json
import os
import secrets
import sys


def get_base_dir():
    """
    مسیر پایه برنامه را برمی‌گرداند.
    وقتی برنامه به exe تبدیل شود (PyInstaller)، فایل‌های کنار exe در
    sys.executable قرار دارند، نه در پوشه موقت استخراج‌شده.
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


BASE_DIR = get_base_dir()
CONFIG_PATH = os.path.join(BASE_DIR, "settings.json")

DEFAULT_SETTINGS = {
    "llm_provider": "gemini",
    "providers": {
        "gemini": {"api_key": "", "model": "gemini-2.5-pro"},
        "openai": {"api_key": "", "model": "gpt-4o"},
        "anthropic": {"api_key": "", "model": "claude-sonnet-5"},
    },
    "batch_size": 8,
    "max_retries": 4,
    "excel_path": os.path.join(BASE_DIR, "database.xlsx"),
    "last_folder": "",
    "flask_secret_key": "",
}


def _deep_merge(base: dict, override: dict) -> dict:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def load_settings():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            return _deep_merge(DEFAULT_SETTINGS, data)
        except Exception:
            return DEFAULT_SETTINGS.copy()
    return DEFAULT_SETTINGS.copy()


def save_settings(new_settings: dict):
    current = load_settings()
    merged = _deep_merge(current, new_settings)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
    return merged


def get_or_create_secret_key():
    settings = load_settings()
    if not settings.get("flask_secret_key"):
        new_key = secrets.token_hex(32)
        settings = save_settings({"flask_secret_key": new_key})
    return settings["flask_secret_key"]
