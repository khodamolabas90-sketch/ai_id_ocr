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


def _usage(response) -> dict:
    usage = getattr(response, "usage", None)
    if usage is None:
        return {}
    prompt_details = getattr(usage, "prompt_tokens_details", None)
    return {
        "input_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
        "output_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
        "cache_tokens": int(
            getattr(prompt_details, "cached_tokens", 0) or 0
        ),
        "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
    }


def _output_limit(image_count: int, runtime_options: dict) -> int:
    try:
        per_image = int(runtime_options.get("max_output_tokens_per_image", 512))
    except (TypeError, ValueError):
        per_image = 512
    return min(8192, max(512, min(2048, max(256, per_image)) * image_count))


def validate_credentials(
    api_key: str,
    model: str,
    timeout_seconds: float = 30,
    runtime_options=None,
):
    runtime_options = runtime_options or {}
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
    common.check_local_budget(runtime_options, PROVIDER_ID, model)
    started = time.monotonic()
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
    usage = _usage(response)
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
        raw,
        request_kind="preflight",
        usage={
            **usage,
            "estimated_cost_usd": usage_entry.get("cost_usd"),
        },
    )
    if not raw and not response.choices:
        raise RuntimeError("مدل در آزمون پیش‌پرواز هیچ پاسخی برنگرداند.")
    return True


def ocr_batch(api_key: str, model: str, images: list, max_retries: int = 4,
              timeout_seconds: float = 120, cancel_event=None,
              system_prompt: str = "", caravan_names=None,
              runtime_options=None) -> dict:
    runtime_options = runtime_options or {}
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
            "schema": common.build_response_schema(
                runtime_options.get("active_extraction_fields")
            ),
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
        common.check_local_budget(runtime_options, PROVIDER_ID, model)
        model_exchange_log.log_request(PROVIDER_ID, model, request_summary)
        started = time.monotonic()
        try:
            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": content}],
                response_format=response_format,
                temperature=0,
                max_tokens=_output_limit(len(images), runtime_options),
                timeout=timeout_seconds,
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
        usage = _usage(response)
        usage_entry = common.report_usage(
            runtime_options,
            PROVIDER_ID,
            model,
            usage,
            elapsed_seconds=elapsed,
        )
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
            parsed,
            images,
            caravan_names=caravan_names,
            raw_response=raw_text,
            active_fields=runtime_options.get("active_extraction_fields"),
        )

    return common.retry_call(
        _call, max_retries, timeout_seconds, cancel_event=cancel_event
    )
