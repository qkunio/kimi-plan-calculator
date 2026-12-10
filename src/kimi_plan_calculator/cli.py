"""Command-line entry point for daily measurement, artifact persistence, and report rendering."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .auth import resolve_credentials
from .chart import render_7d_trend_chart
from .client import DEFAULT_API_BASE, DEFAULT_MODEL, KimiDirectClient
from .probe import ProbeConfig, run_measurement
from .report import REPO_URL, render_report, should_show_chart
from .storage import load_history, save_measurement


def _cmd_measure(args: argparse.Namespace) -> int:
    rotated_out = Path(args.rotated_token_out) if args.rotated_token_out else None
    creds = resolve_credentials(rotated_token_out=rotated_out)

    with KimiDirectClient(creds, base_url=args.api_base, model=args.model) as client:
        run = run_measurement(client, ProbeConfig())

    data_dir = Path(args.data_dir)
    entry, history, daily_path = save_measurement(data_dir, run, plan_label=args.plan_label)

    chart_path: Path | None = None
    if should_show_chart(history):
        chart_path = render_7d_trend_chart(history, Path(args.chart_out))

    report_text = render_report(history, repo_url=args.repo_url)
    if args.report_out:
        out_p = Path(args.report_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        with out_p.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(report_text)

    meta = {
        "date": entry.date,
        "daily_json": str(daily_path),
        "history_days": len(history),
        "show_chart": chart_path is not None,
        "chart_path": str(chart_path) if chart_path else None,
        "is_clean": entry.is_clean,
        "lp_feasible": entry.lp_feasible,
        "max_abs_residual_bp": entry.max_abs_residual_bp,
        "rotated_refresh_token": bool(creds.rotated_refresh_token),
    }
    if args.meta_out:
        meta_p = Path(args.meta_out)
        meta_p.parent.mkdir(parents=True, exist_ok=True)
        meta_p.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(report_text)
    print("\n--- Measurement Meta ---", file=sys.stderr)
    print(json.dumps(meta, ensure_ascii=False, indent=2), file=sys.stderr)
    return 0


def _cmd_render(args: argparse.Namespace) -> int:
    history = load_history(Path(args.data_dir))
    if not history:
        print("Error: data/history.json is empty.", file=sys.stderr)
        return 1

    chart_path: Path | None = None
    if should_show_chart(history):
        chart_path = render_7d_trend_chart(history, Path(args.chart_out))

    report_text = render_report(
        history,
        repo_url=args.repo_url,
        image_key=args.image_key or None,
    )
    if args.report_out:
        out_p = Path(args.report_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        with out_p.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(report_text)

    print(report_text)
    if chart_path:
        print(f"\nChart saved to: {chart_path}", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kimi-plan-calculator",
        description="Measure Kimi Code subscription quota unit prices and render Feishu reports.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_meas = sub.add_parser("measure", help="Run live measurement, store daily data, render report & chart")
    p_meas.add_argument("--data-dir", default="data")
    p_meas.add_argument("--chart-out", default="charts/latest_7d.png")
    p_meas.add_argument("--report-out", default="out/report.md")
    p_meas.add_argument("--meta-out", default="out/meta.json")
    p_meas.add_argument("--rotated-token-out", default=None)
    p_meas.add_argument("--plan-label", default=os.getenv("KIMI_PLAN_LABEL", "Pro199新套餐"))
    p_meas.add_argument("--model", default=DEFAULT_MODEL)
    p_meas.add_argument("--api-base", default=DEFAULT_API_BASE)
    p_meas.add_argument("--repo-url", default=os.getenv("REPO_URL", REPO_URL))
    p_meas.set_defaults(func=_cmd_measure)

    p_ren = sub.add_parser("render", help="Render report & 7-day chart from stored history.json")
    p_ren.add_argument("--data-dir", default="data")
    p_ren.add_argument("--chart-out", default="charts/latest_7d.png")
    p_ren.add_argument("--report-out", default="out/report.md")
    p_ren.add_argument("--image-key", default=None)
    p_ren.add_argument("--repo-url", default=os.getenv("REPO_URL", REPO_URL))
    p_ren.set_defaults(func=_cmd_render)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
