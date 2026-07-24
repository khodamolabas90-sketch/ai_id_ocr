"""پرووایدر Google Gemini با REST API."""
import base64
import json
import time

import requests

import model_exchange_log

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


def _url(api_key: str, model: str) -> str:
    return (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )


def validate_credentials(api_key: str, model: str, timeout_seconds: float = 30):
    """با یک درخواست تصویری بسیار کوچک، کلید، سهمیه و دسترسی مدل را می‌آزماید."""
    payload = {
        "contents": [{
            "parts": [
                {"text": "Preflight vision check. Reply only with OK."},
                {
                    "inline_data": {
                        "mime_type": "image/jpeg",
                        "data": common.validation_image_b64(),
                    }
                },
            ]
        }],
        "generationConfig": {"temperature": 0, "maxOutputTokens": 3},
    }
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
        response = requests.post(
            _url(api_key, model),
            headers={"Content-Type": "application/json"},
            json=payload,
            timeout=(10, timeout_seconds),
        )
    except Exception as exc:
        safe_error = common.redact_secret(exc, api_key)
        model_exchange_log.log_response(
            PROVIDER_ID, model, safe_error, request_kind="preflight", status="error"
        )
        raise RuntimeError(safe_error) from exc
    model_exchange_log.log_response(
        PROVIDER_ID,
        model,
        response.text,
        request_kind="preflight",
        status="ok" if response.status_code == 200 else "error",
    )
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text}")
    data = response.json()
    if not data.get("candidates"):
        raise RuntimeError(f"پاسخ آزمون مدل فاقد candidates بود: {response.text}")
    return True


def ocr_batch(api_key: str, model: str, images: list, max_retries: int = 4,
              timeout_seconds: float = 120, cancel_event=None,
              system_prompt: str = "", caravan_names=None) -> dict:
    parts = [{"text": system_prompt or common.DEFAULT_SYSTEM_PROMPT}]
    total_bytes = 0
    for image in images:
        parts.append({"text": common.image_binding_text(image)})
        with open(image.upload_path, "rb") as source:
            binary = source.read()
        total_bytes += len(binary)
        parts.append({
            "inline_data": {
                "mime_type": "image/jpeg",
                "data": base64.b64encode(binary).decode("ascii"),
            }
        })

    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.0,
            "responseMimeType": "application/json",
            "responseSchema": _GEMINI_SCHEMA,
        },
    }
    request_summary = {
        "system_prompt": system_prompt,
        "images": [common.image_log_descriptor(image) for image in images],
        "generationConfig": {
            "temperature": 0.0,
            "responseMimeType": "application/json",
            "responseSchema": _GEMINI_SCHEMA,
        },
    }

    logger.info(
        f"[Gemini REST] آماده‌سازی دستهٔ {len(images)} عکسی "
        f"({total_bytes / 1024:.0f} کیلوبایت، مدل: {model})"
    )

    def _call():
        model_exchange_log.log_request(PROVIDER_ID, model, request_summary)
        started = time.monotonic()
        try:
            response = requests.post(
                _url(api_key, model),
                headers={"Content-Type": "application/json"},
                json=payload,
                timeout=(10, timeout_seconds),
            )
        except Exception as exc:
            safe_error = common.redact_secret(exc, api_key)
            model_exchange_log.log_response(PROVIDER_ID, model, safe_error, status="error")
            raise RuntimeError(safe_error) from exc

        elapsed = time.monotonic() - started
        if response.status_code != 200:
            model_exchange_log.log_response(
                PROVIDER_ID, model, response.text, status="error"
            )
            raise common.ModelResponseError(
                f"خطای API گوگل (کد {response.status_code}): {response.text}",
                raw_response=response.text,
            )

        try:
            response_data = response.json()
            raw_text = response_data["candidates"][0]["content"]["parts"][0]["text"]
        except (ValueError, KeyError, IndexError) as exc:
            raw_dump = response.text
            model_exchange_log.log_response(
                PROVIDER_ID, model, raw_dump, status="error"
            )
            raise common.ModelResponseError(
                f"خروجی مدل قابل خواندن نبود: {exc}", raw_response=raw_dump
            ) from exc

        model_exchange_log.log_response(PROVIDER_ID, model, raw_text)
        speed_kbps = (total_bytes / 1024) / elapsed if elapsed > 0 else 0
        logger.info(
            f"[Gemini REST] پاسخ در {elapsed:.1f} ثانیه دریافت شد "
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
