"""
آماده‌سازی همهٔ تصاویر ورودی برای ارسال به مدل.

هر تصویر قابل‌خواندن توسط Pillow (از جمله HEIC/HEIF با pillow-heif) به JPEG
RGB تبدیل می‌شود. کیفیت JPEG با جستجوی دودویی روی بیشترین کیفیت ممکن تنظیم
می‌شود و فقط در صورتی که کاهش کیفیت کافی نباشد، ابعاد تصویر به‌تدریج کم
می‌شود تا سقف حجمی تنظیم‌شده رعایت شود.
"""
import math
import os
import uuid
import warnings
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
MAX_INPUT_FILE_BYTES = 100 * 1024 * 1024
MAX_INPUT_PIXELS = 80_000_000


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


def _encode_jpeg_to_path(image: Image.Image, quality: int, output_path: str) -> int:
    """JPEG را مستقیم روی دیسک می‌نویسد و اندازهٔ فایل را برمی‌گرداند."""
    image.save(
        output_path,
        format="JPEG",
        quality=quality,
        optimize=True,
        progressive=True,
    )
    return os.path.getsize(output_path)


def _best_quality_under_limit(image: Image.Image, max_bytes: int, candidate_path: str):
    """بهترین کیفیت را با فایل آزمایشی دیسکی پیدا می‌کند."""
    low = MIN_JPEG_QUALITY
    high = MAX_JPEG_QUALITY
    best_quality = None
    while low <= high:
        quality = (low + high) // 2
        size = _encode_jpeg_to_path(image, quality, candidate_path)
        if size <= max_bytes:
            best_quality = quality
            low = quality + 1
        else:
            high = quality - 1
    if best_quality is None:
        return None, None
    best_size = _encode_jpeg_to_path(image, best_quality, candidate_path)
    return best_quality, best_size


def convert_to_jpeg_file(source_path: str, output_path: str, max_bytes: int):
    """
    تصویر را بدون نگه‌داشتن خروجی فشرده در RAM، مستقیم به یک JPEG دیسکی
    زیر max_bytes تبدیل می‌کند.
    خروجی: (width, height, quality, file_size)
    """
    if max_bytes < 50_000:
        raise ImagePreparationError("حداکثر حجم تصویر نباید کمتر از ۵۰ کیلوبایت باشد.")
    try:
        source_size = os.path.getsize(source_path)
    except OSError as exc:
        raise ImagePreparationError(f"خواندن فایل ورودی ممکن نشد: {exc}") from exc
    if source_size > MAX_INPUT_FILE_BYTES:
        raise ImagePreparationError(
            "حجم فایل ورودی از سقف ایمن ۱۰۰ مگابایت بیشتر است."
        )
    output_path = os.path.abspath(output_path)
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    candidate_path = output_path + f".{uuid.uuid4().hex}.part"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(source_path) as opened:
                if opened.width * opened.height > MAX_INPUT_PIXELS:
                    raise ImagePreparationError(
                        "ابعاد تصویر از سقف ایمن ۸۰ میلیون پیکسل بیشتر است."
                    )
                image = _to_rgb(opened)
    except ImagePreparationError:
        raise
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        UnidentifiedImageError,
        OSError,
        ValueError,
    ) as exc:
        raise ImagePreparationError(
            f"فایل «{os.path.basename(source_path)}» تصویر معتبر یا قابل‌خواندن نیست: {exc}"
        ) from exc

    try:
        while True:
            quality, size = _best_quality_under_limit(
                image, max_bytes, candidate_path
            )
            if quality is not None:
                os.replace(candidate_path, output_path)
                return image.width, image.height, quality, size

            min_quality_size = _encode_jpeg_to_path(
                image, MIN_JPEG_QUALITY, candidate_path
            )
            longest = max(image.size)
            if longest <= MIN_DIMENSION:
                # در ابعاد بسیار کوچک، آخرین راه رعایت سقف استفاده از کیفیت پایین‌تر است.
                for fallback_quality in range(MIN_JPEG_QUALITY - 1, 29, -5):
                    fallback_size = _encode_jpeg_to_path(
                        image, fallback_quality, candidate_path
                    )
                    if fallback_size <= max_bytes:
                        os.replace(candidate_path, output_path)
                        return (
                            image.width,
                            image.height,
                            fallback_quality,
                            fallback_size,
                        )
                raise ImagePreparationError(
                    "حتی پس از کاهش ایمن ابعاد و کیفیت، تصویر زیر سقف حجمی تعیین‌شده قرار نگرفت."
                )

            ratio = math.sqrt(max_bytes / max(min_quality_size, 1)) * 0.96
            ratio = min(0.90, max(0.55, ratio))
            new_width = max(
                MIN_DIMENSION if image.width >= image.height else 1,
                int(image.width * ratio),
            )
            new_height = max(
                MIN_DIMENSION if image.height >= image.width else 1,
                int(image.height * ratio),
            )
            if new_width >= image.width and new_height >= image.height:
                new_width = max(1, int(image.width * 0.85))
                new_height = max(1, int(image.height * 0.85))
            resized = image.resize(
                (new_width, new_height), Image.Resampling.LANCZOS
            )
            image.close()
            image = resized
    except OSError as exc:
        raise ImagePreparationError(
            f"ذخیرهٔ نسخهٔ JPEG روی دیسک ممکن نشد: {exc}"
        ) from exc
    finally:
        image.close()
        try:
            if os.path.exists(candidate_path):
                os.remove(candidate_path)
        except OSError:
            pass


def prepare_image(source_path: str, output_dir: str, max_bytes: int,
                  sequence: int = 0) -> PreparedImage:
    image_id = f"img_{sequence:05d}_{uuid.uuid4().hex[:12]}"
    os.makedirs(output_dir, exist_ok=True)
    upload_path = os.path.join(output_dir, image_id + ".jpg")
    width, height, _quality, upload_size = convert_to_jpeg_file(
        source_path, upload_path, max_bytes
    )

    return PreparedImage(
        image_id=image_id,
        source_path=os.path.abspath(source_path),
        upload_path=upload_path,
        original_filename=os.path.basename(source_path),
        original_size=os.path.getsize(source_path),
        upload_size=upload_size,
        width=width,
        height=height,
    )
