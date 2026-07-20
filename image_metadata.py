"""
استخراج متادیتای عکس: تاریخ/ساعت ایجاد.
اگر عکس متادیتا (EXIF) نداشته باشد، از تاریخ تغییر فایل روی دیسک استفاده می‌شود.
"""
import os
from datetime import datetime
from PIL import Image, ExifTags

_TAG_NAME_TO_ID = {v: k for k, v in ExifTags.TAGS.items()}
TAG_DATETIME_ORIGINAL = _TAG_NAME_TO_ID.get("DateTimeOriginal")
TAG_DATETIME = _TAG_NAME_TO_ID.get("DateTime")


def _clean(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        try:
            value = value.decode(errors="ignore")
        except Exception:
            value = str(value)
    return str(value).strip().strip("\x00")


def extract_metadata(image_path: str) -> dict:
    """
    خروجی: dict شامل filename و created_at
    """
    filename = os.path.basename(image_path)
    created_at = ""

    try:
        with Image.open(image_path) as img:
            exif = img.getexif()
            if exif:
                raw_dt = exif.get(TAG_DATETIME_ORIGINAL) or exif.get(TAG_DATETIME)
                created_at = _clean(raw_dt)
    except Exception:
        pass

    if created_at:
        try:
            dt = datetime.strptime(created_at, "%Y:%m:%d %H:%M:%S")
            created_at = dt.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            pass

    if not created_at:
        try:
            ts = os.path.getmtime(image_path)
            created_at = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            created_at = ""

    return {
        "filename": filename,
        "created_at": created_at,
    }
