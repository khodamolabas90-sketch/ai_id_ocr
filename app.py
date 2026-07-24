"""
برنامه اصلی: سرور Flask محلی که رابط کاربری وب، احراز هویت، کنترل دسترسی
و مدیریت پردازش OCR را ارائه می‌دهد.
"""
import concurrent.futures
import os
import sys
import threading
import uuid
import webbrowser
from datetime import datetime

from flask import (
    Flask,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import applog
import auth
import config
import excel_manager
import image_metadata
import image_preprocessor
import llm_providers
import model_exchange_log
import native_dialogs
import network_info
import ocr_fields
import users
from llm_providers.common import CreditExhausted, OperationCancelled

logger = applog.setup_logging(config.BASE_DIR)


def _resource_dir():
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


_RES_DIR = _resource_dir()
app = Flask(
    __name__,
    template_folder=os.path.join(_RES_DIR, "templates"),
    static_folder=os.path.join(_RES_DIR, "static"),
)
app.secret_key = config.get_or_create_secret_key()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)

JOBS = {}
JOB_EXECUTORS = {}
JOB_CANCEL_EVENTS = {}
ACTIVE_JOB = {"id": None}
ACTIVE_JOB_LOCK = threading.Lock()


@app.after_request
def set_security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; "
        "script-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:;"
    )
    return response


@app.before_request
def check_setup_and_csrf():
    # اگر هنوز هیچ کاربری ساخته نشده، همه‌چیز به صفحه راه‌اندازی اولیه هدایت می‌شود
    if not users.users_exist():
        if request.endpoint not in ("setup", "static"):
            if request.path.startswith("/api/") or request.is_json:
                return jsonify({"ok": False, "error": "سامانه هنوز راه‌اندازی نشده است."}), 400
            return redirect(url_for("setup"))
    csrf_result = auth.csrf_protect()
    if csrf_result is not None:
        return csrf_result


def list_images(folder_path: str):
    files = []
    for name in sorted(os.listdir(folder_path)):
        path = os.path.join(folder_path, name)
        if os.path.isfile(path) and image_preprocessor.is_supported_image_path(path):
            files.append(path)
    return files


# ---------------------------------------------------------------------------
# راه‌اندازی اولیه، ورود و خروج
# ---------------------------------------------------------------------------

@app.route("/setup", methods=["GET", "POST"])
def setup():
    if users.users_exist():
        return redirect(url_for("login"))
    if request.method == "POST":
        data = request.get_json(force=True)
        username = data.get("username", "").strip()
        password = data.get("password", "")
        ok, msg = users.create_initial_admin(username, password)
        if not ok:
            return jsonify({"ok": False, "error": msg}), 400
        session["username"] = username
        session["role"] = "admin"
        logger.info(f"کاربر ادمین اولیه «{username}» ایجاد شد.")
        return jsonify({"ok": True})
    return render_template("setup.html", csrf_token=auth.get_csrf_token())


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        data = request.get_json(force=True)
        username = data.get("username", "").strip()
        password = data.get("password", "")
        ok, role, msg = users.verify_login(username, password)
        if not ok:
            logger.warning(f"تلاش ورود ناموفق برای کاربر «{username}»")
            return jsonify({"ok": False, "error": msg}), 401
        session.clear()
        session["username"] = username
        session["role"] = role
        logger.info(f"کاربر «{username}» ({users.ROLE_LABELS_FA.get(role)}) وارد شد.")
        return jsonify({"ok": True, "role": role})
    if auth.current_user():
        return redirect(url_for("index"))
    return render_template("login.html", csrf_token=auth.get_csrf_token())


@app.route("/logout", methods=["POST"])
def logout():
    user = auth.current_user()
    if user:
        logger.info(f"کاربر «{user['username']}» خارج شد.")
    session.clear()
    return jsonify({"ok": True})


@app.route("/account", methods=["GET", "POST"])
@auth.login_required
def account():
    user = auth.current_user()
    if request.method == "POST":
        data = request.get_json(force=True)
        current_password = data.get("current_password", "")
        new_password = data.get("new_password", "")
        ok, _, msg = users.verify_login(user["username"], current_password)
        if not ok:
            return jsonify({"ok": False, "error": "رمز عبور فعلی اشتباه است."}), 400
        ok, msg = users.set_password(user["username"], new_password)
        if not ok:
            return jsonify({"ok": False, "error": msg}), 400
        logger.info(f"کاربر «{user['username']}» رمز عبور خود را تغییر داد.")
        return jsonify({"ok": True})
    return render_template("account.html", user=user, csrf_token=auth.get_csrf_token())


# ---------------------------------------------------------------------------
# مدیریت کاربران (فقط ادمین)
# ---------------------------------------------------------------------------

@app.route("/admin/users", methods=["GET"])
@auth.role_required("admin")
def admin_users_page():
    return render_template(
        "users.html",
        user=auth.current_user(),
        users_list=users.list_users(),
        roles=users.ROLES,
        role_labels=users.ROLE_LABELS_FA,
        csrf_token=auth.get_csrf_token(),
    )


@app.route("/api/users", methods=["GET", "POST"])
@auth.role_required("admin")
def api_users():
    if request.method == "POST":
        data = request.get_json(force=True)
        ok, msg = users.create_user(
            data.get("username", ""), data.get("password", ""), data.get("role", "")
        )
        if ok:
            logger.info(f"کاربر جدید «{data.get('username')}» با نقش «{data.get('role')}» ایجاد شد.")
        return jsonify({"ok": ok, "error": None if ok else msg})
    return jsonify({"ok": True, "users": users.list_users()})


@app.route("/api/users/<username>", methods=["DELETE"])
@auth.role_required("admin")
def api_delete_user(username):
    ok, msg = users.delete_user(username)
    if ok:
        logger.info(f"کاربر «{username}» حذف شد.")
    return jsonify({"ok": ok, "error": None if ok else msg})


@app.route("/api/users/<username>/role", methods=["POST"])
@auth.role_required("admin")
def api_set_role(username):
    data = request.get_json(force=True)
    ok, msg = users.set_role(username, data.get("role", ""))
    if ok:
        logger.info(f"نقش کاربر «{username}» به «{data.get('role')}» تغییر یافت.")
    return jsonify({"ok": ok, "error": None if ok else msg})


@app.route("/api/users/<username>/reset_password", methods=["POST"])
@auth.role_required("admin")
def api_reset_password(username):
    data = request.get_json(force=True)
    ok, msg = users.set_password(username, data.get("new_password", ""))
    if ok:
        logger.info(f"رمز عبور کاربر «{username}» توسط ادمین بازنشانی شد.")
    return jsonify({"ok": ok, "error": None if ok else msg})


# ---------------------------------------------------------------------------
# صفحه اصلی و تنظیمات
# ---------------------------------------------------------------------------

@app.route("/")
@auth.login_required
def index():
    settings = config.load_settings()
    user = auth.current_user()
    active_fields = llm_providers.common.active_extraction_fields(
        settings.get("active_extraction_fields")
    )
    saved_main_prompt = str(settings.get("main_prompt") or "")
    prompt_is_automatic = not saved_main_prompt.strip()
    prompt_editor_text = llm_providers.common.build_system_prompt(
        saved_main_prompt,
        settings.get("caravan_names", []),
        active_fields=active_fields,
        include_editor_markers=True,
    )
    with ACTIVE_JOB_LOCK:
        active_job_id = ACTIVE_JOB["id"]
    return render_template(
        "index.html",
        settings=settings,
        providers=llm_providers.list_providers_for_ui(),
        prompt_editor_text=prompt_editor_text,
        prompt_is_automatic=prompt_is_automatic,
        extraction_fields=ocr_fields.fields_for_ui(),
        user=user,
        active_job_id=active_job_id,
        csrf_token=auth.get_csrf_token(),
    )


@app.route("/save_settings", methods=["POST"])
@auth.role_required("admin", "config")
def save_settings():
    data = request.get_json(force=True) or {}
    if not isinstance(data, dict):
        return jsonify({"ok": False, "error": "ساختار تنظیمات معتبر نیست."}), 400
    current = config.load_settings()
    try:
        batch_size = int(data.get("batch_size", 8))
        parallel_workers = int(data.get("parallel_workers", 3))
        timeout_seconds = float(data.get("request_timeout_seconds", 120))
        max_image_size_mb = float(data.get("max_image_size_mb", 1.5))
        max_attempts = int(data.get("max_attempts_per_model", 4))
        max_output_tokens_per_image = int(
            data.get("max_output_tokens_per_image", 512)
        )
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "یکی از مقادیر عددی تنظیمات نامعتبر است."}), 400

    if not 1 <= batch_size <= 20:
        return jsonify({"ok": False, "error": "اندازهٔ دسته باید بین ۱ تا ۲۰ باشد."}), 400
    if not 1 <= parallel_workers <= 10:
        return jsonify({"ok": False, "error": "تعداد پردازش هم‌زمان باید بین ۱ تا ۱۰ باشد."}), 400
    if not 20 <= timeout_seconds <= 600:
        return jsonify({"ok": False, "error": "زمان انتظار باید بین ۲۰ تا ۶۰۰ ثانیه باشد."}), 400
    if not 0.05 <= max_image_size_mb <= 20:
        return jsonify({"ok": False, "error": "حداکثر حجم عکس باید بین ۰٫۰۵ تا ۲۰ مگابایت باشد."}), 400
    if not 1 <= max_attempts <= 10:
        return jsonify({"ok": False, "error": "حداکثر تلاش هر مدل باید بین ۱ تا ۱۰ باشد."}), 400
    if not 256 <= max_output_tokens_per_image <= 2048:
        return jsonify({
            "ok": False,
            "error": "سقف توکن خروجی هر عکس باید بین ۲۵۶ تا ۲۰۴۸ باشد.",
        }), 400
    try:
        active_extraction_fields = ocr_fields.validate_active_fields(
            data.get(
                "active_extraction_fields",
                current.get(
                    "active_extraction_fields",
                    ocr_fields.DEFAULT_ACTIVE_FIELDS,
                ),
            )
        )
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    submitted_providers = data.get("providers") or {}
    if not isinstance(submitted_providers, dict):
        return jsonify({
            "ok": False,
            "error": "ساختار تنظیمات پرووایدرها معتبر نیست.",
        }), 400
    raw_model_priority = data.get("model_priority")
    if not isinstance(raw_model_priority, list):
        # سازگاری با کلاینت نسخهٔ قبلی
        raw_model_priority = [
            {
                "provider": provider_id,
                "model": (submitted_providers.get(provider_id) or {}).get(
                    "model",
                    current.get("providers", {}).get(provider_id, {}).get(
                        "model", ""
                    ),
                ),
            }
            for provider_id in (data.get("provider_priority") or [])
        ]

    model_priority = []
    for item in raw_model_priority:
        if not isinstance(item, dict):
            return jsonify({
                "ok": False,
                "error": "ساختار یکی از اولویت‌های مدل معتبر نیست.",
            }), 400
        provider_id = str(
            item.get("provider", item.get("provider_id", ""))
        ).strip()
        model = str(item.get("model", "")).strip()
        if not provider_id:
            continue
        model_priority.append({"provider": provider_id, "model": model})

    if len(model_priority) > 3:
        return jsonify({"ok": False, "error": "حداکثر سه مدل قابل اولویت‌بندی است."}), 400
    if not model_priority:
        return jsonify({"ok": False, "error": "حداقل یک مدل را در اولویت‌ها انتخاب کنید."}), 400
    if any(not item["model"] for item in model_priority):
        return jsonify({"ok": False, "error": "برای هر اولویت باید یک مدل انتخاب شود."}), 400
    identities = [
        (item["provider"], item["model"].casefold()) for item in model_priority
    ]
    if len(identities) != len(set(identities)):
        return jsonify({
            "ok": False,
            "error": "یک جفت سرویس/مدل نباید در دو اولویت تکرار شود.",
        }), 400
    if any(
        item["provider"] not in llm_providers.PROVIDERS
        for item in model_priority
    ):
        return jsonify({"ok": False, "error": "یکی از پرووایدرهای انتخابی معتبر نیست."}), 400

    provider_updates = {}
    for provider_id in llm_providers.PROVIDERS:
        submitted = submitted_providers.get(provider_id, {})
        if not isinstance(submitted, dict):
            return jsonify({
                "ok": False,
                "error": f"تنظیمات پرووایدر «{provider_id}» معتبر نیست.",
            }), 400
        first_selected_model = next(
            (
                item["model"] for item in model_priority
                if item["provider"] == provider_id
            ),
            current.get("providers", {}).get(provider_id, {}).get("model", ""),
        )
        provider_updates[provider_id] = {
            "api_key": str(submitted.get(
                "api_key",
                current.get("providers", {}).get(provider_id, {}).get("api_key", ""),
            )).strip(),
            "model": str(first_selected_model).strip(),
        }

    media_resolution = str(
        data.get(
            "gemini_media_resolution",
            current.get("gemini_media_resolution", "medium"),
        )
    ).strip().lower()
    if media_resolution not in {"low", "medium", "high"}:
        return jsonify({
            "ok": False,
            "error": "رزولوشن Gemini باید low، medium یا high باشد.",
        }), 400

    caravan_names = llm_providers.common.clean_caravan_names(
        data.get("caravan_names", current.get("caravan_names", []))
    )
    update = {
        "llm_provider": model_priority[0]["provider"],
        "provider_priority": [item["provider"] for item in model_priority],
        "model_priority": model_priority,
        "providers": provider_updates,
        "batch_size": batch_size,
        "parallel_workers": parallel_workers,
        "request_timeout_seconds": timeout_seconds,
        "max_image_size_mb": max_image_size_mb,
        "max_attempts_per_model": max_attempts,
        "max_retries": max_attempts,
        "gemini_media_resolution": media_resolution,
        "max_output_tokens_per_image": max_output_tokens_per_image,
        "active_extraction_fields": active_extraction_fields,
        "caravan_names": caravan_names,
        "excel_path": data.get("excel_path") or current["excel_path"],
    }
    if auth.current_user()["role"] == "admin" and "main_prompt" in data:
        prompt_is_automatic = data.get("main_prompt_is_automatic", False)
        if not isinstance(prompt_is_automatic, bool):
            return jsonify({
                "ok": False,
                "error": "وضعیت همگام‌سازی خودکار پرامپت معتبر نیست.",
            }), 400
        submitted_prompt = llm_providers.common.strip_runtime_prompt(
            data.get("main_prompt")
        )
        generated_default = llm_providers.common.default_system_prompt(
            active_extraction_fields
        ).strip()
        update["main_prompt"] = (
            ""
            if prompt_is_automatic
            or submitted_prompt.strip() == generated_default
            else submitted_prompt
        )
    updated = config.save_settings(update)
    logger.info("تنظیمات توسط کاربر بروزرسانی شد.")
    return jsonify({"ok": True, "settings": updated})


@app.route("/api/prompt_preview", methods=["POST"])
@auth.role_required("admin")
def api_prompt_preview():
    data = request.get_json(force=True) or {}
    if not isinstance(data, dict):
        return jsonify({
            "ok": False,
            "error": "ساختار درخواست پیش‌نمایش پرامپت معتبر نیست.",
        }), 400
    try:
        active_fields = ocr_fields.validate_active_fields(
            data.get("active_extraction_fields")
        )
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    prompt_is_automatic = data.get("main_prompt_is_automatic", False)
    if not isinstance(prompt_is_automatic, bool):
        return jsonify({
            "ok": False,
            "error": "وضعیت همگام‌سازی خودکار پرامپت معتبر نیست.",
        }), 400

    base_prompt = ""
    if not prompt_is_automatic:
        base_prompt = llm_providers.common.strip_runtime_prompt(
            data.get("main_prompt")
        )
    prompt = llm_providers.common.build_system_prompt(
        base_prompt,
        data.get("caravan_names", []),
        active_fields=active_fields,
        include_editor_markers=True,
    )
    return jsonify({"ok": True, "prompt": prompt})


@app.route("/browse_folder", methods=["POST"])
@auth.role_required("admin", "config")
def browse_folder():
    try:
        path = native_dialogs.choose_folder()
        return jsonify({"ok": True, "path": path})
    except Exception as e:
        logger.error(f"باز کردن پنجره انتخاب پوشه با خطا مواجه شد: {e}")
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/browse_excel", methods=["POST"])
@auth.role_required("admin", "config")
def browse_excel():
    try:
        path = native_dialogs.choose_excel_save_path()
        return jsonify({"ok": True, "path": path})
    except Exception as e:
        logger.error(f"باز کردن پنجره انتخاب فایل با خطا مواجه شد: {e}")
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/network_info")
@auth.role_required("admin", "config")
def get_network_info():
    return jsonify(network_info.get_network_info())


@app.route("/api/validate_models", methods=["POST"])
@auth.role_required("admin", "config")
def validate_models():
    settings = config.load_settings()
    timeout = min(45.0, float(settings.get("request_timeout_seconds", 120)))
    result = llm_providers.validate_configuration(settings, timeout_seconds=timeout)
    return jsonify(result), (200 if result["ok"] else 400)


# ---------------------------------------------------------------------------
# اجرای پردازش OCR
# ---------------------------------------------------------------------------

def run_job(job_id: str, folder_path: str, settings: dict, duplicate_decisions: dict):
    job = JOBS[job_id]
    job_lock = threading.Lock()
    executor = None
    future_to_batch = {}
    cancel_event = JOB_CANCEL_EVENTS.setdefault(job_id, threading.Event())
    fatal_credit = {"error": None}
    fatal_credit_lock = threading.Lock()

    def _credit_error():
        with fatal_credit_lock:
            return fatal_credit["error"]

    def _remember_credit_error(exc):
        with fatal_credit_lock:
            if fatal_credit["error"] is None:
                fatal_credit["error"] = exc
        cancel_event.set()

    def _future_finished(future):
        if future.cancelled():
            return
        exc = future.exception()
        if isinstance(exc, CreditExhausted):
            # callback در ترد executor اجرا می‌شود و منتظر حلقهٔ اصلی نمی‌ماند.
            _remember_credit_error(exc)

    def _raise_if_stopped(message):
        credit_error = _credit_error()
        if credit_error is not None:
            raise credit_error
        if job.get("cancel") or cancel_event.is_set():
            raise OperationCancelled(message)

    try:
        all_paths = list_images(folder_path)
        duplicate_decisions = duplicate_decisions or {}
        image_paths = [
            p for p in all_paths
            if duplicate_decisions.get(os.path.basename(p), "reprocess") != "skip"
        ]
        skipped_count = len(all_paths) - len(image_paths)
        if skipped_count:
            logger.info(f"{skipped_count} عکس تکراری طبق تصمیم کاربر رد شد.")

        job["total"] = len(image_paths)
        if not image_paths:
            job["finished"] = True
            job["error"] = "هیچ عکسی برای پردازش وجود ندارد (یا همه رد شدند)."
            return

        batch_size = max(1, int(settings.get("batch_size", 8)))
        parallel_workers = max(1, int(settings.get("parallel_workers", 3)))
        max_image_bytes = int(float(settings.get("max_image_size_mb", 1.5)) * 1024 * 1024)
        excel_path = settings.get("excel_path")
        active_fields = llm_providers.common.active_extraction_fields(
            settings.get("active_extraction_fields")
        )

        chain = llm_providers.get_priority_chain(settings)
        chain_label = " ← ".join(
            f"{entry['provider_id']}/{entry['model']}" for entry in chain
        )
        logger.info(
            f"شروع پردازش: {len(image_paths)} عکس، اندازه دسته {batch_size}، "
            f"{parallel_workers} دسته هم‌زمان، زنجیره مدل: {chain_label}، "
            f"{len(active_fields)} فیلد فعال، "
            f"سقف هر JPEG: {max_image_bytes / 1024 / 1024:.2f} MB"
        )
        job["log"].append(f"اعتبار کلیدها و مدل‌ها تأیید شد: {chain_label}")

        compressed_root = os.path.join(
            os.path.abspath(folder_path), "_ai_id_ocr_jpeg"
        )
        compressed_dir = os.path.join(
            compressed_root,
            f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{job_id[:8]}",
        )
        os.makedirs(compressed_dir, exist_ok=False)
        job["compressed_folder"] = compressed_dir
        job["log"].append(
            f"نسخه‌های فشرده‌شده روی دیسک ذخیره می‌شوند: {compressed_dir}"
        )

        executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=parallel_workers
        )
        JOB_EXECUTORS[job_id] = executor

        def submit_batch(batch):
            _raise_if_stopped("پردازش پیش از ارسال دسته متوقف شد.")
            immutable_batch = tuple(batch)
            future = executor.submit(
                llm_providers.run_ocr_batch_with_fallback,
                settings,
                immutable_batch,
                cancel_event=cancel_event,
            )
            future_to_batch[future] = immutable_batch
            future.add_done_callback(_future_finished)
            job["log"].append(
                f"↥ دستهٔ {len(immutable_batch)} عکسی بلافاصله وارد صف OCR شد."
            )

        def consume_future(future, batch):
            try:
                ocr_results = future.result()
            except concurrent.futures.CancelledError:
                return
            except CreditExhausted as exc:
                _remember_credit_error(exc)
                raise
            except OperationCancelled:
                _raise_if_stopped("پردازش دسته متوقف شد.")
                raise
            except llm_providers.AllProvidersFailed as exc:
                logger.error(str(exc))
                ocr_results = llm_providers.common.build_error_records(
                    batch,
                    notes=str(exc),
                    raw_response=exc.raw_response,
                    active_fields=active_fields,
                )
                job["log"].append(
                    "⛔ همهٔ مدل‌های اولویت‌بندی‌شده برای یک دسته ناموفق بودند."
                )
            except Exception as exc:
                logger.error(
                    f"پردازش یک دسته با خطای پیش‌بینی‌نشده مواجه شد: {exc}"
                )
                ocr_results = llm_providers.common.build_error_records(
                    batch,
                    notes=str(exc),
                    raw_response=getattr(exc, "raw_response", "") or str(exc),
                    active_fields=active_fields,
                )

            records = []
            for prepared in batch:
                meta = image_metadata.extract_metadata(prepared.source_path)
                fields = ocr_results.get(prepared.image_id)
                if not fields:
                    fields = llm_providers.common.build_error_records(
                        [prepared],
                        notes="برای شناسهٔ یکتای این تصویر نتیجه‌ای دریافت نشد.",
                        active_fields=active_fields,
                    )[prepared.image_id]
                records.append({
                    **meta,
                    **fields,
                    "source_path": prepared.source_path,
                })
                with job_lock:
                    job["processed"] += 1
                    if fields.get("ocr_status") != "موفق":
                        job["failed"] += 1
                    job["current_file"] = meta["filename"]

            excel_manager.append_records(excel_path, records)
            job["log"].append(
                f"{len(records)} عکس پردازش شد "
                f"(مجموع: {job['processed']} از {job['total']})"
            )

        def drain_completed(block=False, drain_all=False):
            while future_to_batch:
                _raise_if_stopped("پردازش هنگام انتظار پاسخ مدل متوقف شد.")
                if block:
                    done, _pending = concurrent.futures.wait(
                        tuple(future_to_batch),
                        timeout=0.5,
                        return_when=concurrent.futures.FIRST_COMPLETED,
                    )
                    if not done:
                        continue
                else:
                    done = {
                        future for future in future_to_batch if future.done()
                    }
                    if not done:
                        return
                for future in done:
                    batch = future_to_batch.pop(future)
                    consume_future(future, batch)
                if not drain_all:
                    return

        pending_batch = []
        preparation_errors = 0
        for sequence, source_path in enumerate(image_paths):
            _raise_if_stopped("پردازش هنگام آماده‌سازی عکس‌ها متوقف شد.")
            try:
                prepared = image_preprocessor.prepare_image(
                    source_path,
                    compressed_dir,
                    max_image_bytes,
                    sequence=sequence,
                )
                pending_batch.append(prepared)
                reduction = (
                    100 - (prepared.upload_size / prepared.original_size * 100)
                    if prepared.original_size else 0
                )
                job["log"].append(
                    f"JPEG روی دیسک آماده شد: {prepared.original_filename} — "
                    f"{prepared.upload_size / 1024:.0f} KB "
                    f"({prepared.width}×{prepared.height}، کاهش {max(0, reduction):.0f}٪)"
                )
                if len(pending_batch) >= batch_size:
                    submit_batch(pending_batch)
                    pending_batch = []
            except (CreditExhausted, OperationCancelled):
                raise
            except Exception as exc:
                logger.error(f"آماده‌سازی تصویر «{source_path}» ناموفق بود: {exc}")
                meta = image_metadata.extract_metadata(source_path)
                fields = llm_providers.common.build_error_records(
                    [os.path.basename(source_path)],
                    notes=str(exc),
                    ocr_status="خطا در آماده‌سازی تصویر",
                    active_fields=active_fields,
                )[os.path.basename(source_path)]
                excel_manager.append_records(excel_path, [{
                    **meta,
                    **fields,
                    "source_path": os.path.abspath(source_path),
                }])
                preparation_errors += 1
                with job_lock:
                    job["processed"] += 1
                    job["failed"] += 1
                    job["current_file"] = meta["filename"]

            # پاسخ‌های سریع همان هنگام ادامهٔ فشرده‌سازی در Excel ثبت می‌شوند.
            drain_completed(block=False)
            # صف محدود می‌ماند تا در صورت خطای اعتبار، تعداد درخواست‌های
            # ازقبل‌ارسال‌شده بیش از حد نشود.
            if len(future_to_batch) >= parallel_workers * 2:
                drain_completed(block=True)

        if preparation_errors:
            job["log"].append(
                f"{preparation_errors} تصویر به‌دلیل خطای تبدیل ثبت نشد."
            )
        if pending_batch:
            submit_batch(pending_batch)
        drain_completed(block=True, drain_all=True)
        executor.shutdown(wait=True)

        excel_manager.rebuild_summary_sheet(excel_path)
        job["finished"] = True
        if job["failed"]:
            job["warning"] = (
                f"{job['failed']} تصویر با خطا ثبت شد؛ جزئیات را در جدول و لاگ تبادل مدل ببینید."
            )
        logger.info(
            f"پردازش پایان یافت. مجموع: {job['processed']}/{job['total']}، "
            f"خطا: {job['failed']}"
        )
    except CreditExhausted as exc:
        cancel_event.set()
        if executor:
            executor.shutdown(wait=False, cancel_futures=True)
        message = (
            "اعتبار/موجودی API در حین پردازش تمام شد؛ همهٔ ارسال‌های جدید "
            f"فوراً متوقف شدند. جزئیات سرویس: {exc}"
        )
        logger.error(message)
        job["credit_exhausted"] = True
        job["error"] = message
        job["log"].append("⛔ " + message)
        job["finished"] = True
        excel_manager.rebuild_summary_sheet(settings.get("excel_path"))
    except OperationCancelled as exc:
        job["cancel"] = True
        job["log"].append(str(exc))
        job["finished"] = True
        if executor:
            executor.shutdown(wait=False, cancel_futures=True)
        excel_manager.rebuild_summary_sheet(settings.get("excel_path"))
    except Exception as exc:
        cancel_event.set()
        if executor:
            executor.shutdown(wait=False, cancel_futures=True)
        logger.error(f"اجرای پردازش با خطای غیرمنتظره متوقف شد: {exc}")
        job["error"] = str(exc)
        job["finished"] = True
    finally:
        JOB_EXECUTORS.pop(job_id, None)
        JOB_CANCEL_EVENTS.pop(job_id, None)
        with ACTIVE_JOB_LOCK:
            if ACTIVE_JOB["id"] == job_id:
                ACTIVE_JOB["id"] = None


@app.route("/check_folder", methods=["POST"])
@auth.role_required("admin", "config")
def check_folder():
    data = request.get_json(force=True)
    folder_path = data.get("folder_path", "").strip()

    if not folder_path or not os.path.isdir(folder_path):
        return jsonify({"ok": False, "error": "مسیر پوشه معتبر نیست."}), 400

    settings = config.load_settings()
    image_paths = list_images(folder_path)
    existing_records = excel_manager.get_existing_records(settings["excel_path"])

    duplicates = []
    for p in image_paths:
        name = os.path.basename(p)
        if name in existing_records:
            duplicates.append({"filename": name, "existing": existing_records[name]})

    return jsonify({"ok": True, "total": len(image_paths), "duplicates": duplicates})


@app.route("/start", methods=["POST"])
@auth.role_required("admin", "config")
def start_job():
    data = request.get_json(force=True)
    folder_path = data.get("folder_path", "").strip()
    duplicate_decisions = data.get("duplicate_decisions") or {}

    if not folder_path or not os.path.isdir(folder_path):
        return jsonify({"ok": False, "error": "مسیر پوشه معتبر نیست."}), 400
    folder_images = list_images(folder_path)
    if not folder_images:
        return jsonify({"ok": False, "error": "هیچ تصویر پشتیبانی‌شده‌ای در پوشه پیدا نشد."}), 400
    selected_images = [
        path
        for path in folder_images
        if duplicate_decisions.get(os.path.basename(path), "reprocess") != "skip"
    ]
    if not selected_images:
        return jsonify({
            "ok": False,
            "error": "همهٔ تصاویر برای رد شدن انتخاب شده‌اند؛ تصویری برای پردازش باقی نمانده است.",
        }), 400

    with ACTIVE_JOB_LOCK:
        if ACTIVE_JOB["id"] is not None:
            existing = JOBS.get(ACTIVE_JOB["id"])
            if existing and not existing.get("finished"):
                return jsonify({"ok": False, "error": "یک پردازش دیگر هم‌اکنون در حال اجراست."}), 400

    # این آزمون عمداً پیش از ایجاد job و پیش از ارسال هر تصویر واقعی انجام می‌شود.
    settings = config.load_settings()
    validation_timeout = min(
        45.0, float(settings.get("request_timeout_seconds", 120))
    )
    validation = llm_providers.validate_configuration(
        settings, timeout_seconds=validation_timeout
    )
    if not validation["ok"]:
        logger.warning(f"پیش‌پرواز مدل‌ها ناموفق بود: {validation.get('error')}")
        return jsonify({
            "ok": False,
            "error": validation.get("error") or "اعتبارسنجی کلید و مدل ناموفق بود.",
            "validation": validation,
        }), 400

    with ACTIVE_JOB_LOCK:
        if ACTIVE_JOB["id"] is not None:
            existing = JOBS.get(ACTIVE_JOB["id"])
            if existing and not existing.get("finished"):
                return jsonify({"ok": False, "error": "یک پردازش دیگر هم‌اکنون در حال اجراست."}), 400
        config.save_settings({"last_folder": folder_path})
        job_id = uuid.uuid4().hex
        JOBS[job_id] = {
            "total": 0,
            "processed": 0,
            "failed": 0,
            "current_file": "",
            "finished": False,
            "error": None,
            "warning": None,
            "cancel": False,
            "log": [],
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "excel_path": settings.get("excel_path"),
            "validation": validation,
        }
        JOB_CANCEL_EVENTS[job_id] = threading.Event()
        ACTIVE_JOB["id"] = job_id

    thread = threading.Thread(
        target=run_job,
        args=(job_id, folder_path, settings, duplicate_decisions),
        daemon=True,
    )
    thread.start()

    return jsonify({"ok": True, "job_id": job_id, "validation": validation})


@app.route("/current_job")
@auth.role_required("admin", "config")
def current_job():
    with ACTIVE_JOB_LOCK:
        job_id = ACTIVE_JOB["id"]
    if job_id and job_id in JOBS and not JOBS[job_id].get("finished"):
        return jsonify({"ok": True, "job_id": job_id})
    return jsonify({"ok": True, "job_id": None})


@app.route("/status/<job_id>")
@auth.role_required("admin", "config")
def job_status(job_id):
    job = JOBS.get(job_id)
    if not job:
        return jsonify({"ok": False, "error": "شناسه کار پیدا نشد."}), 404
    return jsonify({"ok": True, **job})


@app.route("/cancel/<job_id>", methods=["POST"])
@auth.role_required("admin", "config")
def cancel_job(job_id):
    job = JOBS.get(job_id)
    if not job:
        return jsonify({"ok": False, "error": "کار پیدا نشد."}), 404
    job["cancel"] = True

    cancel_event = JOB_CANCEL_EVENTS.get(job_id)
    if cancel_event:
        cancel_event.set()

    executor = JOB_EXECUTORS.get(job_id)
    if executor:
        try:
            executor.shutdown(wait=False, cancel_futures=True)
        except Exception as e:
            logger.warning(f"توقف اجباری اجراکننده با خطا مواجه شد: {e}")

    job["log"].append("درخواست توقف ثبت شد؛ در حال متوقف کردن (حداکثر تا چند ثانیه دیگر)...")
    logger.info(f"کاربر درخواست توقف کار {job_id} را ثبت کرد.")
    return jsonify({"ok": True})


@app.route("/system_log")
@auth.role_required("admin", "config")
def system_log():
    return jsonify({"ok": True, "lines": applog.get_recent_logs(400)})


@app.route("/clear_log", methods=["POST"])
@auth.role_required("admin", "config")
def clear_log():
    applog.clear_logs()
    return jsonify({"ok": True})


@app.route("/view/model-log")
@auth.role_required("admin", "config")
def view_model_log():
    return render_template(
        "model_log.html",
        user=auth.current_user(),
        csrf_token=auth.get_csrf_token(),
    )


@app.route("/api/model-log")
@auth.role_required("admin", "config")
def api_model_log():
    try:
        after_id = int(request.args.get("after", 0))
    except (TypeError, ValueError):
        after_id = 0
    return jsonify({
        "ok": True,
        "events": model_exchange_log.get_events(after_id=after_id, limit=300),
    })


@app.route("/api/model-log/clear", methods=["POST"])
@auth.role_required("admin", "config")
def clear_model_log():
    model_exchange_log.clear_events()
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# مشاهده زنده جداول (افراد / خلاصه گروه‌ها) با جستجو و فیلتر
# ---------------------------------------------------------------------------

@app.route("/view/people")
@auth.role_required("admin", "config", "monitor")
def view_people():
    user = auth.current_user()
    return render_template(
        "view_table.html",
        title="جدول افراد",
        api_url="/api/table/people",
        user=user,
        is_people=True,
        editable=user["role"] in ("admin", "config"),
        csrf_token=auth.get_csrf_token(),
    )


@app.route("/view/summary")
@auth.role_required("admin", "config", "monitor")
def view_summary():
    return render_template(
        "view_table.html",
        title="خلاصه حضور گروه‌ها",
        api_url="/api/table/summary",
        user=auth.current_user(),
        is_people=False,
        editable=False,
        csrf_token=auth.get_csrf_token(),
    )


@app.route("/api/table/people")
@auth.role_required("admin", "config", "monitor")
def api_table_people():
    settings = config.load_settings()
    return jsonify({"ok": True, **excel_manager.read_sheet_as_table(settings["excel_path"], excel_manager.SHEET_PEOPLE)})


@app.route("/api/table/summary")
@auth.role_required("admin", "config", "monitor")
def api_table_summary():
    settings = config.load_settings()
    excel_path = settings["excel_path"]
    excel_manager.rebuild_summary_sheet(excel_path)
    return jsonify({"ok": True, **excel_manager.read_sheet_as_table(excel_path, excel_manager.SHEET_SUMMARY)})


@app.route("/api/table/people/bulk-delete", methods=["POST"])
@auth.role_required("admin", "config")
def api_bulk_delete_people():
    data = request.get_json(force=True) or {}
    settings = config.load_settings()
    ok, message, deleted_count = excel_manager.delete_person_records(
        settings["excel_path"], data.get("record_ids")
    )
    if ok:
        logger.warning(
            f"{deleted_count} رکورد توسط کاربر "
            f"«{auth.current_user()['username']}» به‌صورت دائمی حذف شد."
        )
    return jsonify({
        "ok": ok,
        "error": None if ok else message,
        "message": message,
        "deleted_count": deleted_count,
    }), (200 if ok else 400)


@app.route("/api/table/people/<record_id>", methods=["PATCH", "DELETE"])
@auth.role_required("admin", "config")
def api_modify_person(record_id):
    settings = config.load_settings()
    if request.method == "DELETE":
        ok, message = excel_manager.delete_person_record(
            settings["excel_path"], record_id
        )
        if ok:
            logger.warning(
                f"رکورد «{record_id}» توسط کاربر «{auth.current_user()['username']}» "
                "به‌صورت دائمی حذف شد."
            )
        return jsonify({"ok": ok, "error": None if ok else message, "message": message}), (
            200 if ok else 400
        )

    data = request.get_json(force=True) or {}
    ok, message = excel_manager.update_person_record(
        settings["excel_path"], record_id, data.get("changes") or {}
    )
    if ok:
        logger.info(
            f"رکورد «{record_id}» توسط کاربر «{auth.current_user()['username']}» ویرایش شد."
        )
    return jsonify({"ok": ok, "error": None if ok else message, "message": message}), (
        200 if ok else 400
    )


@app.route("/api/table/people/<record_id>/open-image", methods=["POST"])
@auth.role_required("admin", "config", "monitor")
def api_person_image(record_id):
    settings = config.load_settings()
    path = excel_manager.get_person_image_path(
        settings["excel_path"],
        record_id,
        fallback_folder=settings.get("last_folder", ""),
    )
    if not path:
        return jsonify({
            "ok": False,
            "error": "فایل تصویر پیدا نشد؛ ممکن است جابه‌جا یا حذف شده باشد.",
        }), 404
    try:
        native_dialogs.open_with_default_app(path)
        return jsonify({
            "ok": True,
            "message": "تصویر با برنامهٔ پیش‌فرض ویندوز باز شد.",
        })
    except Exception as exc:
        logger.error(f"باز کردن تصویر رکورد «{record_id}» ناموفق بود: {exc}")
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", message="شما به این بخش دسترسی ندارید.", code=403), 403


def open_browser():
    webbrowser.open("http://127.0.0.1:5000")


if __name__ == "__main__":
    logger.info("=== برنامه در حال اجراست ===")
    threading.Timer(1.2, open_browser).start()
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
