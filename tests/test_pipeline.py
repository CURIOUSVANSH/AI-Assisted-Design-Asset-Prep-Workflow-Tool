from __future__ import annotations

import csv
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

from asset_workflow.pipeline import (
    WorkflowConfigError,
    create_demo_assets,
    load_config,
    process_batch,
)


class PipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.input_dir = self.root / "input"
        self.output_dir = self.root / "output"
        self.input_dir.mkdir()
        self.config_path = self.root / "config.json"
        self.config_path.write_text(
            json.dumps(
                {
                    "input_dir": "input",
                    "output_dir": "output",
                    "target": {"width": 100, "height": 100},
                    "output_format": "PNG",
                    "fit": "contain",
                    "background": [255, 255, 255],
                    "filename_prefix": "out_",
                    "manual_baseline_seconds": 120,
                    "estimated_fixup_seconds": {
                        "aspect_mismatch": 15,
                        "unreadable_image": 30,
                        "unsupported_format": 30,
                    },
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_batch_continues_after_corrupt_and_unsupported_files(self) -> None:
        Image.new("RGB", (100, 100), "red").save(self.input_dir / "square.png")
        Image.new("RGB", (200, 100), "blue").save(self.input_dir / "wide.png")
        (self.input_dir / "broken.png").write_bytes(b"bad image data")
        (self.input_dir / "notes.txt").write_text("not an image", encoding="utf-8")

        summary = process_batch(load_config(self.config_path))

        self.assertEqual(summary["total_items"], 4)
        self.assertEqual(summary["passed"], 1)
        self.assertEqual(summary["needs_tweak"], 1)
        self.assertEqual(summary["failed"], 2)
        self.assertEqual(summary["most_common_failure_modes"]["aspect_mismatch"], 1)
        with (self.output_dir / "workflow_log.csv").open(newline="", encoding="utf-8") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual([row["status"] for row in rows], ["failed", "failed", "pass", "needs_tweak"])
        self.assertTrue((self.output_dir / "out_square.png").is_file())
        self.assertFalse((self.output_dir / "out_broken.png").exists())
        with Image.open(self.output_dir / "out_wide.png") as output_image:
            self.assertEqual(output_image.size, (100, 100))
            self.assertEqual(output_image.getpixel((50, 0)), (255, 255, 255))

    def test_demo_assets_cover_supported_formats_and_edge_cases(self) -> None:
        create_demo_assets(self.input_dir)

        extensions = {path.suffix.lower() for path in self.input_dir.iterdir()}
        self.assertEqual(
            extensions,
            {".bmp", ".jpg", ".png", ".tiff", ".webp"},
        )
        self.assertEqual(
            (self.input_dir / "product_square.png").read_bytes(),
            (self.input_dir / "product_square_duplicate.png").read_bytes(),
        )
        self.assertEqual(
            (self.input_dir / "intentionally_corrupt.png").read_bytes(),
            b"not a real PNG",
        )
        for image_path in self.input_dir.iterdir():
            if image_path.name == "intentionally_corrupt.png":
                continue
            with Image.open(image_path) as image:
                image.verify()

    def test_sanitized_filename_collisions_get_stable_distinct_outputs(self) -> None:
        Image.new("RGB", (20, 20), "red").save(self.input_dir / "brand mark.png")
        Image.new("RGB", (20, 20), "blue").save(self.input_dir / "brand_mark.jpg")

        process_batch(load_config(self.config_path))

        with (self.output_dir / "workflow_log.csv").open(newline="", encoding="utf-8") as file:
            rows = list(csv.DictReader(file))
        outputs = [row["output_filename"] for row in rows]
        self.assertEqual(len(outputs), len(set(name.casefold() for name in outputs)))
        self.assertTrue(all((self.output_dir / name).is_file() for name in outputs))

    def test_recursive_batch_preserves_subfolders_and_marks_exact_duplicates(self) -> None:
        original = self.input_dir / "icon.png"
        Image.new("RGB", (100, 100), "purple").save(original)
        nested_dir = self.input_dir / "campaign" / "icons"
        nested_dir.mkdir(parents=True)
        shutil.copyfile(original, nested_dir / "icon.png")

        summary = process_batch(load_config(self.config_path))

        self.assertEqual(summary["total_items"], 2)
        with (self.output_dir / "workflow_log.csv").open(newline="", encoding="utf-8") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual(rows[0]["filename"], "icon.png")
        self.assertEqual(rows[1]["filename"], "campaign/icons/icon.png")
        self.assertEqual(rows[0]["status"], "pass")
        self.assertEqual(rows[1]["status"], "needs_tweak")
        self.assertEqual(rows[1]["duplicate_of"], "0001")
        self.assertTrue((self.output_dir / "campaign" / "icons" / "out_icon.png").is_file())
        self.assertTrue((self.output_dir / "out_icon.png").is_file())

    def test_cover_center_can_shift_crop_toward_subject(self) -> None:
        source = Image.new("RGB", (200, 100), "blue")
        ImageDraw.Draw(source).rectangle((0, 0, 49, 99), fill="red")
        source.save(self.input_dir / "wide.png")
        data = json.loads(self.config_path.read_text(encoding="utf-8"))
        data["fit"] = "cover"
        data["cover_center"] = [0.0, 0.5]
        self.config_path.write_text(json.dumps(data), encoding="utf-8")

        process_batch(load_config(self.config_path))

        with Image.open(self.output_dir / "out_wide.png") as output_image:
            self.assertEqual(output_image.getpixel((25, 50)), (255, 0, 0))

    def test_optional_text_overlay_is_applied_and_flagged_for_review(self) -> None:
        fonts_dir = Path(os.environ.get("WINDIR", "C:\\Windows")) / "Fonts"
        font_files = list(fonts_dir.glob("*.ttf"))
        if not font_files:
            self.skipTest("No system TrueType font is available for this test")
        Image.new("RGB", (100, 100), "white").save(self.input_dir / "plain.png")
        data = json.loads(self.config_path.read_text(encoding="utf-8"))
        data["text_overlay"] = {
            "text": "Review",
            "font_path": str(font_files[0]),
            "font_size": 18,
            "color": [0, 0, 0],
            "position": "bottom_center",
            "padding": 8,
        }
        self.config_path.write_text(json.dumps(data), encoding="utf-8")

        summary = process_batch(load_config(self.config_path))

        self.assertEqual(summary["needs_tweak"], 1)
        with (self.output_dir / "workflow_log.csv").open(newline="", encoding="utf-8") as file:
            row = next(csv.DictReader(file))
        self.assertIn("text_overlay_review", row["failure_or_notes_tag"])
        with Image.open(self.output_dir / "out_plain.png") as output_image:
            self.assertTrue(output_image.info.get("icc_profile"))
            text_difference = ImageChops.difference(
                output_image.convert("RGB"),
                Image.new("RGB", output_image.size, "white"),
            )
            self.assertIsNotNone(text_difference.getbbox())

    def test_decompression_bomb_warning_becomes_failed_item(self) -> None:
        image_path = self.input_dir / "large.png"
        Image.new("RGB", (20, 20), "green").save(image_path)
        original_limit = Image.MAX_IMAGE_PIXELS
        try:
            Image.MAX_IMAGE_PIXELS = 100
            summary = process_batch(load_config(self.config_path))
        finally:
            Image.MAX_IMAGE_PIXELS = original_limit

        self.assertEqual(summary["failed"], 1)
        with (self.output_dir / "workflow_log.csv").open(newline="", encoding="utf-8") as file:
            row = next(csv.DictReader(file))
        self.assertEqual(row["status"], "failed")
        self.assertIn("unreadable_image", row["failure_or_notes_tag"])

    def test_invalid_target_dimensions_are_rejected(self) -> None:
        data = json.loads(self.config_path.read_text(encoding="utf-8"))
        data["target"]["width"] = 0
        self.config_path.write_text(json.dumps(data), encoding="utf-8")

        with self.assertRaises(WorkflowConfigError):
            load_config(self.config_path)

    def test_fractional_target_dimensions_are_rejected(self) -> None:
        data = json.loads(self.config_path.read_text(encoding="utf-8"))
        data["target"]["width"] = 100.5
        self.config_path.write_text(json.dumps(data), encoding="utf-8")

        with self.assertRaises(WorkflowConfigError):
            load_config(self.config_path)

    def test_empty_batch_writes_valid_zero_summary(self) -> None:
        summary = process_batch(load_config(self.config_path))

        self.assertEqual(summary["total_items"], 0)
        self.assertEqual(summary["pass_rate_percent"], 0)
        self.assertTrue((self.output_dir / "workflow_log.csv").is_file())
        self.assertTrue((self.output_dir / "summary_report.txt").is_file())


if __name__ == "__main__":
    unittest.main()
