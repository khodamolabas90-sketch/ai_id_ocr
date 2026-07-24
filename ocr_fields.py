"""تعریف مرکزی فیلدهای قابل‌انتخاب برای استخراج OCR."""

DISABLED_VALUE = "غیرفعال"

FIELD_DEFINITIONS = (
    {"key": "first_name", "label": "نام", "group": "اطلاعات هویتی"},
    {"key": "last_name", "label": "نام خانوادگی", "group": "اطلاعات هویتی"},
    {"key": "national_id", "label": "کد ملی", "group": "اطلاعات هویتی"},
    {"key": "birth_date", "label": "تاریخ تولد", "group": "اطلاعات هویتی"},
    {"key": "gender", "label": "جنسیت", "group": "اطلاعات هویتی"},
    {"key": "group_name", "label": "نام گروه/کاروان", "group": "اطلاعات سفر"},
    {"key": "mobile_number", "label": "شماره موبایل", "group": "اطلاعات سفر"},
    {"key": "entry_date", "label": "تاریخ ورود", "group": "اطلاعات سفر"},
    {"key": "entry_time", "label": "زمان ورود", "group": "اطلاعات سفر"},
    {"key": "exit_date", "label": "تاریخ خروج", "group": "اطلاعات سفر"},
    {"key": "exit_time", "label": "زمان خروج", "group": "اطلاعات سفر"},
    {
        "key": "confidence_percent",
        "label": "درصد اطمینان",
        "group": "کنترل کیفیت",
    },
    {"key": "notes", "label": "توضیحات و ابهام‌ها", "group": "کنترل کیفیت"},
)

FIELD_KEYS = tuple(field["key"] for field in FIELD_DEFINITIONS)
FIELD_KEY_SET = frozenset(FIELD_KEYS)
DEFAULT_ACTIVE_FIELDS = list(FIELD_KEYS)


def normalize_active_fields(values, *, fallback_to_all: bool = True) -> list:
    """
    فهرست را بر اساس ترتیب ثابت رابط مرتب و پاک‌سازی می‌کند.

    این تابع برای خواندن تنظیمات قدیمی/خراب محافظه‌کار است. اعتبارسنجی
    سخت‌گیرانهٔ ورودی کاربر در validate_active_fields انجام می‌شود.
    """
    if not isinstance(values, list):
        return list(FIELD_KEYS) if fallback_to_all else []
    requested = {
        str(value or "").strip()
        for value in values
        if str(value or "").strip() in FIELD_KEY_SET
    }
    normalized = [key for key in FIELD_KEYS if key in requested]
    if not normalized and fallback_to_all:
        return list(FIELD_KEYS)
    return normalized


def validate_active_fields(values) -> list:
    """فهرست ارسالی رابط را اعتبارسنجی و با ترتیب استاندارد برمی‌گرداند."""
    if not isinstance(values, list):
        raise ValueError("فهرست پارامترهای استخراج معتبر نیست.")

    submitted = [str(value or "").strip() for value in values]
    if any(not value for value in submitted):
        raise ValueError("نام یکی از پارامترهای استخراج خالی است.")
    unknown = [value for value in submitted if value not in FIELD_KEY_SET]
    if unknown:
        raise ValueError(f"پارامتر استخراج ناشناخته است: {unknown[0]}")
    if len(submitted) != len(set(submitted)):
        raise ValueError("یک پارامتر استخراج بیش از یک بار ارسال شده است.")
    if not submitted:
        raise ValueError("حداقل یک پارامتر استخراج باید فعال باشد.")

    requested = set(submitted)
    return [key for key in FIELD_KEYS if key in requested]


def fields_for_ui() -> list:
    """کپی امن تعاریف برای ارسال به قالب رابط کاربری."""
    return [dict(field) for field in FIELD_DEFINITIONS]
