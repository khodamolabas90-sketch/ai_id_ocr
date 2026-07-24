"""
مدیریت تنظیمات برنامه: کلید API هر سرویس هوش مصنوعی، پروایدر فعال،
اندازه دسته پردازش و کلید امنیتی نشست (Session Secret Key).
تنظیمات درون یک فایل JSON کنار فایل اجرایی ذخیره می‌شود.
"""
import json
import os
import secrets
import sys
from copy import deepcopy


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
    "provider_priority": ["gemini"],
    "providers": {
        "gemini": {"api_key": "", "model": "gemini-2.5-pro"},
        "openai": {"api_key": "", "model": "gpt-4o"},
        "anthropic": {"api_key": "", "model": "claude-sonnet-5"},
    },
    "batch_size": 8,
    "parallel_workers": 3,
    "request_timeout_seconds": 120,
    "max_image_size_mb": 1.5,
    "max_attempts_per_model": 4,
    # برای سازگاری با فایل‌های تنظیمات نسخه‌های قدیمی نگه داشته می‌شود.
    "max_retries": 4,
    "caravan_names": [],
    # رشتهٔ خالی یعنی استفاده از پرامپت استاندارد داخل llm_providers/common.py
    "main_prompt": "",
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
            merged = _deep_merge(DEFAULT_SETTINGS, data)
            # مهاجرت بی‌وقفه از تنظیمات تک‌پرووایدری نسخه‌های قدیمی.
            if "provider_priority" not in data:
                merged["provider_priority"] = [
                    data.get("llm_provider", DEFAULT_SETTINGS["llm_provider"])
                ]
            if "max_attempts_per_model" not in data and "max_retries" in data:
                merged["max_attempts_per_model"] = data["max_retries"]
            return merged
        except (OSError, ValueError, TypeError):
            return deepcopy(DEFAULT_SETTINGS)
    return deepcopy(DEFAULT_SETTINGS)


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
