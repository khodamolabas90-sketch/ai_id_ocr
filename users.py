"""
مدیریت کاربران و سطوح دسترسی.
رمزهای عبور هرگز به‌صورت متن ساده ذخیره نمی‌شوند؛ از هش نمکی امن
Werkzeug استفاده می‌شود و هش‌های نسخه‌های قبلی نیز قابل اعتبارسنجی می‌مانند.

سه نقش:
- admin      : دسترسی کامل + مدیریت کاربران
- config     : تنظیمات، اجرای OCR، مشاهده لاگ/جداول
- monitor    : فقط مشاهده و جستجوی جداول
"""
import json
import os
import re
import threading
from datetime import datetime, timedelta

from werkzeug.security import generate_password_hash, check_password_hash

import config
import role_manager
from storage_utils import atomic_write_json

USERS_PATH = os.path.join(config.BASE_DIR, "users.json")

_lock = threading.RLock()
_attempt_lock = threading.Lock()
_USERNAME_PATTERN = re.compile(r"^[^\s/\\<>:\"|?*]{1,64}$")

# قفل موقت حساب بعد از تلاش‌های ناموفق پیاپی برای ورود (محافظت در برابر حمله جستجوی رمز)
_FAILED_ATTEMPTS = {}  # username -> {"count": int, "locked_until": datetime|None}
MAX_FAILED_ATTEMPTS = 5
LOCK_DURATION_MINUTES = 10


def users_exist() -> bool:
    return os.path.exists(USERS_PATH)


def _load_raw() -> dict:
    if not os.path.exists(USERS_PATH):
        return {}
    try:
        with open(USERS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_raw(data: dict):
    atomic_write_json(USERS_PATH, data)


def list_users():
    with _lock:
        data = _load_raw()
        return [
            {"username": u, "role": info.get("role"), "created_at": info.get("created_at", "")}
            for u, info in data.items()
        ]


def get_user(username: str):
    with _lock:
        info = _load_raw().get(str(username or ""))
        return dict(info) if isinstance(info, dict) else None


def get_user_role(username: str):
    info = get_user(username)
    return info.get("role") if info else None


def count_users_with_role(role: str) -> int:
    with _lock:
        return sum(
            1 for info in _load_raw().values()
            if isinstance(info, dict) and info.get("role") == role
        )


def create_user(username: str, password: str, role: str) -> tuple:
    username = username.strip()
    if not username or not password:
        return False, "نام کاربری و رمز عبور نمی‌توانند خالی باشند."
    if not _USERNAME_PATTERN.fullmatch(username):
        return False, "نام کاربری نامعتبر است یا بیش از ۶۴ نویسه دارد."
    if not role_manager.role_exists(role):
        return False, "نقش نامعتبر است."
    if len(password) < 8:
        return False, "رمز عبور باید حداقل ۸ کاراکتر باشد."

    with _lock:
        data = _load_raw()
        if username in data:
            return False, "این نام کاربری قبلا ثبت شده است."
        data[username] = {
            "password_hash": generate_password_hash(password),
            "role": role,
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        _save_raw(data)
    return True, "کاربر با موفقیت ایجاد شد."


def delete_user(username: str) -> tuple:
    with _lock:
        data = _load_raw()
        if username not in data:
            return False, "کاربر پیدا نشد."
        admin_count = sum(1 for info in data.values() if info.get("role") == "admin")
        if data[username].get("role") == "admin" and admin_count <= 1:
            return False, "نمی‌توان تنها کاربر ادمین سامانه را حذف کرد."
        del data[username]
        _save_raw(data)
    return True, "کاربر حذف شد."


def set_role(username: str, role: str) -> tuple:
    if not role_manager.role_exists(role):
        return False, "نقش نامعتبر است."
    with _lock:
        data = _load_raw()
        if username not in data:
            return False, "کاربر پیدا نشد."
        admin_count = sum(1 for info in data.values() if info.get("role") == "admin")
        if data[username].get("role") == "admin" and role != "admin" and admin_count <= 1:
            return False, "نمی‌توان نقش تنها کاربر ادمین سامانه را تغییر داد."
        data[username]["role"] = role
        _save_raw(data)
    return True, "نقش کاربر بروزرسانی شد."


def set_password(username: str, new_password: str) -> tuple:
    if len(new_password) < 8:
        return False, "رمز عبور باید حداقل ۸ کاراکتر باشد."
    with _lock:
        data = _load_raw()
        if username not in data:
            return False, "کاربر پیدا نشد."
        data[username]["password_hash"] = generate_password_hash(new_password)
        _save_raw(data)
    return True, "رمز عبور بروزرسانی شد."


def _is_locked(username: str) -> bool:
    with _attempt_lock:
        entry = _FAILED_ATTEMPTS.get(username)
        if not entry or not entry.get("locked_until"):
            return False
        if datetime.now() >= entry["locked_until"]:
            _FAILED_ATTEMPTS.pop(username, None)
            return False
        return True


def _register_failed_attempt(username: str):
    with _attempt_lock:
        entry = _FAILED_ATTEMPTS.setdefault(
            username, {"count": 0, "locked_until": None}
        )
        entry["count"] += 1
        if entry["count"] >= MAX_FAILED_ATTEMPTS:
            entry["locked_until"] = (
                datetime.now() + timedelta(minutes=LOCK_DURATION_MINUTES)
            )
            entry["count"] = 0


def _clear_failed_attempts(username: str):
    with _attempt_lock:
        _FAILED_ATTEMPTS.pop(username, None)


def verify_login(username: str, password: str):
    """
    خروجی: (ok: bool, role_or_None, پیام خطا در صورت شکست)
    """
    username = username.strip()
    if _is_locked(username):
        return False, None, "به‌دلیل تلاش‌های ناموفق پیاپی، این حساب موقتا قفل شده است. کمی بعد دوباره تلاش کنید."

    with _lock:
        data = _load_raw()
    info = data.get(username)
    if not info or not check_password_hash(info.get("password_hash", ""), password):
        _register_failed_attempt(username)
        return False, None, "نام کاربری یا رمز عبور اشتباه است."

    _clear_failed_attempts(username)
    return True, info.get("role"), ""


def create_initial_admin(username: str, password: str) -> tuple:
    # بررسی و ایجاد در یک قفل انجام می‌شود تا دو درخواست هم‌زمان setup
    # نتوانند دو ادمین اولیه ایجاد کنند.
    with _lock:
        if users_exist():
            return False, "کاربر ادمین قبلا ایجاد شده است."
        return create_user(username, password, "admin")
