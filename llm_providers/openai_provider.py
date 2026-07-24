"""پرووایدر OpenAI با Structured Outputs و ورودی چندتصویری."""
import json
import time

from openai import OpenAI

import model_exchange_log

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


def validate_credentials(api_key: str, model: str, timeout_seconds: float = 30):
    client = OpenAI(api_key=api_key, timeout=timeout_seconds)
    content = [
        {"type": "text", "text": "Preflight vision check. Reply only with OK."},
        {
            "type": "image_url",
            "image_url": {
                "url": f"data:image/jpeg;base64,{common.validation_image_b64()}"
            },
        },
    ]
    model_exchange_log.log_request(
        PROVIDER_ID,
        model,
        {
            "purpose": "preflight",
            "text": "Preflight vision check. Reply only with OK.",
            "image": "[embedded 96x48 validation JPEG; base64 omitted]",
        },
        request_kind="preflight",
    )
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": content}],
            max_tokens=3,
            temperature=0,
            timeout=timeout_seconds,
        )
        raw = response.choices[0].message.content or ""
    except Exception as exc:
        safe_error = common.redact_secret(exc, api_key)
        model_exchange_log.log_response(
            PROVIDER_ID, model, safe_error, request_kind="preflight", status="error"
        )
        raise RuntimeError(safe_error) from exc
    model_exchange_log.log_response(
        PROVIDER_ID, model, raw, request_kind="preflight"
    )
    if not raw and not response.choices:
        raise RuntimeError("مدل در آزمون پیش‌پرواز هیچ پاسخی برنگرداند.")
    return True


def ocr_batch(api_key: str, model: str, images: list, max_retries: int = 4,
              timeout_seconds: float = 120, cancel_event=None,
              system_prompt: str = "", caravan_names=None) -> dict:
    client = OpenAI(api_key=api_key, timeout=timeout_seconds)

    content = [{"type": "text", "text": system_prompt or common.DEFAULT_SYSTEM_PROMPT}]
    total_bytes = 0
    for image in images:
        b64, _mime, size = common.load_image_b64(image.upload_path)
        total_bytes += size
        content.append({"type": "text", "text": common.image_binding_text(image)})
        content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
        })

    response_format = {
        "type": "json_schema",
        "json_schema": {
            "name": "ocr_results",
            "schema": common.RESPONSE_SCHEMA,
            "strict": True,
        },
    }
    request_summary = {
        "system_prompt": system_prompt,
        "images": [common.image_log_descriptor(image) for image in images],
        "response_format": response_format,
        "temperature": 0,
    }
    logger.info(
        f"[OpenAI] آماده‌سازی دستهٔ {len(images)} عکسی "
        f"({total_bytes / 1024:.0f} کیلوبایت، مدل: {model})"
    )

    def _call():
        model_exchange_log.log_request(PROVIDER_ID, model, request_summary)
        started = time.monotonic()
        try:
            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": content}],
                response_format=response_format,
                temperature=0,
                timeout=timeout_seconds,
            )
        except Exception as exc:
            safe_error = common.redact_secret(exc, api_key)
            model_exchange_log.log_response(PROVIDER_ID, model, safe_error, status="error")
            raise RuntimeError(safe_error) from exc

        elapsed = time.monotonic() - started
        message = response.choices[0].message
        refusal = getattr(message, "refusal", None)
        if refusal:
            model_exchange_log.log_response(
                PROVIDER_ID, model, refusal, status="error"
            )
            raise common.ModelResponseError(
                f"مدل درخواست را رد کرد: {refusal}", raw_response=refusal
            )

        raw_text = message.content or ""
        model_exchange_log.log_response(PROVIDER_ID, model, raw_text)
        speed_kbps = (total_bytes / 1024) / elapsed if elapsed > 0 else 0
        logger.info(
            f"[OpenAI] پاسخ در {elapsed:.1f} ثانیه دریافت شد "
            f"(سرعت تقریبی: {speed_kbps:.0f} کیلوبایت/ثانیه)"
        )
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise common.ModelResponseError(
                f"خروجی مدل JSON معتبر نبود: {exc}", raw_response=raw_text
            ) from exc
        return common.map_results_to_images(
            parsed, images, caravan_names=caravan_names, raw_response=raw_text
        )

    return common.retry_call(
        _call, max_retries, timeout_seconds, cancel_event=cancel_event
    )
