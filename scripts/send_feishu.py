#!/usr/bin/env python3
"""Send the daily Kimi Code quota report (and 7-day trend chart) via official lark-cli."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from kimi_plan_calculator.report import REPO_URL, render_report, should_show_chart
from kimi_plan_calculator.storage import load_history


def _lark_bin() -> str:
    for candidate in ("lark-cli", "lark-cli.cmd", "lark-cli.exe"):
        found = shutil.which(candidate)
        if found:
            return found
    raise RuntimeError("lark-cli not found in PATH. Install via: npm install -g @larksuite/cli")


def _run_lark(args: list[str], *, stdin_text: str | None = None) -> str:
    cmd = [_lark_bin(), *args]
    proc = subprocess.run(
        cmd,
        input=stdin_text,
        text=True,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"lark-cli failed (exit {proc.returncode}): {' '.join(cmd)}\n"
            f"STDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
        )
    return proc.stdout


def _extract_image_key(raw_json: str) -> str:
    payload = json.loads(raw_json)
    key = payload.get("image_key") or (payload.get("data") or {}).get("image_key")
    if not key:
        raise RuntimeError(f"lark-cli im images create did not return image_key: {raw_json[:300]}")
    return str(key)


def main() -> int:
    parser = argparse.ArgumentParser(description="Deliver daily report to Feishu group using lark-cli.")
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--chart-path", default="charts/latest_7d.png")
    parser.add_argument("--report-out", default="out/report_feishu.md")
    parser.add_argument("--chat-id", default=os.getenv("FEISHU_CHAT_ID", ""))
    parser.add_argument("--identity", default=os.getenv("FEISHU_IDENTITY", "bot"), choices=["bot", "user"])
    parser.add_argument("--repo-url", default=os.getenv("REPO_URL", REPO_URL))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not args.chat_id:
        raise RuntimeError("FEISHU_CHAT_ID is required (pass --chat-id or set FEISHU_CHAT_ID).")

    history = load_history(Path(args.data_dir))
    if not history:
        raise RuntimeError("data/history.json is empty; run `kimi-plan-calculator measure` first.")

    image_key: str | None = None
    chart_file = Path(args.chart_path)
    if should_show_chart(history) and chart_file.exists():
        # lark-cli requires cwd-relative paths for local files
        rel_chart = os.path.relpath(chart_file.resolve(), Path.cwd().resolve()).replace("\\", "/")
        if args.dry_run:
            print(f"[dry-run] Would upload chart: {rel_chart}")
            image_key = "img_dry_run_placeholder"
        else:
            upload_out = _run_lark([
                "im", "images", "create",
                "--as", args.identity,
                "--data", '{"image_type":"message"}',
                "--file", f"image={rel_chart}",
                "--format", "json",
            ])
            image_key = _extract_image_key(upload_out)
            print(f"Uploaded trend chart to Feishu: image_key={image_key}")

    report_md = render_report(history, repo_url=args.repo_url, image_key=image_key)
    report_path = Path(args.report_out)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report_md, encoding="utf-8", newline="\n")

    rel_report = os.path.relpath(report_path.resolve(), Path.cwd().resolve()).replace("\\", "/")
    send_cmd = [
        "im", "+messages-send",
        "--as", args.identity,
        "--chat-id", args.chat_id,
        "--markdown", f"@{rel_report}",
        "--format", "json",
    ]
    if args.dry_run:
        send_cmd.append("--dry-run")

    send_out = _run_lark(send_cmd)
    print(send_out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
