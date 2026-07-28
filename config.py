"""
مدیریت تنظیمات برنامه: کلید API هر سرویس هوش مصنوعی، پروایدر فعال،
اندازه دسته پردازش و کلید امنیتی نشست (Session Secret Key).
تنظیمات درون یک فایل JSON کنار فایل اجرایی ذخیره می‌شود.
"""
import hashlib
import json
import os
import secrets
import sys
from copy import deepcopy

import ocr_fields
from storage_utils import atomic_write_json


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

# نسخه‌های قبلی متن بلند پیش‌فرض را هنگام ذخیرهٔ فرم به‌عنوان main_prompt
# نگه می‌داشتند. این اثرانگشت فقط همان متن دقیق و دست‌نخورده را تشخیص می‌دهد؛
# بنابراین پرامپت‌های واقعاً سفارشی کاربر هرگز بازنویسی نمی‌شوند.
_BUNDLED_PROMPT_SHA256 = {
    # پرامپت بلند نسخهٔ نخست
    "845d9af8cfe722520b12284e072a1b3e7283291cc3c542fd53a8766aa8edab65",
    # پرامپت فشردهٔ نسخهٔ کنترل هزینه
    "cb7ad768c5df9c6384140615c09ac6e2c742df60a48326b0ae2a3a4583d2349c",
}

DEFAULT_SETTINGS = {
    "llm_provider": "gemini",
    "provider_priority": ["gemini"],
    # هر اولویت، مدل مستقل خودش را دارد؛ در نتیجه یک پرووایدر می‌تواند
    # چند بار با مدل‌های متفاوت در زنجیرهٔ fallback حضور داشته باشد.
    "model_priority": [
        {"provider": "gemini", "model": "gemini-3.1-flash-lite"},
    ],
    "providers": {
        # model برای سازگاری با settings.json نسخه‌های قبلی نگه داشته می‌شود.
        "gemini": {"api_key": "", "model": "gemini-3.1-flash-lite"},
        "openai": {"api_key": "", "model": "gpt-4o"},
        "anthropic": {"api_key": "", "model": "claude-sonnet-5"},
    },
    "batch_size": 8,
    "parallel_workers": 3,
    "request_timeout_seconds": 120,
    "max_image_size_mb": 1.5,
    "max_attempts_per_model": 2,
    # برای سازگاری با فایل‌های تنظیمات نسخه‌های قدیمی نگه داشته می‌شود.
    "max_retries": 2,
    # رزولوشن medium برای OCR خوانا است و در Gemini 3 حدود نصف high
    # توکن تصویری مصرف می‌کند. کاربر در صورت نیاز می‌تواند آن را تغییر دهد.
    "gemini_media_resolution": "medium",
    # سقف خروجی متناسب با تعداد تصاویر هر دسته محاسبه می‌شود.
    "max_output_tokens_per_image": 512,
    # ماندهٔ واقعی در API عمومی مدل‌ها موجود نیست. در صورت فعال‌سازی،
    # مانده از مقدار اولیه منهای هزینه‌های ثبت‌شده در دفترکل محلی محاسبه می‌شود.
    "budget_tracking": {
        "gemini": {
            "enabled": False,
            "starting_balance_usd": 0.0,
            "minimum_balance_usd": 0.0,
        },
        "openai": {
            "enabled": False,
            "starting_balance_usd": 0.0,
            "minimum_balance_usd": 0.0,
        },
        "anthropic": {
            "enabled": False,
            "starting_balance_usd": 0.0,
            "minimum_balance_usd": 0.0,
        },
    },
    # نبود این کلید در تنظیمات نسخه‌های قبلی به معنی فعال بودن همهٔ فیلدهاست.
    "active_extraction_fields": list(ocr_fields.DEFAULT_ACTIVE_FIELDS),
    "caravan_names": [],
    # رشتهٔ خالی یعنی استفاده از پرامپت استاندارد داخل llm_providers/common.py
    "main_prompt": "",
    "excel_path": os.path.join(BASE_DIR, "database.xlsx"),
    "last_image_source": "local",
    "last_folder": "",
    "last_drive_folder": "",
    "google_drive_client_secret_path": "",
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
            saved_prompt = str(data.get("main_prompt") or "").strip()
            if (
                saved_prompt
                and hashlib.sha256(saved_prompt.encode("utf-8")).hexdigest()
                in _BUNDLED_PROMPT_SHA256
            ):
                # رشتهٔ خالی باعث استفاده از پرامپت کوتاه و بهینهٔ نسخهٔ
                # جاری می‌شود و در ذخیرهٔ بعدی نیز به شکل جدید ثبت خواهد شد.
                merged["main_prompt"] = ""
            merged["active_extraction_fields"] = (
                ocr_fields.normalize_active_fields(
                    data.get("active_extraction_fields"),
                    fallback_to_all=True,
                )
            )
            # مهاجرت بی‌وقفه از تنظیمات تک‌پرووایدری نسخه‌های قدیمی.
            if "provider_priority" not in data:
                merged["provider_priority"] = [
                    data.get("llm_provider", DEFAULT_SETTINGS["llm_provider"])
                ]
            if "model_priority" not in data:
                migrated_priorities = []
                for provider_id in merged.get("provider_priority") or []:
                    provider_id = str(provider_id or "").strip()
                    if not provider_id:
                        continue
                    provider_settings = merged.get("providers", {}).get(
                        provider_id, {}
                    )
                    migrated_priorities.append({
                        "provider": provider_id,
                        "model": str(provider_settings.get("model", "")).strip(),
                    })
                merged["model_priority"] = migrated_priorities
            if "max_attempts_per_model" not in data and "max_retries" in data:
                merged["max_attempts_per_model"] = data["max_retries"]
            return merged
        except (OSError, ValueError, TypeError):
            return deepcopy(DEFAULT_SETTINGS)
    return deepcopy(DEFAULT_SETTINGS)


def save_settings(new_settings: dict):
    current = load_settings()
    merged = _deep_merge(current, new_settings)
    atomic_write_json(CONFIG_PATH, merged)
    return merged


def reset_settings():
    """تنظیمات کاربر را به پیش‌فرض برمی‌گرداند و کلید نشست را حفظ می‌کند."""
    current = load_settings()
    defaults = deepcopy(DEFAULT_SETTINGS)
    defaults["flask_secret_key"] = current.get("flask_secret_key", "")
    atomic_write_json(CONFIG_PATH, defaults)
    return defaults


def get_or_create_secret_key():
    settings = load_settings()
    if not settings.get("flask_secret_key"):
        new_key = secrets.token_hex(32)
        settings = save_settings({"flask_secret_key": new_key})
    return settings["flask_secret_key"]
