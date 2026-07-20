"""
تشخیص و تبدیل انعطاف‌پذیر تاریخ‌هایی که از روی مدارک OCR شده‌اند.
تاریخ‌ها ممکن است شمسی یا میلادی باشند و با ارقام فارسی، عربی یا انگلیسی
و جداکننده‌های مختلف (/ - .) نوشته شده باشند.
خروجی تابع اصلی، یک datetime.date میلادی است (برای محاسبات داخلی)،
و تابع کمکی دیگر آن را دوباره به رشته شمسی برای نمایش برمی‌گرداند.
"""
import re
from datetime import date, datetime, timedelta

try:
    import jdatetime
except ImportError:
    jdatetime = None

_PERSIAN_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
_ARABIC_INDIC_DIGITS = "٠١٢٣٤٥٦٧٨٩"


def normalize_digits(s: str) -> str:
    if not s:
        return s
    for i, d in enumerate(_PERSIAN_DIGITS):
        s = s.replace(d, str(i))
    for i, d in enumerate(_ARABIC_INDIC_DIGITS):
        s = s.replace(d, str(i))
    return s


def parse_flexible_date(raw):
    """
    سعی می‌کند یک رشته تاریخ (شمسی یا میلادی) را به date میلادی تبدیل کند.
    در صورت شکست، None برمی‌گرداند.
    """
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw

    raw = str(raw).strip()
    if raw in ("", "Error", "-", "--", "خطا", "None"):
        return None

    s = normalize_digits(raw)
    s = s.replace(".", "/").replace("-", "/").replace("\\", "/")

    iso_match = re.match(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})", s)
    if iso_match:
        try:
            y, m, d = int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3))
            if 1900 <= y <= 2100:
                return date(y, m, d)
        except Exception:
            pass

    s = re.sub(r"[^0-9/]", "", s)
    parts = [p for p in s.split("/") if p != ""]
    if len(parts) != 3:
        return None

    try:
        n0, n1, n2 = int(parts[0]), int(parts[1]), int(parts[2])
    except ValueError:
        return None

    # ترتیب اجزا ممکن است YYYY/MM/DD (کارت ملی) یا DD/MM/YYYY (بعضی پاسپورت‌ها) باشد.
    # اگر جزء اول یا آخر واضحا سال باشد (۴ رقمی یا در بازه‌ی معقول سال)، از همان استفاده می‌شود.
    if len(parts[0]) == 4 or n0 > 31:
        y, m, d = n0, n1, n2
    elif len(parts[2]) == 4 or n2 > 31:
        y, m, d = n2, n1, n0
    else:
        # سال دو رقمی و در ابتدا (رایج‌ترین حالت شمسی کوتاه، مثلا 03/04/12)
        y, m, d = n0, n1, n2

    if y < 100:
        y += 1400  # سال دو رقمی معمولا شمسی است

    try:
        if 1200 <= y <= 1600 and jdatetime is not None:
            jd = jdatetime.date(y, m, d)
            return jd.togregorian()
        if 1900 <= y <= 2100:
            return date(y, m, d)
    except Exception:
        return None
    return None


def to_jalali_str(g_date: date) -> str:
    if jdatetime is None:
        return g_date.strftime("%Y-%m-%d")
    try:
        jd = jdatetime.date.fromgregorian(date=g_date)
        return jd.strftime("%Y/%m/%d")
    except Exception:
        return g_date.strftime("%Y-%m-%d")


def date_range(start: date, end: date, max_days: int = 400):
    """
    لیست تاریخ‌های میلادی بین start و end (شامل هر دو سر بازه) را برمی‌گرداند.
    اگر بازه بیش از max_days روز بود (احتمالا خطای OCR)، None برمی‌گرداند.
    """
    if start > end:
        return None
    total_days = (end - start).days + 1
    if total_days > max_days:
        return None
    return [start + timedelta(days=i) for i in range(total_days)]
