"""
پرووایدر OpenAI (GPT). از Structured Outputs (response_format: json_schema)
همراه با ورودی چندتصویری استفاده می‌کند.
"""
import json
import time

from openai import OpenAI

from . import common

PROVIDER_ID = "openai"
LABEL_FA = "OpenAI (GPT)"
DEFAULT_MODEL = "gpt-4o"
KNOWN_MODELS = [
    "gpt-4o",
    "gpt-4o-mini",
    "gpt-4.1",
    "gpt-4.1-mini",
]

logger = common.logger


def ocr_batch(api_key: str, model: str, image_paths: list, max_retries: int = 4,
              timeout_seconds: float = 120, cancel_event=None) -> dict:
    client = OpenAI(api_key=api_key)

    content = [{"type": "text", "text": common.SYSTEM_PROMPT}]
    total_bytes = 0
    for idx, path in enumerate(image_paths):
        b64, mime, size = common.load_image_b64(path)
        total_bytes += size
        content.append({"type": "text", "text": f"Image {idx}:"})
        content.append({
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{b64}"},
        })

    logger.info(
        f"[OpenAI] ارسال دسته‌ای شامل {len(image_paths)} عکس در یک پیام واحد "
        f"(حجم کل تقریبی: {total_bytes / 1024:.0f} کیلوبایت، مدل: {model})"
    )

    def _call():
        t0 = time.monotonic()
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": content}],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "ocr_results",
                    "schema": common.RESPONSE_SCHEMA,
                    "strict": True,
                },
            },
            temperature=0,
            timeout=timeout_seconds,
        )
        elapsed = time.monotonic() - t0
        speed_kbps = (total_bytes / 1024) / elapsed if elapsed > 0 else 0
        logger.info(
            f"[OpenAI] پاسخ در {elapsed:.1f} ثانیه دریافت شد "
            f"(سرعت تقریبی ارسال/دریافت: {speed_kbps:.0f} کیلوبایت بر ثانیه)"
        )
        msg = response.choices[0].message
        if getattr(msg, "refusal", None):
            raise common.ModelResponseError(
                f"مدل درخواست را رد کرد: {msg.refusal}", raw_response=msg.refusal
            )
        raw_text = msg.content or ""
        try:
            return json.loads(raw_text)
        except json.JSONDecodeError as e:
            raise common.ModelResponseError(
                f"خروجی مدل JSON معتبر نبود: {e}", raw_response=raw_text
            ) from e

    try:
        data = common.retry_call(_call, max_retries, timeout_seconds, cancel_event=cancel_event)
        results_by_index = {item.get("image_index"): item for item in data.get("results", [])}

        output = {}
        for idx, path in enumerate(image_paths):
            item = results_by_index.get(idx)
            if item is None:
                logger.warning(f"[OpenAI] برای تصویر شماره {idx} ({path}) پاسخی برنگشت")
                record = {field: common.ERROR_VALUE for field in common.REQUIRED_FIELDS}
                record["notes"] = ""
                record["ocr_status"] = "بدون پاسخ از مدل"
                record["raw_response"] = ""
                output[path] = record
            else:
                output[path] = common.postprocess_record(item)
        return output
    except common.OperationCancelled:
        logger.info("[OpenAI] این دسته به‌دلیل درخواست توقف کاربر لغو شد.")
        return common.build_error_records(image_paths, notes="پردازش توسط کاربر متوقف شد.", ocr_status="لغو شده توسط کاربر")
    except common.RateLimitExceeded:
        raise
    except Exception as e:
        raw = getattr(e, "raw_response", "") or str(e)
        logger.error(f"[OpenAI] همه تلاش‌ها برای این دسته ناموفق بود: {e}")
        return common.build_error_records(image_paths, notes=str(e), raw_response=raw)
