"""
مدیریت فایل اکسل به‌عنوان پایگاه‌داده.
- شیت اول «افراد»: هر ردیف مربوط به یک عکس/فرد است. سلول‌های دارای مقدار
  "خطا" با رنگ قرمز روشن مشخص می‌شوند تا در نگاه اول قابل تشخیص باشند.
- شیت دوم «خلاصه حضور گروه‌ها»: به‌ازای هر روز، هر گروه و هر جنسیت، تعداد
  افراد حاضر (بر اساس بازه تاریخ ورود تا خروج هر فرد) محاسبه و بازسازی
  می‌شود.
"""
import os
import threading
from collections import defaultdict
from datetime import date, datetime

from openpyxl import Workbook, load_workbook
from openpyxl.styles import PatternFill

import applog
import date_utils

logger = applog.get_logger()

SHEET_PEOPLE = "افراد"
SHEET_SUMMARY = "خلاصه حضور گروه‌ها"

HEADERS = [
    "نام",
    "نام خانوادگی",
    "کد ملی",
    "تاریخ تولد",
    "جنسیت",
    "نام گروه",
    "شماره موبایل",
    "تاریخ ورود",
    "ساعت ورود",
    "تاریخ خروج",
    "ساعت خروج",
    "وضعیت OCR",
    "توضیحات",
    "پاسخ کامل مدل",
    "نام فایل عکس",
    "تاریخ و ساعت ایجاد عکس",
    "زمان پردازش",
]

SUMMARY_HEADERS = ["تاریخ (شمسی)", "نام گروه", "جنسیت", "تعداد افراد حاضر"]

COL_FIRST_NAME = 0
COL_LAST_NAME = 1
COL_NATIONAL_ID = 2
COL_BIRTH = 3
COL_GENDER = 4
COL_GROUP = 5
COL_MOBILE = 6
COL_ENTRY = 7
COL_ENTRY_TIME = 8
COL_EXIT = 9
COL_EXIT_TIME = 10
COL_STATUS = 11
COL_NOTES = 12
COL_RAW_RESPONSE = 13
COL_FILENAME = 14

ERROR_VALUE = "خطا"
ERROR_FILL = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")

GENDER_MALE = "مرد"
GENDER_FEMALE = "زن"
GENDER_UNKNOWN = "نامشخص"
GENDER_TOTAL = "جمع کل"

_lock = threading.Lock()


def _cell_to_display(value):
    """تبدیل مقدار سلول اکسل به رشته قابل نمایش در JSON/جدول."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    return value


def _ensure_workbook(excel_path: str):
    if not os.path.exists(excel_path):
        wb = Workbook()
        ws = wb.active
        ws.title = SHEET_PEOPLE
        ws.append(HEADERS)
        wb.create_sheet(SHEET_SUMMARY)
        wb[SHEET_SUMMARY].append(SUMMARY_HEADERS)
        wb.save(excel_path)


def get_existing_records(excel_path: str) -> dict:
    """
    برای هر نام فایل عکسی که قبلا در شیت «افراد» ثبت شده، دیکشنری کاملی از
    مقادیر آن ردیف برمی‌گرداند. برای نمایش اطلاعات موجود هنگام تشخیص عکس
    تکراری استفاده می‌شود تا کاربر آگاهانه تصمیم بگیرد.
    """
    if not os.path.exists(excel_path):
        return {}
    try:
        wb = load_workbook(excel_path, read_only=True)
        if SHEET_PEOPLE not in wb.sheetnames:
            return {}
        ws = wb[SHEET_PEOPLE]
        records = {}
        for row in ws.iter_rows(min_row=2, values_only=True):
            if not row or len(row) <= COL_FILENAME or not row[COL_FILENAME]:
                continue
            filename = str(row[COL_FILENAME])
            records[filename] = {
                "first_name": row[COL_FIRST_NAME] or "",
                "last_name": row[COL_LAST_NAME] or "",
                "national_id": row[COL_NATIONAL_ID] or "",
                "birth_date": row[COL_BIRTH] or "",
                "gender": row[COL_GENDER] or "",
                "group_name": row[COL_GROUP] or "",
                "mobile_number": row[COL_MOBILE] or "",
                "entry_date": row[COL_ENTRY] or "",
                "entry_time": row[COL_ENTRY_TIME] or "",
                "exit_date": row[COL_EXIT] or "",
                "exit_time": row[COL_EXIT_TIME] or "",
                "ocr_status": row[COL_STATUS] or "",
            }
        wb.close()
        return records
    except Exception as e:
        logger.error(f"خواندن ردیف‌های موجود از اکسل با خطا مواجه شد: {e}")
        return {}


def append_records(excel_path: str, records: list):
    """
    records: لیستی از dict با کلیدهای مطابق فیلدهای OCR + متادیتای عکس.
    این تابع Thread-safe است تا در پردازش موازی مشکلی پیش نیاید.
    """
    with _lock:
        _ensure_workbook(excel_path)
        wb = load_workbook(excel_path)
        ws = wb[SHEET_PEOPLE] if SHEET_PEOPLE in wb.sheetnames else wb.active

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for r in records:
            row_values = [
                r.get("first_name", ERROR_VALUE),
                r.get("last_name", ERROR_VALUE),
                r.get("national_id", ERROR_VALUE),
                r.get("birth_date", ERROR_VALUE),
                r.get("gender", ERROR_VALUE),
                r.get("group_name", ERROR_VALUE),
                r.get("mobile_number", ERROR_VALUE),
                r.get("entry_date", ERROR_VALUE),
                r.get("entry_time", ERROR_VALUE),
                r.get("exit_date", ERROR_VALUE),
                r.get("exit_time", ERROR_VALUE),
                r.get("ocr_status", ""),
                r.get("notes", ""),
                r.get("raw_response", ""),
                r.get("filename", ""),
                r.get("created_at", ""),
                now_str,
            ]
            ws.append(row_values)
            row_idx = ws.max_row
            for col_idx, value in enumerate(row_values, start=1):
                if value == ERROR_VALUE:
                    ws.cell(row=row_idx, column=col_idx).fill = ERROR_FILL
        wb.save(excel_path)
        logger.debug(f"{len(records)} ردیف به اکسل اضافه شد ({excel_path})")


def _normalize_gender_for_summary(value) -> str:
    if not value:
        return GENDER_UNKNOWN
    v = str(value).strip()
    if v in (GENDER_MALE, GENDER_FEMALE):
        return v
    return GENDER_UNKNOWN


def rebuild_summary_sheet(excel_path: str):
    """
    شیت «خلاصه حضور گروه‌ها» را از روی تمام ردیف‌های موجود در شیت «افراد»
    از نو می‌سازد. برای هر (تاریخ، گروه) هم تفکیک جنسیت (مرد/زن/نامشخص) و
    هم یک ردیف «جمع کل» نوشته می‌شود.
    """
    with _lock:
        if not os.path.exists(excel_path):
            return
        try:
            wb = load_workbook(excel_path)
            if SHEET_PEOPLE not in wb.sheetnames:
                return
            ws_people = wb[SHEET_PEOPLE]

            counts = defaultdict(int)  # (date_str, group_name, gender) -> count
            skipped = 0
            considered = 0

            for row in ws_people.iter_rows(min_row=2, values_only=True):
                if not row:
                    continue

                ocr_status = row[COL_STATUS] if len(row) > COL_STATUS else ""
                if ocr_status and str(ocr_status).strip() in (
                    "خطا در ارتباط با مدل", "لغو شده توسط کاربر", "بدون پاسخ از مدل",
                ):
                    skipped += 1
                    continue

                group_name = row[COL_GROUP] if len(row) > COL_GROUP else None
                gender_raw = row[COL_GENDER] if len(row) > COL_GENDER else None
                entry_raw = row[COL_ENTRY] if len(row) > COL_ENTRY else None
                exit_raw = row[COL_EXIT] if len(row) > COL_EXIT else None

                if not group_name or str(group_name).strip() in ("", ERROR_VALUE):
                    group_name = "نامشخص"
                else:
                    group_name = str(group_name).strip()

                gender = _normalize_gender_for_summary(
                    None if gender_raw == ERROR_VALUE else gender_raw
                )

                if entry_raw in (None, "", ERROR_VALUE) or exit_raw in (None, "", ERROR_VALUE):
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
                for d in days:
                    date_str = date_utils.to_jalali_str(d)
                    counts[(date_str, group_name, gender)] += 1
                    counts[(date_str, group_name, GENDER_TOTAL)] += 1

            if SHEET_SUMMARY in wb.sheetnames:
                del wb[SHEET_SUMMARY]
            ws_summary = wb.create_sheet(SHEET_SUMMARY)
            ws_summary.append(SUMMARY_HEADERS)

            # ترتیب نمایش جنسیت‌ها برای هر (تاریخ، گروه): مرد، زن، نامشخص (در صورت وجود)، سپس جمع کل
            gender_order = {GENDER_MALE: 0, GENDER_FEMALE: 1, GENDER_UNKNOWN: 2, GENDER_TOTAL: 3}
            for (date_str, group_name, gender), count in sorted(
                counts.items(),
                key=lambda x: (x[0][0], x[0][1], gender_order.get(x[0][2], 9)),
            ):
                ws_summary.append([date_str, group_name, gender, count])

            wb.save(excel_path)
            logger.info(
                f"شیت خلاصه بازسازی شد: {considered} نفر لحاظ شد، "
                f"{len(counts)} ردیف (تاریخ/گروه/جنسیت) نوشته شد، "
                f"{skipped} ردیف به‌دلیل وضعیت خطا یا تاریخ نامعتبر نادیده گرفته شد"
            )
        except Exception as e:
            logger.error(f"بازسازی شیت خلاصه با خطا مواجه شد: {e}")


def read_sheet_as_table(excel_path: str, sheet_name: str):
    """
    یک شیت را به فرمت {headers: [...], rows: [[...], ...]} برمی‌گرداند،
    برای نمایش زنده در رابط کاربری (جدول قابل جستجو/فیلتر).
    """
    if not os.path.exists(excel_path):
        return {"headers": [], "rows": []}
    try:
        wb = load_workbook(excel_path, read_only=True)
        if sheet_name not in wb.sheetnames:
            return {"headers": [], "rows": []}
        ws = wb[sheet_name]
        rows_iter = ws.iter_rows(values_only=True)
        headers = [_cell_to_display(h) for h in next(rows_iter, [])]
        rows = [[_cell_to_display(c) for c in row] for row in rows_iter]
        wb.close()
        return {"headers": headers, "rows": rows}
    except Exception as e:
        logger.error(f"خواندن شیت «{sheet_name}» برای نمایش جدول با خطا مواجه شد: {e}")
        return {"headers": [], "rows": []}
