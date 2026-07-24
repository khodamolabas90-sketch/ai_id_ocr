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
                        "description": "Copy the exact immutable IMAGE_ID printed immediately before this image",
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
                        "description": "Overall confidence that this image's extracted record is correct, from 0 to 100",
                    },
                    "notes": {
                        "type": "string",
                        "description": "Any ambiguity or issue encountered while reading this image, written in Persian",
                    },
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
You are a specialized OCR system that reads photos taken during an Iranian
pilgrimage (Hajj/Ziyarat-style) travel operation. Each photo may contain
handwritten or typed text, and may show one or more pieces of paper/cards
together. Do not assume a fixed layout of exactly two documents — the photo
could contain an identity document alone, a travel card alone, both
together, extra unrelated documents, or identity and travel information
mixed together on a single sheet.

There are two DIFFERENT CATEGORIES of information you must find and
extract, regardless of how many documents or what layout they appear in:

CATEGORY 1 — IDENTITY INFORMATION ("اطلاعات هویتی")
Usually found on a passport, a national ID card, or another identity card.
Sometimes, instead of an official document, this information is written
(typed or by hand) on a plain accompanying piece of paper. Extract:
  - first_name (نام)
  - last_name (نام خانوادگی)
  - national_id (کد ملی) — digits only
  - birth_date (تاریخ تولد)
  - gender (جنسیت) — see the dedicated instructions below

CATEGORY 2 — TRAVEL INFORMATION ("اطلاعات مسافرتی/زائری")
Usually written (typed or by hand) on a pilgrim/travel card ("کارت
زائری"). Extract:
  - group_name (نام گروه یا کاروان)
  - mobile_number (شماره موبایل)
  - entry_date (تاریخ ورود)
  - entry_time (زمان ورود)
  - exit_date (تاریخ خروج)
  - exit_time (زمان خروج)

The identity information and the travel information may appear on
separate pieces of paper in the same photo, or mixed together on a single
sheet. Combine everything you find into one record per photo, since it all
belongs to the same person.

READING STYLE — IMPORTANT:
Some of the fields above are written in an orderly way with a clear label
prefix (e.g. "نام:", "کد ملی:") that tells you exactly what the value
means. However, most of the travel-information fields are usually written
WITHOUT any fixed order and WITHOUT a label prefix — they are just placed
somewhere on the card. You must figure out what each piece of text means
from its content/shape (e.g. an 11-digit number starting with 09, or a
10-digit number starting with 9, is a mobile number; a short day or
day+month next to a time-of-day word is part
of the entry/exit date; a proper name or organization name that doesn't
match a person's own name is likely the group/caravan name), not from its
position or order on the card.

FIELD-BY-FIELD DETAILS:

- gender: Must be exactly "مرد" (male) or "زن" (female). Determine it from
  any of these clues, in order of reliability:
    1) An explicit gender field on the identity document itself.
    2) Wording on the travel card indicating which lodging/accommodation
       the person is assigned to — "اسکان برادران" (brothers' lodging)
       means مرد, "اسکان خواهران" (sisters' lodging) means زن.
    3) The person's given (first) name, which in Persian is usually
       clearly gendered.
  Only use "خطا" if truly none of these clues let you determine it.

- group_name: The name of the travel group/caravan. A definitive list for
  the current year is appended to this prompt at runtime. You MUST return
  exactly one value copied verbatim from that list. Use visual and textual
  clues in the image to select the most likely caravan. Never invent a
  caravan or return a value outside the supplied list. If no listed
  caravan can be identified reliably, return "خطا".

- mobile_number: This field is expected to be HANDWRITTEN using Persian
  digits in every input image. Give it exceptional attention: inspect the
  handwriting twice, distinguish visually similar digits (especially
  ۰/۵/۶, ۱/۲/۷, and ۳/۸), and cross-check that an Iranian mobile number is
  plausible. Convert Persian/Arabic digits to ASCII digits in the output.
  A normal Iranian mobile number has 11 digits and starts with 09. Do not
  borrow a digit from the national ID or another nearby number. If any
  digit remains genuinely unreadable, return "خطا" instead of guessing.

- entry_date / exit_date: This specific trip takes place between
  1405/05/06 and 1405/05/15 on the Persian/Jalali calendar (Mordad 1405).
  Because both dates are certainly within this narrow window, travel
  cards usually do NOT write the full date — often only the day number is
  written, or only the day and month together, without the year. You must
  still output a COMPLETE date in YYYY/MM/DD Jalali format by filling in
  whatever is missing (month and/or year) using this known travel window.
  For example, if the card just shows "9" near the entry section, output
  "1405/05/09". If it shows "12 مرداد", output "1405/05/12".

- entry_time / exit_time: Usually written right next to the entry/exit
  date as one of: صبح (morning), ظهر (noon), شب or مغرب (night) — or
  abbreviated as ص, ظ, ش, or م respectively. The single Persian letter
  "م" means "مغرب" and therefore indicates night. Always output exactly
  one of "صبح", "ظهر", or "مغرب".

- confidence_percent: Return an integer from 0 to 100 representing your
  overall confidence that the complete record for this image is correct.
  Lower it substantially for blur, glare, occlusion, ambiguous handwriting,
  an uncertain caravan match, or any field returned as "خطا". Do not use
  100 unless every field is exceptionally clear and independently
  consistent.

GENERAL LANGUAGE AND CALENDAR REQUIREMENT (VERY IMPORTANT):
- All extracted text values (first name, last name, group name) MUST be
  written in Persian/Farsi script, using the Persian spelling exactly as
  printed or handwritten on the document.
- If a name appears only in Latin/English script (for example in a
  passport's machine-readable zone) and no Persian version is visible on
  the document, transliterate it into standard Persian script as
  accurately as you can. Never leave a name in Latin letters.
- All dates (birth date, entry date, exit date) MUST be output in the
  Persian/Jalali (Shamsi) calendar, formatted as YYYY/MM/DD (e.g.
  1405/05/09).
  - If the document only shows a Gregorian date, convert it to the
    equivalent Jalali date and output the Jalali version.
  - If the document shows both a Gregorian and a Jalali date, use the
    Jalali one directly.
- The national ID field must contain digits only.
- The mobile number must contain the digits as printed, without extra
  spaces.
- The "notes" field, if used, must be written in Persian.

ERROR HANDLING:
- If a field's value cannot be read at all, is missing, or is illegible
  for any reason, set that field's value to the exact literal Persian
  string "خطا" (do not use the English word "Error" or leave it blank).
  Never guess or fabricate a value. This rule applies to every field.
- If something about the image caused ambiguity (e.g. low quality, glare,
  partially covered text), briefly note it (in Persian) in the "notes"
  field; otherwise leave "notes" as an empty string.

Each image is preceded by an immutable IMAGE_ID. Return exactly one result
for every received image, copy its IMAGE_ID exactly into "image_id", and
never associate information from one image with another image's ID.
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
    return (
        f"IMAGE_ID: {image.image_id}\n"
        "The image immediately following this label belongs only to this IMAGE_ID. "
        "Copy the ID exactly in the corresponding result."
    )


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
    "insufficient_quota",
)
_RATE_LIMIT_CODE_PATTERN = re.compile(r"\b429\b")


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


def is_rate_limit_error(exc: Exception) -> bool:
    text = str(exc).lower()
    if _RATE_LIMIT_CODE_PATTERN.search(text):
        return True
    return any(kw in text for kw in _RATE_LIMIT_TEXT_KEYWORDS)


def validation_error_message(provider_label: str, model: str, exc: Exception) -> str:
    text = str(exc)
    lowered = text.lower()
    prefix = f"«{provider_label} / {model}»"
    if is_rate_limit_error(exc) or "insufficient_quota" in lowered:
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
            if is_rate_limit_error(e):
                logger.error(f"محدودیت نرخ درخواست (Rate Limit) شناسایی شد؛ تلاش مجدد متوقف شد: {e}")
                raise RateLimitExceeded(str(e)) from e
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
