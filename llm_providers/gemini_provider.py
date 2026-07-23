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
    "gemini-3-pro-image",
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