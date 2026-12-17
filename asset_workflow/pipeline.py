"""Image batch preparation and honest per-item workflow metrics."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import tempfile
import time
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from PIL import Image, ImageCms, ImageDraw, ImageFont, ImageOps
except ImportError as exc:  # pragma: no cover - depends on environment setup
    raise ImportError(
        "Pillow is required. Install project dependencies with "
        "`python -m pip install -r requirements.txt`."
    ) from exc


class WorkflowConfigError(ValueError):
    """Raised when workflow configuration is invalid."""


@dataclass(frozen=True)
class TextOverlay:
    text: str
    font_path: Path
    font_size: int
    color: tuple[int, int, int]
    position: str
    padding: int


@dataclass(frozen=True)
class WorkflowConfig:
    input_dir: Path
    output_dir: Path
    width: int
    height: int
    recursive: bool
    output_format: str
    fit: str
    background: tuple[int, int, int]
    cover_center: tuple[float, float]
    filename_prefix: str
    text_overlay: TextOverlay | None
    detect_exact_duplicates: bool
    manual_baseline_seconds: float
    fixup_seconds: dict[str, float]


LOG_FIELDS = (
    "item_id",
    "filename",
    "output_filename",
    "duplicate_of",
    "status",
    "automated_runtime_seconds",
    "estimated_manual_fixup_seconds",
    "failure_or_notes_tag",
)


def _resolve_from_config(config_path: Path, value: str) -> Path:
    resolved = Path(value)
    if not resolved.is_absolute():
        resolved = config_path.parent / resolved
    return resolved.resolve()


def load_config(config_path: Path) -> WorkflowConfig:
    """Read and validate the JSON config, resolving paths beside that file."""
    config_path = config_path.resolve()
    try:
        raw: dict[str, Any] = json.loads(config_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise WorkflowConfigError(f"Cannot read config '{config_path}': {exc}") from exc
    except json.JSONDecodeError as exc:
        raise WorkflowConfigError(f"Invalid JSON in '{config_path}': {exc}") from exc

    try:
        if not isinstance(raw, dict):
            raise ValueError("top-level config must be an object")
        target = raw["target"]
        if not isinstance(target, dict):
            raise ValueError("target must be an object")
        dimensions = (target["width"], target["height"])
        if any(not isinstance(value, int) or isinstance(value, bool) for value in dimensions):
            raise ValueError("target dimensions must be integers")
        width, height = dimensions
        if width <= 0 or height <= 0:
            raise ValueError("target dimensions must be positive")
        if width * height > 100_000_000:
            raise ValueError("target canvas must not exceed 100 megapixels")

        output_format = str(raw.get("output_format", "PNG")).upper()
        if output_format not in {"PNG", "JPEG", "WEBP"}:
            raise ValueError("output_format must be PNG, JPEG, or WEBP")

        fit = str(raw.get("fit", "contain")).lower()
        if fit not in {"contain", "cover"}:
            raise ValueError("fit must be contain or cover")

        recursive = raw.get("recursive", True)
        if not isinstance(recursive, bool):
            raise ValueError("recursive must be true or false")

        background_values = raw.get("background", [255, 255, 255])
        if (
            not isinstance(background_values, list)
            or len(background_values) != 3
            or any(
                not isinstance(channel, int)
                or isinstance(channel, bool)
                or not 0 <= channel <= 255
                for channel in background_values
            )
        ):
            raise ValueError("background must be three integer RGB channels from 0 to 255")

        cover_center_raw = raw.get("cover_center", [0.5, 0.5])
        if (
            not isinstance(cover_center_raw, list)
            or len(cover_center_raw) != 2
            or any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or not 0 <= value <= 1
                for value in cover_center_raw
            )
        ):
            raise ValueError("cover_center must contain two numbers between 0 and 1")
        cover_center = (float(cover_center_raw[0]), float(cover_center_raw[1]))

        text_overlay_raw = raw.get("text_overlay")
        text_overlay: TextOverlay | None = None
        if text_overlay_raw is not None:
            if not isinstance(text_overlay_raw, dict):
                raise ValueError("text_overlay must be an object")
            text = text_overlay_raw.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("text_overlay.text must be a non-empty string")
            font_path_value = text_overlay_raw.get("font_path")
            if not isinstance(font_path_value, str) or not font_path_value.strip():
                raise ValueError("text_overlay.font_path must point to a TrueType/OpenType font file")
            font_path = _resolve_from_config(config_path, font_path_value)
            if not font_path.is_file():
                raise ValueError(f"text overlay font does not exist: {font_path}")
            font_size = text_overlay_raw.get("font_size", 32)
            padding = text_overlay_raw.get("padding", 24)
            if (
                not isinstance(font_size, int)
                or isinstance(font_size, bool)
                or font_size <= 0
                or not isinstance(padding, int)
                or isinstance(padding, bool)
                or padding < 0
            ):
                raise ValueError("text_overlay.font_size must be positive and padding non-negative integers")
            text_color = text_overlay_raw.get("color", [255, 255, 255])
            if (
                not isinstance(text_color, list)
                or len(text_color) != 3
                or any(
                    not isinstance(channel, int)
                    or isinstance(channel, bool)
                    or not 0 <= channel <= 255
                    for channel in text_color
                )
            ):
                raise ValueError("text_overlay.color must be three integer RGB channels from 0 to 255")
            position = text_overlay_raw.get("position", "bottom_center")
            valid_positions = {
                "top_left", "top_center", "top_right",
                "center",
                "bottom_left", "bottom_center", "bottom_right",
            }
            if position not in valid_positions:
                raise ValueError(f"text_overlay.position must be one of {sorted(valid_positions)}")
            text_overlay = TextOverlay(
                text=text,
                font_path=font_path,
                font_size=font_size,
                color=tuple(text_color),
                position=position,
                padding=padding,
            )

        detect_exact_duplicates = raw.get("detect_exact_duplicates", True)
        if not isinstance(detect_exact_duplicates, bool):
            raise ValueError("detect_exact_duplicates must be true or false")

        baseline_value = raw.get("manual_baseline_seconds", 180)
        if isinstance(baseline_value, bool):
            raise ValueError("manual_baseline_seconds must be a non-negative number")
        baseline = float(baseline_value)
        if not math.isfinite(baseline) or baseline < 0:
            raise ValueError("manual_baseline_seconds must be a non-negative number")

        fixup_raw = raw.get("estimated_fixup_seconds", {})
        if not isinstance(fixup_raw, dict):
            raise ValueError("estimated_fixup_seconds must be an object")
        if any(isinstance(seconds, bool) for seconds in fixup_raw.values()):
            raise ValueError("fix-up estimates must be non-negative numbers")
        fixup_seconds = {str(tag): float(seconds) for tag, seconds in fixup_raw.items()}
        if any(not math.isfinite(seconds) or seconds < 0 for seconds in fixup_seconds.values()):
            raise ValueError("fix-up estimates must be non-negative numbers")

        input_dir = _resolve_from_config(config_path, str(raw["input_dir"]))
        output_dir = _resolve_from_config(config_path, str(raw["output_dir"]))
        if input_dir == output_dir or input_dir in output_dir.parents:
            raise ValueError("output_dir must not be the same as or inside input_dir")

        prefix = str(raw.get("filename_prefix", "")).strip()
        if Path(prefix).name != prefix or any(char in prefix for char in '<>:"/\\|?*'):
            raise ValueError("filename_prefix must not contain path separators or reserved characters")

        return WorkflowConfig(
            input_dir=input_dir,
            output_dir=output_dir,
            width=width,
            height=height,
            recursive=recursive,
            output_format=output_format,
            fit=fit,
            background=tuple(background_values),
            cover_center=cover_center,
            filename_prefix=prefix,
            text_overlay=text_overlay,
            detect_exact_duplicates=detect_exact_duplicates,
            manual_baseline_seconds=baseline,
            fixup_seconds=fixup_seconds,
        )
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise WorkflowConfigError(f"Invalid workflow config: {exc}") from exc


def _output_extension(output_format: str) -> str:
    return {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}[output_format]


def _safe_stem(stem: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    cleaned = cleaned or "asset"
    if cleaned.upper() in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(
        r"(COM|LPT)[1-9]", cleaned, re.IGNORECASE
    ):
        cleaned = f"asset_{cleaned}"
    return cleaned


def _assign_output_names(
    input_files: list[Path], config: WorkflowConfig, extension: str
) -> dict[Path, str]:
    """Preserve subfolders and disambiguate normalized names without overwriting."""
    relative_paths = {path: path.relative_to(config.input_dir) for path in input_files}
    stems = {
        path: relative_paths[path].with_name(
            f"{config.filename_prefix}{_safe_stem(path.stem)}"
        )
        for path in input_files
    }
    collisions: dict[str, list[Path]] = {}
    for path, relative_stem in stems.items():
        collisions.setdefault(relative_stem.as_posix().casefold(), []).append(path)

    names: dict[Path, str] = {}
    used: set[str] = set()
    for path in input_files:
        relative_stem = stems[path]
        if len(collisions[relative_stem.as_posix().casefold()]) > 1:
            digest = hashlib.sha256(relative_paths[path].as_posix().encode("utf-8")).hexdigest()[:8]
            relative_stem = relative_stem.with_name(f"{relative_stem.name}_{digest}")
        candidate = relative_stem.with_name(f"{relative_stem.name}{extension}")
        candidate_key = candidate.as_posix().casefold()
        if candidate_key in used:
            raise WorkflowConfigError(f"Unable to create a unique output name for '{path.name}'")
        used.add(candidate_key)
        names[path] = candidate.as_posix()
    return names


_SRGB_PROFILE = ImageCms.createProfile("sRGB")
_SRGB_ICC = ImageCms.ImageCmsProfile(_SRGB_PROFILE).tobytes()


def _convert_to_srgb(image: Image.Image) -> tuple[Image.Image, list[str]]:
    image = ImageOps.exif_transpose(image)
    notes: list[str] = []
    rgba = image.convert("RGBA")
    alpha = rgba.getchannel("A")
    rgb = rgba.convert("RGB")
    embedded_profile = image.info.get("icc_profile")
    if embedded_profile:
        try:
            source_profile = ImageCms.ImageCmsProfile(io.BytesIO(embedded_profile))
            rgb = ImageCms.profileToProfile(
                rgb,
                source_profile,
                _SRGB_PROFILE,
                outputMode="RGB",
            )
        except (OSError, TypeError, ValueError, ImageCms.PyCMSError):
            notes.append("icc_profile_invalid")
    rgb.putalpha(alpha)
    return rgb, notes


def _prepare_image(image: Image.Image, config: WorkflowConfig) -> tuple[Image.Image, list[str]]:
    image, notes = _convert_to_srgb(image)
    source_width, source_height = image.size
    if source_width <= 0 or source_height <= 0:
        raise ValueError("image has invalid dimensions")

    source_ratio = source_width / source_height
    target_ratio = config.width / config.height
    aspect_mismatch = abs(source_ratio - target_ratio) / target_ratio > 0.05
    scale = max(config.width / source_width, config.height / source_height) if config.fit == "cover" else min(
        config.width / source_width, config.height / source_height
    )
    if aspect_mismatch:
        notes.append("crop_review" if config.fit == "cover" else "aspect_mismatch")
    if scale > 2:
        notes.append("upscale_review")

    image = image.convert("RGBA")
    if config.fit == "cover":
        prepared = ImageOps.fit(
            image,
            (config.width, config.height),
            method=Image.Resampling.LANCZOS,
            centering=config.cover_center,
        )
        canvas = Image.new("RGB", prepared.size, config.background)
        canvas.paste(prepared, mask=prepared.getchannel("A"))
        result = canvas
    else:
        image.thumbnail((config.width, config.height), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (config.width, config.height), (*config.background, 255))
        canvas.alpha_composite(image, ((config.width - image.width) // 2, (config.height - image.height) // 2))
        result = canvas.convert("RGB")

    return result, notes


def _apply_text_overlay(
    image: Image.Image, overlay: TextOverlay
) -> tuple[Image.Image, list[str]]:
    font = ImageFont.truetype(str(overlay.font_path), overlay.font_size)
    width, height = image.size
    positions = {
        "top_left": (overlay.padding, overlay.padding, "lt"),
        "top_center": (width / 2, overlay.padding, "mt"),
        "top_right": (width - overlay.padding, overlay.padding, "rt"),
        "center": (width / 2, height / 2, "mm"),
        "bottom_left": (overlay.padding, height - overlay.padding, "lb"),
        "bottom_center": (width / 2, height - overlay.padding, "mb"),
        "bottom_right": (width - overlay.padding, height - overlay.padding, "rb"),
    }
    x, y, anchor = positions[overlay.position]
    draw = ImageDraw.Draw(image)
    bounds = draw.textbbox((x, y), overlay.text, font=font, anchor=anchor)
    if bounds[0] < 0 or bounds[1] < 0 or bounds[2] > width or bounds[3] > height:
        return image, ["text_overflow"]
    draw.text((x, y), overlay.text, font=font, fill=overlay.color, anchor=anchor)
    return image, ["text_overlay_review"]


def _write_outputs(output_dir: Path, rows: list[dict[str, Any]], summary: dict[str, Any]) -> None:
    log_path = output_dir / "workflow_log.csv"
    with log_path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=LOG_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    with (output_dir / "summary_report.json").open("w", encoding="utf-8") as report_file:
        json.dump(summary, report_file, indent=2)
        report_file.write("\n")

    common_modes = ", ".join(
        f"{tag} ({count})" for tag, count in summary["most_common_failure_modes"].items()
    ) or "none"
    report = (
        "Asset workflow summary\n"
        "======================\n"
        f"Total items: {summary['total_items']}\n"
        f"Pass rate: {summary['pass_rate_percent']:.1f}% "
        f"({summary['passed']} pass, {summary['needs_tweak']} needs_tweak, "
        f"{summary['failed']} failed)\n"
        f"Automated runtime: {summary['automated_seconds']:.2f} seconds\n"
        f"Batch runtime before report writing: {summary['batch_runtime_seconds_before_report_write']:.2f} seconds\n"
        f"Estimated manual baseline: {summary['manual_baseline_seconds']:.2f} seconds\n"
        f"Estimated remaining manual fix-up: {summary['estimated_manual_fixup_seconds']:.2f} seconds\n"
        f"Estimated time saved: {summary['estimated_time_saved_seconds']:.2f} seconds\n"
        f"Most common failure/review modes: {common_modes}\n"
        "\n"
        "Estimates are configurable planning values, not measured designer timings. "
        "Review generated assets before delivery.\n"
    )
    (output_dir / "summary_report.txt").write_text(report, encoding="utf-8")


def process_batch(config: WorkflowConfig) -> dict[str, Any]:
    """Transform configured input files, recording failures without stopping the batch."""
    batch_started = time.perf_counter()
    if not config.input_dir.is_dir():
        raise WorkflowConfigError(f"Input folder does not exist: {config.input_dir}")
    config.output_dir.mkdir(parents=True, exist_ok=True)

    candidates = config.input_dir.rglob("*") if config.recursive else config.input_dir.iterdir()
    input_files = sorted(
        (path for path in candidates if path.is_file()),
        key=lambda path: (
            len(path.relative_to(config.input_dir).parts),
            path.relative_to(config.input_dir).as_posix().casefold(),
        ),
    )
    rows: list[dict[str, Any]] = []
    mode_counts: dict[str, int] = {}
    duplicate_owners: dict[str, tuple[str, str]] = {}
    extension = _output_extension(config.output_format)
    output_names = _assign_output_names(input_files, config, extension)

    for item_index, source_path in enumerate(input_files, start=1):
        started = time.perf_counter()
        output_filename = output_names[source_path]
        relative_filename = source_path.relative_to(config.input_dir).as_posix()
        status = "pass"
        tags: list[str] = []
        fixup_seconds = 0.0
        duplicate_of = ""
        temporary_output: Path | None = None
        stage = "input"
        try:
            content_hash = ""
            if config.detect_exact_duplicates:
                digest = hashlib.sha256()
                with source_path.open("rb") as source_file:
                    for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
                        digest.update(chunk)
                content_hash = digest.hexdigest()
                if content_hash in duplicate_owners:
                    duplicate_of = duplicate_owners[content_hash][0]
                else:
                    duplicate_owners[content_hash] = (
                        f"{item_index:04d}",
                        relative_filename,
                    )

            if source_path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}:
                status = "failed"
                tags.append("unsupported_format")
                fixup_seconds = config.fixup_seconds.get("unsupported_format", 0.0)
            else:
                with warnings.catch_warnings():
                    warnings.simplefilter("error", Image.DecompressionBombWarning)
                    with Image.open(source_path) as source_image:
                        source_image.verify()
                    with Image.open(source_path) as source_image:
                        stage = "processing"
                        prepared, tags = _prepare_image(source_image, config)
                        if config.text_overlay is not None:
                            prepared, text_tags = _apply_text_overlay(prepared, config.text_overlay)
                            tags.extend(text_tags)
                        save_options: dict[str, Any] = {}
                        if config.output_format == "JPEG":
                            save_options["quality"] = 92
                            save_options["optimize"] = True
                        save_options["icc_profile"] = _SRGB_ICC
                        stage = "output"
                        destination = config.output_dir / Path(output_filename)
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        with tempfile.NamedTemporaryFile(
                            dir=destination.parent,
                            suffix=extension,
                            prefix=".asset-workflow-",
                            delete=False,
                        ) as temporary_file:
                            temporary_output = Path(temporary_file.name)
                        prepared.save(temporary_output, format=config.output_format, **save_options)
                        os.replace(temporary_output, destination)
                        temporary_output = None
                    if tags:
                        status = "needs_tweak"
                        fixup_seconds = sum(config.fixup_seconds.get(tag, 0.0) for tag in tags)
                    if duplicate_of:
                        tags.append("duplicate_content")
                        status = "needs_tweak"
                        fixup_seconds += config.fixup_seconds.get("duplicate_content", 0.0)
        except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            status = "failed"
            error_tag = {
                "input": "unreadable_image",
                "processing": "processing_error",
                "output": "output_write_error",
            }[stage]
            tags = [error_tag]
            fixup_seconds = config.fixup_seconds.get(error_tag, 0.0)
            # Keep the error explicit in the notes without including a traceback that aborts the batch.
            tags.append(f"detail_{type(exc).__name__.lower()}")
        finally:
            if temporary_output is not None:
                try:
                    temporary_output.unlink(missing_ok=True)
                except OSError:
                    status = "failed"
                    tags.append("temporary_file_cleanup_error")
                    fixup_seconds += config.fixup_seconds.get("temporary_file_cleanup_error", 0.0)

        runtime = time.perf_counter() - started
        for tag in tags:
            if not tag.startswith("detail_"):
                mode_counts[tag] = mode_counts.get(tag, 0) + 1
        rows.append(
            {
                "item_id": f"{item_index:04d}",
                "filename": relative_filename,
                "output_filename": output_filename if status != "failed" else "",
                "duplicate_of": duplicate_of,
                "status": status,
                "automated_runtime_seconds": f"{runtime:.6f}",
                "estimated_manual_fixup_seconds": f"{fixup_seconds:.2f}",
                "failure_or_notes_tag": ";".join(tags),
            }
        )
        print(
            f"[{item_index}/{len(input_files)}] {relative_filename}: "
            f"{status} ({';'.join(tags) or 'ok'})"
        )

    passed = sum(row["status"] == "pass" for row in rows)
    needs_tweak = sum(row["status"] == "needs_tweak" for row in rows)
    failed = sum(row["status"] == "failed" for row in rows)
    total = len(rows)
    automated_seconds = sum(float(row["automated_runtime_seconds"]) for row in rows)
    estimated_fixup = sum(float(row["estimated_manual_fixup_seconds"]) for row in rows)
    manual_baseline = total * config.manual_baseline_seconds
    summary = {
        "total_items": total,
        "passed": passed,
        "needs_tweak": needs_tweak,
        "failed": failed,
        "pass_rate_percent": (passed / total * 100) if total else 0.0,
        "automated_seconds": automated_seconds,
        "batch_runtime_seconds_before_report_write": time.perf_counter() - batch_started,
        "manual_baseline_seconds": manual_baseline,
        "estimated_manual_fixup_seconds": estimated_fixup,
        "estimated_time_saved_seconds": manual_baseline - automated_seconds - estimated_fixup,
        "most_common_failure_modes": dict(
            sorted(mode_counts.items(), key=lambda entry: (-entry[1], entry[0]))
        ),
    }
    _write_outputs(config.output_dir, rows, summary)
    return summary


def create_demo_assets(input_dir: Path) -> None:
    """Create deterministic samples in every supported raster format plus edge cases."""
    input_dir.mkdir(parents=True, exist_ok=True)

    square = Image.new("RGB", (480, 480), "#f2e9dc")
    draw = ImageDraw.Draw(square)
    draw.rounded_rectangle((160, 70, 320, 390), radius=36, fill="#e07a5f")
    draw.rectangle((185, 125, 295, 270), fill="#f4f1de")
    draw.ellipse((205, 50, 275, 120), fill="#3d405b")
    draw.text((178, 420), "PRODUCT A-104", fill="#3d405b")
    square.save(input_dir / "product_square.png")

    wide = Image.new("RGB", (720, 360), "#81b29a")
    draw = ImageDraw.Draw(wide)
    draw.ellipse((430, 35, 690, 295), fill="#f2cc8f")
    draw.rounded_rectangle((55, 60, 310, 300), radius=32, fill="#3d405b")
    draw.text((90, 160), "BANNER 01", fill="#ffffff")
    wide.save(input_dir / "landscape_banner.jpg", quality=94)

    logo = Image.new("RGBA", (420, 180), (0, 0, 0, 0))
    draw = ImageDraw.Draw(logo)
    draw.ellipse((20, 30, 140, 150), fill="#e07a5f")
    draw.ellipse((54, 64, 106, 116), fill="#f2e9dc")
    draw.rounded_rectangle((160, 42, 400, 138), radius=20, fill="#3d405b")
    draw.text((194, 82), "NORTH STAR", fill="#ffffff")
    logo.save(input_dir / "transparent_logo.png")

    portrait = Image.new("RGB", (300, 540), "#f4f1de")
    draw = ImageDraw.Draw(portrait)
    draw.rectangle((34, 36, 266, 504), fill="#81b29a")
    draw.ellipse((80, 90, 220, 230), fill="#e07a5f")
    draw.text((72, 434), "PORTRAIT ART", fill="#3d405b")
    portrait.save(input_dir / "portrait_poster.webp", quality=90)

    badge = Image.new("RGB", (360, 360), "#f2cc8f")
    draw = ImageDraw.Draw(badge)
    draw.ellipse((42, 42, 318, 318), fill="#3d405b")
    draw.text((118, 166), "BADGE", fill="#ffffff")
    badge.save(input_dir / "badge_bitmap.bmp")

    print_sample = Image.new("RGB", (600, 360), "#d8e2dc")
    draw = ImageDraw.Draw(print_sample)
    draw.rectangle((28, 28, 572, 332), outline="#3d405b", width=8)
    draw.text((72, 150), "TIFF SAMPLE - LANDSCAPE", fill="#3d405b")
    print_sample.save(input_dir / "print_sample.tiff")

    square.save(input_dir / "product_square_duplicate.png")
    (input_dir / "intentionally_corrupt.png").write_bytes(b"not a real PNG")
