"""
آماده‌سازی همهٔ تصاویر ورودی برای ارسال به مدل.

هر تصویر قابل‌خواندن توسط Pillow (از جمله HEIC/HEIF با pillow-heif) به JPEG
RGB تبدیل می‌شود. کیفیت JPEG با جستجوی دودویی روی بیشترین کیفیت ممکن تنظیم
می‌شود و فقط در صورتی که کاهش کیفیت کافی نباشد، ابعاد تصویر به‌تدریج کم
می‌شود تا سقف حجمی تنظیم‌شده رعایت شود.
"""
import io
import math
import os
import uuid
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:
    register_heif_opener = None


MIN_JPEG_QUALITY = 70
MAX_JPEG_QUALITY = 95
MIN_DIMENSION = 640


class ImagePreparationError(Exception):
    pass


@dataclass(frozen=True)
class PreparedImage:
    image_id: str
    source_path: str
    upload_path: str
    original_filename: str
    original_size: int
    upload_size: int
    width: int
    height: int


def supported_extensions():
    extensions = {ext.lower() for ext in Image.registered_extensions()}
    extensions.update({".heic", ".heif", ".hif"})
    return extensions


def is_supported_image_path(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in supported_extensions()


def _to_rgb(image: Image.Image) -> Image.Image:
    image = ImageOps.exif_transpose(image)
    if getattr(image, "is_animated", False):
        image.seek(0)
    if image.mode == "RGB":
        return image.copy()
    if image.mode in ("RGBA", "LA") or "transparency" in image.info:
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")


def _encode_jpeg(image: Image.Image, quality: int) -> bytes:
    output = io.BytesIO()
    image.save(
        output,
        format="JPEG",
        quality=quality,
        optimize=True,
        progressive=True,
    )
    return output.getvalue()


def _best_quality_under_limit(image: Image.Image, max_bytes: int):
    """(bytes, quality) یا (None, None) اگر کیفیت حداقل هم جا نشود."""
    low = MIN_JPEG_QUALITY
    high = MAX_JPEG_QUALITY
    best_data = None
    best_quality = None
    while low <= high:
        quality = (low + high) // 2
        data = _encode_jpeg(image, quality)
        if len(data) <= max_bytes:
            best_data = data
            best_quality = quality
            low = quality + 1
        else:
            high = quality - 1
    return best_data, best_quality


def convert_to_jpeg_bytes(source_path: str, max_bytes: int):
    """
    تصویر را با بیشترین کیفیت عملی به JPEG زیر max_bytes تبدیل می‌کند.
    خروجی: (jpeg_bytes, width, height, quality)
    """
    if max_bytes < 50_000:
        raise ImagePreparationError("حداکثر حجم تصویر نباید کمتر از ۵۰ کیلوبایت باشد.")
    try:
        with Image.open(source_path) as opened:
            image = _to_rgb(opened)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ImagePreparationError(
            f"فایل «{os.path.basename(source_path)}» تصویر معتبر یا قابل‌خواندن نیست: {exc}"
        ) from exc

    while True:
        data, quality = _best_quality_under_limit(image, max_bytes)
        if data is not None:
            return data, image.width, image.height, quality

        min_quality_data = _encode_jpeg(image, MIN_JPEG_QUALITY)
        longest = max(image.size)
        if longest <= MIN_DIMENSION:
            # در ابعاد بسیار کوچک، آخرین راه رعایت سقف استفاده از کیفیت پایین‌تر است.
            for fallback_quality in range(MIN_JPEG_QUALITY - 1, 29, -5):
                fallback = _encode_jpeg(image, fallback_quality)
                if len(fallback) <= max_bytes:
                    return fallback, image.width, image.height, fallback_quality
            raise ImagePreparationError(
                "حتی پس از کاهش ایمن ابعاد و کیفیت، تصویر زیر سقف حجمی تعیین‌شده قرار نگرفت."
            )

        ratio = math.sqrt(max_bytes / max(len(min_quality_data), 1)) * 0.96
        ratio = min(0.90, max(0.55, ratio))
        new_width = max(MIN_DIMENSION if image.width >= image.height else 1, int(image.width * ratio))
        new_height = max(MIN_DIMENSION if image.height >= image.width else 1, int(image.height * ratio))
        if new_width >= image.width and new_height >= image.height:
            new_width = max(1, int(image.width * 0.85))
            new_height = max(1, int(image.height * 0.85))
        image = image.resize((new_width, new_height), Image.Resampling.LANCZOS)


def prepare_image(source_path: str, output_dir: str, max_bytes: int,
                  sequence: int = 0) -> PreparedImage:
    image_id = f"img_{sequence:05d}_{uuid.uuid4().hex[:12]}"
    jpeg_data, width, height, _quality = convert_to_jpeg_bytes(source_path, max_bytes)
    upload_path = os.path.join(output_dir, image_id + ".jpg")
    try:
        with open(upload_path, "wb") as output:
            output.write(jpeg_data)
    except OSError as exc:
        raise ImagePreparationError(f"ذخیرهٔ نسخهٔ موقت JPEG ممکن نشد: {exc}") from exc

    return PreparedImage(
        image_id=image_id,
        source_path=os.path.abspath(source_path),
        upload_path=upload_path,
        original_filename=os.path.basename(source_path),
        original_size=os.path.getsize(source_path),
        upload_size=len(jpeg_data),
        width=width,
        height=height,
    )
