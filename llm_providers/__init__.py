"""
رجیستری پرووایدرهای هوش مصنوعی. برای افزودن یک پرووایدر جدید در آینده،
کافیست یک ماژول مشابه gemini_provider.py بسازید (با تابع ocr_batch با همان
امضا) و آن را در PROVIDERS زیر ثبت کنید؛ بقیه‌ی برنامه بدون تغییر کار
می‌کند (طراحی افزونه‌پذیر).
"""
from . import gemini_provider
from . import openai_provider
from . import anthropic_provider

PROVIDERS = {
    gemini_provider.PROVIDER_ID: {
        "label": gemini_provider.LABEL_FA,
        "default_model": gemini_provider.DEFAULT_MODEL,
        "known_models": gemini_provider.KNOWN_MODELS,
        "module": gemini_provider,
    },
    openai_provider.PROVIDER_ID: {
        "label": openai_provider.LABEL_FA,
        "default_model": openai_provider.DEFAULT_MODEL,
        "known_models": openai_provider.KNOWN_MODELS,
        "module": openai_provider,
    },
    anthropic_provider.PROVIDER_ID: {
        "label": anthropic_provider.LABEL_FA,
        "default_model": anthropic_provider.DEFAULT_MODEL,
        "known_models": anthropic_provider.KNOWN_MODELS,
        "module": anthropic_provider,
    },
}

DEFAULT_PROVIDER = "gemini"


def list_providers_for_ui():
    return [
        {
            "id": pid,
            "label": info["label"],
            "default_model": info["default_model"],
            "known_models": info["known_models"],
        }
        for pid, info in PROVIDERS.items()
    ]


def run_ocr_batch(provider_id: str, api_key: str, model: str, image_paths: list,
                   max_retries: int = 4, timeout_seconds: float = 120, cancel_event=None) -> dict:
    provider = PROVIDERS.get(provider_id)
    if provider is None:
        from . import common
        return common.build_error_records(
            image_paths,
            notes=f"پرووایدر «{provider_id}» شناخته‌شده نیست.",
            ocr_status="خطای پیکربندی",
        )
    return provider["module"].ocr_batch(
        api_key=api_key,
        model=model,
        image_paths=image_paths,
        max_retries=max_retries,
        timeout_seconds=timeout_seconds,
        cancel_event=cancel_event,
    )
