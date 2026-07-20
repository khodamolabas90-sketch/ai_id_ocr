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

from flask import Flask, render_template, request, jsonify, redirect, url_for, session, abort

import config
import image_metadata
import excel_manager
import native_dialogs
import applog
import users
import auth
import network_info
import llm_providers
from llm_providers.common import OperationCancelled, RateLimitExceeded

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

VALID_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}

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
        ext = os.path.splitext(name)[1].lower()
        if ext in VALID_EXTENSIONS:
            files.append(os.path.join(folder_path, name))
    return files


def chunk_list(items, size):
    return [items[i:i + size] for i in range(0, len(items), size)]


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
    with ACTIVE_JOB_LOCK:
        active_job_id = ACTIVE_JOB["id"]
    return render_template(
        "index.html",
        settings=settings,
        providers=llm_providers.list_providers_for_ui(),
        user=user,
        active_job_id=active_job_id,
        csrf_token=auth.get_csrf_token(),
    )


@app.route("/save_settings", methods=["POST"])
@auth.role_required("admin", "config")
def save_settings():
    data = request.get_json(force=True)
    update = {
        "llm_provider": data.get("llm_provider", "gemini"),
        "providers": data.get("providers", {}),
        "batch_size": int(data.get("batch_size", 8)),
        "parallel_workers": int(data.get("parallel_workers", 3)),
        "request_timeout_seconds": float(data.get("request_timeout_seconds", 120)),
        "excel_path": data.get("excel_path") or config.load_settings()["excel_path"],
    }
    updated = config.save_settings(update)
    logger.info("تنظیمات توسط کاربر بروزرسانی شد.")
    return jsonify({"ok": True, "settings": updated})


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


# ---------------------------------------------------------------------------
# اجرای پردازش OCR
# ---------------------------------------------------------------------------

def run_job(job_id: str, folder_path: str, settings: dict, duplicate_decisions: dict):
    job = JOBS[job_id]
    job_lock = threading.Lock()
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
        provider_id = settings.get("llm_provider", "gemini")
        provider_conf = settings.get("providers", {}).get(provider_id, {})
        api_key = provider_conf.get("api_key", "")
        model = provider_conf.get("model", "")
        max_retries = int(settings.get("max_retries", 4))
        timeout_seconds = float(settings.get("request_timeout_seconds", 120))
        parallel_workers = max(1, int(settings.get("parallel_workers", 3)))
        excel_path = settings.get("excel_path")

        batches = chunk_list(image_paths, batch_size)
        logger.info(
            f"شروع پردازش: {len(image_paths)} عکس در {len(batches)} دسته "
            f"(اندازه دسته {batch_size})، {parallel_workers} دسته هم‌زمان، "
            f"پرووایدر «{provider_id}»، مدل «{model}»"
        )

        executor = concurrent.futures.ThreadPoolExecutor(max_workers=parallel_workers)
        JOB_EXECUTORS[job_id] = executor
        cancel_event = threading.Event()
        JOB_CANCEL_EVENTS[job_id] = cancel_event

        future_to_batch = {
            executor.submit(
                llm_providers.run_ocr_batch, provider_id, api_key, model, batch, max_retries,
                timeout_seconds, cancel_event
            ): batch
            for batch in batches
        }

        for future in concurrent.futures.as_completed(future_to_batch):
            if job.get("cancel"):
                break
            batch = future_to_batch[future]
            try:
                ocr_results = future.result()
            except concurrent.futures.CancelledError:
                continue
            except RateLimitExceeded as e:
                logger.error(f"محدودیت نرخ درخواست (Rate Limit) شناسایی شد؛ کل پردازش متوقف می‌شود: {e}")
                job["cancel"] = True
                job["rate_limited"] = True
                job["error"] = (
                    "به محدودیت نرخ درخواست (Rate Limit) یا سقف مصرف کلید API فعلی رسیده‌اید. "
                    "پردازش به‌طور کامل متوقف شد. لطفاً از یک کلید API دیگر استفاده کنید یا "
                    "بعد از مدتی دوباره تلاش کنید."
                )
                job["log"].append("⛔ محدودیت نرخ درخواست (Rate Limit) شناسایی شد؛ پردازش متوقف شد.")
                cancel_event.set()
                break
            except Exception as e:
                logger.error(f"پردازش یک دسته با خطای پیش‌بینی‌نشده مواجه شد: {e}")
                ocr_results = {}

            records = []
            for path in batch:
                meta = image_metadata.extract_metadata(path)
                fields = ocr_results.get(path, {})
                if not fields:
                    from llm_providers import common as llm_common
                    fields = {f: llm_common.ERROR_VALUE for f in llm_common.REQUIRED_FIELDS}
                    fields["notes"] = "نتیجه‌ای از مدل دریافت نشد"
                    fields["ocr_status"] = "خطا در ارتباط با مدل"
                    fields["raw_response"] = "نتیجه‌ای از مدل دریافت نشد"
                record = {**meta, **fields}
                records.append(record)
                with job_lock:
                    job["processed"] += 1
                    job["current_file"] = meta["filename"]

            excel_manager.append_records(excel_path, records)
            job["log"].append(
                f"{len(records)} عکس پردازش شد (مجموع تا این لحظه: {job['processed']} از {job['total']})"
            )

        if job.get("cancel"):
            executor.shutdown(wait=False, cancel_futures=True)
            if job.get("rate_limited"):
                logger.info("پردازش به‌دلیل محدودیت نرخ درخواست (Rate Limit) متوقف شد.")
            else:
                job["log"].append("پردازش طبق درخواست کاربر متوقف شد.")
                logger.info("پردازش توسط کاربر متوقف شد.")
        else:
            executor.shutdown(wait=True)

        excel_manager.rebuild_summary_sheet(excel_path)
        job["finished"] = True
        logger.info(f"پردازش پایان یافت. مجموع پردازش‌شده: {job['processed']}/{job['total']}")
    except Exception as e:
        logger.error(f"اجرای پردازش با خطای غیرمنتظره متوقف شد: {e}")
        job["error"] = str(e)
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

    with ACTIVE_JOB_LOCK:
        if ACTIVE_JOB["id"] is not None:
            existing = JOBS.get(ACTIVE_JOB["id"])
            if existing and not existing.get("finished"):
                return jsonify({"ok": False, "error": "یک پردازش دیگر هم‌اکنون در حال اجراست."}), 400

        settings = config.load_settings()
        provider_id = settings.get("llm_provider", "gemini")
        provider_conf = settings.get("providers", {}).get(provider_id, {})
        if not provider_conf.get("api_key"):
            return jsonify({
                "ok": False,
                "error": f"ابتدا کلید API مربوط به «{provider_id}» را در تنظیمات وارد و ذخیره کنید.",
            }), 400

        config.save_settings({"last_folder": folder_path})

        job_id = uuid.uuid4().hex
        JOBS[job_id] = {
            "total": 0,
            "processed": 0,
            "current_file": "",
            "finished": False,
            "error": None,
            "cancel": False,
            "rate_limited": False,
            "log": [],
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "excel_path": settings.get("excel_path"),
        }
        ACTIVE_JOB["id"] = job_id

    thread = threading.Thread(
        target=run_job,
        args=(job_id, folder_path, settings, duplicate_decisions),
        daemon=True,
    )
    thread.start()

    return jsonify({"ok": True, "job_id": job_id})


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


# ---------------------------------------------------------------------------
# مشاهده زنده جداول (افراد / خلاصه گروه‌ها) با جستجو و فیلتر
# ---------------------------------------------------------------------------

@app.route("/view/people")
@auth.role_required("admin", "config", "monitor")
def view_people():
    return render_template("view_table.html", title="جدول افراد", api_url="/api/table/people",
                           user=auth.current_user(), csrf_token=auth.get_csrf_token())


@app.route("/view/summary")
@auth.role_required("admin", "config", "monitor")
def view_summary():
    return render_template("view_table.html", title="خلاصه حضور گروه‌ها", api_url="/api/table/summary",
                           user=auth.current_user(), csrf_token=auth.get_csrf_token())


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


@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", message="شما به این بخش دسترسی ندارید.", code=403), 403


def open_browser():
    webbrowser.open("http://127.0.0.1:5000")


if __name__ == "__main__":
    logger.info("=== برنامه در حال اجراست ===")
    threading.Timer(1.2, open_browser).start()
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
