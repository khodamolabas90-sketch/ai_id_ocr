"""
راه‌اندازی لاگ‌گیری برنامه:
- تمام لاگ‌ها (سطوح DEBUG تا ERROR) در فایل app.log کنار exe ذخیره می‌شوند.
- علاوه بر آن، یک نسخه در حافظه نگه داشته می‌شود تا رابط کاربری بتواند آن‌ها
  را به‌صورت زنده نمایش دهد (بخش «لاگ سیستم» در پایین صفحه).
"""
import logging
import os
import threading
from collections import deque
from logging.handlers import RotatingFileHandler

_MEMORY_LOG = deque(maxlen=3000)
_MEMORY_LOCK = threading.Lock()

LOGGER_NAME = "id_ocr"


class MemoryLogHandler(logging.Handler):
    def emit(self, record):
        try:
            msg = self.format(record)
            with _MEMORY_LOCK:
                _MEMORY_LOG.append(msg)
        except Exception:
            pass


def setup_logging(base_dir: str):
    logger = logging.getLogger(LOGGER_NAME)
    if logger.handlers:
        return logger  # قبلا راه‌اندازی شده

    logger.setLevel(logging.DEBUG)

    fmt = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    log_path = os.path.join(base_dir, "app.log")
    file_handler = RotatingFileHandler(
        log_path, maxBytes=3_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    mem_handler = MemoryLogHandler()
    mem_handler.setLevel(logging.DEBUG)
    mem_handler.setFormatter(fmt)
    logger.addHandler(mem_handler)

    logger.propagate = False
    return logger


def get_logger():
    return logging.getLogger(LOGGER_NAME)


def get_recent_logs(limit: int = 400):
    with _MEMORY_LOCK:
        return list(_MEMORY_LOG)[-limit:]


def clear_logs():
    """
    لاگ‌های نمایش‌داده‌شده در حافظه و فایل app.log را پاک می‌کند.
    برای کاربرانی با دسترسی پیکربندی استفاده می‌شود.
    """
    with _MEMORY_LOCK:
        _MEMORY_LOG.clear()

    logger = logging.getLogger(LOGGER_NAME)
    for handler in logger.handlers:
        if isinstance(handler, RotatingFileHandler):
            try:
                handler.acquire()
                stream = handler.stream
                stream.seek(0)
                stream.truncate(0)
            finally:
                handler.release()
    logger.info("لاگ‌ها توسط کاربر پاک شدند.")
