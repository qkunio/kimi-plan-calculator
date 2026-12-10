"""7-day trend chart generator for Kimi Code token quota unit prices."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib import font_manager

from .storage import HistoryEntry


def _configure_cjk_font() -> None:
    preferred = [
        "Noto Sans CJK SC",
        "Noto Sans CJK TC",
        "Source Han Sans SC",
        "WenQuanYi Zen Hei",
        "Microsoft YaHei",
        "SimHei",
        "PingFang SC",
        "Hiragino Sans GB",
        "DejaVu Sans",
    ]
    available = {f.name for f in font_manager.fontManager.ttflist}
    chosen = [name for name in preferred if name in available]
    if not chosen:
        chosen = ["DejaVu Sans"]
    plt.rcParams["font.sans-serif"] = chosen
    plt.rcParams["axes.unicode_minus"] = False


def render_7d_trend_chart(
    history: list[HistoryEntry],
    output_path: Path,
    *,
    max_days: int = 7,
) -> Optional[Path]:
    """Render a 3-panel 7-day trend PNG (Input / Cache Read / Output unit prices).

    Each panel plots 5h quota consumption (%/1M tokens) on the left axis (with LP
    error band if available) and monthly quota consumption (%/1M tokens) on the right
    axis so any shrinkage in either window is immediately visible.
    """
    if len(history) < 2:
        return None

    _configure_cjk_font()
    recent = history[-max_days:]
    dates = [e.date[5:] for e in recent]  # MM-DD
    x = list(range(len(recent)))

    fig, axes = plt.subplots(3, 1, figsize=(8.6, 8.0), sharex=True, dpi=180)
    fig.patch.set_facecolor("#FFFFFF")

    plan_label = recent[-1].plan_label
    model = recent[-1].model
    fig.suptitle(
        f"Kimi Code ({plan_label} · {model}) 近{len(recent)}日单价趋势\n"
        "单价越高 = 同样1M Token消耗越多额度（即额度缩水）",
        fontsize=12.5,
        fontweight="bold",
        y=0.97,
        color="#111827",
    )

    specs = [
        (
            "输入单价 (Input)",
            [e.input_5h_pct for e in recent],
            [e.input_month_pct for e in recent],
            "input",
            "#2563EB",
            "#93C5FD",
            "{:.2f}%",
        ),
        (
            "缓存读取单价 (Cache Read)",
            [e.cache_5h_pct for e in recent],
            [e.cache_month_pct for e in recent],
            "cache_read",
            "#059669",
            "#6EE7B7",
            "{:.3f}%",
        ),
        (
            "输出单价 (Output)",
            [e.output_5h_pct for e in recent],
            [e.output_month_pct for e in recent],
            "output",
            "#DC2626",
            "#FCA5A5",
            "{:.2f}%",
        ),
    ]

    for ax, (title, y_5h, y_month, bound_key, color, band_color, fmt) in zip(axes, specs):
        ax.set_facecolor("#F9FAFB")
        ax.grid(True, linestyle="--", alpha=0.35, color="#9CA3AF")
        ax.spines["top"].set_visible(False)

        # LP feasible error band if available for all points
        lows, highs = [], []
        has_bounds = True
        for e in recent:
            b = (e.lp_bounds_5h or {}).get(bound_key)
            if b and "low_pct" in b and "high_pct" in b:
                lows.append(b["low_pct"])
                highs.append(b["high_pct"])
            else:
                has_bounds = False
                break
        if has_bounds:
            ax.fill_between(x, lows, highs, color=band_color, alpha=0.28, label="5h 量化误差界")

        l1 = ax.plot(
            x,
            y_5h,
            marker="o",
            linewidth=2.2,
            markersize=6,
            color=color,
            label="5h额度 (%/1M)",
            zorder=4,
        )
        ax.set_ylabel("5h额度 (%/1M)", color=color, fontsize=9.5, fontweight="bold")
        ax.tick_params(axis="y", labelcolor=color, labelsize=9)
        ax.set_title(title, loc="left", fontsize=10.5, fontweight="bold", color="#1F2937", pad=6)

        # Annotate 5h values neatly above points
        y_min, y_max = min(y_5h), max(y_5h)
        span = max(y_max - y_min, y_max * 0.15, 1e-4)
        ax.set_ylim(max(0.0, y_min - span * 0.45), y_max + span * 0.6)
        for xi, yi in zip(x, y_5h):
            ax.annotate(
                fmt.format(yi),
                (xi, yi),
                textcoords="offset points",
                xytext=(0, 7),
                ha="center",
                fontsize=8.2,
                color=color,
                fontweight="bold",
            )

        # Secondary axis for monthly quota consumption
        valid_month = [(xi, ym) for xi, ym in zip(x, y_month) if ym is not None]
        handles = list(l1)
        if valid_month:
            ax2 = ax.twinx()
            ax2.spines["top"].set_visible(False)
            xm, ym_vals = zip(*valid_month)
            l2 = ax2.plot(
                xm,
                ym_vals,
                marker="s",
                linestyle="--",
                linewidth=1.5,
                markersize=4.5,
                color="#6B7280",
                alpha=0.85,
                label="月额度 (%/1M)",
                zorder=3,
            )
            ax2.set_ylabel("月额度 (%/1M)", color="#4B5563", fontsize=9)
            ax2.tick_params(axis="y", labelcolor="#4B5563", labelsize=8.5)
            m_min, m_max = min(ym_vals), max(ym_vals)
            m_span = max(m_max - m_min, m_max * 0.15, 1e-4)
            ax2.set_ylim(max(0.0, m_min - m_span * 0.45), m_max + m_span * 0.6)
            handles.extend(l2)

        labels = [h.get_label() for h in handles]
        ax.legend(handles, labels, loc="upper left", fontsize=8, frameon=True, facecolor="#FFFFFF", framealpha=0.85)

    axes[-1].set_xticks(x)
    axes[-1].set_xticklabels(dates, fontsize=9.5)
    axes[-1].set_xlabel("测量日期 (UTC+8)", fontsize=9.5, color="#374151")

    fig.tight_layout(rect=[0, 0.01, 1, 0.91])
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=180)
    plt.close(fig)
    return output_path
