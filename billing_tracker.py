"""محاسبه و ثبت محلی مصرف توکن، هزینه و کیفیت سرویس مدل‌ها.

APIهای تولید محتوا معمولاً ماندهٔ پولی واقعی حساب را برنمی‌گردانند. این
ماژول با استفاده از usage واقعی پاسخ‌ها و قیمت‌های ثبت‌شده، یک دفترکل محلی
قابل ممیزی نگه می‌دارد. اعداد پولی همگی دلار آمریکا هستند.
"""

import json
import os
import threading
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import config
from storage_utils import atomic_write_json

LEDGER_PATH = os.path.join(config.BASE_DIR, "usage_ledger.json")
PRICE_VERSION = "2026-07-27"
ZERO = Decimal("0")
MILLION = Decimal("1000000")

# نرخ‌ها به ازای یک میلیون توکن (USD). نرخ خروجی Gemini شامل thinking است.
# مدل ناشناخته عمداً قیمت ندارد تا سامانه هزینه‌ای ساختگی گزارش نکند.
MODEL_PRICES = {
    "gemini": {
        "gemini-3.6-flash": {
            "input": "1.50", "output": "7.50", "cache_read": "0.15",
        },
        "gemini-3.5-flash": {
            "input": "1.50", "output": "9.00", "cache_read": "0.15",
        },
        "gemini-3.5-flash-lite": {
            "input": "0.30", "output": "2.50", "cache_read": "0.03",
        },
        "gemini-3.1-flash-lite": {
            "input": "0.25", "output": "1.50", "cache_read": "0.025",
        },
        "gemini-3.1-pro-preview": {
            "input": "2.00", "output": "12.00", "cache_read": "0.20",
            "long_context_threshold": 200000,
            "input_long": "4.00", "output_long": "18.00",
            "cache_read_long": "0.40",
        },
        "gemini-2.5-flash-lite": {
            "input": "0.10", "output": "0.40", "cache_read": "0.01",
        },
        "gemini-2.5-flash": {
            "input": "0.30", "output": "2.50", "cache_read": "0.03",
        },
        "gemini-2.5-pro": {
            "input": "1.25", "output": "10.00", "cache_read": "0.125",
            "long_context_threshold": 200000,
            "input_long": "2.50", "output_long": "15.00",
            "cache_read_long": "0.25",
        },
    },
    "openai": {
        "gpt-4o": {
            "input": "2.50", "output": "10.00", "cache_read": "1.25",
        },
        "gpt-4o-mini": {
            "input": "0.15", "output": "0.60", "cache_read": "0.075",
        },
        "gpt-4.1": {
            "input": "2.00", "output": "8.00", "cache_read": "0.50",
        },
        "gpt-4.1-mini": {
            "input": "0.40", "output": "1.60", "cache_read": "0.10",
        },
    },
    "anthropic": {
        "claude-sonnet-5": {
            "input": "2.00", "output": "10.00",
            "cache_read": "0.20", "cache_write": "2.50",
        },
        "claude-opus-4-8": {
            "input": "5.00", "output": "25.00",
            "cache_read": "0.50", "cache_write": "6.25",
        },
        "claude-haiku-4-5-20251001": {
            "input": "1.00", "output": "5.00",
            "cache_read": "0.10", "cache_write": "1.25",
        },
    },
}

USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_tokens",
    "cache_write_tokens",
    "thinking_tokens",
    "total_tokens",
)

_lock = threading.RLock()


class BudgetBlocked(Exception):
    """ماندهٔ برآوردی سرویس به حد توقف تنظیم‌شده رسیده است."""


class PricingUnavailable(Exception):
    """برای مدل انتخابی نرخ قابل اتکایی در رجیستری موجود نیست."""


def _decimal(value, default=ZERO) -> Decimal:
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else default
    except (InvalidOperation, TypeError, ValueError):
        return default


def _empty_provider() -> dict:
    return {
        "spent_usd": "0",
        "usage": {key: 0 for key in USAGE_KEYS},
        "models": {},
    }


def _empty_ledger() -> dict:
    return {
        "schema_version": 1,
        "price_version": PRICE_VERSION,
        "providers": {},
        "hourly_metrics": {},
        "updated_at": "",
    }


def _load_unlocked() -> dict:
    if not os.path.exists(LEDGER_PATH):
        return _empty_ledger()
    try:
        with open(LEDGER_PATH, "r", encoding="utf-8") as source:
            loaded = json.load(source)
        if not isinstance(loaded, dict):
            return _empty_ledger()
        loaded.setdefault("providers", {})
        loaded.setdefault("hourly_metrics", {})
        loaded.setdefault("price_version", PRICE_VERSION)
        return loaded
    except (OSError, ValueError, TypeError):
        return _empty_ledger()


def _save_unlocked(ledger: dict):
    ledger["updated_at"] = datetime.now(timezone.utc).isoformat()
    atomic_write_json(LEDGER_PATH, ledger)


def normalize_usage(usage) -> dict:
    source = usage if isinstance(usage, dict) else {}
    normalized = {}
    for key in USAGE_KEYS:
        try:
            normalized[key] = max(0, int(source.get(key, 0) or 0))
        except (TypeError, ValueError):
            normalized[key] = 0
    if not normalized["total_tokens"]:
        normalized["total_tokens"] = (
            normalized["input_tokens"]
            + normalized["output_tokens"]
            + normalized["cache_write_tokens"]
            + normalized["thinking_tokens"]
        )
    return normalized


def price_for(provider_id: str, model: str):
    return MODEL_PRICES.get(str(provider_id or ""), {}).get(
        str(model or "").strip().lower()
    )


def calculate_cost(provider_id: str, model: str, usage) -> tuple:
    """(cost_decimal|None, breakdown) را برمی‌گرداند."""
    normalized = normalize_usage(usage)
    price = price_for(provider_id, model)
    if not price:
        return None, {
            "known_price": False,
            "price_version": PRICE_VERSION,
            "usage": normalized,
        }

    cached = min(normalized["cache_tokens"], normalized["input_tokens"])
    uncached_input = max(0, normalized["input_tokens"] - cached)
    output_and_thinking = (
        normalized["output_tokens"] + normalized["thinking_tokens"]
    )
    use_long_rates = (
        int(price.get("long_context_threshold", 0) or 0) > 0
        and normalized["input_tokens"]
        > int(price["long_context_threshold"])
    )
    input_rate = price.get("input_long") if use_long_rates else price.get("input")
    output_rate = (
        price.get("output_long") if use_long_rates else price.get("output")
    )
    cache_rate = (
        price.get("cache_read_long") if use_long_rates
        else price.get("cache_read", input_rate)
    )
    components = {
        "input": Decimal(uncached_input) * _decimal(input_rate) / MILLION,
        "output": (
            Decimal(output_and_thinking)
            * _decimal(output_rate)
            / MILLION
        ),
        "cache_read": (
            Decimal(cached)
            * _decimal(cache_rate)
            / MILLION
        ),
        "cache_write": (
            Decimal(normalized["cache_write_tokens"])
            * _decimal(price.get("cache_write", input_rate))
            / MILLION
        ),
    }
    cost = sum(components.values(), ZERO)
    return cost, {
        "known_price": True,
        "price_version": PRICE_VERSION,
        "long_context_rate": use_long_rates,
        "usage": normalized,
        "components_usd": {
            key: format(value.quantize(Decimal("0.00000001")), "f")
            for key, value in components.items()
        },
    }


def _provider_budget(settings: dict, provider_id: str) -> dict:
    budget = (
        (settings or {}).get("budget_tracking", {}).get(provider_id, {})
    )
    return budget if isinstance(budget, dict) else {}


def get_provider_status(settings: dict, provider_id: str) -> dict:
    budget = _provider_budget(settings, provider_id)
    enabled = bool(budget.get("enabled", False))
    starting = max(ZERO, _decimal(budget.get("starting_balance_usd", 0)))
    minimum = max(ZERO, _decimal(budget.get("minimum_balance_usd", 0)))
    with _lock:
        ledger = _load_unlocked()
        provider = ledger.get("providers", {}).get(provider_id, {})
        spent = max(ZERO, _decimal(provider.get("spent_usd", 0)))
        usage = normalize_usage(provider.get("usage", {}))
    remaining = max(ZERO, starting - spent)
    return {
        "provider": provider_id,
        "enabled": enabled,
        "currency": "USD",
        "starting_balance_usd": float(starting),
        "minimum_balance_usd": float(minimum),
        "spent_usd": float(spent),
        "remaining_usd": float(remaining),
        "blocked": bool(enabled and remaining <= minimum),
        "usage": usage,
        "price_version": PRICE_VERSION,
        "updated_at": ledger.get("updated_at", ""),
        "notice": (
            "برآورد محلی بر پایهٔ usage پاسخ‌ها است و با ماندهٔ صورتحساب "
            "ارائه‌دهنده همگام نیست."
        ),
    }


def all_provider_statuses(settings: dict) -> list:
    provider_ids = ("gemini", "openai", "anthropic")
    return [get_provider_status(settings, item) for item in provider_ids]


def assert_can_use(settings: dict, provider_id: str, model: str):
    """اگر بودجهٔ محلی به حداقل رسیده یا قیمت ناشناخته باشد خطا می‌دهد."""
    status = get_provider_status(settings, provider_id)
    if not status["enabled"]:
        return
    if not price_for(provider_id, model):
        raise PricingUnavailable(
            f"کنترل بودجه برای مدل «{model}» فعال است، اما نرخ این مدل در "
            "نسخهٔ فعلی تعریف نشده است؛ مدل را تغییر دهید یا کنترل بودجه "
            "این سرویس را موقتاً غیرفعال کنید."
        )
    if status["blocked"]:
        raise BudgetBlocked(
            f"ماندهٔ برآوردی {provider_id} به حد توقف رسیده است "
            f"(${status['remaining_usd']:.4f} ≤ "
            f"${status['minimum_balance_usd']:.4f})."
        )


def _record_hourly_metric(
    ledger: dict,
    provider_id: str,
    model: str,
    elapsed_seconds,
    status: str,
):
    if elapsed_seconds is None:
        return
    try:
        elapsed = max(0.0, float(elapsed_seconds))
    except (TypeError, ValueError):
        return
    now = datetime.now(timezone.utc)
    key = f"{provider_id}|{model}|{now.hour:02d}"
    metric = ledger.setdefault("hourly_metrics", {}).setdefault(key, {
        "provider": provider_id,
        "model": model,
        "utc_hour": now.hour,
        "success_count": 0,
        "error_count": 0,
        "total_latency_seconds": 0.0,
        "last_seen": "",
    })
    if status == "ok":
        metric["success_count"] = int(metric.get("success_count", 0)) + 1
        metric["total_latency_seconds"] = round(
            float(metric.get("total_latency_seconds", 0)) + elapsed, 6
        )
    else:
        metric["error_count"] = int(metric.get("error_count", 0)) + 1
    metric["last_seen"] = now.isoformat()


def record_usage(
    provider_id: str,
    model: str,
    usage,
    *,
    elapsed_seconds=None,
    status: str = "ok",
    request_kind: str = "ocr",
) -> dict:
    normalized = normalize_usage(usage)
    cost, breakdown = calculate_cost(provider_id, model, normalized)
    with _lock:
        ledger = _load_unlocked()
        providers = ledger.setdefault("providers", {})
        provider = providers.setdefault(provider_id, _empty_provider())
        totals = provider.setdefault(
            "usage", {key: 0 for key in USAGE_KEYS}
        )
        for key, value in normalized.items():
            totals[key] = int(totals.get(key, 0)) + value

        model_key = str(model or "").strip()
        model_entry = provider.setdefault("models", {}).setdefault(model_key, {
            "spent_usd": "0",
            "requests": 0,
            "usage": {key: 0 for key in USAGE_KEYS},
        })
        model_entry["requests"] = int(model_entry.get("requests", 0)) + 1
        for key, value in normalized.items():
            model_entry["usage"][key] = (
                int(model_entry["usage"].get(key, 0)) + value
            )
        if cost is not None:
            provider["spent_usd"] = format(
                _decimal(provider.get("spent_usd", 0)) + cost, "f"
            )
            model_entry["spent_usd"] = format(
                _decimal(model_entry.get("spent_usd", 0)) + cost, "f"
            )
        model_entry["last_request_kind"] = request_kind
        model_entry["last_seen"] = datetime.now(timezone.utc).isoformat()
        _record_hourly_metric(
            ledger, provider_id, model_key, elapsed_seconds, status
        )
        _save_unlocked(ledger)
    return {
        "provider": provider_id,
        "model": model,
        "usage": normalized,
        "cost_usd": None if cost is None else float(cost),
        **breakdown,
    }


def record_latency(
    provider_id: str,
    model: str,
    elapsed_seconds,
    *,
    status: str,
):
    with _lock:
        ledger = _load_unlocked()
        _record_hourly_metric(
            ledger, provider_id, model, elapsed_seconds, status
        )
        _save_unlocked(ledger)


def reset_ledger():
    with _lock:
        _save_unlocked(_empty_ledger())


def best_hours(provider_id: str = "gemini", minimum_samples: int = 3) -> list:
    """ساعت‌های پیشنهادی را فقط از دادهٔ واقعی همین نصب استخراج می‌کند."""
    with _lock:
        metrics = list(_load_unlocked().get("hourly_metrics", {}).values())
    output = []
    for metric in metrics:
        if metric.get("provider") != provider_id:
            continue
        successes = int(metric.get("success_count", 0))
        errors = int(metric.get("error_count", 0))
        total = successes + errors
        if total < minimum_samples or successes <= 0:
            continue
        output.append({
            "model": metric.get("model", ""),
            "utc_hour": int(metric.get("utc_hour", 0)),
            "samples": total,
            "success_rate": round(successes / total * 100, 1),
            "average_latency_seconds": round(
                float(metric.get("total_latency_seconds", 0)) / successes, 2
            ),
        })
    return sorted(
        output,
        key=lambda item: (
            item["model"],
            -item["success_rate"],
            item["average_latency_seconds"],
        ),
    )


def allocate_usage_to_rows(usage: dict, cost_usd, count: int) -> list:
    """مصرف یک درخواست دسته‌ای را بدون از دست رفتن جمع، بین ردیف‌ها پخش می‌کند."""
    if count <= 0:
        return []
    normalized = normalize_usage(usage)
    allocations = [{key: 0 for key in USAGE_KEYS} for _ in range(count)]
    for key, total in normalized.items():
        quotient, remainder = divmod(total, count)
        for index in range(count):
            allocations[index][key] = quotient + (1 if index < remainder else 0)

    cost = ZERO if cost_usd is None else max(ZERO, _decimal(cost_usd))
    micro = Decimal("0.00000001")
    base = (cost / Decimal(count)).quantize(micro, rounding=ROUND_HALF_UP)
    assigned = base * Decimal(count)
    for allocation in allocations:
        allocation["estimated_cost_usd"] = float(base)
    if allocations:
        allocations[-1]["estimated_cost_usd"] = float(
            (base + cost - assigned).quantize(micro)
        )
    return allocations
