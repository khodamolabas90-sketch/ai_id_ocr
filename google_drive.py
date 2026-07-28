"""اتصال فقط‌خواندنی Google Drive برای دریافت تصاویر پوشه‌ها.

این ماژول عمداً از REST API و ``requests`` استفاده می‌کند تا قابلیت Drive
در Python 3.8 مسیر Legacy ویندوز نیز بدون وابستگی تازه قابل اجرا بماند.
OAuth از جریان Desktop App با loopback redirect، state و PKCE استفاده می‌کند.
توکن‌ها فقط در فایل محلی با دسترسی محدود ذخیره می‌شوند و هیچ‌گاه به مرورگر
رابط برنامه فرستاده نمی‌شوند.
"""

import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import requests

import config
import image_preprocessor
from storage_utils import atomic_write_json


AUTHORIZATION_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
FOLDER_MIME_TYPE = "application/vnd.google-apps.folder"
TOKEN_PATH = os.path.join(config.BASE_DIR, "google_drive_token.json")
MAX_CREDENTIAL_FILE_BYTES = 1024 * 1024
MAX_DOWNLOAD_BYTES = image_preprocessor.MAX_INPUT_FILE_BYTES
OAUTH_TIMEOUT_SECONDS = 5 * 60

_DRIVE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,200}$")
_AUTH_LOCK = threading.RLock()
_AUTH_FLOW = {
    "status": "idle",
    "message": "",
    "authorization_url": "",
    "started_at": 0.0,
    "flow_id": "",
}


class GoogleDriveError(RuntimeError):
    """خطای قابل نمایش به کاربر در اتصال یا خواندن Google Drive."""


class GoogleDriveNotConnected(GoogleDriveError):
    """اتصال معتبر Google Drive در این نصب وجود ندارد."""


@dataclass(frozen=True)
class DriveImage:
    file_id: str
    name: str
    mime_type: str
    size: int
    modified_time: str
    web_view_link: str


@dataclass(frozen=True)
class DriveFolderListing:
    folder_id: str
    folder_name: str
    images: tuple


def _safe_json(response):
    try:
        value = response.json()
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def _google_error(response, default: str) -> GoogleDriveError:
    payload = _safe_json(response)
    error = payload.get("error", {})
    if isinstance(error, dict):
        message = str(error.get("message") or "").strip()
    else:
        message = str(error or "").strip()
    if not message:
        message = default
    message = message.replace("\r", " ").replace("\n", " ")[:500]
    return GoogleDriveError(f"{message} (HTTP {response.status_code})")


def _load_token_unlocked() -> dict:
    if not os.path.isfile(TOKEN_PATH):
        return {}
    try:
        if os.path.getsize(TOKEN_PATH) > MAX_CREDENTIAL_FILE_BYTES:
            return {}
        with open(TOKEN_PATH, "r", encoding="utf-8") as source:
            token = json.load(source)
        return token if isinstance(token, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _save_token_unlocked(token: dict) -> None:
    atomic_write_json(TOKEN_PATH, token)


def _load_client_credentials(path: str) -> dict:
    absolute_path = os.path.abspath(str(path or "").strip())
    if not absolute_path or not os.path.isfile(absolute_path):
        raise GoogleDriveError("فایل JSON کلاینت OAuth پیدا نشد.")
    try:
        if os.path.getsize(absolute_path) > MAX_CREDENTIAL_FILE_BYTES:
            raise GoogleDriveError("حجم فایل JSON کلاینت OAuth غیرعادی است.")
        with open(absolute_path, "r", encoding="utf-8") as source:
            payload = json.load(source)
    except GoogleDriveError:
        raise
    except (OSError, ValueError, TypeError) as exc:
        raise GoogleDriveError(
            "فایل انتخاب‌شده JSON معتبر Google OAuth نیست."
        ) from exc

    installed = payload.get("installed") if isinstance(payload, dict) else None
    if not isinstance(installed, dict):
        raise GoogleDriveError(
            "نوع کلاینت OAuth باید «Desktop app» باشد."
        )
    client_id = str(installed.get("client_id") or "").strip()
    client_secret = str(installed.get("client_secret") or "").strip()
    if (
        not client_id.endswith(".apps.googleusercontent.com")
        or not client_secret
    ):
        raise GoogleDriveError(
            "client_id یا client_secret فایل Desktop OAuth معتبر نیست."
        )
    return {
        "client_id": client_id,
        "client_secret": client_secret,
    }


def _set_auth_flow(
    status: str,
    message: str,
    authorization_url: str = "",
    *,
    flow_id: str = "",
):
    with _AUTH_LOCK:
        _AUTH_FLOW.update({
            "status": status,
            "message": str(message or ""),
            "authorization_url": authorization_url,
            "started_at": (
                time.time() if status == "waiting" else 0.0
            ),
            "flow_id": flow_id,
        })


def _set_current_auth_flow(
    flow_id: str,
    status: str,
    message: str,
) -> bool:
    """فقط همان جریان فعال را تغییر می‌دهد تا callback قدیمی برنده نشود."""
    with _AUTH_LOCK:
        if (
            _AUTH_FLOW.get("status") != "waiting"
            or not secrets.compare_digest(
                str(_AUTH_FLOW.get("flow_id") or ""),
                str(flow_id or ""),
            )
        ):
            return False
        _AUTH_FLOW.update({
            "status": status,
            "message": str(message or ""),
            "authorization_url": "",
            "started_at": 0.0,
            "flow_id": "",
        })
        return True


def connection_status() -> dict:
    """وضعیت غیرحساس اتصال را برای رابط کاربری برمی‌گرداند."""
    with _AUTH_LOCK:
        token = _load_token_unlocked()
        status = str(_AUTH_FLOW.get("status") or "idle")
        message = str(_AUTH_FLOW.get("message") or "")
        auth_url = str(_AUTH_FLOW.get("authorization_url") or "")
        started_at = float(_AUTH_FLOW.get("started_at") or 0)
        if (
            status == "waiting"
            and started_at
            and time.time() - started_at > OAUTH_TIMEOUT_SECONDS + 10
        ):
            status = "error"
            message = "زمان اتصال Google Drive پایان یافت؛ دوباره تلاش کنید."
            auth_url = ""
            _AUTH_FLOW.update({
                "status": status,
                "message": message,
                "authorization_url": "",
                "started_at": 0.0,
                "flow_id": "",
            })
        connected = bool(
            token.get("refresh_token")
            and token.get("client_id")
            and token.get("client_secret")
        )
        if connected and status in {"idle", "connected"}:
            status = "connected"
            message = message or "Google Drive متصل است."
        elif not connected and status == "connected":
            status = "idle"
            message = ""
        return {
            "connected": connected,
            "authorization_status": status,
            "message": message,
            # این URL حاوی state/PKCE است اما توکن یا client_secret نیست.
            "authorization_url": auth_url if status == "waiting" else "",
        }


def _callback_handler_factory(expected_state: str, result: dict):
    class OAuthCallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlparse(self.path)
            params = parse_qs(parsed.query)
            if parsed.path != "/":
                self.send_error(404)
                return
            received_state = (params.get("state") or [""])[0]
            if not secrets.compare_digest(received_state, expected_state):
                self._respond(
                    400,
                    "درخواست اتصال معتبر نیست. این پنجره را ببندید و "
                    "اتصال را دوباره از داخل برنامه آغاز کنید.",
                )
                return
            result["code"] = (params.get("code") or [""])[0]
            result["error"] = (params.get("error") or [""])[0]
            self._respond(
                200,
                "مجوز Google Drive دریافت شد. می‌توانید این پنجره را "
                "ببندید و به برنامه برگردید.",
            )

        def _respond(self, status_code: int, message: str):
            body = (
                "<!doctype html><html lang=\"fa\" dir=\"rtl\"><head>"
                "<meta charset=\"utf-8\"><title>اتصال Google Drive</title>"
                "<style>body{font-family:Tahoma,Arial,sans-serif;"
                "max-width:680px;margin:70px auto;padding:30px;line-height:2;"
                "color:#172554;background:#f8fafc}main{background:#fff;"
                "border:1px solid #dbe3ef;border-radius:16px;padding:26px}"
                "</style></head><body><main><h1>AI ID OCR</h1><p>"
                + message
                + "</p></main></body></html>"
            ).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format, *_args):
            return

    return OAuthCallbackHandler


def _finish_authorization(
    server,
    result: dict,
    credentials: dict,
    verifier: str,
    redirect_uri: str,
    flow_id: str,
):
    deadline = time.monotonic() + OAUTH_TIMEOUT_SECONDS
    try:
        server.timeout = 1.0
        while time.monotonic() < deadline and not result:
            server.handle_request()
    finally:
        server.server_close()

    if not result:
        _set_current_auth_flow(
            flow_id,
            "error",
            "زمان اتصال Google Drive پایان یافت؛ دوباره تلاش کنید.",
        )
        return
    if result.get("error"):
        _set_current_auth_flow(
            flow_id,
            "error",
            "مجوز Google Drive صادر نشد: " + str(result["error"])[:200],
        )
        return
    code = str(result.get("code") or "")
    if not code:
        _set_current_auth_flow(
            flow_id, "error", "کد تأیید Google دریافت نشد."
        )
        return
    with _AUTH_LOCK:
        if (
            _AUTH_FLOW.get("status") != "waiting"
            or not secrets.compare_digest(
                str(_AUTH_FLOW.get("flow_id") or ""), flow_id
            )
        ):
            # کاربر اتصال را قطع یا جریان تازه‌ای را آغاز کرده است.
            return

    try:
        response = requests.post(
            TOKEN_URL,
            data={
                "client_id": credentials["client_id"],
                "client_secret": credentials["client_secret"],
                "code": code,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
            },
            timeout=30,
        )
        if response.status_code != 200:
            error = _google_error(
                response, "تبدیل کد مجوز Google به توکن ناموفق بود."
            )
            response.close()
            raise error
        payload = _safe_json(response)
        response.close()
        access_token = str(payload.get("access_token") or "")
        refresh_token = str(payload.get("refresh_token") or "")
        granted_scopes = set(str(payload.get("scope") or "").split())
        if not access_token or not refresh_token:
            raise GoogleDriveError(
                "Google توکن دسترسی پایدار برنگرداند؛ اتصال را دوباره "
                "تأیید کنید."
            )
        if granted_scopes and DRIVE_READONLY_SCOPE not in granted_scopes:
            raise GoogleDriveError(
                "مجوز فقط‌خواندنی Google Drive توسط کاربر تأیید نشد."
            )
        try:
            expires_in = max(60, int(payload.get("expires_in", 3600)))
        except (TypeError, ValueError):
            expires_in = 3600
        with _AUTH_LOCK:
            if (
                _AUTH_FLOW.get("status") != "waiting"
                or not secrets.compare_digest(
                    str(_AUTH_FLOW.get("flow_id") or ""), flow_id
                )
            ):
                return
            _save_token_unlocked({
                "client_id": credentials["client_id"],
                "client_secret": credentials["client_secret"],
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_at": time.time() + expires_in,
                "scope": DRIVE_READONLY_SCOPE,
                "token_type": "Bearer",
            })
        _set_current_auth_flow(
            flow_id, "connected", "Google Drive با موفقیت متصل شد."
        )
    except (GoogleDriveError, requests.RequestException) as exc:
        _set_current_auth_flow(
            flow_id,
            "error",
            "اتصال Google Drive کامل نشد: " + str(exc)[:500],
        )
        return


def begin_authorization(client_credentials_path: str) -> dict:
    """جریان OAuth مرورگر را آغاز می‌کند و URL مجوز را برمی‌گرداند."""
    credentials = _load_client_credentials(client_credentials_path)
    with _AUTH_LOCK:
        if (
            _AUTH_FLOW.get("status") == "waiting"
            and time.time() - float(_AUTH_FLOW.get("started_at") or 0)
            < OAUTH_TIMEOUT_SECONDS
        ):
            return connection_status()

        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode("ascii")).digest()
        ).rstrip(b"=").decode("ascii")
        result = {}
        handler = _callback_handler_factory(state, result)
        server = HTTPServer(("127.0.0.1", 0), handler)
        redirect_uri = f"http://127.0.0.1:{server.server_port}/"
        authorization_url = AUTHORIZATION_URL + "?" + urlencode({
            "client_id": credentials["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": DRIVE_READONLY_SCOPE,
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        })
        _set_auth_flow(
            "waiting",
            "در انتظار تأیید دسترسی در مرورگر Google...",
            authorization_url,
            flow_id=state,
        )
        worker = threading.Thread(
            target=_finish_authorization,
            args=(
                server,
                result,
                credentials,
                verifier,
                redirect_uri,
                state,
            ),
            daemon=True,
            name="google-drive-oauth",
        )
        worker.start()
        return connection_status()


def _refresh_access_token_unlocked(token: dict) -> dict:
    if not token.get("refresh_token"):
        raise GoogleDriveNotConnected(
            "Google Drive متصل نیست؛ ابتدا اتصال را در برنامه تأیید کنید."
        )
    try:
        response = requests.post(
            TOKEN_URL,
            data={
                "client_id": token.get("client_id", ""),
                "client_secret": token.get("client_secret", ""),
                "refresh_token": token["refresh_token"],
                "grant_type": "refresh_token",
            },
            timeout=30,
        )
    except requests.RequestException as exc:
        raise GoogleDriveError(
            f"تازه‌سازی اتصال Google Drive ناموفق بود: {exc}"
        ) from exc
    if response.status_code != 200:
        error = _google_error(
            response,
            "توکن Google Drive منقضی یا لغو شده است؛ دوباره متصل شوید.",
        )
        response.close()
        raise error
    payload = _safe_json(response)
    response.close()
    access_token = str(payload.get("access_token") or "")
    if not access_token:
        raise GoogleDriveError("Google access token معتبر برنگرداند.")
    try:
        expires_in = max(60, int(payload.get("expires_in", 3600)))
    except (TypeError, ValueError):
        expires_in = 3600
    updated = dict(token)
    updated.update({
        "access_token": access_token,
        "expires_at": time.time() + expires_in,
        "token_type": "Bearer",
    })
    _save_token_unlocked(updated)
    return updated


def access_token(*, force_refresh: bool = False) -> str:
    with _AUTH_LOCK:
        token = _load_token_unlocked()
        if not token:
            raise GoogleDriveNotConnected(
                "Google Drive متصل نیست؛ ابتدا اتصال را در برنامه تأیید کنید."
            )
        try:
            expires_at = float(token.get("expires_at", 0))
        except (TypeError, ValueError):
            expires_at = 0
        current = str(token.get("access_token") or "")
        if current and not force_refresh and expires_at > time.time() + 60:
            return current
        return _refresh_access_token_unlocked(token)["access_token"]


def _authorized_get(path: str, *, params=None, stream=False, timeout=45):
    url = DRIVE_API_BASE + path
    token = access_token()
    try:
        response = requests.get(
            url,
            params=params or {},
            headers={"Authorization": f"Bearer {token}"},
            stream=stream,
            timeout=timeout,
        )
        if response.status_code == 401:
            response.close()
            token = access_token(force_refresh=True)
            response = requests.get(
                url,
                params=params or {},
                headers={"Authorization": f"Bearer {token}"},
                stream=stream,
                timeout=timeout,
            )
        return response
    except requests.RequestException as exc:
        raise GoogleDriveError(
            f"ارتباط با Google Drive برقرار نشد: {exc}"
        ) from exc


def extract_folder_id(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        raise GoogleDriveError("لینک یا شناسهٔ پوشه Google Drive خالی است.")
    if raw == "root":
        return raw
    candidate = raw
    if "://" in raw:
        parsed = urlparse(raw)
        if parsed.scheme != "https" or parsed.netloc.lower() != "drive.google.com":
            raise GoogleDriveError(
                "فقط لینک پوشه از دامنه drive.google.com پذیرفته می‌شود."
            )
        match = re.search(r"/folders/([A-Za-z0-9_-]+)", parsed.path)
        if match:
            candidate = match.group(1)
        else:
            candidate = (parse_qs(parsed.query).get("id") or [""])[0]
    if not _DRIVE_ID_RE.fullmatch(candidate):
        raise GoogleDriveError("شناسهٔ پوشه Google Drive معتبر نیست.")
    return candidate


def _validated_file_id(value: str) -> str:
    file_id = str(value or "")
    if not _DRIVE_ID_RE.fullmatch(file_id):
        raise GoogleDriveError("شناسهٔ فایل Google Drive معتبر نیست.")
    return file_id


def list_images(folder_reference: str) -> DriveFolderListing:
    """تصاویر مستقیم داخل پوشه را فهرست می‌کند؛ زیرپوشه‌ها پیمایش نمی‌شوند."""
    folder_id = extract_folder_id(folder_reference)
    response = _authorized_get(
        f"/files/{folder_id}",
        params={
            "fields": "id,name,mimeType",
            "supportsAllDrives": "true",
        },
    )
    if response.status_code != 200:
        error = _google_error(
            response, "پوشه Google Drive پیدا نشد یا دسترسی خواندن ندارد."
        )
        response.close()
        raise error
    folder = _safe_json(response)
    response.close()
    if folder.get("mimeType") != FOLDER_MIME_TYPE:
        raise GoogleDriveError("شناسه واردشده متعلق به پوشه نیست.")

    files = []
    page_token = ""
    while True:
        params = {
            "q": f"'{folder_id}' in parents and trashed = false",
            "fields": (
                "nextPageToken,files("
                "id,name,mimeType,size,modifiedTime,webViewLink)"
            ),
            "orderBy": "name_natural",
            "pageSize": 1000,
            "spaces": "drive",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        if page_token:
            params["pageToken"] = page_token
        response = _authorized_get("/files", params=params)
        if response.status_code != 200:
            error = _google_error(
                response, "خواندن فایل‌های پوشه Google Drive ناموفق بود."
            )
            response.close()
            raise error
        payload = _safe_json(response)
        response.close()
        for item in payload.get("files", []):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            mime_type = str(item.get("mimeType") or "").strip().lower()
            if (
                not name
                or mime_type == FOLDER_MIME_TYPE
                or not image_preprocessor.is_supported_image_path(name)
            ):
                continue
            file_id = str(item.get("id") or "")
            if not _DRIVE_ID_RE.fullmatch(file_id):
                continue
            try:
                size = max(0, int(item.get("size", 0) or 0))
            except (TypeError, ValueError):
                size = 0
            files.append(DriveImage(
                file_id=file_id,
                name=name,
                mime_type=mime_type,
                size=size,
                modified_time=str(item.get("modifiedTime") or ""),
                web_view_link=str(item.get("webViewLink") or ""),
            ))
        page_token = str(payload.get("nextPageToken") or "")
        if not page_token:
            break
    return DriveFolderListing(
        folder_id=folder_id,
        folder_name=str(folder.get("name") or "Google Drive"),
        images=tuple(files),
    )


def _safe_cache_name(image: DriveImage, sequence: int) -> str:
    stem, extension = os.path.splitext(image.name)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", stem)
    stem = stem.strip(" .") or "image"
    extension = re.sub(r"[^A-Za-z0-9.]+", "", extension.lower())
    if not extension or len(extension) > 12:
        extension = ".img"
    return (
        f"{sequence:05d}_{stem[:80]}_{image.file_id[:10]}{extension}"
    )


def download_image(
    image: DriveImage,
    output_directory: str,
    *,
    sequence: int,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
) -> str:
    """یک تصویر Drive را با سقف حجمی در پوشهٔ امن job ذخیره می‌کند."""
    file_id = _validated_file_id(image.file_id)
    if image.size and image.size > max_bytes:
        raise GoogleDriveError(
            f"حجم «{image.name}» از سقف ایمن "
            f"{max_bytes // 1024 // 1024} مگابایت بیشتر است."
        )
    output_directory = os.path.abspath(output_directory)
    os.makedirs(output_directory, exist_ok=True)
    output_path = os.path.join(
        output_directory, _safe_cache_name(image, sequence)
    )
    response = _authorized_get(
        f"/files/{file_id}",
        params={"alt": "media", "supportsAllDrives": "true"},
        stream=True,
        timeout=120,
    )
    if response.status_code != 200:
        error = _google_error(
            response, f"دانلود تصویر «{image.name}» ناموفق بود."
        )
        response.close()
        raise error
    try:
        content_length = int(response.headers.get("Content-Length", 0) or 0)
    except (TypeError, ValueError):
        content_length = 0
    if content_length > max_bytes:
        response.close()
        raise GoogleDriveError(
            f"حجم «{image.name}» از سقف ایمن دانلود بیشتر است."
        )

    descriptor, temporary_path = tempfile.mkstemp(
        prefix=os.path.basename(output_path) + ".",
        suffix=".part",
        dir=output_directory,
    )
    downloaded = 0
    try:
        with os.fdopen(descriptor, "wb") as output:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                downloaded += len(chunk)
                if downloaded > max_bytes:
                    raise GoogleDriveError(
                        f"دانلود «{image.name}» از سقف ایمن عبور کرد."
                    )
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        if downloaded <= 0:
            raise GoogleDriveError(
                f"Google Drive برای «{image.name}» فایل خالی برگرداند."
            )
        try:
            os.chmod(temporary_path, 0o600)
        except OSError:
            pass
        os.replace(temporary_path, output_path)
        if image.modified_time:
            try:
                modified = datetime.fromisoformat(
                    image.modified_time.replace("Z", "+00:00")
                )
                os.utime(output_path, (modified.timestamp(), modified.timestamp()))
            except (ValueError, OSError, OverflowError):
                pass
        return output_path
    finally:
        response.close()
        if os.path.exists(temporary_path):
            try:
                os.remove(temporary_path)
            except OSError:
                pass


def disconnect() -> dict:
    """توکن را در Google لغو و نسخهٔ محلی را حذف می‌کند."""
    with _AUTH_LOCK:
        token = _load_token_unlocked()
    revoke_token = str(
        token.get("refresh_token") or token.get("access_token") or ""
    )
    warning = ""
    if revoke_token:
        try:
            response = requests.post(
                REVOKE_URL,
                data={"token": revoke_token},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=20,
            )
            if response.status_code not in {200, 400}:
                warning = (
                    "لغو سمت Google تأیید نشد، اما توکن محلی حذف شد."
                )
            response.close()
        except requests.RequestException:
            warning = "اتصال شبکه نبود؛ توکن محلی حذف شد."
    try:
        if os.path.isfile(TOKEN_PATH):
            os.remove(TOKEN_PATH)
    except OSError as exc:
        raise GoogleDriveError(f"حذف توکن محلی ممکن نشد: {exc}") from exc
    _set_auth_flow("idle", "")
    return {"connected": False, "warning": warning}
