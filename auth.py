"""
ابزارهای احراز هویت و کنترل دسترسی:
- login_required / role_required: decoratorهای محافظت از مسیرها
- CSRF ساده مبتنی بر توکن نشست، برای محافظت از درخواست‌های تغییردهنده (POST)
"""
import secrets
from functools import wraps

from flask import session, redirect, url_for, request, jsonify, abort

import users


def get_csrf_token() -> str:
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(24)
    return session["csrf_token"]


def csrf_protect():
    """در before_request برای متدهای تغییردهنده فراخوانی می‌شود."""
    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        # مسیرهای ورود/راه‌اندازی اولیه هنوز نشست معتبر ندارند
        if request.endpoint in ("login", "setup"):
            return None
        token = request.headers.get("X-CSRF-Token") or (request.get_json(silent=True) or {}).get("_csrf")
        if not token or token != session.get("csrf_token"):
            return jsonify({"ok": False, "error": "توکن امنیتی نامعتبر است. صفحه را رفرش کنید."}), 403
    return None


def current_user():
    if "username" in session and "role" in session:
        return {"username": session["username"], "role": session["role"]}
    return None


def login_required(view_func):
    @wraps(view_func)
    def wrapper(*args, **kwargs):
        if not current_user():
            if request.path.startswith("/api/") or request.is_json:
                return jsonify({"ok": False, "error": "ابتدا وارد شوید."}), 401
            return redirect(url_for("login", next=request.path))
        return view_func(*args, **kwargs)
    return wrapper


def role_required(*allowed_roles):
    def decorator(view_func):
        @wraps(view_func)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                if request.path.startswith("/api/") or request.is_json:
                    return jsonify({"ok": False, "error": "ابتدا وارد شوید."}), 401
                return redirect(url_for("login", next=request.path))
            if user["role"] not in allowed_roles:
                if request.path.startswith("/api/") or request.is_json:
                    return jsonify({"ok": False, "error": "شما به این بخش دسترسی ندارید."}), 403
                abort(403)
            return view_func(*args, **kwargs)
        return wrapper
    return decorator
