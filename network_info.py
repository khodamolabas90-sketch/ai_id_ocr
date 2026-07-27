"""
دریافت IP عمومی و موقعیت مکانی سیستمی که این برنامه روی آن اجرا می‌شود
(همان سیستمی که درخواست‌های OCR از طریق آن به سرویس‌های هوش مصنوعی ارسال
می‌شود). نتیجه چند دقیقه کش می‌شود تا فشار زیادی به سرویس بیرونی وارد نشود.
"""
import threading
import time

import requests

import applog

logger = applog.get_logger()

_cache = {"data": None, "fetched_at": 0}
_lock = threading.Lock()
CACHE_SECONDS = 300


def get_network_info(force_refresh: bool = False) -> dict:
    with _lock:
        now = time.time()
        if not force_refresh and _cache["data"] and (now - _cache["fetched_at"] < CACHE_SECONDS):
            return _cache["data"]

        try:
            resp = requests.get(
                "https://ipwho.is/",
                params={"fields": "success,message,ip,country,city,connection"},
                timeout=(3, 6),
            )
            resp.raise_for_status()
            info = resp.json()
            if info.get("success", True):
                connection = info.get("connection") or {}
                result = {
                    "ok": True,
                    "ip": info.get("ip", ""),
                    "country": info.get("country", ""),
                    "city": info.get("city", ""),
                    "isp": connection.get("isp", ""),
                }
            else:
                result = {"ok": False, "error": info.get("message", "خطای نامشخص")}
        except Exception as e:
            logger.warning(f"دریافت اطلاعات IP/موقعیت مکانی ناموفق بود: {e}")
            result = {"ok": False, "error": str(e)}

        _cache["data"] = result
        _cache["fetched_at"] = now
        return result
