"""
پرووایدر Google Gemini (پیش‌فرض سامانه).
"""
import json
import time
import platform

from . import common

PROVIDER_ID = "gemini"
LABEL_FA = "Gemini (Google)"
DEFAULT_MODEL = "gemini-2.5-pro"
"""
پرووایدر Google Gemini (نسخه REST API سازگار با تمامی ویندوزها).
"""
import json
import time
import base64
import requests

from . import common

PROVIDER_ID = "gemini"
LABEL_FA = "Gemini (Google)"
DEFAULT_MODEL = "gemini-2.5-pro"
KNOWN_MODELS = [
    "gemini-3.5-flash",
    "gemini-3.1-pro-preview",
    "gemini-2.5-pro",
    "gemini-2.5-flash",
]

logger = common.logger

_GEMINI_SCHEMA = common.strip_unsupported_schema_keys(common.RESPONSE_SCHEMA)

def ocr_batch(api_key: str, model: str, image_paths: list, max_retries: int = 4,
              timeout_seconds: float = 120, cancel_event=None) -> dict:
    
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"

    # Build the payload contents
    parts = [{"text": common.SYSTEM_PROMPT}]
    total_bytes = 0
    
    for idx, path in enumerate(image_paths):
        parts.append({"text": f"Image {idx}:"})
        with open(path, "rb") as f:
            data = f.read()
        total_bytes += len(data)
        
        # Convert image to base64 string for the REST API
        encoded_image = base64.b64encode(data).decode("utf-8")
        parts.append({
            "inline_data": {
                "mime_type": common.guess_mime(path),
                "data": encoded_image
            }
        })

    # Assemble the final JSON payload
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.0,
            "responseMimeType": "application/json",
            "responseSchema": _GEMINI_SCHEMA
        }
    }

    logger.info(
        f"[Gemini REST] ارسال دسته‌ای شامل {len(image_paths)} عکس در یک پیام واحد "
        f"(حجم کل تقریبی: {total_bytes / 1024:.0f} کیلوبایت، مدل: {model})"
    )

    def _call():
        t0 = time.monotonic()
        # Post the payload directly to the Gemini API
        response = requests.post(url, headers={"Content-Type": "application/json"}, json=payload, timeout=(10, timeout_seconds))
        elapsed = time.monotonic() - t0
        
        if response.status_code != 200:
            raise common.ModelResponseError(
                f"خطای API گوگل (کد {response.status_code}): {response.text}", 
                raw_response=response.text
            )
            
        data = response.json()
        try:
            # Extract the generated text from the REST response structure
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
            speed_kbps = (total_bytes / 1024) / elapsed if elapsed > 0 else 0
            logger.info(
                f"[Gemini REST] پاسخ در {elapsed:.1f} ثانیه دریافت شد "
                f"(سرعت تقریبی ارسال/دریافت: {speed_kbps:.0f} کیلوبایت بر ثانیه)"
            )
            return json.loads(raw_text)
        except (KeyError, IndexError, json.JSONDecodeError) as e:
            raise common.ModelResponseError(
                f"خروجی مدل قابل خواندن نبود: {e}", raw_response=json.dumps(data)
            ) from e

    try:
        data = common.retry_call(_call, max_retries, timeout_seconds, cancel_event=cancel_event)
        results_by_index = {item.get("image_index"): item for item in data.get("results", [])}

        output = {}
        for idx, path in enumerate(image_paths):
            item = results_by_index.get(idx)
            if item is None:
                logger.warning(f"[Gemini REST] برای تصویر شماره {idx} ({path}) پاسخی برنگشت")
                record = {field: common.ERROR_VALUE for field in common.REQUIRED_FIELDS}
                record["notes"] = ""
                record["ocr_status"] = "بدون پاسخ از مدل"
                record["raw_response"] = ""
                output[path] = record
            else:
                output[path] = common.postprocess_record(item)
        return output
    except common.OperationCancelled:
        logger.info("[Gemini REST] این دسته به‌دلیل درخواست توقف کاربر لغو شد.")
        return common.build_error_records(image_paths, notes="پردازش توسط کاربر متوقف شد.", ocr_status="لغو شده توسط کاربر")
    except common.RateLimitExceeded:
        raise
    except Exception as e:
        raw = getattr(e, "raw_response", "") or str(e)
        logger.error(f"[Gemini REST] همه تلاش‌ها برای این دسته ناموفق بود: {e}")
        return common.build_error_records(image_paths, notes=str(e), raw_response=raw)

logger = common.logger

_GEMINI_SCHEMA = common.strip_unsupported_schema_keys(common.RESPONSE_SCHEMA)

# =======================================================
# 1. Check OS and Handle Conditional Imports
# =======================================================
IS_WINDOWS_7 = platform.system() == "Windows" and platform.release() == "7"

if IS_WINDOWS_7:
    # Windows 7 / Python 3.8 Fallback
    import google.generativeai as legacy_genai
else:
    # Modern Windows / Python 3.9+
    from google import genai
    from google.genai import types


def ocr_batch(api_key: str, model: str, image_paths: list, max_retries: int = 4,
              timeout_seconds: float = 120, cancel_event=None) -> dict:
    """
    Main entry point. Routes to the correct function based on the OS.
    """
    if IS_WINDOWS_7:
        return _ocr_batch_legacy(api_key, model, image_paths, max_retries, timeout_seconds, cancel_event)
    else:
        return _ocr_batch_modern(api_key, model, image_paths, max_retries, timeout_seconds, cancel_event)


# =======================================================
# 2. Modern Logic (Windows 10/11, Python 3.9+)
# =======================================================
def _ocr_batch_modern(api_key: str, model: str, image_paths: list, max_retries: int, timeout_seconds: float, cancel_event) -> dict:
    client = genai.Client(api_key=api_key)

    parts = [types.Part.from_text(text=common.SYSTEM_PROMPT)]
    total_bytes = 0
    for idx, path in enumerate(image_paths):
        parts.append(types.Part.from_text(text=f"Image {idx}:"))
        with open(path, "rb") as f:
            data = f.read()
        total_bytes += len(data)
        parts.append(types.Part.from_bytes(data=data, mime_type=common.guess_mime(path)))

    config_obj = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=_GEMINI_SCHEMA,
        temperature=0.0,
    )

    logger.info(
        f"[Gemini] ارسال دسته‌ای شامل {len(image_paths)} عکس در یک پیام واحد "
        f"(حجم کل تقریبی: {total_bytes / 1024:.0f} کیلوبایت، مدل: {model})"
    )

    def _call():
        t0 = time.monotonic()
        response = client.models.generate_content(
            model=model,
            contents=[types.Content(role="user", parts=parts)],
            config=config_obj,
        )
        elapsed = time.monotonic() - t0
        return _process_response(response, total_bytes, elapsed)

    return _execute_with_retries(_call, image_paths, max_retries, timeout_seconds, cancel_event)


# =======================================================
# 3. Legacy Logic (Windows 7, Python 3.8.10)
# =======================================================
def _ocr_batch_legacy(api_key: str, model: str, image_paths: list, max_retries: int, timeout_seconds: float, cancel_event) -> dict:
    legacy_genai.configure(api_key=api_key)
    model_instance = legacy_genai.GenerativeModel(model)

    contents = [common.SYSTEM_PROMPT]
    total_bytes = 0
    
    for idx, path in enumerate(image_paths):
        contents.append(f"Image {idx}:")
        with open(path, "rb") as f:
            data = f.read()
        total_bytes += len(data)
        contents.append({
            "mime_type": common.guess_mime(path),
            "data": data
        })

    config_obj = legacy_genai.types.GenerationConfig(
        response_mime_type="application/json",
        response_schema=_GEMINI_SCHEMA,
        temperature=0.0,
    )

    logger.info(
        f"[Gemini - Win7 Legacy] ارسال دسته‌ای شامل {len(image_paths)} عکس در یک پیام واحد "
        f"(حجم کل تقریبی: {total_bytes / 1024:.0f} کیلوبایت، مدل: {model})"
    )

    def _call():
        t0 = time.monotonic()
        response = model_instance.generate_content(
            contents,
            generation_config=config_obj,
        )
        elapsed = time.monotonic() - t0
        return _process_response(response, total_bytes, elapsed)

    return _execute_with_retries(_call, image_paths, max_retries, timeout_seconds, cancel_event)


# =======================================================
# 4. Shared Helper Functions (Keeps Code DRY)
# =======================================================
def _process_response(response, total_bytes: int, elapsed: float) -> dict:
    speed_kbps = (total_bytes / 1024) / elapsed if elapsed > 0 else 0
    logger.info(
        f"[Gemini] پاسخ در {elapsed:.1f} ثانیه دریافت شد "
        f"(سرعت تقریبی ارسال/دریافت: {speed_kbps:.0f} کیلوبایت بر ثانیه)"
    )
    raw_text = response.text or ""
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError as e:
        raise common.ModelResponseError(
            f"خروجی مدل JSON معتبر نبود: {e}", raw_response=raw_text
        ) from e


def _execute_with_retries(call_func, image_paths: list, max_retries: int, timeout_seconds: float, cancel_event) -> dict:
    try:
        data = common.retry_call(call_func, max_retries, timeout_seconds, cancel_event=cancel_event)
        results_by_index = {item.get("image_index"): item for item in data.get("results", [])}

        output = {}
        for idx, path in enumerate(image_paths):
            item = results_by_index.get(idx)
            if item is None:
                logger.warning(f"[Gemini] برای تصویر شماره {idx} ({path}) پاسخی برنگشت")
                record = {field: common.ERROR_VALUE for field in common.REQUIRED_FIELDS}
                record["notes"] = ""
                record["ocr_status"] = "بدون پاسخ از مدل"
                record["raw_response"] = ""
                output[path] = record
            else:
                output[path] = common.postprocess_record(item)
        return output
    except common.OperationCancelled:
        logger.info("[Gemini] این دسته به‌دلیل درخواست توقف کاربر لغو شد.")
        return common.build_error_records(image_paths, notes="پردازش توسط کاربر متوقف شد.", ocr_status="لغو شده توسط کاربر")
    except common.RateLimitExceeded:
        raise
    except Exception as e:
        raw = getattr(e, "raw_response", "") or str(e)
        logger.error(f"[Gemini] همه تلاش‌ها برای این دسته ناموفق بود: {e}")
        return common.build_error_records(image_paths, notes=str(e), raw_response=raw)