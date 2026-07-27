"""پرووایدر Google Gemini با REST API."""
import base64
import json
import time

import requests

import model_exchange_log

from . import common

PROVIDER_ID = "gemini"
LABEL_FA = "Gemini (Google)"
DEFAULT_MODEL = "gemini-3.1-flash-lite"
KNOWN_MODELS = [
    "gemini-3.1-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.1-pro-preview",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-2.5-pro",
]

logger = common.logger


def _url(api_key: str, model: str) -> str:
    return (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )


def _thinking_config(model: str) -> dict:
    """کمترین سطح Thinking مجاز هر خانواده را اعمال می‌کند."""
    normalized = model.lower()
    if "2.5-pro" in normalized:
        return {"thinkingBudget": 128}
    if "2.5-" in normalized:
        return {"thinkingBudget": 0}
    if "3.1-pro" in normalized or "3-pro" in normalized:
        return {"thinkingLevel": "low"}
    if normalized.startswith("gemini-3"):
        return {"thinkingLevel": "minimal"}
    return {}


def _generation_config(model: str, image_count: int, runtime_options: dict) -> dict:
    try:
        per_image = int(runtime_options.get("max_output_tokens_per_image", 512))
    except (TypeError, ValueError):
        per_image = 512
    per_image = min(2048, max(256, per_image))
    max_output_tokens = min(8192, max(512, per_image * max(1, image_count)))

    resolution = str(
        runtime_options.get("gemini_media_resolution", "medium")
    ).strip().lower()
    if resolution not in {"low", "medium", "high"}:
        resolution = "medium"

    config = {
        "maxOutputTokens": max_output_tokens,
        "mediaResolution": f"MEDIA_RESOLUTION_{resolution.upper()}",
        "responseMimeType": "application/json",
        "responseSchema": common.strip_unsupported_schema_keys(
            common.build_response_schema(
                runtime_options.get("active_extraction_fields")
            )
        ),
    }
    thinking = _thinking_config(model)
    if thinking:
        config["thinkingConfig"] = thinking
    # دمای پیش‌فرض برای Gemini 3 حفظ می‌شود؛ دمای بسیار پایین می‌تواند
    # باعث loop یا افت کیفیت شود. روی نسل 2.5 برای OCR قطعی‌تر نگه می‌داریم.
    if not model.lower().startswith("gemini-3"):
        config["temperature"] = 0.0
    return config


def _usage_metadata(response_data: dict) -> dict:
    usage = response_data.get("usageMetadata") or {}
    if not usage:
        return {}
    return {
        "input_tokens": int(usage.get("promptTokenCount") or 0),
        "output_tokens": int(usage.get("candidatesTokenCount") or 0),
        "cache_tokens": int(usage.get("cachedContentTokenCount") or 0),
        "thinking_tokens": int(usage.get("thoughtsTokenCount") or 0),
        "total_tokens": int(usage.get("totalTokenCount") or 0),
    }


def validate_credentials(
    api_key: str,
    model: str,
    timeout_seconds: float = 30,
    runtime_options=None,
):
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
        "generationConfig": {
            # برای مدل‌های Pro باید حداقل بودجهٔ Thinking (۱۲۸) نیز در
            # سقف جا شود؛ پاسخ واقعی همچنان فقط «OK» است.
            "maxOutputTokens": 256,
            "mediaResolution": "MEDIA_RESOLUTION_LOW",
            **(
                {"thinkingConfig": _thinking_config(model)}
                if _thinking_config(model) else {}
            ),
        },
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
    runtime_options = runtime_options or {}
    common.check_local_budget(runtime_options, PROVIDER_ID, model)
    started = time.monotonic()
    try:
        response = requests.post(
            _url(api_key, model),
            headers={"Content-Type": "application/json"},
            json=payload,
            timeout=(10, timeout_seconds),
        )
    except Exception as exc:
        common.report_latency(
            runtime_options,
            PROVIDER_ID,
            model,
            time.monotonic() - started,
            status="error",
        )
        safe_exception = common.provider_exception(exc, api_key)
        model_exchange_log.log_response(
            PROVIDER_ID,
            model,
            str(safe_exception),
            request_kind="preflight",
            status="error",
        )
        raise safe_exception from exc
    if response.status_code != 200:
        common.report_latency(
            runtime_options,
            PROVIDER_ID,
            model,
            time.monotonic() - started,
            status="error",
        )
        model_exchange_log.log_response(
            PROVIDER_ID,
            model,
            response.text,
            request_kind="preflight",
            status="error",
        )
        raise common.ProviderHTTPError(
            response.status_code,
            f"HTTP {response.status_code}: {response.text}",
            raw_response=response.text,
        )
    data = response.json()
    usage = _usage_metadata(data)
    usage_entry = common.report_usage(
        runtime_options,
        PROVIDER_ID,
        model,
        usage,
        elapsed_seconds=time.monotonic() - started,
        request_kind="preflight",
    )
    model_exchange_log.log_response(
        PROVIDER_ID,
        model,
        response.text,
        request_kind="preflight",
        usage={
            **usage,
            "estimated_cost_usd": usage_entry.get("cost_usd"),
        },
    )
    if not data.get("candidates"):
        raise RuntimeError(f"پاسخ آزمون مدل فاقد candidates بود: {response.text}")
    return True


def ocr_batch(api_key: str, model: str, images: list, max_retries: int = 4,
              timeout_seconds: float = 120, cancel_event=None,
              system_prompt: str = "", caravan_names=None,
              runtime_options=None) -> dict:
    runtime_options = runtime_options or {}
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

    generation_config = _generation_config(
        model, len(images), runtime_options
    )
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": generation_config,
    }
    request_summary = {
        "system_prompt": system_prompt,
        "images": [common.image_log_descriptor(image) for image in images],
        "generationConfig": generation_config,
    }

    logger.info(
        f"[Gemini REST] آماده‌سازی دستهٔ {len(images)} عکسی "
        f"({total_bytes / 1024:.0f} کیلوبایت، مدل: {model})"
    )

    def _call():
        common.check_local_budget(runtime_options, PROVIDER_ID, model)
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
            common.report_latency(
                runtime_options,
                PROVIDER_ID,
                model,
                time.monotonic() - started,
                status="error",
            )
            safe_exception = common.provider_exception(exc, api_key)
            model_exchange_log.log_response(
                PROVIDER_ID, model, str(safe_exception), status="error"
            )
            raise safe_exception from exc

        elapsed = time.monotonic() - started
        if response.status_code != 200:
            common.report_latency(
                runtime_options,
                PROVIDER_ID,
                model,
                elapsed,
                status="error",
            )
            model_exchange_log.log_response(
                PROVIDER_ID, model, response.text, status="error"
            )
            raise common.ProviderHTTPError(
                response.status_code,
                f"خطای API گوگل (کد {response.status_code}): {response.text}",
                raw_response=response.text,
            )

        try:
            response_data = response.json()
        except ValueError as exc:
            raw_dump = response.text
            common.report_latency(
                runtime_options,
                PROVIDER_ID,
                model,
                elapsed,
                status="error",
            )
            model_exchange_log.log_response(
                PROVIDER_ID, model, raw_dump, status="error"
            )
            raise common.ModelResponseError(
                f"خروجی مدل قابل خواندن نبود: {exc}", raw_response=raw_dump
            ) from exc

        usage = _usage_metadata(response_data)
        usage_entry = common.report_usage(
            runtime_options,
            PROVIDER_ID,
            model,
            usage,
            elapsed_seconds=elapsed,
        )
        try:
            raw_text = response_data["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError) as exc:
            raw_dump = response.text
            model_exchange_log.log_response(
                PROVIDER_ID, model, raw_dump, status="error"
            )
            raise common.ModelResponseError(
                f"خروجی مدل قابل خواندن نبود: {exc}", raw_response=raw_dump
            ) from exc

        model_exchange_log.log_response(
            PROVIDER_ID,
            model,
            raw_text,
            usage={
                **usage,
                "estimated_cost_usd": usage_entry.get("cost_usd"),
            },
        )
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
            parsed,
            images,
            caravan_names=caravan_names,
            raw_response=raw_text,
            active_fields=runtime_options.get("active_extraction_fields"),
        )

    return common.retry_call(
        _call, max_retries, timeout_seconds, cancel_event=cancel_event
    )
