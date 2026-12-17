# AI-Assisted Design & Asset Prep Workflow Tool

![Python](https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white)
![GitHub](https://img.shields.io/badge/Open_Source-181717?style=for-the-badge&logo=github&logoColor=white)

Put image files in an input folder, choose the output rules, and prepare the whole batch with one command. The tool saves resized images and a report that identifies files a person should review.

> **What “AI-assisted” means here:** this version does not use a generative AI model or understand written prompts. It applies deterministic image rules locally; it does not make creative decisions or replace designer review.

## 1. Set it up

Install Python 3.10 or later. Open a terminal in this project folder (the folder containing `main.py`) and check Python:

```powershell
python --version
```

### Windows (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### macOS or Linux

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
```

These commands create an isolated Python environment and install Pillow. Run commands with that environment's Python; activation is optional. Once Pillow is installed, image processing runs locally.

The examples below show PowerShell commands. On macOS or Linux, replace `.\.venv\Scripts\python.exe` with `./.venv/bin/python`.

## 2. Try the included sample input

Run the end-to-end demo:

```powershell
.\.venv\Scripts\python.exe main.py --demo
```

The demo creates these **eight sample files** in `input/sample_assets/`, then processes them using [config.json](./config.json):

| Sample file | What it demonstrates |
|---|---|
| `product_square.png` | Square PNG artwork with letters drawn into the image. |
| `product_square_duplicate.png` | A byte-identical copy, to demonstrate duplicate detection. |
| `landscape_banner.jpg` | Wide JPEG artwork with letters drawn into the image. |
| `portrait_poster.webp` | Portrait WebP artwork with letters drawn into the image. |
| `transparent_logo.png` | Transparent PNG artwork. |
| `badge_bitmap.bmp` | BMP input. |
| `print_sample.tiff` | TIFF input. |
| `intentionally_corrupt.png` | Deliberately invalid file, to demonstrate batch error handling. |

On a clean sample folder the expected statuses are 2 `pass`, 5 `needs_tweak`, and 1 `failed`. The failed row is intentional; the duplicate and geometry review tags are intentional too. `--demo` overwrites only these named sample files—it does not delete other files in that folder.

The demo creates image files without needing a downloaded dataset. Images are illustrative test art, not finished campaign designs.

## 3. Use your own images

1. Create a folder such as `input/summer_campaign`.
2. Copy your images into it. You can also use subfolders.
3. Choose one of the example configurations in [`examples/`](./examples/), or edit [config.json](./config.json).
4. Change the config's `input_dir` to your folder and set an output folder that is separate from the input.
5. Run the command for your chosen task in the next section.
6. Review the generated images and `workflow_log.csv`.

All paths in a config are resolved relative to that config file. For example, in `examples/product_square.json`, set:

```json
"input_dir": "../input/summer_campaign",
"output_dir": "../output/summer_campaign_square"
```

Do not put the output folder inside the input folder. The default example configs read `input/sample_assets/`; change `input_dir` before using them on your own assets.

## 4. Choose a task and run its command

Run each command from the project folder. Every example processes the same sample input folder and writes to its own output folder. For your own images, first change that example's `input_dir` as described above.

### A. Keep the whole image; make square product assets

Use `contain` to preserve the entire image and add background padding when needed. This is the safer option when a crop could remove part of a product, logo, or design.

```powershell
.\.venv\Scripts\python.exe main.py --config examples/product_square.json
```

Settings: 1080 × 1080 PNG on white, in `output/product_square/`.

### B. Fill a square canvas with a center crop

Use `cover` when the canvas must be completely filled and cropping is acceptable. Check every result because the tool cannot tell whether the crop cuts off important content.

```powershell
.\.venv\Scripts\python.exe main.py --config examples/social_cover.json
```

Settings: 1080 × 1080 JPEG in `output/social_cover/`. The `cover_center` value controls one shared crop focus for the batch: `[0.5, 0.5]` is centered, `[0, 0.5]` biases left, and `[1, 0.5]` biases right.

### C. Prepare vertical story/poster assets

```powershell
.\.venv\Scripts\python.exe main.py --config examples/story_portrait.json
```

Settings: 1080 × 1920 PNG in `output/story_portrait/`. It uses `contain`, so the whole image stays visible and unused space is filled with the configured dark background.

### D. Convert a batch to WebP

```powershell
.\.venv\Scripts\python.exe main.py --config examples/webp_export.json
```

Settings: 800 × 800 WebP in `output/webp_export/`. You can change the target dimensions and fit mode in that example config.

### E. Add the same text label to each image

```powershell
.\.venv\Scripts\python.exe main.py --config examples/text_overlay_windows.json
```

This example adds “NEW ARRIVAL” near the bottom of every prepared image and writes PNGs to `output/text_overlay/`. It uses the Arial font at `C:/Windows/Fonts/arial.ttf`, which is available on many Windows installations. If that path does not exist on your computer (including on macOS/Linux), edit `font_path` to point to a local `.ttf` or `.otf` font file you are licensed to use.

The overlay repeats the same text on every image. It does not create per-image captions, automatically wrap text, add a contrast panel, or check brand rules. Every overlay is marked `needs_tweak` for visual review.

### F. Run the default configuration

```powershell
.\.venv\Scripts\python.exe main.py
```

This uses `config.json`: 512 × 512 PNG, `contain`, and the configured background/prefix. Use this when you have edited the default config for your own batch.

## 5. What input types and text can it handle?

Supported image inputs: **PNG, JPG/JPEG, WebP, BMP, and TIFF**. Outputs can be **PNG, JPEG, or WebP**. The batch scans subfolders by default and preserves their relative folder structure in the output.

The demo artwork contains a few baked-in letters to show that regular image text is resized as part of the image. To add new letters, use the optional text overlay above. A `.txt`, Word, PDF, PSD, AI, SVG, or layered design file is **not** converted as input artwork; unsupported files are logged as `failed` while image files continue processing.

## 6. Understand the output

Each output folder contains the prepared images plus:

- **`workflow_log.csv`** — one row per input file, with item ID, relative source/output paths, duplicate reference, status, automated time, estimated fix-up time, and notes/failure tags.
- **`summary_report.txt`** — readable totals and common review/failure modes.
- **`summary_report.json`** — the same summary in a machine-readable format.

Status meanings:

- **`pass`** — no implemented review rule fired. This is not a visual approval.
- **`needs_tweak`** — inspect the image; an aspect mismatch, crop, enlargement, duplicate, color-profile, or text-overlay rule requested review.
- **`failed`** — this file could not be processed; the rest of the batch continues.

The pass rate counts only `pass` rows. The manual baseline and fix-up times are estimates from the config, not measured designer timings. Estimated time saved is manual baseline minus automated item time minus estimated fix-up time; it can be negative. `batch_runtime_seconds_before_report_write` includes scanning and processing but not report-writing time.

Every run replaces the CSV and summary with the latest run. Existing output images that are not rewritten are **not** automatically deleted. For a clean delivery, choose a new output folder or remove old results yourself.

## 7. Customize settings

Open the config you plan to use and edit its existing values:

| Setting | What it changes |
|---|---|
| `input_dir`, `output_dir` | Source and destination folders. |
| `recursive` | Include subfolders (`true` by default). |
| `target.width`, `target.height` | Output canvas dimensions; maximum 100 megapixels. |
| `output_format` | `PNG`, `JPEG`, or `WEBP`. |
| `fit` | `contain` preserves all source pixels; `cover` crops to fill. |
| `cover_center` | Shared `[x, y]` crop focus for `cover`, each number from 0 to 1. |
| `background` | Three RGB values from 0 to 255; used for padding and transparency flattening. |
| `filename_prefix` | Prefix added to each output filename. |
| `detect_exact_duplicates` | Find byte-for-byte identical files using SHA-256 (`true` by default). |
| `manual_baseline_seconds` | Your estimated manual work per input file. |
| `estimated_fixup_seconds` | Your estimated human review/fix-up time for note tags. |

JPEG output uses quality 92. Embedded ICC profiles are converted to sRGB; missing profiles are assumed to already be sRGB. Transparency is flattened onto the configured background.

## 8. Test the project

Run the automated tests:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

On macOS or Linux, run:

```bash
./.venv/bin/python -m unittest discover -s tests -v
```

Use a config file at another path:

```powershell
.\.venv\Scripts\python.exe main.py --config ".\examples\product_square.json"
```

## Troubleshooting

- **Input folder does not exist:** create the folder named by `input_dir`, or fix the path in the config.
- **`No module named PIL`:** install the dependency with `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`.
- **Invalid config:** check JSON commas/quotes, supported `fit`/format values, positive integer dimensions, and any text-overlay font path.
- **Unexpected crop:** switch `fit` to `contain`, or adjust `cover_center` and run the crop example again.
- **Slow duplicate detection:** set `detect_exact_duplicates` to `false` for large batches where exact-file matching is not needed.

## Honest limitations

The workflow runs locally after Pillow is installed; it does not upload images or call an AI service. It does not understand a natural-language request, generate designs, remove backgrounds, or decide if an asset is attractive, readable, on-brand, or ready to publish. Cropping is geometric, not subject-aware. Duplicate matching finds exact file copies only, not visually similar images. Text placement is fixed and requires review. This is an image utility CLI—not a desktop design editor or a print color-management system.

Use the prepared images as a first pass and have a person approve the final assets.

## License

This project is released under the [MIT License](./LICENSE).

👨‍💻 Author
Vansh Panchal

High-school student exploring programming, technology, economics, and interdisciplinary problem-solving.

Always learning. Always experimenting.

Built as an independent learning project.

