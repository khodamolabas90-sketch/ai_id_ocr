"""
پرووایدر Anthropic (Claude). از قابلیت Tool Use برای تضمین خروجی
ساختاریافته JSON استفاده می‌شود.
"""
import time

import anthropic

from . import common

PROVIDER_ID = "anthropic"
LABEL_FA = "Anthropic (Claude)"
DEFAULT_MODEL = "claude-sonnet-5"
KNOWN_MODELS = [
    "claude-sonnet-5",
    "claude-opus-4-8",
    "claude-haiku-4-5-20251001",
]

logger = common.logger

_TOOL_NAME = "submit_ocr_results"
_TOOLS = [{
    "name": _TOOL_NAME,
    "description": "Submit the OCR extraction results for every image received in this message.",
    "input_schema": common.RESPONSE_SCHEMA,
}]


def ocr_batch(api_key: str, model: str, image_paths: list, max_retries: int = 4,
              timeout_seconds: float = 120, cancel_event=None) -> dict:
    client = anthropic.Anthropic(api_key=api_key, timeout=timeout_seconds)

    content = [{"type": "text", "text": common.SYSTEM_PROMPT}]
    total_bytes = 0
    for idx, path in enumerate(image_paths):
        b64, mime, size = common.load_image_b64(path)
        total_bytes += size
        content.append({"type": "text", "text": f"Image {idx}:"})
        content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": mime, "data": b64},
        })

    logger.info(
        f"[Claude] ارسال دسته‌ای شامل {len(image_paths)} عکس در یک پیام واحد "
        f"(حجم کل تقریبی: {total_bytes / 1024:.0f} کیلوبایت، مدل: {model})"
    )

    def _call():
        t0 = time.monotonic()
        message = client.messages.create(
            model=model,
            max_tokens=4096,
            tools=_TOOLS,
            tool_choice={"type": "tool", "name": _TOOL_NAME},
            messages=[{"role": "user", "content": content}],
        )
        elapsed = time.monotonic() - t0
        speed_kbps = (total_bytes / 1024) / elapsed if elapsed > 0 else 0
        logger.info(
            f"[Claude] پاسخ در {elapsed:.1f} ثانیه دریافت شد "
            f"(سرعت تقریبی ارسال/دریافت: {speed_kbps:.0f} کیلوبایت بر ثانیه)"
        )
        for block in message.content:
            if block.type == "tool_use":
                return block.input
        raw_dump = "\n".join(
            getattr(b, "text", None) or str(b) for b in message.content
        )
        raise common.ModelResponseError(
            "مدل خروجی ساختاریافته مورد انتظار را برنگرداند", raw_response=raw_dump
        )

    try:
        data = common.retry_call(_call, max_retries, timeout_seconds, cancel_event=cancel_event)
        results_by_index = {item.get("image_index"): item for item in data.get("results", [])}

        output = {}
        for idx, path in enumerate(image_paths):
            item = results_by_index.get(idx)
            if item is None:
                logger.warning(f"[Claude] برای تصویر شماره {idx} ({path}) پاسخی برنگشت")
                record = {field: common.ERROR_VALUE for field in common.REQUIRED_FIELDS}
                record["notes"] = ""
                record["ocr_status"] = "بدون پاسخ از مدل"
                record["raw_response"] = ""
                output[path] = record
            else:
                output[path] = common.postprocess_record(item)
        return output
    except common.OperationCancelled:
        logger.info("[Claude] این دسته به‌دلیل درخواست توقف کاربر لغو شد.")
        return common.build_error_records(image_paths, notes="پردازش توسط کاربر متوقف شد.", ocr_status="لغو شده توسط کاربر")
    except common.RateLimitExceeded:
        raise
    except Exception as e:
        raw = getattr(e, "raw_response", "") or str(e)
        logger.error(f"[Claude] همه تلاش‌ها برای این دسته ناموفق بود: {e}")
        return common.build_error_records(image_paths, notes=str(e), raw_response=raw)
