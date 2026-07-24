import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from openpyxl import Workbook, load_workbook
from PIL import Image

import config
import excel_manager
import image_preprocessor
import llm_providers
from llm_providers import common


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

    def test_api_keys_are_redacted_from_errors(self):
        secret = "sk-super-secret"
        redacted = common.redact_secret(
            f"request to https://example.test?key={secret} failed", secret
        )
        self.assertNotIn(secret, redacted)
        self.assertIn("[API_KEY_REDACTED]", redacted)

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


class ImagePreprocessorTests(unittest.TestCase):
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
            pillow_heif.from_pillow(
                Image.new("RGB", (320, 200), "white")
            ).save(source, quality=90)
            data, width, height, _quality = (
                image_preprocessor.convert_to_jpeg_bytes(source, 100_000)
            )
            self.assertTrue(data.startswith(b"\xff\xd8"))
            self.assertLessEqual(len(data), 100_000)
            self.assertEqual((width, height), (320, 200))


class ExcelManagerTests(unittest.TestCase):
    def _record(self, source_path):
        raw = common.postprocess_record(
            valid_raw("unused"), caravan_names=["کاروان الف"]
        )
        return {
            **raw,
            "model_used": "gemini / gemini-test",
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
            migrated = load_workbook(excel_path)
            headers = [cell.value for cell in migrated[excel_manager.SHEET_PEOPLE][1]]
            self.assertIn(excel_manager.HEADER_RECORD_ID, headers)
            migrated.close()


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
                self.assertEqual(settings["max_attempts_per_model"], 7)
        finally:
            config.CONFIG_PATH = old_path


if __name__ == "__main__":
    unittest.main()
