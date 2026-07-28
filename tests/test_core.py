import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from openpyxl import Workbook, load_workbook
from PIL import Image

import config
import billing_tracker
import excel_manager
import google_drive
import image_preprocessor
import image_sources
import llm_providers
import model_exchange_log
import native_dialogs
import ocr_fields
import role_manager
from llm_providers import common, gemini_provider


def fake_image(image_id):
    return SimpleNamespace(
        image_id=image_id,
        original_filename=image_id + ".heic",
        upload_size=1234,
        width=800,
        height=600,
    )


def valid_raw(image_id, first_name="علی"):
    return {
        "image_id": image_id,
        "first_name": first_name,
        "last_name": "رضایی",
        "national_id": "۱۲۳۴۵۶۷۸۹۰",
        "birth_date": "1400/01/02",
        "gender": "مرد",
        "group_name": "کاروان الف",
        "mobile_number": "۰۹۱۲۱۲۳۴۵۶۷",
        "entry_date": "1405/05/09",
        "entry_time": "م",
        "exit_date": "1405/05/12",
        "exit_time": "مغرب",
        "confidence_percent": 87,
        "notes": "",
    }


class CommonTests(unittest.TestCase):
    def test_maghrib_and_handwritten_mobile_are_normalized(self):
        record = common.postprocess_record(
            valid_raw("img_1"), caravan_names=["کاروان الف"]
        )
        self.assertEqual(record["entry_time"], "مغرب")
        self.assertEqual(record["exit_time"], "مغرب")
        self.assertEqual(record["mobile_number"], "09121234567")
        self.assertEqual(record["confidence_percent"], 87)

    def test_caravan_must_come_from_configured_list(self):
        raw = valid_raw("img_1")
        raw["group_name"] = "کاروان خارج از فهرست"
        record = common.postprocess_record(raw, caravan_names=["کاروان الف"])
        self.assertEqual(record["group_name"], common.ERROR_VALUE)
        self.assertIn("فهرست مصوب", record["notes"])

    def test_prompt_contains_runtime_caravans_and_binding_rules(self):
        prompt = common.build_system_prompt("پرامپت مدیر", ["کاروان الف", "کاروان ب"])
        self.assertIn("پرامپت مدیر", prompt)
        self.assertIn('["کاروان الف", "کاروان ب"]', prompt)
        self.assertIn("IMAGE_ID", prompt)
        self.assertIn("handwritten Persian mobile", prompt)

    def test_disabled_fields_are_absent_from_prompt_and_schema(self):
        active = ["first_name", "mobile_number"]
        prompt = common.build_system_prompt(
            "",
            ["کاروان الف"],
            active_fields=active,
        )
        self.assertIn("first_name", prompt)
        self.assertIn("mobile_number", prompt)
        self.assertNotIn("last_name", prompt)
        self.assertNotIn("group_name", prompt)
        self.assertNotIn("کاروان الف", prompt)

        schema = common.build_response_schema(active)
        item = schema["properties"]["results"]["items"]
        self.assertEqual(
            list(item["properties"]),
            ["image_id", "first_name", "mobile_number"],
        )
        self.assertEqual(
            item["required"],
            ["image_id", "first_name", "mobile_number"],
        )

    def test_prompt_preview_rebuilds_dynamic_block_and_keeps_custom_text(self):
        original = common.build_system_prompt(
            "",
            ["کاروان الف"],
            active_fields=["first_name", "group_name"],
            include_editor_markers=True,
        )
        self.assertIn("group_name", original)
        self.assertIn("کاروان الف", original)

        custom_base = (
            common.strip_runtime_prompt(original)
            + "\nCUSTOM ADMIN INSTRUCTION"
        )
        rebuilt = common.build_system_prompt(
            custom_base,
            [],
            active_fields=["mobile_number"],
            include_editor_markers=True,
        )
        self.assertIn("CUSTOM ADMIN INSTRUCTION", rebuilt)
        self.assertIn("mobile_number", rebuilt)
        self.assertNotIn("group_name", rebuilt)
        self.assertNotIn("کاروان الف", rebuilt)
        self.assertEqual(rebuilt.count(common.DEFAULT_PROMPT_BEGIN), 1)
        self.assertEqual(rebuilt.count(common.DEFAULT_PROMPT_END), 1)
        self.assertEqual(rebuilt.count(common.RUNTIME_PROMPT_BEGIN), 1)
        self.assertEqual(rebuilt.count(common.RUNTIME_PROMPT_END), 1)
        model_prompt = common.build_system_prompt(
            custom_base,
            [],
            active_fields=["mobile_number"],
        )
        self.assertNotIn(common.DEFAULT_PROMPT_BEGIN, model_prompt)
        self.assertNotIn(common.DEFAULT_PROMPT_END, model_prompt)
        self.assertNotIn(common.RUNTIME_PROMPT_BEGIN, model_prompt)
        self.assertNotIn(common.RUNTIME_PROMPT_END, model_prompt)

    def test_disabled_fields_are_marked_without_reading_model_values(self):
        raw = valid_raw("img_1")
        record = common.postprocess_record(
            raw,
            caravan_names=["کاروان الف"],
            active_fields=["first_name", "mobile_number"],
        )
        self.assertEqual(record["first_name"], "علی")
        self.assertEqual(record["mobile_number"], "09121234567")
        self.assertEqual(record["last_name"], ocr_fields.DISABLED_VALUE)
        self.assertEqual(record["group_name"], ocr_fields.DISABLED_VALUE)
        self.assertEqual(
            record["confidence_percent"],
            ocr_fields.DISABLED_VALUE,
        )
        self.assertEqual(record["notes"], ocr_fields.DISABLED_VALUE)

        errors = common.build_error_records(
            [fake_image("img_1")],
            notes="failed",
            active_fields=["first_name"],
        )
        self.assertEqual(errors["img_1"]["first_name"], common.ERROR_VALUE)
        self.assertEqual(
            errors["img_1"]["last_name"],
            ocr_fields.DISABLED_VALUE,
        )

    def test_api_keys_are_redacted_from_errors(self):
        secret = "sk-super-secret"
        redacted = common.redact_secret(
            f"request to https://example.test?key={secret} failed", secret
        )
        self.assertNotIn(secret, redacted)
        self.assertIn("[API_KEY_REDACTED]", redacted)

    def test_active_field_validation_rejects_empty_or_unknown_values(self):
        self.assertEqual(
            ocr_fields.validate_active_fields(
                ["mobile_number", "first_name"]
            ),
            ["first_name", "mobile_number"],
        )
        with self.assertRaises(ValueError):
            ocr_fields.validate_active_fields([])
        with self.assertRaises(ValueError):
            ocr_fields.validate_active_fields(["unknown_field"])

    def test_results_are_mapped_by_id_not_order(self):
        first = fake_image("img_a")
        second = fake_image("img_b")
        data = {
            "results": [
                valid_raw("img_b", first_name="زهرا"),
                valid_raw("img_a", first_name="علی"),
            ]
        }
        mapped = common.map_results_to_images(
            data, [first, second], caravan_names=["کاروان الف"]
        )
        self.assertEqual(mapped["img_a"]["first_name"], "علی")
        self.assertEqual(mapped["img_b"]["first_name"], "زهرا")

    def test_missing_or_unknown_id_rejects_whole_response(self):
        images = [fake_image("img_a"), fake_image("img_b")]
        with self.assertRaises(common.ModelResponseError):
            common.map_results_to_images(
                {"results": [valid_raw("img_a")]},
                images,
                caravan_names=["کاروان الف"],
            )
        with self.assertRaises(common.ModelResponseError):
            common.map_results_to_images(
                {"results": [valid_raw("img_a"), valid_raw("wrong")]},
                images,
                caravan_names=["کاروان الف"],
            )


class PromptPreviewApiTests(unittest.TestCase):
    def test_admin_preview_updates_fields_and_preserves_custom_text(self):
        import app as app_module

        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["username"] = "admin"
            session["role"] = "admin"
            session["csrf_token"] = "test-token"

        original = common.build_system_prompt(
            "",
            ["کاروان الف"],
            active_fields=["first_name", "group_name"],
            include_editor_markers=True,
        )
        custom_prompt = (
            common.strip_runtime_prompt(original)
            + "\nCUSTOM ADMIN INSTRUCTION"
        )
        with mock.patch.object(
            app_module.users, "users_exist", return_value=True
        ), mock.patch.object(
            app_module.users, "get_user_role", return_value="admin"
        ):
            response = client.post(
                "/api/prompt_preview",
                json={
                    "active_extraction_fields": ["mobile_number"],
                    "caravan_names": [],
                    "main_prompt": custom_prompt,
                    "main_prompt_is_automatic": False,
                },
                headers={"X-CSRF-Token": "test-token"},
            )

        self.assertEqual(response.status_code, 200)
        prompt = response.get_json()["prompt"]
        self.assertIn("CUSTOM ADMIN INSTRUCTION", prompt)
        self.assertIn("mobile_number", prompt)
        self.assertNotIn("group_name", prompt)
        self.assertNotIn("کاروان الف", prompt)


class ImagePreprocessorTests(unittest.TestCase):
    def test_oversized_source_file_is_rejected_before_decode(self):
        with tempfile.TemporaryDirectory() as folder:
            source = os.path.join(folder, "oversized.jpg")
            Image.new("RGB", (10, 10), "white").save(source)
            with mock.patch.object(
                image_preprocessor.os.path,
                "getsize",
                return_value=image_preprocessor.MAX_INPUT_FILE_BYTES + 1,
            ):
                with self.assertRaises(
                    image_preprocessor.ImagePreparationError
                ):
                    image_preprocessor.convert_to_jpeg_file(
                        source,
                        os.path.join(folder, "output.jpg"),
                        100_000,
                    )

    def test_png_is_converted_to_bounded_jpeg(self):
        with tempfile.TemporaryDirectory() as folder:
            source = os.path.join(folder, "input.png")
            output_dir = os.path.join(folder, "prepared")
            os.mkdir(output_dir)
            image = Image.effect_noise((1600, 1200), 80).convert("RGB")
            image.save(source, format="PNG")
            prepared = image_preprocessor.prepare_image(
                source, output_dir, 90_000, sequence=3
            )
            self.assertLessEqual(prepared.upload_size, 90_000)
            self.assertTrue(prepared.upload_path.endswith(".jpg"))
            with Image.open(prepared.upload_path) as converted:
                self.assertEqual(converted.format, "JPEG")
                self.assertEqual(converted.mode, "RGB")
            self.assertEqual(prepared.source_path, os.path.abspath(source))
            self.assertTrue(prepared.image_id.startswith("img_00003_"))

    def test_heic_is_decoded_and_converted_to_jpeg(self):
        try:
            import pillow_heif
        except ImportError:
            self.skipTest("pillow-heif نصب نیست")
        with tempfile.TemporaryDirectory() as folder:
            source = os.path.join(folder, "phone_photo.heic")
            output = os.path.join(folder, "converted.jpg")
            pillow_heif.from_pillow(
                Image.new("RGB", (320, 200), "white")
            ).save(source, quality=90)
            width, height, _quality, file_size = (
                image_preprocessor.convert_to_jpeg_file(
                    source, output, 100_000
                )
            )
            with open(output, "rb") as converted:
                self.assertEqual(converted.read(2), b"\xff\xd8")
            self.assertLessEqual(file_size, 100_000)
            self.assertEqual((width, height), (320, 200))


class GoogleDriveSourceTests(unittest.TestCase):
    def test_folder_id_accepts_drive_url_and_rejects_other_hosts(self):
        folder_id = "1AbCdEfGhIjKlMnOpQrStUvWxYz"
        self.assertEqual(
            google_drive.extract_folder_id(
                "https://drive.google.com/drive/u/0/folders/"
                + folder_id
                + "?usp=sharing"
            ),
            folder_id,
        )
        self.assertEqual(google_drive.extract_folder_id(folder_id), folder_id)
        with self.assertRaises(google_drive.GoogleDriveError):
            google_drive.extract_folder_id(
                "https://example.com/drive/folders/" + folder_id
            )

    def test_only_desktop_oauth_json_is_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            desktop_path = os.path.join(folder, "desktop.json")
            with open(desktop_path, "w", encoding="utf-8") as output:
                json.dump({
                    "installed": {
                        "client_id": "123.apps.googleusercontent.com",
                        "client_secret": "desktop-secret",
                    }
                }, output)
            credentials = google_drive._load_client_credentials(
                desktop_path
            )
            self.assertEqual(
                credentials["client_id"],
                "123.apps.googleusercontent.com",
            )

            web_path = os.path.join(folder, "web.json")
            with open(web_path, "w", encoding="utf-8") as output:
                json.dump({
                    "web": {
                        "client_id": "123.apps.googleusercontent.com",
                        "client_secret": "web-secret",
                    }
                }, output)
            with self.assertRaises(google_drive.GoogleDriveError):
                google_drive._load_client_credentials(web_path)

    def test_connection_status_never_returns_oauth_tokens_or_secret(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
            google_drive,
            "TOKEN_PATH",
            os.path.join(folder, "google_drive_token.json"),
        ):
            with open(
                google_drive.TOKEN_PATH, "w", encoding="utf-8"
            ) as output:
                json.dump({
                    "client_id": "123.apps.googleusercontent.com",
                    "client_secret": "never-render-client-secret",
                    "access_token": "never-render-access-token",
                    "refresh_token": "never-render-refresh-token",
                    "expires_at": 9999999999,
                }, output)
            status = google_drive.connection_status()
        serialized = json.dumps(status)
        self.assertTrue(status["connected"])
        self.assertNotIn("never-render", serialized)
        self.assertNotIn("access_token", status)
        self.assertNotIn("refresh_token", status)

    def test_local_and_drive_sources_have_one_processing_contract(self):
        with tempfile.TemporaryDirectory() as folder:
            local_image = os.path.join(folder, "person.jpg")
            Image.new("RGB", (20, 20), "white").save(local_image)
            with open(
                os.path.join(folder, "notes.txt"), "w", encoding="utf-8"
            ) as output:
                output.write("not an image")
            local = image_sources.list_images("local", folder)
            self.assertEqual(len(local.images), 1)
            self.assertEqual(local.images[0].filename, "person.jpg")
            self.assertTrue(local.images[0].local_path)

        drive_image = google_drive.DriveImage(
            file_id="1AbCdEfGhIjKlMnOpQrStUvWxYz",
            name="drive-person.heic",
            mime_type="image/heic",
            size=1234,
            modified_time="2026-07-28T08:00:00Z",
            web_view_link="https://drive.google.com/file/d/test/view",
        )
        with mock.patch.object(
            google_drive,
            "list_images",
            return_value=google_drive.DriveFolderListing(
                folder_id="1FolderAbCdEfGhIjKlMn",
                folder_name="مدارک",
                images=(drive_image,),
            ),
        ):
            remote = image_sources.list_images(
                "google_drive", "1FolderAbCdEfGhIjKlMn"
            )
        self.assertEqual(remote.display_name, "مدارک")
        self.assertEqual(remote.images[0].filename, "drive-person.heic")
        self.assertEqual(
            remote.images[0].source_key,
            "drive:" + drive_image.file_id,
        )

    def test_oversized_drive_file_is_rejected_before_network_download(self):
        image = google_drive.DriveImage(
            file_id="1AbCdEfGhIjKlMnOpQrStUvWxYz",
            name="large.jpg",
            mime_type="image/jpeg",
            size=google_drive.MAX_DOWNLOAD_BYTES + 1,
            modified_time="",
            web_view_link="",
        )
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
            google_drive, "_authorized_get"
        ) as get:
            with self.assertRaises(google_drive.GoogleDriveError):
                google_drive.download_image(
                    image, folder, sequence=0
                )
        get.assert_not_called()

    def test_drive_listing_keeps_supported_images_and_shared_drive_flags(self):
        folder_response = mock.Mock(status_code=200)
        folder_response.json.return_value = {
            "id": "1FolderAbCdEfGhIjKlMn",
            "name": "مدارک",
            "mimeType": google_drive.FOLDER_MIME_TYPE,
        }
        files_response = mock.Mock(status_code=200)
        files_response.json.return_value = {
            "files": [
                {
                    "id": "1ImageAbCdEfGhIjKlMn",
                    "name": "person.jpg",
                    "mimeType": "image/jpeg",
                    "size": "123",
                },
                {
                    "id": "1VectorAbCdEfGhIjKlMn",
                    "name": "drawing.svg",
                    "mimeType": "image/svg+xml",
                    "size": "456",
                },
            ]
        }
        with mock.patch.object(
            google_drive,
            "_authorized_get",
            side_effect=[folder_response, files_response],
        ) as get:
            listing = google_drive.list_images(
                "1FolderAbCdEfGhIjKlMn"
            )
        self.assertEqual(
            [image.name for image in listing.images], ["person.jpg"]
        )
        list_params = get.call_args_list[1].kwargs["params"]
        self.assertEqual(list_params["supportsAllDrives"], "true")
        self.assertEqual(list_params["includeItemsFromAllDrives"], "true")

    def test_usage_ledger_no_longer_collects_hourly_metrics(self):
        old_path = billing_tracker.LEDGER_PATH
        try:
            with tempfile.TemporaryDirectory() as folder:
                billing_tracker.LEDGER_PATH = os.path.join(
                    folder, "ledger.json"
                )
                billing_tracker.record_usage(
                    "gemini",
                    "gemini-2.5-flash",
                    {"input_tokens": 10, "output_tokens": 5},
                    elapsed_seconds=1.25,
                )
                with open(
                    billing_tracker.LEDGER_PATH,
                    "r",
                    encoding="utf-8",
                ) as source:
                    ledger = json.load(source)
            self.assertNotIn("hourly_metrics", ledger)
            self.assertFalse(hasattr(billing_tracker, "best_hours"))
        finally:
            billing_tracker.LEDGER_PATH = old_path

    def test_legacy_hourly_metrics_are_removed_on_next_ledger_write(self):
        old_path = billing_tracker.LEDGER_PATH
        try:
            with tempfile.TemporaryDirectory() as folder:
                billing_tracker.LEDGER_PATH = os.path.join(
                    folder, "ledger.json"
                )
                with open(
                    billing_tracker.LEDGER_PATH, "w", encoding="utf-8"
                ) as output:
                    json.dump({
                        "schema_version": 1,
                        "providers": {},
                        "hourly_metrics": {
                            "gemini|model|10": {"success_count": 4}
                        },
                    }, output)
                billing_tracker.record_usage(
                    "gemini",
                    "gemini-2.5-flash",
                    {"input_tokens": 1, "output_tokens": 1},
                    elapsed_seconds=0.25,
                    status="ok",
                )
                with open(
                    billing_tracker.LEDGER_PATH,
                    "r",
                    encoding="utf-8",
                ) as source:
                    ledger = json.load(source)
            self.assertEqual(ledger["schema_version"], 2)
            self.assertNotIn("hourly_metrics", ledger)
        finally:
            billing_tracker.LEDGER_PATH = old_path


class ExcelManagerTests(unittest.TestCase):
    def _record(self, source_path):
        raw = common.postprocess_record(
            valid_raw("unused"), caravan_names=["کاروان الف"]
        )
        return {
            **raw,
            "model_used": "gemini / gemini-test",
            "input_tokens": 120,
            "output_tokens": 30,
            "cache_tokens": 10,
            "thinking_tokens": 5,
            "total_tokens": 155,
            "estimated_cost_usd": 0.00042,
            "usage_attempts": 1,
            "filename": os.path.basename(source_path),
            "source_path": source_path,
            "created_at": "2026-07-23 10:00:00",
        }

    def test_append_edit_open_and_permanent_delete(self):
        with tempfile.TemporaryDirectory() as folder:
            excel_path = os.path.join(folder, "db.xlsx")
            image_path = os.path.join(folder, "person.jpg")
            Image.new("RGB", (20, 20), "white").save(image_path)
            excel_manager.append_records(excel_path, [self._record(image_path)])

            table = excel_manager.read_sheet_as_table(
                excel_path, excel_manager.SHEET_PEOPLE
            )
            self.assertEqual(len(table["rows"]), 1)
            record_id = table["row_ids"][0]
            self.assertNotIn(excel_manager.HEADER_RECORD_ID, table["headers"])
            self.assertIn(excel_manager.HEADER_MODEL, table["headers"])
            self.assertIn(excel_manager.HEADER_CONFIDENCE, table["headers"])
            self.assertIn(excel_manager.HEADER_TOTAL_TOKENS, table["headers"])
            self.assertIn(
                excel_manager.HEADER_ESTIMATED_COST, table["headers"]
            )
            self.assertEqual(
                excel_manager.get_person_image_path(excel_path, record_id),
                os.path.abspath(image_path),
            )

            ok, _ = excel_manager.update_person_record(
                excel_path,
                record_id,
                {
                    excel_manager.HEADER_FIRST_NAME: "حسن",
                    excel_manager.HEADER_CONFIDENCE: "91",
                },
            )
            self.assertTrue(ok)
            updated = excel_manager.read_sheet_as_table(
                excel_path, excel_manager.SHEET_PEOPLE
            )
            first_name_col = updated["headers"].index(excel_manager.HEADER_FIRST_NAME)
            confidence_col = updated["headers"].index(excel_manager.HEADER_CONFIDENCE)
            self.assertEqual(updated["rows"][0][first_name_col], "حسن")
            self.assertEqual(updated["rows"][0][confidence_col], 91)

            ok, _ = excel_manager.delete_person_record(excel_path, record_id)
            self.assertTrue(ok)
            deleted = excel_manager.read_sheet_as_table(
                excel_path, excel_manager.SHEET_PEOPLE
            )
            self.assertEqual(deleted["rows"], [])

    def test_legacy_workbook_gets_stable_ids_and_new_columns(self):
        with tempfile.TemporaryDirectory() as folder:
            excel_path = os.path.join(folder, "legacy.xlsx")
            workbook = Workbook()
            worksheet = workbook.active
            worksheet.title = excel_manager.SHEET_PEOPLE
            legacy_headers = [
                "نام", "نام خانوادگی", "کد ملی", "تاریخ تولد", "جنسیت",
                "نام گروه", "شماره موبایل", "تاریخ ورود", "ساعت ورود",
                "تاریخ خروج", "ساعت خروج", "وضعیت OCR", "توضیحات",
                "پاسخ کامل مدل", "نام فایل عکس", "تاریخ و ساعت ایجاد عکس",
                "زمان پردازش",
            ]
            worksheet.append(legacy_headers)
            worksheet.append(["علی"] + [""] * 13 + ["old.jpg", "", ""])
            workbook.save(excel_path)

            table = excel_manager.read_sheet_as_table(
                excel_path, excel_manager.SHEET_PEOPLE
            )
            self.assertEqual(len(table["row_ids"][0]), 32)
            self.assertIn(excel_manager.HEADER_MODEL, table["headers"])
            self.assertIn(excel_manager.HEADER_CONFIDENCE, table["headers"])
            self.assertIn(excel_manager.HEADER_TOTAL_TOKENS, table["headers"])
            migrated = load_workbook(excel_path)
            headers = [cell.value for cell in migrated[excel_manager.SHEET_PEOPLE][1]]
            self.assertIn(excel_manager.HEADER_RECORD_ID, headers)
            migrated.close()

    def test_bulk_delete_is_atomic_and_removes_selected_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            excel_path = os.path.join(folder, "db.xlsx")
            paths = []
            for index in range(3):
                path = os.path.join(folder, f"person-{index}.jpg")
                Image.new("RGB", (20, 20), "white").save(path)
                paths.append(path)
            excel_manager.append_records(
                excel_path, [self._record(path) for path in paths]
            )
            table = excel_manager.read_sheet_as_table(
                excel_path, excel_manager.SHEET_PEOPLE
            )
            selected_ids = [table["row_ids"][0], table["row_ids"][2]]
            ok, message, count = excel_manager.delete_person_records(
                excel_path, selected_ids
            )
            self.assertTrue(ok, message)
            self.assertEqual(count, 2)
            remaining = excel_manager.read_sheet_as_table(
                excel_path, excel_manager.SHEET_PEOPLE
            )
            self.assertEqual(len(remaining["rows"]), 1)
            self.assertEqual(remaining["row_ids"], [table["row_ids"][1]])

            before = remaining["rows"]
            ok, _message, count = excel_manager.delete_person_records(
                excel_path, [remaining["row_ids"][0], "missing"]
            )
            self.assertFalse(ok)
            self.assertEqual(count, 0)
            after = excel_manager.read_sheet_as_table(
                excel_path, excel_manager.SHEET_PEOPLE
            )
            self.assertEqual(after["rows"], before)

    def test_disabled_confidence_does_not_block_inline_row_edit(self):
        with tempfile.TemporaryDirectory() as folder:
            excel_path = os.path.join(folder, "db.xlsx")
            image_path = os.path.join(folder, "person.jpg")
            Image.new("RGB", (20, 20), "white").save(image_path)
            record = {
                **common.postprocess_record(
                    valid_raw("unused"),
                    active_fields=["first_name"],
                ),
                "filename": os.path.basename(image_path),
                "source_path": image_path,
            }
            excel_manager.append_records(excel_path, [record])
            table = excel_manager.read_sheet_as_table(
                excel_path, excel_manager.SHEET_PEOPLE
            )
            ok, message = excel_manager.update_person_record(
                excel_path,
                table["row_ids"][0],
                {
                    excel_manager.HEADER_FIRST_NAME: "حسن",
                    excel_manager.HEADER_CONFIDENCE: (
                        ocr_fields.DISABLED_VALUE
                    ),
                },
            )
            self.assertTrue(ok, message)


class ProviderFallbackTests(unittest.TestCase):
    def settings(self):
        return {
            "provider_priority": ["gemini", "openai"],
            "providers": {
                "gemini": {"api_key": "g", "model": "gemini-test"},
                "openai": {"api_key": "o", "model": "gpt-test"},
            },
            "max_attempts_per_model": 2,
            "request_timeout_seconds": 10,
            "caravan_names": ["کاروان الف"],
            "main_prompt": "",
        }

    def test_second_priority_is_used_after_first_failure(self):
        image = fake_image("img_a")
        success_record = common.postprocess_record(
            valid_raw("img_a"), caravan_names=["کاروان الف"]
        )
        gemini = llm_providers.PROVIDERS["gemini"]["module"]
        openai = llm_providers.PROVIDERS["openai"]["module"]
        with mock.patch.object(gemini, "ocr_batch", side_effect=RuntimeError("down")) as first, \
             mock.patch.object(openai, "ocr_batch", return_value={"img_a": success_record}) as second:
            result = llm_providers.run_ocr_batch_with_fallback(
                self.settings(), [image]
            )
        self.assertEqual(first.call_count, 1)
        self.assertEqual(second.call_count, 1)
        self.assertEqual(result["img_a"]["model_used"], "openai / gpt-test")
        self.assertEqual(second.call_args.kwargs["max_retries"], 2)

    def test_preflight_blocks_when_any_priority_is_invalid(self):
        settings = self.settings()
        gemini = llm_providers.PROVIDERS["gemini"]["module"]
        openai = llm_providers.PROVIDERS["openai"]["module"]
        with mock.patch.object(gemini, "validate_credentials", return_value=True), \
             mock.patch.object(openai, "validate_credentials", side_effect=RuntimeError("429 quota")):
            result = llm_providers.validate_configuration(settings, timeout_seconds=5)
        self.assertFalse(result["ok"])
        self.assertIn("سهمیه", result["error"])

    def test_preflight_does_not_require_caravans_when_group_is_disabled(self):
        settings = self.settings()
        settings["active_extraction_fields"] = ["first_name"]
        settings["caravan_names"] = []
        gemini = llm_providers.PROVIDERS["gemini"]["module"]
        openai = llm_providers.PROVIDERS["openai"]["module"]
        with mock.patch.object(
            gemini, "validate_credentials", return_value=True
        ), mock.patch.object(
            openai, "validate_credentials", return_value=True
        ):
            result = llm_providers.validate_configuration(
                settings, timeout_seconds=5
            )
        self.assertTrue(result["ok"], result["error"])

    def test_same_provider_can_use_different_models_in_priorities(self):
        settings = self.settings()
        settings["model_priority"] = [
            {"provider": "gemini", "model": "gemini-first"},
            {"provider": "gemini", "model": "gemini-second"},
        ]
        gemini = llm_providers.PROVIDERS["gemini"]["module"]
        success_record = common.postprocess_record(
            valid_raw("img_a"), caravan_names=["کاروان الف"]
        )
        with mock.patch.object(
            gemini,
            "ocr_batch",
            side_effect=[RuntimeError("first unavailable"), {"img_a": success_record}],
        ) as call:
            result = llm_providers.run_ocr_batch_with_fallback(
                settings, [fake_image("img_a")]
            )
        self.assertEqual(call.call_count, 2)
        self.assertEqual(
            [item.kwargs["model"] for item in call.call_args_list],
            ["gemini-first", "gemini-second"],
        )
        self.assertEqual(
            result["img_a"]["model_used"], "gemini / gemini-second"
        )

    def test_credit_exhaustion_never_falls_back(self):
        settings = self.settings()
        gemini = llm_providers.PROVIDERS["gemini"]["module"]
        openai = llm_providers.PROVIDERS["openai"]["module"]
        with mock.patch.object(
            gemini,
            "ocr_batch",
            side_effect=common.CreditExhausted("insufficient credit balance"),
        ), mock.patch.object(openai, "ocr_batch") as second:
            with self.assertRaises(common.CreditExhausted):
                llm_providers.run_ocr_batch_with_fallback(
                    settings, [fake_image("img_a")]
                )
        second.assert_not_called()

    def test_reported_batch_usage_and_cost_are_attached_to_each_row(self):
        settings = self.settings()
        settings["model_priority"] = [{
            "provider": "gemini",
            "model": "gemini-2.5-flash",
        }]
        images = [fake_image("img_a"), fake_image("img_b")]
        provider = llm_providers.PROVIDERS["gemini"]["module"]
        old_ledger = billing_tracker.LEDGER_PATH

        def successful_batch(**kwargs):
            kwargs["runtime_options"]["_usage_callback"](
                "gemini",
                "gemini-2.5-flash",
                {
                    "input_tokens": 1001,
                    "output_tokens": 101,
                    "total_tokens": 1102,
                },
            )
            return {
                image.image_id: common.postprocess_record(
                    valid_raw(image.image_id),
                    caravan_names=["کاروان الف"],
                )
                for image in images
            }

        try:
            with tempfile.TemporaryDirectory() as folder:
                billing_tracker.LEDGER_PATH = os.path.join(
                    folder, "ledger.json"
                )
                with mock.patch.object(
                    provider, "ocr_batch", side_effect=successful_batch
                ):
                    result = llm_providers.run_ocr_batch_with_fallback(
                        settings, images
                    )
            self.assertEqual(
                sum(row["input_tokens"] for row in result.values()), 1001
            )
            self.assertEqual(
                sum(row["output_tokens"] for row in result.values()), 101
            )
            self.assertGreater(
                sum(row["estimated_cost_usd"] for row in result.values()), 0
            )
            self.assertTrue(all(
                row["usage_attempts"] == 1 for row in result.values()
            ))
        finally:
            billing_tracker.LEDGER_PATH = old_ledger


class CostControlTests(unittest.TestCase):
    def test_cost_calculation_and_row_allocation_preserve_totals(self):
        usage = {
            "input_tokens": 1000,
            "output_tokens": 100,
            "cache_tokens": 200,
            "thinking_tokens": 10,
            "total_tokens": 1110,
        }
        cost, details = billing_tracker.calculate_cost(
            "gemini", "gemini-2.5-flash", usage
        )
        self.assertTrue(details["known_price"])
        self.assertAlmostEqual(float(cost), 0.000521, places=9)

        flash_36_cost, flash_36_details = billing_tracker.calculate_cost(
            "gemini",
            "gemini-3.6-flash",
            {"input_tokens": 1_000_000, "output_tokens": 1_000_000},
        )
        self.assertTrue(flash_36_details["known_price"])
        self.assertEqual(float(flash_36_cost), 9.0)

        allocations = billing_tracker.allocate_usage_to_rows(
            usage, cost, 3
        )
        for key in billing_tracker.USAGE_KEYS:
            self.assertEqual(
                sum(item[key] for item in allocations),
                billing_tracker.normalize_usage(usage)[key],
            )
        self.assertAlmostEqual(
            sum(item["estimated_cost_usd"] for item in allocations),
            float(cost),
            places=8,
        )

    def test_local_minimum_balance_blocks_new_requests(self):
        old_path = billing_tracker.LEDGER_PATH
        try:
            with tempfile.TemporaryDirectory() as folder:
                billing_tracker.LEDGER_PATH = os.path.join(
                    folder, "ledger.json"
                )
                settings = {
                    "budget_tracking": {
                        "gemini": {
                            "enabled": True,
                            "starting_balance_usd": 0.01,
                            "minimum_balance_usd": 0.005,
                        }
                    }
                }
                billing_tracker.record_usage(
                    "gemini",
                    "gemini-2.5-flash",
                    {"output_tokens": 3000},
                )
                status = billing_tracker.get_provider_status(
                    settings, "gemini"
                )
                self.assertTrue(status["blocked"])
                with self.assertRaises(billing_tracker.BudgetBlocked):
                    billing_tracker.assert_can_use(
                        settings, "gemini", "gemini-2.5-flash"
                    )
        finally:
            billing_tracker.LEDGER_PATH = old_path

    def test_gemini_generation_config_minimizes_thinking_and_media_tokens(self):
        flash = gemini_provider._generation_config(
            "gemini-3.5-flash", 8, {
                "gemini_media_resolution": "medium",
                "max_output_tokens_per_image": 512,
            }
        )
        self.assertEqual(
            flash["thinkingConfig"], {"thinkingLevel": "minimal"}
        )
        self.assertEqual(
            flash["mediaResolution"], "MEDIA_RESOLUTION_MEDIUM"
        )
        self.assertEqual(flash["maxOutputTokens"], 4096)
        self.assertNotIn("temperature", flash)

        limited = gemini_provider._generation_config(
            "gemini-3.5-flash",
            1,
            {
                "active_extraction_fields": ["first_name"],
            },
        )
        item = limited["responseSchema"]["properties"]["results"]["items"]
        self.assertEqual(
            list(item["properties"]),
            ["image_id", "first_name"],
        )

        pro = gemini_provider._generation_config(
            "gemini-2.5-pro", 1, {}
        )
        self.assertEqual(pro["thinkingConfig"], {"thinkingBudget": 128})

    def test_invalid_model_response_is_not_retried_and_credit_is_fatal(self):
        calls = []

        def invalid_response():
            calls.append(1)
            raise common.ModelResponseError("invalid paid response")

        with self.assertRaises(common.ModelResponseError):
            common.retry_call(invalid_response, max_retries=5)
        self.assertEqual(len(calls), 1)

        with self.assertRaises(common.CreditExhausted):
            common.retry_call(
                lambda: (_ for _ in ()).throw(
                    RuntimeError("HTTP 429: insufficient credit balance")
                ),
                max_retries=5,
            )

    def test_transient_503_retries_but_permanent_404_does_not(self):
        transient_calls = []

        def transient_then_ok():
            transient_calls.append(1)
            if len(transient_calls) == 1:
                raise common.ProviderHTTPError(503, "HTTP 503")
            return "ok"

        with mock.patch.object(common.time, "sleep"):
            self.assertEqual(
                common.retry_call(transient_then_ok, max_retries=2),
                "ok",
            )
        self.assertEqual(len(transient_calls), 2)

        permanent_calls = []

        def missing_model():
            permanent_calls.append(1)
            raise common.ProviderHTTPError(404, "HTTP 404")

        with self.assertRaises(common.ProviderHTTPError):
            common.retry_call(missing_model, max_retries=5)
        self.assertEqual(len(permanent_calls), 1)

    def test_model_exchange_log_keeps_reported_usage(self):
        model_exchange_log.clear_events()
        model_exchange_log.log_response(
            "gemini",
            "test",
            "{}",
            usage={
                "input_tokens": 100,
                "output_tokens": 20,
                "cache_tokens": 10,
                "thinking_tokens": 5,
            },
        )
        event = model_exchange_log.get_events()[0]
        self.assertEqual(event["usage"]["input_tokens"], 100)
        self.assertEqual(event["usage"]["thinking_tokens"], 5)


class PipelineTests(unittest.TestCase):
    @staticmethod
    def _job_state():
        return {
            "total": 0,
            "processed": 0,
            "failed": 0,
            "current_file": "",
            "finished": False,
            "error": None,
            "warning": None,
            "cancel": False,
            "log": [],
        }

    @staticmethod
    def _settings(excel_path, batch_size=2, workers=2):
        return {
            "model_priority": [
                {"provider": "gemini", "model": "gemini-test"}
            ],
            "providers": {
                "gemini": {"api_key": "test", "model": "gemini-test"}
            },
            "batch_size": batch_size,
            "parallel_workers": workers,
            "request_timeout_seconds": 10,
            "max_image_size_mb": 0.2,
            "max_attempts_per_model": 1,
            "max_output_tokens_per_image": 512,
            "gemini_media_resolution": "medium",
            "caravan_names": ["کاروان الف"],
            "main_prompt": "",
            "excel_path": excel_path,
        }

    def test_compression_is_persisted_and_first_batch_starts_early(self):
        import app as app_module

        with tempfile.TemporaryDirectory() as folder:
            for index in range(4):
                Image.effect_noise((900, 700), 40).convert("RGB").save(
                    os.path.join(folder, f"photo-{index}.png")
                )
            excel_path = os.path.join(folder, "db.xlsx")
            job_id = "pipeline-test"
            app_module.JOBS[job_id] = self._job_state()
            app_module.JOB_CANCEL_EVENTS[job_id] = threading.Event()

            first_ocr_started = threading.Event()
            third_image_saw_ocr = []
            batch_sizes = []
            original_prepare = image_preprocessor.prepare_image

            def tracked_prepare(*args, **kwargs):
                if kwargs.get("sequence") == 2:
                    third_image_saw_ocr.append(
                        first_ocr_started.wait(timeout=2)
                    )
                return original_prepare(*args, **kwargs)

            def fake_ocr(_settings, batch, cancel_event=None):
                batch_sizes.append(len(batch))
                first_ocr_started.set()
                return {
                    image.image_id: {
                        **common.postprocess_record(
                            valid_raw(image.image_id),
                            caravan_names=["کاروان الف"],
                        ),
                        "model_used": "gemini / gemini-test",
                    }
                    for image in batch
                }

            with mock.patch.object(
                app_module.image_preprocessor,
                "prepare_image",
                side_effect=tracked_prepare,
            ), mock.patch.object(
                app_module.llm_providers,
                "run_ocr_batch_with_fallback",
                side_effect=fake_ocr,
            ):
                app_module.run_job(
                    job_id,
                    folder,
                    self._settings(excel_path),
                    {},
                )

            job = app_module.JOBS.pop(job_id)
            self.assertTrue(job["finished"])
            self.assertIsNone(job["error"])
            self.assertEqual(job["processed"], 4)
            self.assertEqual(sorted(batch_sizes), [2, 2])
            self.assertEqual(third_image_saw_ocr, [True])
            compressed_folder = job["compressed_folder"]
            self.assertTrue(
                os.path.commonpath([compressed_folder, folder]) == folder
            )
            self.assertEqual(
                len([
                    name for name in os.listdir(compressed_folder)
                    if name.endswith(".jpg")
                ]),
                4,
            )
            table = excel_manager.read_sheet_as_table(
                excel_path, excel_manager.SHEET_PEOPLE
            )
            filename_index = table["headers"].index(
                excel_manager.HEADER_FILENAME
            )
            for row, record_id in zip(table["rows"], table["row_ids"]):
                self.assertTrue(str(row[filename_index]).endswith(".jpg"))
                opened_path = excel_manager.get_person_image_path(
                    excel_path, record_id
                )
                self.assertEqual(
                    os.path.dirname(opened_path), compressed_folder
                )

    def test_credit_exhaustion_stops_new_batches(self):
        import app as app_module

        with tempfile.TemporaryDirectory() as folder:
            for index in range(6):
                Image.new("RGB", (300, 200), "white").save(
                    os.path.join(folder, f"photo-{index}.jpg")
                )
            excel_path = os.path.join(folder, "db.xlsx")
            job_id = "credit-test"
            app_module.JOBS[job_id] = self._job_state()
            app_module.JOB_CANCEL_EVENTS[job_id] = threading.Event()
            calls = []

            def no_credit(_settings, batch, cancel_event=None):
                calls.append(batch[0].image_id)
                raise common.CreditExhausted("insufficient credit balance")

            with mock.patch.object(
                app_module.llm_providers,
                "run_ocr_batch_with_fallback",
                side_effect=no_credit,
            ):
                app_module.run_job(
                    job_id,
                    folder,
                    self._settings(excel_path, batch_size=1, workers=1),
                    {},
                )

            job = app_module.JOBS.pop(job_id)
            self.assertTrue(job["finished"])
            self.assertTrue(job["credit_exhausted"])
            self.assertIn("فوراً متوقف", job["error"])
            self.assertLess(len(calls), 6)
            self.assertEqual(job["processed"], 0)


class NativeViewerTests(unittest.TestCase):
    def test_non_image_extension_is_never_launched(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "not-an-image.exe")
            with open(path, "wb") as output:
                output.write(b"MZ")
            with mock.patch.object(native_dialogs.sys, "platform", "win32"), \
                 mock.patch.object(
                     native_dialogs.os, "startfile", create=True
                 ) as startfile:
                with self.assertRaises(ValueError):
                    native_dialogs.open_with_default_app(path)
            startfile.assert_not_called()

    def test_windows_default_app_is_used_for_image(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "person.jpg")
            Image.new("RGB", (10, 10), "white").save(path)
            with mock.patch.object(native_dialogs.sys, "platform", "win32"), \
                 mock.patch.object(
                     native_dialogs.os, "startfile", create=True
                 ) as startfile:
                native_dialogs.open_with_default_app(path)
            startfile.assert_called_once_with(os.path.normpath(path))


class ConfigMigrationTests(unittest.TestCase):
    def test_old_single_provider_settings_are_migrated(self):
        old_path = config.CONFIG_PATH
        try:
            with tempfile.TemporaryDirectory() as folder:
                config.CONFIG_PATH = os.path.join(folder, "settings.json")
                with open(config.CONFIG_PATH, "w", encoding="utf-8") as output:
                    json.dump(
                        {"llm_provider": "openai", "max_retries": 7},
                        output,
                    )
                settings = config.load_settings()
                self.assertEqual(settings["provider_priority"], ["openai"])
                self.assertEqual(
                    settings["model_priority"],
                    [{"provider": "openai", "model": "gpt-4o"}],
                )
                self.assertEqual(settings["max_attempts_per_model"], 7)
                self.assertEqual(
                    settings["active_extraction_fields"],
                    list(ocr_fields.DEFAULT_ACTIVE_FIELDS),
                )
        finally:
            config.CONFIG_PATH = old_path

    def test_untouched_legacy_default_prompt_is_migrated_only_by_fingerprint(self):
        old_path = config.CONFIG_PATH
        old_fingerprints = set(config._BUNDLED_PROMPT_SHA256)
        legacy_prompt = "legacy bundled prompt"
        try:
            with tempfile.TemporaryDirectory() as folder:
                config.CONFIG_PATH = os.path.join(folder, "settings.json")
                config._BUNDLED_PROMPT_SHA256 = {
                    config.hashlib.sha256(
                        legacy_prompt.encode("utf-8")
                    ).hexdigest()
                }
                with open(config.CONFIG_PATH, "w", encoding="utf-8") as output:
                    json.dump({"main_prompt": legacy_prompt}, output)
                self.assertEqual(config.load_settings()["main_prompt"], "")

                with open(config.CONFIG_PATH, "w", encoding="utf-8") as output:
                    json.dump({"main_prompt": legacy_prompt + " customized"}, output)
                self.assertEqual(
                    config.load_settings()["main_prompt"],
                    legacy_prompt + " customized",
                )
        finally:
            config.CONFIG_PATH = old_path
            config._BUNDLED_PROMPT_SHA256 = old_fingerprints

    def test_reset_preserves_session_secret_and_removes_custom_settings(self):
        old_path = config.CONFIG_PATH
        try:
            with tempfile.TemporaryDirectory() as folder:
                config.CONFIG_PATH = os.path.join(folder, "settings.json")
                config.save_settings({
                    "flask_secret_key": "keep-me",
                    "batch_size": 19,
                    "providers": {
                        "gemini": {
                            "api_key": "remove-me",
                            "model": "gemini-test",
                        }
                    },
                })
                reset = config.reset_settings()
                self.assertEqual(reset["flask_secret_key"], "keep-me")
                self.assertEqual(
                    reset["batch_size"], config.DEFAULT_SETTINGS["batch_size"]
                )
                self.assertEqual(
                    reset["providers"]["gemini"]["api_key"], ""
                )
        finally:
            config.CONFIG_PATH = old_path


class WindowsInstallerTests(unittest.TestCase):
    def _read(self, filename):
        project_root = os.path.dirname(os.path.dirname(__file__))
        with open(
            os.path.join(project_root, filename),
            "r",
            encoding="utf-8",
        ) as source:
            return source.read()

    def test_dispatcher_and_python_versions_cover_windows_7_through_11(self):
        dispatcher = self._read("install_or_update.bat")
        modern = self._read("install_or_update_modern.bat")
        legacy = self._read("install_or_update_win7.bat")
        runner = self._read("run.bat")

        self.assertIn('/C:"6.1."', dispatcher)
        self.assertIn('/C:"6.2."', dispatcher)
        self.assertIn('/C:"6.3."', modern)
        self.assertIn("python-3.11.9-amd64.exe", modern)
        self.assertIn("python-3.12.10-amd64.exe", modern)
        self.assertIn("python-3.8.10-amd64.exe", legacy)
        self.assertIn(r'set "INSTALL_DIR=C:\IDOcrApp"', runner)
        self.assertIn(r"%INSTALL_DIR%\.venv\Scripts\python.exe", runner)
        self.assertIn("google_drive_token.json", modern)
        self.assertIn("_ai_id_ocr_drive", modern)
        self.assertIn("google_drive_token.json", legacy)


class RoleManagerTests(unittest.TestCase):
    def test_custom_role_lifecycle_and_admin_critical_permissions(self):
        old_path = role_manager.ROLES_PATH
        try:
            with tempfile.TemporaryDirectory() as folder:
                role_manager.ROLES_PATH = os.path.join(folder, "roles.json")
                ok, message = role_manager.create_role(
                    "reviewer",
                    "بازبین",
                    ["view_people", "edit_people"],
                )
                self.assertTrue(ok, message)
                self.assertTrue(role_manager.has_permission(
                    "reviewer", "edit_people"
                ))
                ok, message = role_manager.update_role(
                    "admin", "مدیر", ["view_people"]
                )
                self.assertTrue(ok, message)
                self.assertTrue(role_manager.has_permission(
                    "admin", "manage_roles"
                ))
                self.assertTrue(role_manager.has_permission(
                    "admin", "manage_users"
                ))
                ok, message = role_manager.delete_role("reviewer")
                self.assertTrue(ok, message)
                self.assertFalse(role_manager.role_exists("reviewer"))
        finally:
            role_manager.ROLES_PATH = old_path


class TableFilterJavascriptTests(unittest.TestCase):
    def test_persian_search_and_empty_selection_filter_rows_correctly(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js برای تست منطق مستقل فیلتر در دسترس نیست")
        project_root = os.path.dirname(os.path.dirname(__file__))
        asset_path = os.path.join(
            project_root, "static", "table_filters.js"
        )
        script = f"""
const assert = require('assert');
const filters = require({json.dumps(asset_path)});
const rows = [
  {{cells: ['علی', '۱۲۳۴', 'تهران']}},
  {{cells: ['علي', '5678', 'قم']}},
  {{cells: ['زهرا', '', 'مشهد']}},
];
assert.strictEqual(filters.normalizeSearchText('ك ي ۱۲٣'), 'ک ی 123');
assert.strictEqual(filters.uniqueValues(rows, 0).length, 2);
const aliKey = filters.filterKey('علی');
assert.strictEqual(
  filters.filterRows(rows, {{0: new Set([aliKey])}}, '').length,
  2
);
assert.strictEqual(
  filters.filterRows(rows, {{}}, '۱۲۳۴').length,
  1
);
assert.strictEqual(
  filters.filterRows(rows, {{0: new Set()}}, '').length,
  0
);
"""
        result = subprocess.run(
            [node, "-e", script],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class SecurityRegressionTests(unittest.TestCase):
    @staticmethod
    def _signed_in_client(role="admin", csrf_token="test-token"):
        import app as app_module

        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["username"] = "security-test"
            session["role"] = role
            session["csrf_token"] = csrf_token
        return app_module, client

    def test_api_key_is_not_rendered_and_csp_nonce_matches(self):
        app_module, client = self._signed_in_client()
        settings = config.load_settings()
        settings["providers"]["gemini"]["api_key"] = (
            "super-secret-api-key-9xY7"
        )
        with mock.patch.object(
            app_module.users, "users_exist", return_value=True
        ), mock.patch.object(
            app_module.users, "get_user_role", return_value="admin"
        ), mock.patch.object(
            app_module.config, "load_settings", return_value=settings
        ):
            response = client.get("/")

        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertNotIn("super-secret-api-key-9xY7", html)
        self.assertIn("9xY7", html)
        csp = response.headers["Content-Security-Policy"]
        nonce_match = re.search(r"script-src 'self' 'nonce-([^']+)'", csp)
        self.assertIsNotNone(nonce_match)
        self.assertIn(
            f'nonce="{nonce_match.group(1)}"',
            html,
        )
        script_directive = next(
            directive
            for directive in csp.split(";")
            if directive.strip().startswith("script-src")
        )
        self.assertNotIn("'unsafe-inline'", script_directive)
        self.assertIn('name="imageSource"', html)
        self.assertIn('value="google_drive"', html)
        self.assertIn('id="driveFolder"', html)
        self.assertNotIn("bestGeminiHours", html)
        self.assertNotIn("ساعت‌های سریع‌تر Gemini", html)

    def test_drive_folder_check_uses_remote_source_without_token_exposure(self):
        app_module, client = self._signed_in_client()
        remote_image = image_sources.SourceImage(
            source_key="drive:1AbCdEfGhIjKlMnOpQrStUvWxYz",
            filename="person.jpg",
            local_path="",
            size=1200,
            modified_time="2026-07-28T08:00:00Z",
            original_reference=(
                "https://drive.google.com/file/d/"
                "1AbCdEfGhIjKlMnOpQrStUvWxYz/view"
            ),
        )
        listing = image_sources.SourceListing(
            source_type="google_drive",
            reference="1FolderAbCdEfGhIjKlMn",
            display_name="مدارک Drive",
            images=(remote_image,),
        )
        with mock.patch.object(
            app_module.users, "users_exist", return_value=True
        ), mock.patch.object(
            app_module.users, "get_user_role", return_value="admin"
        ), mock.patch.object(
            app_module.image_sources,
            "list_images",
            return_value=listing,
        ) as source_list, mock.patch.object(
            app_module.excel_manager,
            "get_existing_records",
            return_value={"person.jpg": {"first_name": "علی"}},
        ):
            response = client.post(
                "/check_folder",
                json={
                    "source_type": "google_drive",
                    "drive_folder": listing.reference,
                },
                headers={"X-CSRF-Token": "test-token"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["source_name"], "مدارک Drive")
        self.assertEqual(payload["total"], 1)
        self.assertEqual(
            payload["duplicates"][0]["source_key"],
            remote_image.source_key,
        )
        source_list.assert_called_once_with(
            "google_drive", listing.reference
        )

    def test_balance_api_has_no_best_hour_payload(self):
        app_module, client = self._signed_in_client()
        with mock.patch.object(
            app_module.users, "users_exist", return_value=True
        ), mock.patch.object(
            app_module.users, "get_user_role", return_value="admin"
        ):
            response = client.get("/api/balance")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("best_gemini_hours", response.get_json())

    def test_dashboard_javascript_and_icon_references_are_valid(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js برای بررسی JavaScript در دسترس نیست")
        app_module, client = self._signed_in_client()
        with mock.patch.object(
            app_module.users, "users_exist", return_value=True
        ), mock.patch.object(
            app_module.users, "get_user_role", return_value="admin"
        ):
            response = client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        scripts = re.findall(
            r"<script[^>]*>(.*?)</script>", html, flags=re.DOTALL
        )
        self.assertEqual(len(scripts), 1)
        checked = subprocess.run(
            [node, "--check", "-"],
            input=scripts[0],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(checked.returncode, 0, checked.stderr)

        project_root = os.path.dirname(os.path.dirname(__file__))
        with open(
            os.path.join(project_root, "static", "icons.svg"),
            "r",
            encoding="utf-8",
        ) as source:
            icon_source = source.read()
        defined = set(re.findall(r'<symbol id="([^"]+)"', icon_source))
        referenced = set(re.findall(
            r"/static/icons\.svg#([^\"']+)", html
        ))
        self.assertTrue(referenced)
        self.assertEqual(referenced - defined, set())

    def test_csrf_blocks_state_change_and_valid_token_allows_it(self):
        app_module, client = self._signed_in_client()
        with mock.patch.object(
            app_module.users, "users_exist", return_value=True
        ), mock.patch.object(
            app_module.users, "get_user_role", return_value="admin"
        ), mock.patch.object(
            app_module.config, "reset_settings"
        ) as reset:
            rejected = client.post("/api/settings/reset", json={})
            accepted = client.post(
                "/api/settings/reset",
                json={},
                headers={"X-CSRF-Token": "test-token"},
            )

        self.assertEqual(rejected.status_code, 403)
        self.assertEqual(accepted.status_code, 200)
        reset.assert_called_once_with()

    def test_untrusted_host_is_rejected_before_route_execution(self):
        app_module, client = self._signed_in_client()
        with mock.patch.object(
            app_module.users, "users_exist", return_value=True
        ):
            response = client.get("/", headers={"Host": "attacker.example"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("Host", response.get_data(as_text=True))

    def test_monitor_role_cannot_delete_people(self):
        app_module, client = self._signed_in_client(role="monitor")
        with mock.patch.object(
            app_module.users, "users_exist", return_value=True
        ), mock.patch.object(
            app_module.users, "get_user_role", return_value="monitor"
        ), mock.patch.object(
            app_module.excel_manager, "delete_person_record"
        ) as delete:
            response = client.delete(
                "/api/table/people/arbitrary-id",
                headers={"X-CSRF-Token": "test-token"},
            )

        self.assertEqual(response.status_code, 403)
        delete.assert_not_called()

    def test_summary_footer_column_chooser_and_shift_selection_are_rendered(self):
        app_module, client = self._signed_in_client()
        with mock.patch.object(
            app_module.users, "users_exist", return_value=True
        ), mock.patch.object(
            app_module.users, "get_user_role", return_value="admin"
        ):
            summary = client.get("/view/summary")
            people = client.get("/view/people")

        self.assertEqual(summary.status_code, 200)
        summary_html = summary.get_data(as_text=True)
        self.assertIn("جمع افراد مطابق فیلتر", summary_html)
        self.assertIn('id="columnChoices"', summary_html)
        self.assertIn("updateSummaryTotal(filtered)", summary_html)

        self.assertEqual(people.status_code, 200)
        people_html = people.get_data(as_text=True)
        self.assertIn("event.shiftKey", people_html)
        self.assertIn('id="bulkDeleteBtn"', people_html)
        self.assertIn("/static/table_filters.js", people_html)
        self.assertIn('id="activeFilterBar"', people_html)
        self.assertIn("Set خالی یک فیلتر معتبر است", people_html)


if __name__ == "__main__":
    unittest.main()
