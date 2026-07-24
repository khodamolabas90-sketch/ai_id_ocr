"""
لاگ اختصاصی تبادل با مدل‌ها.

این لاگ عمداً از لاگ فنی برنامه جداست و فقط دو نوع رویداد نگه می‌دارد:
درخواست ارسالی و پاسخ دریافتی. دادهٔ باینری/base64 عکس‌ها در نمایش لاگ
تکرار نمی‌شود؛ به‌جای آن شناسه، نام و اندازهٔ هر عکس ثبت می‌شود تا هم لاگ
خوانا بماند و هم حافظه بی‌دلیل مصرف نشود.
"""
import json
import threading
from collections import deque
from datetime import datetime

_EVENTS = deque(maxlen=1200)
_LOCK = threading.Lock()
_NEXT_ID = 1
_MAX_CONTENT_CHARS = 250_000


def _as_text(content) -> str:
    if isinstance(content, str):
        text = content
    else:
        try:
            text = json.dumps(content, ensure_ascii=False, indent=2, default=str)
        except (TypeError, ValueError):
            text = str(content)
    if len(text) > _MAX_CONTENT_CHARS:
        omitted = len(text) - _MAX_CONTENT_CHARS
        text = text[:_MAX_CONTENT_CHARS] + f"\n… ({omitted} نویسهٔ دیگر از نمایش حذف شد)"
    return text


def add_event(direction: str, provider: str, model: str, content, *,
              request_kind: str = "ocr", status: str = "ok",
              usage: dict = None) -> dict:
    """یک درخواست یا پاسخ را به‌صورت thread-safe ثبت می‌کند."""
    if direction not in ("request", "response"):
        raise ValueError("direction باید request یا response باشد")

    global _NEXT_ID
    event = {
        "id": 0,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "direction": direction,
        "provider": provider,
        "model": model,
        "request_kind": request_kind,
        "status": status,
        "content": _as_text(content),
        "usage": dict(usage or {}),
    }
    with _LOCK:
        event["id"] = _NEXT_ID
        _NEXT_ID += 1
        _EVENTS.append(event)
    return event


def log_request(provider: str, model: str, content, *, request_kind: str = "ocr"):
    return add_event(
        "request", provider, model, content, request_kind=request_kind, status="sent"
    )


def log_response(provider: str, model: str, content, *, request_kind: str = "ocr",
                 status: str = "ok", usage: dict = None):
    return add_event(
        "response",
        provider,
        model,
        content,
        request_kind=request_kind,
        status=status,
        usage=usage,
    )


def get_events(after_id: int = 0, limit: int = 250):
    limit = max(1, min(int(limit), 500))
    with _LOCK:
        events = [dict(event) for event in _EVENTS if event["id"] > after_id]
    return events[-limit:]


def clear_events():
    with _LOCK:
        _EVENTS.clear()
