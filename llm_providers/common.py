"""
اجزای مشترک بین همه‌ی پرووایدرهای هوش مصنوعی (Gemini، OpenAI، Anthropic و ...):
پرامپت یکسان، شمای JSON یکسان، پس‌پردازش یکسان (فارسی‌سازی، تاریخ شمسی، "خطا")
و مهم‌تر از همه: یک مکانیزم Timeout واقعی و تضمینی که اجازه نمی‌دهد هیچ
تماس شبکه‌ای برای همیشه بدون پاسخ بماند، به‌علاوه تشخیص محدودیت نرخ درخواست
(Rate Limit) برای توقف تلاش روی همان مدل و رفتن به اولویت بعدی.
"""
import base64
import io
import json
import re
import threading
import time

from PIL import Image, ImageDraw

import applog
import date_utils

logger = applog.get_logger()

ERROR_VALUE = "خطا"

REQUIRED_FIELDS = [
    "first_name", "last_name", "national_id", "birth_date", "gender",
    "group_name", "mobile_number", "entry_date", "entry_time",
    "exit_date", "exit_time",
]

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "image_id": {
                        "type": "string",
                        "description": "Exact IMAGE_ID preceding the image",
                    },
                    "first_name": {"type": "string"},
                    "last_name": {"type": "string"},
                    "national_id": {"type": "string"},
                    "birth_date": {"type": "string"},
                    "gender": {"type": "string"},
                    "group_name": {"type": "string"},
                    "mobile_number": {"type": "string"},
                    "entry_date": {"type": "string"},
                    "entry_time": {"type": "string"},
                    "exit_date": {"type": "string"},
                    "exit_time": {"type": "string"},
                    "confidence_percent": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 100,
                    },
                    "notes": {"type": "string"},
                },
                "required": [
                    "image_id", "first_name", "last_name", "national_id",
                    "birth_date", "gender", "group_name", "mobile_number",
                    "entry_date", "entry_time", "exit_date", "exit_time",
                    "confidence_percent", "notes",
                ],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}

DEFAULT_SYSTEM_PROMPT = """
OCR Iranian pilgrimage documents. One photo may contain a passport,
national card, travel card, handwritten sheet, or any combination. Produce
exactly one record per IMAGE_ID and never mix or reorder people.

Extract: first_name, last_name, national_id, birth_date, gender, group_name,
mobile_number, entry_date, entry_time, exit_date, exit_time,
confidence_percent, notes.

Rules:
- Labels/order may be absent; infer each field from value shape and context,
  not fixed position. Combine identity and travel data found in the same photo.
- Output names/text in Persian. Transliterate Latin-only names to Persian.
- Dates are Jalali YYYY/MM/DD; convert Gregorian dates. This trip is
  1405/05/06..1405/05/15, so complete partial travel dates within that range.
- gender is exactly "مرد" or "زن". Infer from explicit sex, اسکان برادران/
  اسکان خواهران, then first name; otherwise "خطا".
- group_name must be copied verbatim from the runtime caravan list.
- The handwritten Persian mobile number is critical: inspect it twice,
  distinguish ۰/۵/۶, ۱/۲/۷, ۳/۸, convert digits to ASCII, and accept only a
  supported Iranian 11-digit 09xxxxxxxxx. Never borrow digits from national
  ID and never guess.
- entry_time/exit_time is exactly "صبح", "ظهر", or "مغرب". ص=صبح، ظ=ظهر،
  ش/شب=مغرب، م/مغرب=مغرب.
- national_id contains digits only. notes is brief Persian and empty if no issue.
- confidence_percent is integer 0..100; reduce it for any ambiguity or "خطا".
- Any missing/illegible/unsupported field is exactly "خطا", never blank or
  fabricated.
- Copy each preceding IMAGE_ID exactly into its own result.
"""

# نام قدیمی برای سازگاری با افزونه‌های پرووایدر احتمالی بیرون از مخزن.
SYSTEM_PROMPT = DEFAULT_SYSTEM_PROMPT


def clean_caravan_names(values) -> list:
    """فهرست کاروان‌ها را پاک‌سازی و بدون تکرار برمی‌گرداند."""
    output = []
    seen = set()
    for value in values or []:
        name = str(value).strip()
        normalized = normalize_text_for_match(name)
        if name and normalized and normalized not in seen:
            seen.add(normalized)
            output.append(name)
    return output


def build_system_prompt(main_prompt: str = "", caravan_names=None) -> str:
    """
    پرامپت قابل‌ویرایش مدیر را با قواعد سیستمی پویا ترکیب می‌کند.
    فهرست کاروان‌ها در هر اجرا از تنظیمات خوانده می‌شود تا خروجی گروه به
    همان گزینه‌های مصوب محدود باشد.
    """
    base_prompt = (main_prompt or "").strip() or DEFAULT_SYSTEM_PROMPT.strip()
    caravans = clean_caravan_names(caravan_names)
    caravan_json = json.dumps(caravans, ensure_ascii=False)
    dynamic_rules = f"""

RUNTIME ENFORCEMENT — THESE RULES OVERRIDE ANY CONFLICTING TEXT ABOVE:
1. The only valid current-year caravan names are this exact JSON list:
   {caravan_json}
   The value of group_name MUST be copied exactly from this list. If the
   image does not support a reliable choice, use the exact value "خطا".
2. Every image is introduced by an IMAGE_ID. Copy that ID exactly and bind
   only the immediately following image's information to it. Never infer
   filenames and never reorder people.
3. Treat handwritten Persian mobile digits as a critical field. Read them
   twice and return an 11-digit 09xxxxxxxxx number only when supported.
4. For night, both "مغرب" and its abbreviation "م" mean "مغرب".
5. confidence_percent must be an integer from 0 through 100.
"""
    return base_prompt + dynamic_rules


def image_binding_text(image) -> str:
    return f"IMAGE_ID={image.image_id}; next image belongs only to this ID."


def image_log_descriptor(image) -> dict:
    return {
        "image_id": image.image_id,
        "filename": image.original_filename,
        "jpeg_bytes": image.upload_size,
        "dimensions": f"{image.width}x{image.height}",
        "binary_data": "[base64 JPEG omitted from UI log]",
    }


_VALIDATION_IMAGE_B64 = None


def validation_image_b64() -> str:
    """یک JPEG کوچک و بی‌خطر برای آزمون دسترسی تصویری مدل می‌سازد."""
    global _VALIDATION_IMAGE_B64
    if _VALIDATION_IMAGE_B64 is None:
        image = Image.new("RGB", (96, 48), "white")
        draw = ImageDraw.Draw(image)
        draw.text((8, 16), "OCR OK", fill="black")
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=80)
        _VALIDATION_IMAGE_B64 = base64.b64encode(output.getvalue()).decode("ascii")
    return _VALIDATION_IMAGE_B64


_MIME_MAP = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "heic": "image/heic",
    "heif": "image/heif",
}

_RATE_LIMIT_TEXT_KEYWORDS = (
    "rate limit", "rate_limit", "ratelimit", "quota",
    "resource_exhausted", "resource exhausted", "too many requests",
)
_RATE_LIMIT_CODE_PATTERN = re.compile(r"\b429\b")
_PERMANENT_CODE_PATTERN = re.compile(
    r"\b(?:http|status|error\s*code|code)\D{0,5}(400|401|402|403|404)\b"
)
_CREDIT_TEXT_KEYWORDS = (
    "insufficient_quota",
    "insufficient quota",
    "insufficient credit",
    "credit balance",
    "account balance",
    "prepaid balance",
    "prepay",
    "payment required",
    "billing account",
    "billing disabled",
    "spend cap",
    "spending limit",
)
_PERMANENT_HTTP_CODES = {400, 401, 402, 403, 404}


def strip_unsupported_schema_keys(schema):
    """
    یک نسخه تمیزشده از RESPONSE_SCHEMA برمی‌گرداند که کلیدهای JSON Schema
    استاندارد ولی ناپشتیبانی‌شده توسط Gemini (مثل additionalProperties) را
    ندارد. Gemini فقط یک زیرمجموعه محدود از OpenAPI Schema را قبول می‌کند؛
    ارسال additionalProperties باعث خطای «Unknown name» می‌شود.
    """
    if isinstance(schema, dict):
        return {
            k: strip_unsupported_schema_keys(v)
            for k, v in schema.items()
            if k != "additionalProperties"
        }
    if isinstance(schema, list):
        return [strip_unsupported_schema_keys(item) for item in schema]
    return schema


def guess_mime(path: str) -> str:
    ext = path.lower().rsplit(".", 1)[-1]
    return _MIME_MAP.get(ext, "image/jpeg")


def load_image_b64(path: str):
    with open(path, "rb") as f:
        data = f.read()
    return base64.standard_b64encode(data).decode("utf-8"), guess_mime(path), len(data)


class HardTimeout(Exception):
    pass


class OperationCancelled(Exception):
    pass


class RateLimitExceeded(Exception):
    """
    وقتی سرویس هوش مصنوعی محدودیت نرخ درخواست (Rate Limit / Quota) اعلام
    کند raise می‌شود. برخلاف خطاهای موقت دیگر، این خطا دیگر تلاش مجدد
    نمی‌شود تا هماهنگ‌کننده بتواند همان دسته را با مدل اولویت بعدی ادامه دهد.
    """


class CreditExhausted(Exception):
    """اعتبار/موجودی حساب تمام شده و کل پردازش باید فوراً متوقف شود."""


class ModelResponseError(Exception):
    """
    خطایی که هنگام تجزیه یا اعتبارسنجی پاسخ مدل رخ می‌دهد (مثلا JSON
    نامعتبر یا نبود خروجی ساختاریافته)، به‌همراه متن خام واقعی پاسخ مدل
    (raw_response) که برای نمایش به کاربر در ستون «پاسخ کامل مدل» ذخیره
    می‌شود.
    """
    def __init__(self, message, raw_response=""):
        super().__init__(message)
        self.raw_response = raw_response


class ProviderHTTPError(ModelResponseError):
    """خطای HTTP پرووایدر با کد قابل‌تشخیص برای سیاست تلاش مجدد."""

    def __init__(self, status_code: int, message: str, raw_response=""):
        super().__init__(message, raw_response=raw_response)
        self.status_code = int(status_code)


def is_credit_exhausted_error(exc: Exception) -> bool:
    if isinstance(exc, CreditExhausted):
        return True
    text = str(exc).lower()
    status_code = getattr(exc, "status_code", None)
    if status_code == 402:
        return True
    if any(keyword in text for keyword in _CREDIT_TEXT_KEYWORDS):
        return True
    # بعضی APIها اتمام سهمیهٔ پولی را با 429 و اشارهٔ صریح به billing گزارش می‌کنند.
    return bool(
        _RATE_LIMIT_CODE_PATTERN.search(text)
        and any(word in text for word in ("billing", "payment", "credit", "balance"))
    )


def is_rate_limit_error(exc: Exception) -> bool:
    text = str(exc).lower()
    if _RATE_LIMIT_CODE_PATTERN.search(text):
        return True
    return any(kw in text for kw in _RATE_LIMIT_TEXT_KEYWORDS)


def is_permanent_provider_error(exc: Exception) -> bool:
    status_code = getattr(exc, "status_code", None)
    if status_code in _PERMANENT_HTTP_CODES:
        return True
    text = str(exc).lower()
    if _PERMANENT_CODE_PATTERN.search(text):
        return True
    return any(
        marker in text
        for marker in (
            "http 400", "http 401", "http 402", "http 403", "http 404",
            "invalid api key", "unauthorized", "forbidden", "model_not_found",
            "not found for api version",
        )
    )


def validation_error_message(provider_label: str, model: str, exc: Exception) -> str:
    text = str(exc)
    lowered = text.lower()
    prefix = f"«{provider_label} / {model}»"
    if is_credit_exhausted_error(exc):
        return (
            f"{prefix}: اعتبار/موجودی حساب API کافی نیست و پردازش شروع نمی‌شود. "
            f"جزئیات سرویس: {text}"
        )
    if is_rate_limit_error(exc):
        return (
            f"{prefix}: سهمیه/شارژ کلید API کافی نیست یا سرویس محدودیت نرخ اعمال کرده است. "
            f"جزئیات سرویس: {text}"
        )
    if any(code in lowered for code in ("401", "unauthorized", "invalid api key", "authentication")):
        return f"{prefix}: کلید API نامعتبر است یا احراز هویت نشد. جزئیات سرویس: {text}"
    if any(code in lowered for code in ("403", "permission", "forbidden")):
        return f"{prefix}: کلید API به این مدل دسترسی ندارد. جزئیات سرویس: {text}"
    if any(code in lowered for code in ("404", "model_not_found", "not found")):
        return f"{prefix}: مدل انتخابی پیدا نشد یا برای این حساب فعال نیست. جزئیات سرویس: {text}"
    if "billing" in lowered or "payment" in lowered or "402" in lowered:
        return f"{prefix}: وضعیت پرداخت/شارژ حساب اجازهٔ درخواست نمی‌دهد. جزئیات سرویس: {text}"
    return f"{prefix}: آزمون کلید و مدل ناموفق بود. جزئیات سرویس: {text}"


def redact_secret(value, secret: str) -> str:
    text = str(value)
    if secret:
        text = text.replace(secret, "[API_KEY_REDACTED]")
    return text


def provider_exception(exc: Exception, secret: str) -> Exception:
    """خطای SDK را با حفظ status_code و حذف کلید API استاندارد می‌کند."""
    safe_error = redact_secret(exc, secret)
    status_code = getattr(exc, "status_code", None)
    try:
        status_code = int(status_code) if status_code is not None else None
    except (TypeError, ValueError):
        status_code = None
    if status_code is not None:
        return ProviderHTTPError(
            status_code,
            safe_error,
            raw_response=safe_error,
        )
    return RuntimeError(safe_error)


def call_with_hard_timeout(fn, timeout_seconds: float, cancel_event=None, poll_interval: float = 1.0):
    """
    fn را در یک ترد daemon جداگانه اجرا می‌کند و حداکثر timeout_seconds ثانیه
    صبر می‌کند. این تابع تضمین می‌کند که حتی اگر کتابخانه HTTP زیرین هیچ
    timeout داخلی نداشته باشد و اتصال شبکه برای همیشه معلق بماند، تابع
    فراخوانی‌کننده هرگز برای همیشه بلاک نمی‌شود.

    از یک threading.Thread با daemon=True (نه ThreadPoolExecutor) استفاده
    می‌شود؛ چون تردهای ThreadPoolExecutor به‌طور پیش‌فرض غیر-daemon هستند و
    در صورت معلق ماندن واقعی یک تماس شبکه‌ای، برای همیشه زنده می‌مانند و
    منابع را نشت می‌دهند. با daemon=True، این تردهای رهاشده هیچ تاثیری روی
    ادامه کار برنامه ندارند.

    اگر cancel_event داده شده باشد، هر poll_interval ثانیه یک‌بار بررسی
    می‌شود؛ به محض ست‌شدن آن، این تابع فوراً با OperationCancelled خارج
    می‌شود.
    """
    result_holder = {}
    done_event = threading.Event()

    def _worker():
        try:
            result_holder["value"] = fn()
        except Exception as e:
            result_holder["error"] = e
        finally:
            done_event.set()

    threading.Thread(target=_worker, daemon=True).start()

    waited = 0.0
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise OperationCancelled("پردازش توسط کاربر متوقف شد.")

        remaining = timeout_seconds - waited
        if remaining <= 0:
            raise HardTimeout(f"پاسخی از سرویس هوش مصنوعی در بازه {timeout_seconds} ثانیه دریافت نشد (timeout)")

        slice_wait = min(poll_interval, remaining)
        if done_event.wait(timeout=slice_wait):
            if "error" in result_holder:
                raise result_holder["error"]
            return result_holder.get("value")
        waited += slice_wait


def retry_call(callable_fn, max_retries: int, timeout_seconds: float = 120, cancel_event=None):
    """
    callable_fn را با تلاش مجدد (تاخیر تصاعدی) و سقف زمانی مطمئن اجرا می‌کند.
    - اگر cancel_event ست شود، بلافاصله با OperationCancelled متوقف می‌شود.
    - اگر خطا از نوع محدودیت نرخ درخواست (Rate Limit) تشخیص داده شود،
      دیگر هیچ تلاش مجددی انجام نمی‌شود و بلافاصله RateLimitExceeded
      raise می‌شود (چون تلاش مجدد روی یک کلید محدودشده فایده‌ای ندارد).
    اگر همه تلاش‌ها شکست بخورد (بدون لغو و بدون محدودیت نرخ)، آخرین خطا را
    raise می‌کند.
    """
    max_attempts = max(1, int(max_retries))
    last_error = None
    for attempt in range(1, max_attempts + 1):
        if cancel_event is not None and cancel_event.is_set():
            raise OperationCancelled("پردازش قبل از این تلاش متوقف شد.")
        try:
            return call_with_hard_timeout(callable_fn, timeout_seconds, cancel_event=cancel_event)
        except OperationCancelled:
            raise
        except Exception as e:
            if is_credit_exhausted_error(e):
                logger.error(f"اتمام اعتبار API شناسایی شد؛ کل پردازش باید متوقف شود: {e}")
                raise CreditExhausted(str(e)) from e
            if is_rate_limit_error(e):
                logger.error(f"محدودیت نرخ درخواست (Rate Limit) شناسایی شد؛ تلاش مجدد متوقف شد: {e}")
                raise RateLimitExceeded(str(e)) from e
            # تکرار پاسخِ قبلاً محاسبه‌شده یا خطای دائمی، هزینه را بالا می‌برد
            # و نتیجه‌ای ندارد؛ مستقیماً به مدل اولویت بعدی می‌رویم.
            if isinstance(e, ProviderHTTPError):
                if is_permanent_provider_error(e):
                    logger.error(f"خطای HTTP دائمی شناسایی شد: {e}")
                    raise
            elif isinstance(e, ModelResponseError) or is_permanent_provider_error(e):
                logger.error(f"خطای غیرقابل‌تلاش‌مجدد شناسایی شد: {e}")
                raise
            last_error = e
            if attempt >= max_attempts:
                break
            wait_time = min(2 ** attempt, 30)
            logger.warning(
                f"تلاش {attempt} از {max_attempts} برای این دسته ناموفق بود ({e}). "
                f"تلاش مجدد پس از {wait_time} ثانیه..."
            )
            if cancel_event is not None:
                if cancel_event.wait(timeout=wait_time):
                    raise OperationCancelled("پردازش در حین انتظار برای تلاش مجدد متوقف شد.")
            else:
                time.sleep(wait_time)
    if last_error is None:
        raise RuntimeError("هیچ تلاشی برای تماس با مدل انجام نشد.")
    raise last_error


def _normalize_digits_keep_plus(value: str) -> str:
    value = date_utils.normalize_digits(value)
    return re.sub(r"[^\d+]", "", value)


def _normalize_digits_only(value: str) -> str:
    value = date_utils.normalize_digits(value)
    return re.sub(r"[^\d]", "", value)


def normalize_text_for_match(value: str) -> str:
    """نرمال‌سازی محافظه‌کارانه برای تطبیق نام کاروان بدون تغییر مقدار خروجی."""
    value = str(value or "").strip()
    value = value.replace("ي", "ی").replace("ك", "ک")
    value = value.replace("\u200c", " ").replace("\u200f", "").replace("\u200e", "")
    value = re.sub(r"[\sـ]+", " ", value)
    value = re.sub(r"\s*([()（）\-–—/])\s*", r"\1", value)
    return value.casefold()


_GENDER_MALE_HINTS = ("مرد", "آقا", "پسر", "برادر")
_GENDER_FEMALE_HINTS = ("زن", "خانم", "دختر", "خواهر")


def _normalize_gender(value: str) -> str:
    v = value.strip()
    if any(h in v for h in _GENDER_MALE_HINTS):
        return "مرد"
    if any(h in v for h in _GENDER_FEMALE_HINTS):
        return "زن"
    if v in ("مرد", "زن"):
        return v
    return ERROR_VALUE


_TIME_OF_DAY_MAP = {
    "ص": "صبح", "صبح": "صبح",
    "ظ": "ظهر", "ظهر": "ظهر",
    "ش": "مغرب", "شب": "مغرب", "شب/مغرب": "مغرب",
    "م": "مغرب", "م.": "مغرب", "مغرب": "مغرب",
}


def _normalize_time_of_day(value: str) -> str:
    v = value.strip()
    return _TIME_OF_DAY_MAP.get(v, v)


def _normalize_confidence(value) -> int:
    if value is None:
        return 0
    normalized = date_utils.normalize_digits(str(value))
    match = re.search(r"-?\d+(?:\.\d+)?", normalized)
    if not match:
        return 0
    try:
        return max(0, min(100, round(float(match.group(0)))))
    except ValueError:
        return 0


def _canonical_caravan(value: str, caravan_names) -> str:
    if value == ERROR_VALUE:
        return value
    lookup = {
        normalize_text_for_match(name): name
        for name in clean_caravan_names(caravan_names)
    }
    return lookup.get(normalize_text_for_match(value), ERROR_VALUE)


def postprocess_record(raw: dict, caravan_names=None) -> dict:
    """
    خروجی خام مدل (هر پرووایدری) را به یک ساختار یکسان و تمیز تبدیل می‌کند:
    - مقدارهای خالی/انگلیسی "Error" -> "خطا"
    - کد ملی و موبایل: فقط ارقام
    - تاریخ‌ها: در صورت امکان، به فرمت شمسی یکنواخت (YYYY/MM/DD) نرمال می‌شوند
    - جنسیت: نرمال‌سازی به دقیقا "مرد" یا "زن"
    - ساعت ورود/خروج: نرمال‌سازی ص/ظ/ش/م به صبح/ظهر/مغرب
    """
    out = {}
    for field in REQUIRED_FIELDS:
        value = raw.get(field)
        if value is None:
            value = ERROR_VALUE
        elif isinstance(value, str):
            v = value.strip()
            if v == "" or v.lower() == "error":
                value = ERROR_VALUE
            else:
                value = v
        out[field] = value

    if out["national_id"] != ERROR_VALUE:
        cleaned = _normalize_digits_only(out["national_id"])
        out["national_id"] = cleaned if cleaned else ERROR_VALUE

    if out["mobile_number"] != ERROR_VALUE:
        cleaned = _normalize_digits_keep_plus(out["mobile_number"])
        if cleaned.startswith("+98") and len(cleaned) == 13:
            cleaned = "0" + cleaned[3:]
        elif cleaned.startswith("98") and len(cleaned) == 12:
            cleaned = "0" + cleaned[2:]
        elif cleaned.startswith("9") and len(cleaned) == 10:
            cleaned = "0" + cleaned
        out["mobile_number"] = (
            cleaned if len(cleaned) == 11 and cleaned.startswith("09") else ERROR_VALUE
        )

    if out["gender"] != ERROR_VALUE:
        out["gender"] = _normalize_gender(out["gender"])

    for field in ("entry_time", "exit_time"):
        if out[field] != ERROR_VALUE:
            out[field] = _normalize_time_of_day(out[field])

    for field in ("birth_date", "entry_date", "exit_date"):
        if out[field] != ERROR_VALUE:
            g_date = date_utils.parse_flexible_date(out[field])
            if g_date is not None:
                out[field] = date_utils.to_jalali_str(g_date)
            # اگر تجزیه نشد، مقدار اصلی مدل (احتمالا هنوز شمسی معتبر با فرمت غیرمعمول) نگه داشته می‌شود

    notes = raw.get("notes", "")
    notes = notes if isinstance(notes, str) else ""
    if caravan_names:
        original_group = out["group_name"]
        out["group_name"] = _canonical_caravan(original_group, caravan_names)
        if out["group_name"] == ERROR_VALUE and original_group != ERROR_VALUE:
            warning = "نام کاروان بازگشتی مدل در فهرست مصوب امسال نبود."
            notes = f"{notes} {warning}".strip()

    out["confidence_percent"] = _normalize_confidence(raw.get("confidence_percent"))
    out["notes"] = notes
    out["ocr_status"] = raw.get("ocr_status", "موفق")
    out["raw_response"] = raw.get("raw_response", "")
    return out


def map_results_to_images(data: dict, images: list, caravan_names=None,
                          raw_response: str = "") -> dict:
    """
    نتایج را فقط بر پایهٔ IMAGE_ID به تصاویر جفت می‌کند.
    کمبود، شناسهٔ ناشناخته یا شناسهٔ تکراری کل پاسخ را نامعتبر می‌کند تا
    هیچ اطلاعاتی به نام فایل فرد دیگری ذخیره نشود.
    """
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ModelResponseError("پاسخ مدل آرایهٔ results معتبر ندارد.", raw_response)

    expected_ids = {image.image_id for image in images}
    seen = set()
    mapped = {}
    for item in data["results"]:
        if not isinstance(item, dict):
            raise ModelResponseError("یکی از نتایج مدل شیء JSON معتبر نیست.", raw_response)
        image_id = str(item.get("image_id", "")).strip()
        if image_id not in expected_ids:
            raise ModelResponseError(
                f"مدل IMAGE_ID ناشناخته یا خالی برگرداند: {image_id or '(خالی)'}",
                raw_response,
            )
        if image_id in seen:
            raise ModelResponseError(
                f"مدل برای IMAGE_ID «{image_id}» بیش از یک نتیجه برگرداند.",
                raw_response,
            )
        seen.add(image_id)
        mapped[image_id] = postprocess_record(item, caravan_names=caravan_names)

    missing = expected_ids - seen
    if missing or len(data["results"]) != len(images):
        raise ModelResponseError(
            "تعداد/شناسهٔ نتایج مدل با تصاویر ارسالی یکسان نیست؛ "
            f"شناسه‌های بدون نتیجه: {', '.join(sorted(missing)) or '-'}",
            raw_response,
        )
    return mapped


def build_error_records(images, notes: str, ocr_status: str = "خطا در ارتباط با مدل",
                        raw_response: str = ""):
    output = {}
    full_response = raw_response or notes
    for image in images:
        image_id = getattr(image, "image_id", None) or str(image)
        record = {field: ERROR_VALUE for field in REQUIRED_FIELDS}
        record["confidence_percent"] = 0
        record["model_used"] = ""
        record["notes"] = notes
        record["ocr_status"] = ocr_status
        record["raw_response"] = full_response if ocr_status == "خطا در ارتباط با مدل" else ""
        output[image_id] = record
    return output
