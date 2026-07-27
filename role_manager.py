"""تعریف نقش‌های پویا و مجوزهای جزئی سامانه."""

import json
import os
import re
import threading
from copy import deepcopy

import config
from storage_utils import atomic_write_json

ROLES_PATH = os.path.join(config.BASE_DIR, "roles.json")

PERMISSION_DEFINITIONS = (
    {
        "key": "view_dashboard",
        "label": "مشاهده صفحه اصلی و وضعیت کلی",
        "group": "عمومی",
    },
    {
        "key": "manage_settings",
        "label": "ویرایش تنظیمات پردازش و کلیدهای API",
        "group": "پیکربندی",
    },
    {
        "key": "edit_main_prompt",
        "label": "ویرایش پرامپت اصلی",
        "group": "پیکربندی",
    },
    {
        "key": "reset_settings",
        "label": "بازگردانی تنظیمات اولیه",
        "group": "پیکربندی",
    },
    {
        "key": "run_ocr",
        "label": "انتخاب پوشه، اجرای OCR و توقف پردازش",
        "group": "پردازش",
    },
    {
        "key": "view_network",
        "label": "مشاهده و به‌روزرسانی IP و موقعیت اتصال",
        "group": "پردازش",
    },
    {
        "key": "view_api_balance",
        "label": "مشاهده مانده و هزینه برآوردی API",
        "group": "پردازش",
    },
    {
        "key": "view_system_log",
        "label": "مشاهده لاگ سیستم",
        "group": "لاگ‌ها",
    },
    {
        "key": "clear_system_log",
        "label": "پاک‌کردن لاگ سیستم",
        "group": "لاگ‌ها",
    },
    {
        "key": "view_model_log",
        "label": "مشاهده لاگ request/response مدل",
        "group": "لاگ‌ها",
    },
    {
        "key": "clear_model_log",
        "label": "پاک‌کردن لاگ تبادل مدل",
        "group": "لاگ‌ها",
    },
    {
        "key": "view_people",
        "label": "مشاهده جدول افراد",
        "group": "جداول",
    },
    {
        "key": "view_summary",
        "label": "مشاهده جدول خلاصه",
        "group": "جداول",
    },
    {
        "key": "edit_people",
        "label": "ویرایش ردیف‌های جدول افراد",
        "group": "جداول",
    },
    {
        "key": "delete_people",
        "label": "حذف دائمی ردیف‌های افراد",
        "group": "جداول",
    },
    {
        "key": "open_images",
        "label": "بازکردن تصویر مربوط به رکورد",
        "group": "جداول",
    },
    {
        "key": "manage_users",
        "label": "ایجاد، حذف و ویرایش کاربران",
        "group": "مدیریت",
    },
    {
        "key": "manage_roles",
        "label": "تعریف نقش و تعیین مجوزهای نقش‌ها",
        "group": "مدیریت",
    },
)

PERMISSION_KEYS = tuple(item["key"] for item in PERMISSION_DEFINITIONS)
PERMISSION_KEY_SET = frozenset(PERMISSION_KEYS)
ADMIN_CRITICAL_PERMISSIONS = frozenset({"manage_users", "manage_roles"})

DEFAULT_ROLES = {
    "admin": {
        "label": "ادمین",
        "permissions": list(PERMISSION_KEYS),
        "built_in": True,
    },
    "config": {
        "label": "پیکربندی",
        "permissions": [
            "view_dashboard",
            "manage_settings",
            "run_ocr",
            "view_network",
            "view_api_balance",
            "view_system_log",
            "clear_system_log",
            "view_model_log",
            "clear_model_log",
            "view_people",
            "view_summary",
            "edit_people",
            "delete_people",
            "open_images",
        ],
        "built_in": True,
    },
    "monitor": {
        "label": "مانیتورینگ",
        "permissions": [
            "view_dashboard",
            "view_people",
            "view_summary",
            "open_images",
        ],
        "built_in": True,
    },
}

_ROLE_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
_lock = threading.RLock()


def _normalize_permissions(values) -> list:
    if not isinstance(values, list):
        return []
    selected = {str(value or "").strip() for value in values}
    return [key for key in PERMISSION_KEYS if key in selected]


def _normalize_role(role_key: str, value: dict, default=None) -> dict:
    default = default or {}
    label = str(value.get("label") or default.get("label") or role_key).strip()
    permissions = _normalize_permissions(
        value.get("permissions", default.get("permissions", []))
    )
    if role_key == "admin":
        selected = set(permissions) | set(ADMIN_CRITICAL_PERMISSIONS)
        permissions = [key for key in PERMISSION_KEYS if key in selected]
    return {
        "label": label[:64] or role_key,
        "permissions": permissions,
        "built_in": bool(default.get("built_in") or value.get("built_in")),
    }


def load_roles() -> dict:
    with _lock:
        raw = {}
        if os.path.exists(ROLES_PATH):
            try:
                with open(ROLES_PATH, "r", encoding="utf-8") as source:
                    loaded = json.load(source)
                if isinstance(loaded, dict):
                    raw = loaded
            except (OSError, ValueError, TypeError):
                raw = {}

        roles = {}
        for role_key, default in DEFAULT_ROLES.items():
            candidate = raw.get(role_key)
            roles[role_key] = _normalize_role(
                role_key,
                candidate if isinstance(candidate, dict) else {},
                default,
            )
        for role_key, value in raw.items():
            if (
                role_key not in roles
                and _ROLE_KEY_PATTERN.fullmatch(str(role_key))
                and isinstance(value, dict)
            ):
                roles[role_key] = _normalize_role(role_key, value)
        return roles


def save_roles(roles: dict) -> dict:
    with _lock:
        normalized = {}
        for role_key, value in roles.items():
            if _ROLE_KEY_PATTERN.fullmatch(str(role_key)) and isinstance(value, dict):
                default = DEFAULT_ROLES.get(role_key, {})
                normalized[role_key] = _normalize_role(role_key, value, default)
        for role_key, default in DEFAULT_ROLES.items():
            if role_key not in normalized:
                normalized[role_key] = deepcopy(default)
        atomic_write_json(ROLES_PATH, normalized)
        return normalized


def list_roles() -> list:
    return [
        {
            "key": key,
            "label": value["label"],
            "permissions": list(value["permissions"]),
            "built_in": bool(value.get("built_in")),
        }
        for key, value in load_roles().items()
    ]


def role_exists(role_key: str) -> bool:
    return str(role_key or "") in load_roles()


def role_label(role_key: str) -> str:
    role = load_roles().get(str(role_key or ""))
    return role["label"] if role else str(role_key or "")


def permissions_for_role(role_key: str) -> frozenset:
    role = load_roles().get(str(role_key or ""))
    return frozenset(role["permissions"] if role else [])


def has_permission(role_key: str, permission: str) -> bool:
    return permission in permissions_for_role(role_key)


def create_role(role_key: str, label: str, permissions: list) -> tuple:
    role_key = str(role_key or "").strip().lower()
    label = str(label or "").strip()
    if not _ROLE_KEY_PATTERN.fullmatch(role_key):
        return (
            False,
            "شناسه نقش باید ۲ تا ۳۲ نویسه و فقط شامل حروف کوچک انگلیسی، عدد، خط تیره یا زیرخط باشد.",
        )
    if not label or len(label) > 64:
        return False, "عنوان نقش باید بین ۱ تا ۶۴ نویسه باشد."
    unknown = [value for value in permissions or [] if value not in PERMISSION_KEY_SET]
    if unknown:
        return False, f"مجوز ناشناخته است: {unknown[0]}"
    with _lock:
        roles = load_roles()
        if role_key in roles:
            return False, "این شناسه نقش قبلاً ثبت شده است."
        roles[role_key] = {
            "label": label,
            "permissions": _normalize_permissions(permissions),
            "built_in": False,
        }
        save_roles(roles)
    return True, "نقش ایجاد شد."


def update_role(role_key: str, label: str, permissions: list) -> tuple:
    role_key = str(role_key or "").strip()
    label = str(label or "").strip()
    if not label or len(label) > 64:
        return False, "عنوان نقش باید بین ۱ تا ۶۴ نویسه باشد."
    if not isinstance(permissions, list):
        return False, "فهرست مجوزها معتبر نیست."
    unknown = [value for value in permissions if value not in PERMISSION_KEY_SET]
    if unknown:
        return False, f"مجوز ناشناخته است: {unknown[0]}"
    with _lock:
        roles = load_roles()
        if role_key not in roles:
            return False, "نقش پیدا نشد."
        roles[role_key]["label"] = label
        roles[role_key]["permissions"] = _normalize_permissions(permissions)
        save_roles(roles)
    return True, "نقش بروزرسانی شد."


def delete_role(role_key: str) -> tuple:
    role_key = str(role_key or "").strip()
    with _lock:
        roles = load_roles()
        role = roles.get(role_key)
        if not role:
            return False, "نقش پیدا نشد."
        if role.get("built_in") or role_key in DEFAULT_ROLES:
            return False, "نقش‌های پیش‌فرض قابل حذف نیستند."
        del roles[role_key]
        save_roles(roles)
    return True, "نقش حذف شد."
