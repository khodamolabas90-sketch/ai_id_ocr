"""پرووایدر Anthropic Claude با Tool Use برای خروجی ساختاریافته."""
import json
import time

import anthropic

import model_exchange_log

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


def _tools(active_fields=None) -> list:
    return [{
        "name": _TOOL_NAME,
        "description": (
            "Submit only the enabled OCR extraction fields for every IMAGE_ID."
        ),
        "input_schema": common.build_response_schema(active_fields),
    }]


def _message_dump(message) -> str:
    if hasattr(message, "model_dump_json"):
        try:
            return message.model_dump_json(indent=2)
        except (TypeError, ValueError):
            pass
    return str(message)


def _usage(message) -> dict:
    usage = getattr(message, "usage", None)
    if usage is None:
        return {}
    cache_read = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
    cache_write = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
    output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "total_tokens": input_tokens + output_tokens + cache_read + cache_write,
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
    client = anthropic.Anthropic(api_key=api_key, timeout=timeout_seconds)
    content = [
        {"type": "text", "text": "Preflight vision check. Reply only with OK."},
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/jpeg",
                "data": common.validation_image_b64(),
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
        message = client.messages.create(
            model=model,
            max_tokens=3,
            messages=[{"role": "user", "content": content}],
        )
        raw = _message_dump(message)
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
    usage = _usage(message)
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
    if not message.content:
        raise RuntimeError("مدل در آزمون پیش‌پرواز هیچ پاسخی برنگرداند.")
    return True


def ocr_batch(api_key: str, model: str, images: list, max_retries: int = 4,
              timeout_seconds: float = 120, cancel_event=None,
              system_prompt: str = "", caravan_names=None,
              runtime_options=None) -> dict:
    runtime_options = runtime_options or {}
    client = anthropic.Anthropic(api_key=api_key, timeout=timeout_seconds)
    tools = _tools(runtime_options.get("active_extraction_fields"))

    content = [{"type": "text", "text": system_prompt or common.DEFAULT_SYSTEM_PROMPT}]
    total_bytes = 0
    for image in images:
        b64, _mime, size = common.load_image_b64(image.upload_path)
        total_bytes += size
        content.append({"type": "text", "text": common.image_binding_text(image)})
        content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": "image/jpeg", "data": b64},
        })

    request_summary = {
        "system_prompt": system_prompt,
        "images": [common.image_log_descriptor(image) for image in images],
        "tools": tools,
        "tool_choice": {"type": "tool", "name": _TOOL_NAME},
    }
    logger.info(
        f"[Claude] آماده‌سازی دستهٔ {len(images)} عکسی "
        f"({total_bytes / 1024:.0f} کیلوبایت، مدل: {model})"
    )

    def _call():
        common.check_local_budget(runtime_options, PROVIDER_ID, model)
        model_exchange_log.log_request(PROVIDER_ID, model, request_summary)
        started = time.monotonic()
        try:
            message = client.messages.create(
                model=model,
                max_tokens=_output_limit(len(images), runtime_options),
                tools=tools,
                tool_choice={"type": "tool", "name": _TOOL_NAME},
                messages=[{"role": "user", "content": content}],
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
        usage = _usage(message)
        usage_entry = common.report_usage(
            runtime_options,
            PROVIDER_ID,
            model,
            usage,
            elapsed_seconds=elapsed,
        )
        raw_dump = _message_dump(message)
        for block in message.content:
            if block.type == "tool_use" and block.name == _TOOL_NAME:
                model_exchange_log.log_response(
                    PROVIDER_ID,
                    model,
                    json.dumps(block.input, ensure_ascii=False, indent=2),
                    usage={
                        **usage,
                        "estimated_cost_usd": usage_entry.get("cost_usd"),
                    },
                )
                speed_kbps = (total_bytes / 1024) / elapsed if elapsed > 0 else 0
                logger.info(
                    f"[Claude] پاسخ در {elapsed:.1f} ثانیه دریافت شد "
                    f"(سرعت تقریبی: {speed_kbps:.0f} کیلوبایت/ثانیه)"
                )
                return common.map_results_to_images(
                    block.input,
                    images,
                    caravan_names=caravan_names,
                    raw_response=raw_dump,
                    active_fields=runtime_options.get(
                        "active_extraction_fields"
                    ),
                )

        model_exchange_log.log_response(
            PROVIDER_ID,
            model,
            raw_dump,
            status="error",
            usage={
                **usage,
                "estimated_cost_usd": usage_entry.get("cost_usd"),
            },
        )
        raise common.ModelResponseError(
            "مدل خروجی ساختاریافتهٔ مورد انتظار را برنگرداند",
            raw_response=raw_dump,
        )

    return common.retry_call(
        _call, max_retries, timeout_seconds, cancel_event=cancel_event
    )
