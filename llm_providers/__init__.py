"""رجیستری پرووایدرها، اعتبارسنجی پیش‌پرواز و زنجیرهٔ fallback مدل‌ها."""
from . import anthropic_provider, common, gemini_provider, openai_provider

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


class ConfigurationError(Exception):
    pass


class AllProvidersFailed(Exception):
    def __init__(self, failures):
        self.failures = failures
        self.raw_response = "\n\n".join(
            f"[{failure['provider']} / {failure['model']}]\n"
            f"{failure.get('raw_response') or failure['error']}"
            for failure in failures
        )
        summary = "؛ ".join(
            f"{failure['provider']}/{failure['model']}: {failure['error']}"
            for failure in failures
        )
        super().__init__(f"همهٔ مدل‌های اولویت‌بندی‌شده ناموفق بودند: {summary}")


def list_providers_for_ui():
    return [
        {
            "id": provider_id,
            "label": info["label"],
            "default_model": info["default_model"],
            "known_models": info["known_models"],
        }
        for provider_id, info in PROVIDERS.items()
    ]


def get_priority_chain(settings: dict) -> list:
    raw_priorities = settings.get("model_priority")
    if not raw_priorities:
        legacy_priorities = settings.get("provider_priority")
        if not legacy_priorities:
            legacy_priorities = [settings.get("llm_provider", DEFAULT_PROVIDER)]
        raw_priorities = [
            {
                "provider": provider_id,
                "model": settings.get("providers", {})
                .get(str(provider_id or "").strip(), {})
                .get("model", ""),
            }
            for provider_id in legacy_priorities
        ]
    if not isinstance(raw_priorities, list):
        raise ConfigurationError("اولویت مدل‌ها باید یک فهرست باشد.")
    non_empty_priorities = []
    for item in raw_priorities:
        if isinstance(item, dict):
            provider_id = str(
                item.get("provider", item.get("provider_id", ""))
            ).strip()
            model = str(item.get("model", "")).strip()
        else:
            provider_id = str(item or "").strip()
            model = str(
                settings.get("providers", {})
                .get(provider_id, {})
                .get("model", "")
            ).strip()
        if provider_id:
            non_empty_priorities.append((provider_id, model))
    if len(non_empty_priorities) > 3:
        raise ConfigurationError("حداکثر سه مدل می‌تواند در اولویت‌ها قرار گیرد.")

    chain = []
    seen = set()
    for provider_id, model in non_empty_priorities:
        if provider_id not in PROVIDERS:
            raise ConfigurationError(f"پرووایدر «{provider_id}» شناخته‌شده نیست.")
        if not model:
            raise ConfigurationError(
                f"برای پرووایدر «{provider_id}» مدل انتخاب نشده است."
            )
        identity = (provider_id, model.casefold())
        if identity in seen:
            raise ConfigurationError(
                "یک جفت پرووایدر/مدل نمی‌تواند دو بار در اولویت‌ها باشد."
            )
        seen.add(identity)
        provider_info = PROVIDERS[provider_id]
        provider_settings = settings.get("providers", {}).get(provider_id, {})
        chain.append({
            "provider_id": provider_id,
            "label": provider_info["label"],
            "module": provider_info["module"],
            "api_key": str(provider_settings.get("api_key", "")).strip(),
            "model": model,
        })

    if not chain:
        raise ConfigurationError("حداقل یک مدل باید در فهرست اولویت‌ها انتخاب شود.")
    return chain


def validate_configuration(settings: dict, timeout_seconds: float = 30) -> dict:
    """
    پیش از شروع پردازش، وجود کلید و مدل و امکان یک درخواست تصویری واقعی را
    برای تمام اولویت‌ها بررسی می‌کند. موفقیت این درخواست کوچک، اعتبار کلید،
    دسترسی به مدل و در دسترس بودن سهمیه/شارژ را در همان لحظه تأیید می‌کند.
    """
    try:
        chain = get_priority_chain(settings)
    except ConfigurationError as exc:
        return {"ok": False, "providers": [], "error": str(exc)}

    active_fields = common.active_extraction_fields(
        settings.get("active_extraction_fields")
    )
    caravan_names = common.clean_caravan_names(settings.get("caravan_names"))
    if "group_name" in active_fields and not caravan_names:
        return {
            "ok": False,
            "providers": [],
            "error": (
                "فیلد نام گروه فعال است اما فهرست کاروان‌های امسال خالی است؛ "
                "حداقل یک کاروان وارد یا این فیلد را غیرفعال کنید."
            ),
        }

    results = []
    errors = []
    for position, entry in enumerate(chain, start=1):
        base_result = {
            "priority": position,
            "provider": entry["provider_id"],
            "label": entry["label"],
            "model": entry["model"],
        }
        if not entry["api_key"]:
            message = f"برای «{entry['label']}» کلید API وارد نشده است."
            results.append({**base_result, "ok": False, "message": message})
            errors.append(message)
            continue
        if not entry["model"]:
            message = f"برای «{entry['label']}» مدل انتخاب نشده است."
            results.append({**base_result, "ok": False, "message": message})
            errors.append(message)
            continue
        try:
            entry["module"].validate_credentials(
                entry["api_key"], entry["model"], timeout_seconds=timeout_seconds
            )
            message = "کلید معتبر، مدل در دسترس و سهمیهٔ درخواست فعال است."
            results.append({**base_result, "ok": True, "message": message})
        except Exception as exc:
            message = common.validation_error_message(
                entry["label"], entry["model"], exc
            )
            results.append({**base_result, "ok": False, "message": message})
            errors.append(message)

    return {
        "ok": not errors,
        "providers": results,
        "error": "\n".join(errors) if errors else None,
    }


def run_ocr_batch_with_fallback(settings: dict, images: list, *,
                                cancel_event=None) -> dict:
    chain = get_priority_chain(settings)
    max_attempts = max(1, int(settings.get(
        "max_attempts_per_model", settings.get("max_retries", 4)
    )))
    timeout_seconds = float(settings.get("request_timeout_seconds", 120))
    caravan_names = common.clean_caravan_names(settings.get("caravan_names"))
    active_fields = common.active_extraction_fields(
        settings.get("active_extraction_fields")
    )
    system_prompt = common.build_system_prompt(
        settings.get("main_prompt", ""),
        caravan_names,
        active_fields=active_fields,
    )

    failures = []
    for position, entry in enumerate(chain, start=1):
        if cancel_event is not None and cancel_event.is_set():
            raise common.OperationCancelled("پردازش توسط کاربر متوقف شد.")
        common.logger.info(
            f"تلاش با اولویت {position}: {entry['label']} / {entry['model']} "
            f"(حداکثر {max_attempts} تلاش)"
        )
        try:
            records = entry["module"].ocr_batch(
                api_key=entry["api_key"],
                model=entry["model"],
                images=images,
                max_retries=max_attempts,
                timeout_seconds=timeout_seconds,
                cancel_event=cancel_event,
                system_prompt=system_prompt,
                caravan_names=caravan_names,
                runtime_options=settings,
            )
            for record in records.values():
                record["model_used"] = f"{entry['provider_id']} / {entry['model']}"
            return records
        except common.OperationCancelled:
            raise
        except common.CreditExhausted:
            # اتمام اعتبار یک وضعیت حساب است، نه خرابی یک مدل؛ fallback نیز
            # می‌تواند هزینه/درخواست بیشتری ایجاد کند و باید کل کار متوقف شود.
            raise
        except Exception as exc:
            raw_response = getattr(exc, "raw_response", "") or str(exc)
            failure = {
                "provider": entry["provider_id"],
                "model": entry["model"],
                "error": str(exc),
                "raw_response": raw_response,
            }
            failures.append(failure)
            common.logger.warning(
                f"مدل اولویت {position} ({entry['provider_id']} / {entry['model']}) "
                f"ناموفق بود؛ {'رفتن به اولویت بعدی' if position < len(chain) else 'اولویت دیگری باقی نمانده'}: {exc}"
            )

    raise AllProvidersFailed(failures)


def run_ocr_batch(provider_id: str, api_key: str, model: str, images: list,
                  max_retries: int = 4, timeout_seconds: float = 120,
                  cancel_event=None, system_prompt: str = "",
                  caravan_names=None, runtime_options=None) -> dict:
    """رابط سازگاری برای فراخوانی مستقیم یک پرووایدر."""
    provider = PROVIDERS.get(provider_id)
    if provider is None:
        raise ConfigurationError(f"پرووایدر «{provider_id}» شناخته‌شده نیست.")
    return provider["module"].ocr_batch(
        api_key=api_key,
        model=model,
        images=images,
        max_retries=max_retries,
        timeout_seconds=timeout_seconds,
        cancel_event=cancel_event,
        system_prompt=system_prompt or common.DEFAULT_SYSTEM_PROMPT,
        caravan_names=caravan_names,
        runtime_options=runtime_options or {},
    )
