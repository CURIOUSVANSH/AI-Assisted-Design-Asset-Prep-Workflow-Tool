"""Command-line entry point for the design asset preparation workflow."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from asset_workflow.pipeline import (
    WorkflowConfigError,
    create_demo_assets,
    load_config,
    process_batch,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Prepare a folder of image assets and log review metrics."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config.json"),
        help="Path to the workflow JSON config (default: config.json).",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Create a small local demo batch before processing it.",
    )
    args = parser.parse_args()

    try:
        config = load_config(args.config)
        if args.demo:
            create_demo_assets(config.input_dir)
        summary = process_batch(config)
    except (WorkflowConfigError, OSError, json.JSONDecodeError) as exc:
        print(f"Workflow could not start: {exc}", file=sys.stderr)
        return 2

    print(f"Processed {summary['total_items']} items.")
    print(
        "Pass rate: "
        f"{summary['pass_rate_percent']:.1f}% "
        f"({summary['passed']} pass, {summary['needs_tweak']} needs_tweak, "
        f"{summary['failed']} failed)"
    )
    print(
        "Automated time: "
        f"{summary['automated_seconds']:.2f}s; estimated manual baseline: "
        f"{summary['manual_baseline_seconds']:.0f}s; estimated remaining "
        f"fix-up: {summary['estimated_manual_fixup_seconds']:.0f}s"
    )
    print(
        "Batch runtime before report writing: "
        f"{summary['batch_runtime_seconds_before_report_write']:.2f}s"
    )
    print(f"Summary: {config.output_dir / 'summary_report.txt'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
