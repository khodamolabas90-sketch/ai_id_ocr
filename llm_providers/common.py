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
import ocr_fields
import billing_tracker

logger = applog.get_logger()

ERROR_VALUE = "خطا"
DISABLED_VALUE = ocr_fields.DISABLED_VALUE
DEFAULT_PROMPT_BEGIN = "[[AI_ID_OCR_DEFAULT_BEGIN]]"
DEFAULT_PROMPT_END = "[[AI_ID_OCR_DEFAULT_END]]"
RUNTIME_PROMPT_BEGIN = "[[AI_ID_OCR_RUNTIME_BEGIN]]"
RUNTIME_PROMPT_END = "[[AI_ID_OCR_RUNTIME_END]]"

REQUIRED_FIELDS = list(ocr_fields.FIELD_KEYS[:11])
MODEL_FIELDS = list(ocr_fields.FIELD_KEYS)

_FIELD_SCHEMAS = {
    **{field: {"type": "string"} for field in MODEL_FIELDS},
    "confidence_percent": {
        "type": "integer",
        "minimum": 0,
        "maximum": 100,
    },
}


def active_extraction_fields(values=None) -> list:
    """فیلدهای فعال را با ترتیب استاندارد و سازگاری نسخه‌های قدیمی برمی‌گرداند."""
    return ocr_fields.normalize_active_fields(values, fallback_to_all=True)


def build_response_schema(active_fields=None) -> dict:
    """JSON Schema را فقط با IMAGE_ID و فیلدهای فعال می‌سازد."""
    active = active_extraction_fields(active_fields)
    properties = {
        "image_id": {
            "type": "string",
            "description": "Exact IMAGE_ID preceding the image",
        }
    }
    properties.update({
        field: dict(_FIELD_SCHEMAS[field])
        for field in active
    })
    return {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": properties,
                    "required": ["image_id", *active],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["results"],
        "additionalProperties": False,
    }


def default_system_prompt(active_fields=None) -> str:
    active = active_extraction_fields(active_fields)
    selected = set(active)
    rules = [
        "OCR Iranian pilgrimage documents. One photo may contain a passport, "
        "national card, travel card, handwritten sheet, or any combination.",
        "Produce exactly one record per IMAGE_ID; never mix or reorder people.",
        f"Extract only these fields: {', '.join(active)}.",
        "Labels/order may be absent; infer requested fields from value shape and "
        "context, not fixed position.",
    ]
    if selected & {"first_name", "last_name", "group_name", "notes"}:
        rules.append(
            "Return requested names/text in Persian; transliterate Latin-only names."
        )
    if selected & {"birth_date", "entry_date", "exit_date"}:
        rules.append(
            "Requested dates are Jalali YYYY/MM/DD; convert Gregorian dates. "
            "Travel dates fall within 1405/05/06..1405/05/15."
        )
    if "gender" in selected:
        rules.append(
            'gender is exactly "مرد" or "زن"; use explicit sex, lodging wording, '
            'then first name, otherwise "خطا".'
        )
    if "group_name" in selected:
        rules.append(
            "group_name must be copied verbatim from the runtime caravan list."
        )
    if "mobile_number" in selected:
        rules.append(
            "The handwritten Persian mobile is critical: inspect it twice, "
            "distinguish similar digits, convert to ASCII, and accept only an "
            "Iranian 11-digit 09xxxxxxxxx; never guess."
        )
    if selected & {"entry_time", "exit_time"}:
        rules.append(
            'Requested entry/exit times are exactly "صبح", "ظهر", or "مغرب"; '
            "ص=صبح، ظ=ظهر، ش/شب=مغرب، م/مغرب=مغرب."
        )
    if "national_id" in selected:
        rules.append("national_id contains digits only.")
    if "notes" in selected:
        rules.append("notes is brief Persian and empty when there is no issue.")
    if "confidence_percent" in selected:
        rules.append(
            "confidence_percent is an integer 0..100 for the requested fields."
        )
    rules.extend([
        'A missing/illegible requested field is exactly "خطا", never blank or fabricated.',
        "Copy each preceding IMAGE_ID exactly into its own result.",
    ])
    return "\n".join(rules)


DEFAULT_SYSTEM_PROMPT = default_system_prompt()
# شمای کامل برای سازگاری با افزونه‌های بیرونی؛ پرووایدرهای داخلی در هر
# درخواست schema پویا می‌سازند.
RESPONSE_SCHEMA = build_response_schema()

# نام قدیمی برای سازگاری با افزونه‌های پرووایدر احتمالی بیرون از مخزن.
SYSTEM_PROMPT = DEFAULT_SYSTEM_PROMPT


def strip_runtime_prompt(prompt: str) -> str:
    """
    بخش پویایی را که رابط کاربری برای پیش‌نمایش به انتهای پرامپت افزوده
    حذف می‌کند. این کار مانع ذخیره یا ارسال چندبارهٔ همان قواعد می‌شود.
    """
    text = str(prompt or "")
    pattern = re.compile(
        rf"\s*{re.escape(RUNTIME_PROMPT_BEGIN)}.*?"
        rf"{re.escape(RUNTIME_PROMPT_END)}\s*",
        flags=re.DOTALL,
    )
    return pattern.sub("\n", text).strip()


def refresh_managed_default_prompt(prompt: str, active_fields=None) -> str:
    """
    اگر متن شامل بخش پیش‌فرض مدیریت‌شده باشد، فقط همان بخش را مطابق
    checkboxهای فعلی بازسازی می‌کند و نوشته‌های سفارشی بیرون آن را نگه می‌دارد.
    """
    text = str(prompt or "")
    active = active_extraction_fields(active_fields)
    managed = (
        f"{DEFAULT_PROMPT_BEGIN}\n"
        f"{default_system_prompt(active)}\n"
        f"{DEFAULT_PROMPT_END}"
    )
    pattern = re.compile(
        rf"{re.escape(DEFAULT_PROMPT_BEGIN)}.*?"
        rf"{re.escape(DEFAULT_PROMPT_END)}",
        flags=re.DOTALL,
    )
    if pattern.search(text):
        return pattern.sub(managed, text).strip()
    return text.strip()


def managed_default_prompt(active_fields=None) -> str:
    """نسخهٔ علامت‌گذاری‌شدهٔ پرامپت پیش‌فرض برای ویرایشگر زنده."""
    return refresh_managed_default_prompt(
        f"{DEFAULT_PROMPT_BEGIN}\n{DEFAULT_PROMPT_END}",
        active_fields,
    )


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


def build_system_prompt(
    main_prompt: str = "",
    caravan_names=None,
    active_fields=None,
    include_editor_markers: bool = False,
) -> str:
    """
    پرامپت قابل‌ویرایش مدیر را با قواعد سیستمی پویا ترکیب می‌کند.
    فهرست کاروان‌ها در هر اجرا از تنظیمات خوانده می‌شود تا خروجی گروه به
    همان گزینه‌های مصوب محدود باشد.
    """
    active = active_extraction_fields(active_fields)
    selected = set(active)
    submitted_base = strip_runtime_prompt(main_prompt)
    if submitted_base:
        base_prompt = refresh_managed_default_prompt(submitted_base, active)
    elif include_editor_markers:
        base_prompt = managed_default_prompt(active)
    else:
        base_prompt = default_system_prompt(active)
    if not include_editor_markers:
        base_prompt = (
            base_prompt
            .replace(DEFAULT_PROMPT_BEGIN, "")
            .replace(DEFAULT_PROMPT_END, "")
            .strip()
        )
    caravans = clean_caravan_names(caravan_names)
    active_json = json.dumps(active, ensure_ascii=False)
    rules = [
        "RUNTIME ENFORCEMENT — THESE RULES OVERRIDE CONFLICTING TEXT ABOVE:",
        f"- Extract and return ONLY these enabled fields: {active_json}.",
        "- Do not extract, infer, mention, or return any field outside that list.",
        "- Every image has an IMAGE_ID. Copy it exactly and bind only the next "
        "image to it; never infer filenames or reorder people.",
    ]
    if "group_name" in selected:
        caravan_json = json.dumps(caravans, ensure_ascii=False)
        rules.append(
            "- group_name must be copied exactly from this current-year caravan "
            f"list: {caravan_json}; otherwise use \"خطا\"."
        )
    if "mobile_number" in selected:
        rules.append(
            "- Read handwritten Persian mobile digits twice and return a supported "
            "11-digit 09xxxxxxxxx only."
        )
    if selected & {"entry_time", "exit_time"}:
        rules.append('- For night, both "مغرب" and "م" mean "مغرب".')
    if "confidence_percent" in selected:
        rules.append("- confidence_percent is an integer from 0 through 100.")
    if include_editor_markers:
        rules.insert(0, RUNTIME_PROMPT_BEGIN)
        rules.append(RUNTIME_PROMPT_END)
    return base_prompt + "\n\n" + "\n".join(rules)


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


def check_local_budget(runtime_options: dict, provider_id: str, model: str):
    """پیش از هر درخواست HTTP، حد توقف دفترکل محلی را کنترل می‌کند."""
    try:
        billing_tracker.assert_can_use(
            runtime_options or {}, provider_id, model
        )
    except billing_tracker.BudgetBlocked as exc:
        raise CreditExhausted(str(exc)) from exc


def report_usage(
    runtime_options: dict,
    provider_id: str,
    model: str,
    usage: dict,
    *,
    elapsed_seconds=None,
    request_kind: str = "ocr",
):
    """usage را به callback هماهنگ‌کننده می‌فرستد یا مستقیم ثبت می‌کند."""
    callback = (runtime_options or {}).get("_usage_callback")
    if callable(callback):
        return callback(
            provider_id,
            model,
            usage,
            elapsed_seconds=elapsed_seconds,
            request_kind=request_kind,
        )
    return billing_tracker.record_usage(
        provider_id,
        model,
        usage,
        elapsed_seconds=elapsed_seconds,
        request_kind=request_kind,
    )


def report_latency(
    runtime_options: dict,
    provider_id: str,
    model: str,
    elapsed_seconds,
    *,
    status: str,
):
    callback = (runtime_options or {}).get("_latency_callback")
    if callable(callback):
        return callback(
            provider_id,
            model,
            elapsed_seconds=elapsed_seconds,
            status=status,
        )
    return billing_tracker.record_latency(
        provider_id, model, elapsed_seconds, status=status
    )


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


def postprocess_record(raw: dict, caravan_names=None, active_fields=None) -> dict:
    """
    خروجی خام مدل (هر پرووایدری) را به یک ساختار یکسان و تمیز تبدیل می‌کند:
    - مقدارهای خالی/انگلیسی "Error" -> "خطا"
    - کد ملی و موبایل: فقط ارقام
    - تاریخ‌ها: در صورت امکان، به فرمت شمسی یکنواخت (YYYY/MM/DD) نرمال می‌شوند
    - جنسیت: نرمال‌سازی به دقیقا "مرد" یا "زن"
    - ساعت ورود/خروج: نرمال‌سازی ص/ظ/ش/م به صبح/ظهر/مغرب
    """
    active = set(active_extraction_fields(active_fields))
    out = {
        field: DISABLED_VALUE
        for field in MODEL_FIELDS
        if field not in active
    }
    for field in REQUIRED_FIELDS:
        if field not in active:
            continue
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

    if "national_id" in active and out["national_id"] != ERROR_VALUE:
        cleaned = _normalize_digits_only(out["national_id"])
        out["national_id"] = cleaned if cleaned else ERROR_VALUE

    if "mobile_number" in active and out["mobile_number"] != ERROR_VALUE:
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

    if "gender" in active and out["gender"] != ERROR_VALUE:
        out["gender"] = _normalize_gender(out["gender"])

    for field in ("entry_time", "exit_time"):
        if field in active and out[field] != ERROR_VALUE:
            out[field] = _normalize_time_of_day(out[field])

    for field in ("birth_date", "entry_date", "exit_date"):
        if field in active and out[field] != ERROR_VALUE:
            g_date = date_utils.parse_flexible_date(out[field])
            if g_date is not None:
                out[field] = date_utils.to_jalali_str(g_date)
            # اگر تجزیه نشد، مقدار اصلی مدل (احتمالا هنوز شمسی معتبر با فرمت غیرمعمول) نگه داشته می‌شود

    if "notes" in active:
        notes = raw.get("notes", "")
        notes = notes if isinstance(notes, str) else ""
    else:
        notes = DISABLED_VALUE
    if "group_name" in active and caravan_names:
        original_group = out["group_name"]
        out["group_name"] = _canonical_caravan(original_group, caravan_names)
        if (
            "notes" in active
            and out["group_name"] == ERROR_VALUE
            and original_group != ERROR_VALUE
        ):
            warning = "نام کاروان بازگشتی مدل در فهرست مصوب امسال نبود."
            notes = f"{notes} {warning}".strip()

    if "confidence_percent" in active:
        out["confidence_percent"] = _normalize_confidence(
            raw.get("confidence_percent")
        )
    out["notes"] = notes
    out["ocr_status"] = raw.get("ocr_status", "موفق")
    out["raw_response"] = raw.get("raw_response", "")
    return out


def map_results_to_images(data: dict, images: list, caravan_names=None,
                          raw_response: str = "", active_fields=None) -> dict:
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
        mapped[image_id] = postprocess_record(
            item,
            caravan_names=caravan_names,
            active_fields=active_fields,
        )

    missing = expected_ids - seen
    if missing or len(data["results"]) != len(images):
        raise ModelResponseError(
            "تعداد/شناسهٔ نتایج مدل با تصاویر ارسالی یکسان نیست؛ "
            f"شناسه‌های بدون نتیجه: {', '.join(sorted(missing)) or '-'}",
            raw_response,
        )
    return mapped


def build_error_records(images, notes: str, ocr_status: str = "خطا در ارتباط با مدل",
                        raw_response: str = "", active_fields=None):
    active = set(active_extraction_fields(active_fields))
    output = {}
    full_response = raw_response or notes
    for image in images:
        image_id = getattr(image, "image_id", None) or str(image)
        record = {
            field: ERROR_VALUE if field in active else DISABLED_VALUE
            for field in REQUIRED_FIELDS
        }
        record["confidence_percent"] = (
            0 if "confidence_percent" in active else DISABLED_VALUE
        )
        record["model_used"] = ""
        record["notes"] = notes if "notes" in active else DISABLED_VALUE
        record["ocr_status"] = ocr_status
        record["raw_response"] = full_response if ocr_status == "خطا در ارتباط با مدل" else ""
        output[image_id] = record
    return output
