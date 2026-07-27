"""مدیریت thread-safe فایل اکسل به‌عنوان پایگاه‌دادهٔ محلی."""
import os
import tempfile
import threading
import uuid
from collections import defaultdict
from datetime import date, datetime

from openpyxl import Workbook, load_workbook
from openpyxl.styles import PatternFill
from openpyxl.utils import get_column_letter

import applog
import date_utils
import ocr_fields

logger = applog.get_logger()

SHEET_PEOPLE = "افراد"
SHEET_SUMMARY = "خلاصه حضور گروه‌ها"

HEADER_FIRST_NAME = "نام"
HEADER_LAST_NAME = "نام خانوادگی"
HEADER_NATIONAL_ID = "کد ملی"
HEADER_BIRTH = "تاریخ تولد"
HEADER_GENDER = "جنسیت"
HEADER_GROUP = "نام گروه"
HEADER_MOBILE = "شماره موبایل"
HEADER_ENTRY = "تاریخ ورود"
HEADER_ENTRY_TIME = "ساعت ورود"
HEADER_EXIT = "تاریخ خروج"
HEADER_EXIT_TIME = "ساعت خروج"
HEADER_STATUS = "وضعیت OCR"
HEADER_MODEL = "مدل استفاده‌شده"
HEADER_CONFIDENCE = "درصد اطمینان"
HEADER_INPUT_TOKENS = "توکن ورودی"
HEADER_OUTPUT_TOKENS = "توکن خروجی"
HEADER_CACHE_TOKENS = "توکن کش‌خوانی"
HEADER_CACHE_WRITE_TOKENS = "توکن کش‌نویسی"
HEADER_THINKING_TOKENS = "توکن تفکر"
HEADER_TOTAL_TOKENS = "مجموع توکن مصرفی"
HEADER_ESTIMATED_COST = "هزینه برآوردی (دلار)"
HEADER_USAGE_ATTEMPTS = "تعداد پاسخ‌های محاسبه‌شده"
HEADER_NOTES = "توضیحات"
HEADER_RAW_RESPONSE = "پاسخ کامل مدل"
HEADER_FILENAME = "نام فایل عکس"
HEADER_CREATED_AT = "تاریخ و ساعت ایجاد عکس"
HEADER_PROCESSED_AT = "زمان پردازش"
HEADER_RECORD_ID = "شناسه داخلی رکورد"
HEADER_SOURCE_PATH = "مسیر فایل عکس"
HEADER_ORIGINAL_FILENAME = "نام فایل اصلی"
HEADER_ORIGINAL_SOURCE_PATH = "مسیر فایل اصلی"

PEOPLE_HEADERS = [
    HEADER_FIRST_NAME,
    HEADER_LAST_NAME,
    HEADER_NATIONAL_ID,
    HEADER_BIRTH,
    HEADER_GENDER,
    HEADER_GROUP,
    HEADER_MOBILE,
    HEADER_ENTRY,
    HEADER_ENTRY_TIME,
    HEADER_EXIT,
    HEADER_EXIT_TIME,
    HEADER_STATUS,
    HEADER_MODEL,
    HEADER_CONFIDENCE,
    HEADER_INPUT_TOKENS,
    HEADER_OUTPUT_TOKENS,
    HEADER_CACHE_TOKENS,
    HEADER_CACHE_WRITE_TOKENS,
    HEADER_THINKING_TOKENS,
    HEADER_TOTAL_TOKENS,
    HEADER_ESTIMATED_COST,
    HEADER_USAGE_ATTEMPTS,
    HEADER_NOTES,
    HEADER_RAW_RESPONSE,
    HEADER_FILENAME,
    HEADER_CREATED_AT,
    HEADER_PROCESSED_AT,
]
INTERNAL_HEADERS = [
    HEADER_RECORD_ID,
    HEADER_SOURCE_PATH,
    HEADER_ORIGINAL_FILENAME,
    HEADER_ORIGINAL_SOURCE_PATH,
]
HEADERS = PEOPLE_HEADERS + INTERNAL_HEADERS
SUMMARY_HEADERS = ["تاریخ (شمسی)", HEADER_GROUP, HEADER_GENDER, "تعداد افراد حاضر"]

ERROR_VALUE = "خطا"
ERROR_FILL = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
NO_FILL = PatternFill(fill_type=None)

GENDER_MALE = "مرد"
GENDER_FEMALE = "زن"
GENDER_UNKNOWN = "نامشخص"
GENDER_TOTAL = "جمع کل"

_lock = threading.RLock()


def _save_workbook_atomic(workbook, excel_path: str):
    """فایل کامل را کنار مقصد می‌سازد و فقط پس از موفقیت جایگزین می‌کند."""
    parent = os.path.dirname(os.path.abspath(excel_path))
    os.makedirs(parent, exist_ok=True)
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=os.path.basename(excel_path) + ".",
        suffix=".xlsx",
        dir=parent,
    )
    os.close(descriptor)
    try:
        workbook.save(temporary_path)
        os.replace(temporary_path, excel_path)
    finally:
        if os.path.exists(temporary_path):
            try:
                os.remove(temporary_path)
            except OSError:
                pass


def _cell_to_display(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    return value


def _header_map(worksheet) -> dict:
    return {
        str(cell.value): cell.column
        for cell in worksheet[1]
        if cell.value is not None and str(cell.value).strip()
    }


def _write_cell(cell, value):
    """مقادیر متنی را صریحاً string می‌کند تا ورودی مدل فرمول Excel نشود."""
    if value is None:
        value = ""
    cell.value = value
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        cell.data_type = "s"
    cell.fill = ERROR_FILL if value == ERROR_VALUE else NO_FILL


def _ensure_people_schema(workbook):
    if SHEET_PEOPLE not in workbook.sheetnames:
        worksheet = workbook.create_sheet(SHEET_PEOPLE, 0)
        worksheet.append(HEADERS)
    else:
        worksheet = workbook[SHEET_PEOPLE]
        if worksheet.max_row == 0 or not any(cell.value for cell in worksheet[1]):
            worksheet.append(HEADERS)

    mapping = _header_map(worksheet)
    for header in HEADERS:
        if header not in mapping:
            column = worksheet.max_column + 1
            worksheet.cell(row=1, column=column, value=header)
            mapping[header] = column

    record_id_col = mapping[HEADER_RECORD_ID]
    for row_idx in range(2, worksheet.max_row + 1):
        if not worksheet.cell(row=row_idx, column=record_id_col).value:
            worksheet.cell(row=row_idx, column=record_id_col, value=uuid.uuid4().hex)

    for header in INTERNAL_HEADERS:
        worksheet.column_dimensions[get_column_letter(mapping[header])].hidden = True
    return worksheet, mapping


def _ensure_workbook_unlocked(excel_path: str):
    parent = os.path.dirname(os.path.abspath(excel_path))
    if parent:
        os.makedirs(parent, exist_ok=True)

    if os.path.exists(excel_path):
        # لینک‌های خارجی برای این پایگاه داده کاربرد ندارند و برای جلوگیری
        # از حفظ ارجاع ناخواسته به منابع بیرونی حذف می‌شوند.
        workbook = load_workbook(excel_path, keep_links=False)
    else:
        workbook = Workbook()
        workbook.active.title = SHEET_PEOPLE
        workbook[SHEET_PEOPLE].append(HEADERS)
        workbook.create_sheet(SHEET_SUMMARY)
        workbook[SHEET_SUMMARY].append(SUMMARY_HEADERS)

    worksheet, mapping = _ensure_people_schema(workbook)
    if SHEET_SUMMARY not in workbook.sheetnames:
        workbook.create_sheet(SHEET_SUMMARY).append(SUMMARY_HEADERS)
    return workbook, worksheet, mapping


def ensure_workbook_schema(excel_path: str):
    with _lock:
        workbook, _worksheet, _mapping = _ensure_workbook_unlocked(excel_path)
        _save_workbook_atomic(workbook, excel_path)
        workbook.close()


def _value(row, mapping, header, default=""):
    column = mapping.get(header)
    if not column or len(row) < column:
        return default
    value = row[column - 1]
    return default if value is None else value


def get_existing_records(excel_path: str) -> dict:
    if not os.path.exists(excel_path):
        return {}
    with _lock:
        try:
            workbook, worksheet, mapping = _ensure_workbook_unlocked(excel_path)
            records = {}
            for row in worksheet.iter_rows(min_row=2, values_only=True):
                filename = (
                    _value(row, mapping, HEADER_ORIGINAL_FILENAME)
                    or _value(row, mapping, HEADER_FILENAME)
                )
                if not filename:
                    continue
                records[str(filename)] = {
                    "first_name": _value(row, mapping, HEADER_FIRST_NAME),
                    "last_name": _value(row, mapping, HEADER_LAST_NAME),
                    "national_id": _value(row, mapping, HEADER_NATIONAL_ID),
                    "birth_date": _value(row, mapping, HEADER_BIRTH),
                    "gender": _value(row, mapping, HEADER_GENDER),
                    "group_name": _value(row, mapping, HEADER_GROUP),
                    "mobile_number": _value(row, mapping, HEADER_MOBILE),
                    "entry_date": _value(row, mapping, HEADER_ENTRY),
                    "entry_time": _value(row, mapping, HEADER_ENTRY_TIME),
                    "exit_date": _value(row, mapping, HEADER_EXIT),
                    "exit_time": _value(row, mapping, HEADER_EXIT_TIME),
                    "ocr_status": _value(row, mapping, HEADER_STATUS),
                    "model_used": _value(row, mapping, HEADER_MODEL),
                    "confidence_percent": _value(row, mapping, HEADER_CONFIDENCE),
                }
            _save_workbook_atomic(workbook, excel_path)
            workbook.close()
            return records
        except Exception as exc:
            logger.error(f"خواندن ردیف‌های موجود از اکسل با خطا مواجه شد: {exc}")
            return {}


def append_records(excel_path: str, records: list):
    with _lock:
        workbook, worksheet, mapping = _ensure_workbook_unlocked(excel_path)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for record in records:
            row_idx = worksheet.max_row + 1
            values = {
                HEADER_FIRST_NAME: record.get("first_name", ERROR_VALUE),
                HEADER_LAST_NAME: record.get("last_name", ERROR_VALUE),
                HEADER_NATIONAL_ID: record.get("national_id", ERROR_VALUE),
                HEADER_BIRTH: record.get("birth_date", ERROR_VALUE),
                HEADER_GENDER: record.get("gender", ERROR_VALUE),
                HEADER_GROUP: record.get("group_name", ERROR_VALUE),
                HEADER_MOBILE: record.get("mobile_number", ERROR_VALUE),
                HEADER_ENTRY: record.get("entry_date", ERROR_VALUE),
                HEADER_ENTRY_TIME: record.get("entry_time", ERROR_VALUE),
                HEADER_EXIT: record.get("exit_date", ERROR_VALUE),
                HEADER_EXIT_TIME: record.get("exit_time", ERROR_VALUE),
                HEADER_STATUS: record.get("ocr_status", ""),
                HEADER_MODEL: record.get("model_used", ""),
                HEADER_CONFIDENCE: record.get("confidence_percent", 0),
                HEADER_INPUT_TOKENS: record.get("input_tokens", 0),
                HEADER_OUTPUT_TOKENS: record.get("output_tokens", 0),
                HEADER_CACHE_TOKENS: record.get("cache_tokens", 0),
                HEADER_CACHE_WRITE_TOKENS: record.get(
                    "cache_write_tokens", 0
                ),
                HEADER_THINKING_TOKENS: record.get("thinking_tokens", 0),
                HEADER_TOTAL_TOKENS: record.get("total_tokens", 0),
                HEADER_ESTIMATED_COST: record.get(
                    "estimated_cost_usd", ""
                ),
                HEADER_USAGE_ATTEMPTS: record.get("usage_attempts", 0),
                HEADER_NOTES: record.get("notes", ""),
                HEADER_RAW_RESPONSE: record.get("raw_response", ""),
                HEADER_FILENAME: record.get("filename", ""),
                HEADER_CREATED_AT: record.get("created_at", ""),
                HEADER_PROCESSED_AT: now_str,
                HEADER_RECORD_ID: record.get("record_id") or uuid.uuid4().hex,
                HEADER_SOURCE_PATH: os.path.abspath(record.get("source_path", ""))
                if record.get("source_path") else "",
                HEADER_ORIGINAL_FILENAME: record.get(
                    "original_filename", record.get("filename", "")
                ),
                HEADER_ORIGINAL_SOURCE_PATH: os.path.abspath(
                    record.get("original_source_path", "")
                ) if record.get("original_source_path") else "",
            }
            for header, value in values.items():
                _write_cell(worksheet.cell(row=row_idx, column=mapping[header]), value)

        _save_workbook_atomic(workbook, excel_path)
        workbook.close()
        logger.debug(f"{len(records)} ردیف به اکسل اضافه شد ({excel_path})")


def _find_record_row(worksheet, mapping, record_id: str):
    id_column = mapping[HEADER_RECORD_ID]
    for row_idx in range(2, worksheet.max_row + 1):
        if str(worksheet.cell(row=row_idx, column=id_column).value or "") == record_id:
            return row_idx
    return None


def update_person_record(excel_path: str, record_id: str, changes: dict):
    if not isinstance(changes, dict) or not changes:
        return False, "هیچ تغییری ارسال نشده است."
    invalid = [header for header in changes if header not in PEOPLE_HEADERS]
    if invalid:
        return False, f"ستون غیرقابل‌ویرایش است: {invalid[0]}"

    cleaned = dict(changes)
    if HEADER_CONFIDENCE in cleaned:
        confidence_text = str(cleaned[HEADER_CONFIDENCE]).strip()
        if confidence_text == ocr_fields.DISABLED_VALUE:
            cleaned[HEADER_CONFIDENCE] = ocr_fields.DISABLED_VALUE
        else:
            try:
                confidence = int(float(confidence_text))
            except (TypeError, ValueError):
                return False, "درصد اطمینان باید عددی بین ۰ تا ۱۰۰ باشد."
            if not 0 <= confidence <= 100:
                return False, "درصد اطمینان باید بین ۰ تا ۱۰۰ باشد."
            cleaned[HEADER_CONFIDENCE] = confidence

    with _lock:
        try:
            workbook, worksheet, mapping = _ensure_workbook_unlocked(excel_path)
            row_idx = _find_record_row(worksheet, mapping, record_id)
            if row_idx is None:
                workbook.close()
                return False, "رکورد پیدا نشد؛ جدول را بروزرسانی کنید."
            for header, value in cleaned.items():
                _write_cell(worksheet.cell(row=row_idx, column=mapping[header]), value)
            _save_workbook_atomic(workbook, excel_path)
            workbook.close()
            rebuild_summary_sheet(excel_path)
            return True, "ردیف بروزرسانی شد."
        except Exception as exc:
            logger.error(f"ویرایش ردیف اکسل با خطا مواجه شد: {exc}")
            return False, str(exc)


def delete_person_record(excel_path: str, record_id: str):
    ok, message, _deleted_count = delete_person_records(
        excel_path, [record_id]
    )
    return ok, message


def delete_person_records(excel_path: str, record_ids: list):
    """چند ردیف را در یک تراکنش فایل و با یک save دائمی حذف می‌کند."""
    if not isinstance(record_ids, list):
        return False, "فهرست شناسه‌های ردیف معتبر نیست.", 0
    cleaned_ids = []
    seen = set()
    for value in record_ids:
        record_id = str(value or "").strip()
        if record_id and record_id not in seen:
            seen.add(record_id)
            cleaned_ids.append(record_id)
    if not cleaned_ids:
        return False, "هیچ ردیفی برای حذف انتخاب نشده است.", 0
    if len(cleaned_ids) > 1000:
        return False, "در هر عملیات حداکثر ۱۰۰۰ ردیف قابل حذف است.", 0

    with _lock:
        try:
            workbook, worksheet, mapping = _ensure_workbook_unlocked(excel_path)
            id_column = mapping[HEADER_RECORD_ID]
            requested = set(cleaned_ids)
            rows_by_id = {}
            for row_idx in range(2, worksheet.max_row + 1):
                current_id = str(
                    worksheet.cell(row=row_idx, column=id_column).value or ""
                )
                if current_id in requested:
                    rows_by_id[current_id] = row_idx

            missing = [record_id for record_id in cleaned_ids if record_id not in rows_by_id]
            if missing:
                workbook.close()
                return (
                    False,
                    "حداقل یک رکورد پیدا نشد؛ جدول را بروزرسانی کنید و دوباره تلاش کنید.",
                    0,
                )

            for row_idx in sorted(rows_by_id.values(), reverse=True):
                worksheet.delete_rows(row_idx, 1)
            _save_workbook_atomic(workbook, excel_path)
            workbook.close()
            rebuild_summary_sheet(excel_path)
            count = len(rows_by_id)
            return True, f"{count} ردیف به‌صورت دائمی حذف شد.", count
        except Exception as exc:
            logger.error(f"حذف دسته‌جمعی ردیف‌های اکسل با خطا مواجه شد: {exc}")
            return False, str(exc), 0


def get_person_image_path(excel_path: str, record_id: str, fallback_folder: str = ""):
    if not os.path.exists(excel_path):
        return None
    with _lock:
        try:
            workbook, worksheet, mapping = _ensure_workbook_unlocked(excel_path)
            row_idx = _find_record_row(worksheet, mapping, record_id)
            if row_idx is None:
                workbook.close()
                return None
            source_path = worksheet.cell(
                row=row_idx, column=mapping[HEADER_SOURCE_PATH]
            ).value
            filename = worksheet.cell(
                row=row_idx, column=mapping[HEADER_FILENAME]
            ).value
            _save_workbook_atomic(workbook, excel_path)
            workbook.close()
            if source_path and os.path.isfile(str(source_path)):
                return os.path.abspath(str(source_path))
            if fallback_folder and filename:
                candidate = os.path.abspath(
                    os.path.join(fallback_folder, os.path.basename(str(filename)))
                )
                if os.path.isfile(candidate):
                    return candidate
            return None
        except Exception as exc:
            logger.error(f"یافتن مسیر تصویر با خطا مواجه شد: {exc}")
            return None


def _normalize_gender_for_summary(value) -> str:
    if not value:
        return GENDER_UNKNOWN
    value = str(value).strip()
    return value if value in (GENDER_MALE, GENDER_FEMALE) else GENDER_UNKNOWN


def rebuild_summary_sheet(excel_path: str):
    with _lock:
        if not os.path.exists(excel_path):
            return
        try:
            workbook, worksheet, mapping = _ensure_workbook_unlocked(excel_path)
            counts = defaultdict(int)
            skipped = 0
            considered = 0

            for row in worksheet.iter_rows(min_row=2, values_only=True):
                if not row:
                    continue
                status = str(_value(row, mapping, HEADER_STATUS) or "").strip()
                if status in (
                    "خطا در ارتباط با مدل",
                    "لغو شده توسط کاربر",
                    "بدون پاسخ از مدل",
                    "خطا در آماده‌سازی تصویر",
                ):
                    skipped += 1
                    continue

                group_name = _value(row, mapping, HEADER_GROUP)
                gender = _normalize_gender_for_summary(
                    None if _value(row, mapping, HEADER_GENDER) == ERROR_VALUE
                    else _value(row, mapping, HEADER_GENDER)
                )
                entry_raw = _value(row, mapping, HEADER_ENTRY)
                exit_raw = _value(row, mapping, HEADER_EXIT)
                if not group_name or str(group_name).strip() in (
                    "",
                    ERROR_VALUE,
                    ocr_fields.DISABLED_VALUE,
                ):
                    group_name = "نامشخص"
                else:
                    group_name = str(group_name).strip()

                missing_values = (
                    None,
                    "",
                    ERROR_VALUE,
                    ocr_fields.DISABLED_VALUE,
                )
                if entry_raw in missing_values or exit_raw in missing_values:
                    skipped += 1
                    continue
                entry_date = date_utils.parse_flexible_date(entry_raw)
                exit_date = date_utils.parse_flexible_date(exit_raw)
                if entry_date is None or exit_date is None:
                    skipped += 1
                    continue
                days = date_utils.date_range(entry_date, exit_date)
                if days is None:
                    skipped += 1
                    continue

                considered += 1
                for day in days:
                    date_str = date_utils.to_jalali_str(day)
                    counts[(date_str, group_name, gender)] += 1
                    counts[(date_str, group_name, GENDER_TOTAL)] += 1

            if SHEET_SUMMARY in workbook.sheetnames:
                del workbook[SHEET_SUMMARY]
            summary = workbook.create_sheet(SHEET_SUMMARY)
            summary.append(SUMMARY_HEADERS)
            gender_order = {
                GENDER_MALE: 0,
                GENDER_FEMALE: 1,
                GENDER_UNKNOWN: 2,
                GENDER_TOTAL: 3,
            }
            for (date_str, group_name, gender), count in sorted(
                counts.items(),
                key=lambda item: (
                    item[0][0],
                    item[0][1],
                    gender_order.get(item[0][2], 9),
                ),
            ):
                summary.append([date_str, group_name, gender, count])

            _save_workbook_atomic(workbook, excel_path)
            workbook.close()
            logger.info(
                f"شیت خلاصه بازسازی شد: {considered} نفر لحاظ شد، "
                f"{len(counts)} ردیف نوشته شد، {skipped} ردیف نادیده گرفته شد"
            )
        except Exception as exc:
            logger.error(f"بازسازی شیت خلاصه با خطا مواجه شد: {exc}")


def read_sheet_as_table(excel_path: str, sheet_name: str):
    if not os.path.exists(excel_path):
        return {"headers": [], "rows": [], "row_ids": []}
    with _lock:
        try:
            workbook, _people_sheet, people_mapping = _ensure_workbook_unlocked(excel_path)
            if sheet_name not in workbook.sheetnames:
                workbook.close()
                return {"headers": [], "rows": [], "row_ids": []}
            worksheet = workbook[sheet_name]
            headers = [_cell_to_display(cell.value) for cell in worksheet[1]]
            visible_columns = list(range(1, len(headers) + 1))
            row_ids = []
            if sheet_name == SHEET_PEOPLE:
                visible_columns = [
                    column
                    for column, header in enumerate(headers, start=1)
                    if header not in INTERNAL_HEADERS
                ]

            rows = []
            for row_idx in range(2, worksheet.max_row + 1):
                rows.append([
                    _cell_to_display(worksheet.cell(row=row_idx, column=column).value)
                    for column in visible_columns
                ])
                if sheet_name == SHEET_PEOPLE:
                    row_ids.append(str(worksheet.cell(
                        row=row_idx, column=people_mapping[HEADER_RECORD_ID]
                    ).value or ""))

            visible_headers = [headers[column - 1] for column in visible_columns]
            _save_workbook_atomic(workbook, excel_path)
            workbook.close()
            return {
                "headers": visible_headers,
                "rows": rows,
                "row_ids": row_ids,
                "filename_header": HEADER_FILENAME if sheet_name == SHEET_PEOPLE else None,
            }
        except Exception as exc:
            logger.error(f"خواندن شیت «{sheet_name}» برای نمایش جدول با خطا مواجه شد: {exc}")
            return {"headers": [], "rows": [], "row_ids": []}
