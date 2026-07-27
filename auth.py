"""
ابزارهای احراز هویت و کنترل دسترسی:
- login_required / role_required: decoratorهای محافظت از مسیرها
- CSRF ساده مبتنی بر توکن نشست، برای محافظت از درخواست‌های تغییردهنده (POST)
"""
import secrets
from functools import wraps

from flask import abort, jsonify, redirect, request, session, url_for

import role_manager
import users


def get_csrf_token() -> str:
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(24)
    return session["csrf_token"]


def csrf_protect():
    """در before_request برای متدهای تغییردهنده فراخوانی می‌شود."""
    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        token = request.headers.get("X-CSRF-Token") or (
            request.get_json(silent=True) or {}
        ).get("_csrf")
        expected = session.get("csrf_token")
        if (
            not isinstance(token, str)
            or not isinstance(expected, str)
            or not secrets.compare_digest(token, expected)
        ):
            return jsonify({"ok": False, "error": "توکن امنیتی نامعتبر است. صفحه را رفرش کنید."}), 403
    return None


def current_user():
    username = session.get("username")
    if username:
        role = users.get_user_role(username)
        if role and role_manager.role_exists(role):
            if session.get("role") != role:
                session["role"] = role
            return {
                "username": username,
                "role": role,
                "role_label": role_manager.role_label(role),
                "permissions": sorted(role_manager.permissions_for_role(role)),
            }
        session.clear()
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


def permission_required(*required_permissions):
    """مسیر را بر پایهٔ مجوزهای نقش جاری محافظت می‌کند."""
    required = frozenset(required_permissions)

    def decorator(view_func):
        @wraps(view_func)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                if request.path.startswith("/api/") or request.is_json:
                    return jsonify({"ok": False, "error": "ابتدا وارد شوید."}), 401
                return redirect(url_for("login", next=request.path))
            permissions = frozenset(user.get("permissions") or [])
            if not required.issubset(permissions):
                if request.path.startswith("/api/") or request.is_json:
                    return jsonify({
                        "ok": False,
                        "error": "شما مجوز لازم برای این عملیات را ندارید.",
                    }), 403
                abort(403)
            return view_func(*args, **kwargs)

        return wrapper

    return decorator


def any_permission_required(*allowed_permissions):
    """داشتن حداقل یکی از مجوزهای داده‌شده را الزامی می‌کند."""
    allowed = frozenset(allowed_permissions)

    def decorator(view_func):
        @wraps(view_func)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                if request.path.startswith("/api/") or request.is_json:
                    return jsonify({"ok": False, "error": "ابتدا وارد شوید."}), 401
                return redirect(url_for("login", next=request.path))
            if not (allowed & frozenset(user.get("permissions") or [])):
                if request.path.startswith("/api/") or request.is_json:
                    return jsonify({
                        "ok": False,
                        "error": "شما مجوز لازم برای این عملیات را ندارید.",
                    }), 403
                abort(403)
            return view_func(*args, **kwargs)

        return wrapper

    return decorator
