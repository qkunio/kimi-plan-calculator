"""Daily Feishu report generator matching the exact group notification template."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .storage import HistoryEntry

REPO_URL = "https://github.com/qkunio/kimi-plan-calculator"

# Thresholds beyond quantization noise:
# - input_5h LP uncertainty is ~+-0.35%, output_5h is ~+-0.8%, combined primary noise <1%.
# - 3.0% threshold prevents false shrinkage alerts from 4-decimal rounding jitter.
PRIMARY_SHRINK_THRESHOLD_PCT = 3.0
MONTH_SHRINK_THRESHOLD_PCT = 6.0
CACHE_SHRINK_THRESHOLD_PCT = 15.0

# Minimum days required before attaching the 7-day trend chart ("前4日不展示")
MIN_DAYS_FOR_CHART = 5


@dataclass(frozen=True)
class ComparisonSummary:
    verdict: str  # "缩水了" | "增加了" | "几乎没有缩水" | "几乎没有膨胀"
    input_5h_change_pct: float
    cache_5h_change_pct: float
    output_5h_change_pct: float
    month_change_pct: Optional[float]
    detail_text: str


def _rel_change_pct(current: float, previous: float) -> float:
    if previous <= 0:
        return 0.0
    return (current - previous) / previous * 100.0


def _fmt_pct(value: Optional[float], decimals: int = 2) -> str:
    if value is None:
        return "N/A"
    return f"{value:.{decimals}f}%"


def _fmt_delta_phrase(label: str, change_pct: float) -> str:
    if change_pct >= 0:
        return f"{label}增加{change_pct:.2f}%"
    return f"{label}减少{abs(change_pct):.2f}%"


def compare_entries(today: HistoryEntry, yesterday: HistoryEntry) -> ComparisonSummary:
    """Compare today's unit quota costs against yesterday's.

    Note on direction:
      - Higher quota cost per 1M tokens (+%) => SAME tokens consume MORE quota => 额度缩水了.
      - Lower quota cost per 1M tokens (-%)  => SAME tokens consume LESS quota => 额度增加了.
    """
    d_in = _rel_change_pct(today.input_5h_pct, yesterday.input_5h_pct)
    d_cache = _rel_change_pct(today.cache_5h_pct, yesterday.cache_5h_pct)
    d_out = _rel_change_pct(today.output_5h_pct, yesterday.output_5h_pct)

    d_month: Optional[float] = None
    if today.input_month_pct is not None and yesterday.input_month_pct is not None and yesterday.input_month_pct > 0:
        d_month = _rel_change_pct(today.input_month_pct, yesterday.input_month_pct)

    # Primary composite cost index from the two highest-SNR signals (input & output 5h)
    primary_avg = (d_in + d_out) / 2.0

    # Determine if any primary metric crossed the significance threshold
    significant_shrink = (
        primary_avg > PRIMARY_SHRINK_THRESHOLD_PCT
        or d_in > PRIMARY_SHRINK_THRESHOLD_PCT
        or d_out > PRIMARY_SHRINK_THRESHOLD_PCT
        or (d_month is not None and d_month > MONTH_SHRINK_THRESHOLD_PCT)
        or d_cache > CACHE_SHRINK_THRESHOLD_PCT
    )
    significant_expand = (
        primary_avg < -PRIMARY_SHRINK_THRESHOLD_PCT
        or d_in < -PRIMARY_SHRINK_THRESHOLD_PCT
        or d_out < -PRIMARY_SHRINK_THRESHOLD_PCT
        or (d_month is not None and d_month < -MONTH_SHRINK_THRESHOLD_PCT)
        or d_cache < -CACHE_SHRINK_THRESHOLD_PCT
    )

    if significant_shrink and not significant_expand:
        verdict = "缩水了"
    elif significant_expand and not significant_shrink:
        verdict = "增加了"
    elif significant_shrink and significant_expand:
        verdict = "缩水了" if primary_avg >= 0 else "增加了"
    else:
        verdict = "几乎没有缩水" if primary_avg >= 0 else "几乎没有膨胀"

    parts = [
        _fmt_delta_phrase("5h输入单价", d_in),
        _fmt_delta_phrase("5h缓存单价", d_cache),
        _fmt_delta_phrase("5h输出单价", d_out),
    ]
    if d_month is not None:
        parts.append(_fmt_delta_phrase("月输入单价", d_month))

    return ComparisonSummary(
        verdict=verdict,
        input_5h_change_pct=d_in,
        cache_5h_change_pct=d_cache,
        output_5h_change_pct=d_out,
        month_change_pct=d_month,
        detail_text="，".join(parts),
    )


def should_show_chart(history: list[HistoryEntry]) -> bool:
    """前4日不展示，第5日及以后展示7日内趋势图。"""
    return len(history) >= MIN_DAYS_FOR_CHART


def render_report(
    history: list[HistoryEntry],
    *,
    repo_url: str = REPO_URL,
    image_key: Optional[str] = None,
) -> str:
    """Render the daily Feishu message text/markdown according to the user's format."""
    if not history:
        raise ValueError("Cannot render report with empty history")

    today = history[-1]
    lines: list[str] = [
        "【今天KimiCode订阅缩水了吗】",
        f"测量（{today.plan_label} · {today.model} · {today.date}）",
        f"输入单价：每1M消耗 {_fmt_pct(today.input_5h_pct, 2)}5h额度，{_fmt_pct(today.input_month_pct, 2)}月额度",
        f"缓存单价：每1M消耗 {_fmt_pct(today.cache_5h_pct, 3)}5h额度，{_fmt_pct(today.cache_month_pct, 3)}月额度",
        f"输出单价：每1M消耗 {_fmt_pct(today.output_5h_pct, 2)}5h额度，{_fmt_pct(today.output_month_pct, 2)}月额度",
    ]

    # Day 1 does NOT display the conclusion line
    if len(history) >= 2:
        prev = history[-2]
        cmp = compare_entries(today, prev)
        lines.append(f"**结论：与昨日相比额度 {cmp.verdict}**（{cmp.detail_text}）")

    if not today.is_clean:
        lines.append("⚠️ 注：本次测量检测到窗口重置或并发用量波动，结果可能含额外误差，详见仓库当日原始记录。")

    # Day 5+ embeds the 7-day trend chart if an uploaded image_key is provided
    if should_show_chart(history) and image_key:
        lines.append("")
        lines.append(f"![7日内趋势图]({image_key})")
        lines.append("")

    lines.append(f"算法：{repo_url} ，欢迎查看代码指出错误")
    return "\n".join(lines)


def render_feishu_post_payload(
    history: list[HistoryEntry],
    *,
    repo_url: str = REPO_URL,
    image_key: Optional[str] = None,
) -> dict:
    """Render Feishu `msg_type=post` content JSON optimized for 话题群 (topic groups).

    In a Feishu topic group, `zh_cn.title` renders as the topic headline, body rows
    render cleanly line-by-line, and Day 5+ embeds the uploaded trend chart image.
    """
    if not history:
        raise ValueError("Cannot render Feishu post with empty history")

    today = history[-1]
    rows: list[list[dict[str, str]]] = [
        [{"tag": "text", "text": f"测量（{today.plan_label} · {today.model} · {today.date}）"}],
        [{"tag": "text", "text": f"输入单价：每1M消耗 {_fmt_pct(today.input_5h_pct, 2)}5h额度，{_fmt_pct(today.input_month_pct, 2)}月额度"}],
        [{"tag": "text", "text": f"缓存单价：每1M消耗 {_fmt_pct(today.cache_5h_pct, 3)}5h额度，{_fmt_pct(today.cache_month_pct, 3)}月额度"}],
        [{"tag": "text", "text": f"输出单价：每1M消耗 {_fmt_pct(today.output_5h_pct, 2)}5h额度，{_fmt_pct(today.output_month_pct, 2)}月额度"}],
    ]

    if len(history) >= 2:
        prev = history[-2]
        cmp = compare_entries(today, prev)
        rows.append([{"tag": "text", "text": f"结论：与昨日相比额度 {cmp.verdict}（{cmp.detail_text}）"}])

    if not today.is_clean:
        rows.append([{"tag": "text", "text": "⚠️ 注：本次测量检测到窗口重置或并发用量波动，结果可能含额外误差，详见仓库当日原始记录。"}])

    if should_show_chart(history) and image_key:
        rows.append([{"tag": "img", "image_key": image_key}])

    rows.append([
        {"tag": "text", "text": "算法："},
        {"tag": "a", "text": repo_url, "href": repo_url},
        {"tag": "text", "text": " ，欢迎查看代码指出错误"},
    ])

    return {
        "zh_cn": {
            "title": "【今天KimiCode订阅缩水了吗】",
            "content": rows,
        }
    }


def _fmt_signed_pct(change_pct: float) -> str:
    sign = "+" if change_pct >= 0 else ""
    return f"{sign}{change_pct:.2f}%"


def _fmt_cst_display(measured_at_cst: str) -> str:
    # "2026-12-11T02:51:21+08:00" -> "2026-12-11 02:51 (UTC+8)"
    if "T" in measured_at_cst:
        date_part, rest = measured_at_cst.split("T", 1)
        return f"{date_part} {rest[:5]} (UTC+8)"
    return f"{measured_at_cst} (UTC+8)"


def render_feishu_card_payload(
    history: list[HistoryEntry],
    *,
    repo_url: str = REPO_URL,
    image_key: Optional[str] = None,
) -> dict:
    """Render a Feishu Interactive Card (JSON Schema 2.0) with a native table.

    Formatting rules:
      - Header color reflects verdict: red (缩水了), green (增加了), blue (Day 1 / 几乎没变).
      - Native `table` displays Input / Cache Read / Output per-1M quota costs (5h & month),
        plus day-over-day 5h delta starting on Day 2.
      - Conclusion line is bold (`**结论：与昨日相比额度 xxx**`), while details inside
        parentheses `（...）` are NOT bold. Hidden on Day 1.
      - 7-day trend chart (`img`) is embedded starting on Day 5 when `image_key` is provided.
    """
    if not history:
        raise ValueError("Cannot render Feishu card with empty history")

    today = history[-1]
    cmp: Optional[ComparisonSummary] = compare_entries(today, history[-2]) if len(history) >= 2 else None

    if cmp is None:
        header_template = "blue"
    elif cmp.verdict == "缩水了":
        header_template = "red"
    elif cmp.verdict == "增加了":
        header_template = "green"
    else:
        header_template = "blue"

    columns: list[dict[str, str]] = [
        {"name": "item", "display_name": "计费项", "data_type": "text", "width": "auto"},
        {
            "name": "cost_5h",
            "display_name": "5h额度 / 1M",
            "data_type": "lark_md",
            "width": "auto",
            "horizontal_align": "right",
        },
        {
            "name": "cost_month",
            "display_name": "月额度 / 1M",
            "data_type": "lark_md",
            "width": "auto",
            "horizontal_align": "right",
        },
    ]
    if cmp is not None:
        columns.append({
            "name": "delta_5h",
            "display_name": "较昨日(5h)",
            "data_type": "lark_md",
            "width": "auto",
            "horizontal_align": "right",
        })

    def _row(label: str, c5h: str, cmt: str, delta: Optional[float]) -> dict[str, str]:
        r: dict[str, str] = {
            "item": label,
            "cost_5h": f"**{c5h}**",
            "cost_month": cmt,
        }
        if cmp is not None and delta is not None:
            r["delta_5h"] = _fmt_signed_pct(delta)
        return r

    rows = [
        _row(
            "输入 (Input)",
            _fmt_pct(today.input_5h_pct, 2),
            _fmt_pct(today.input_month_pct, 2),
            cmp.input_5h_change_pct if cmp else None,
        ),
        _row(
            "缓存 (Cache)",
            _fmt_pct(today.cache_5h_pct, 3),
            _fmt_pct(today.cache_month_pct, 3),
            cmp.cache_5h_change_pct if cmp else None,
        ),
        _row(
            "输出 (Output)",
            _fmt_pct(today.output_5h_pct, 2),
            _fmt_pct(today.output_month_pct, 2),
            cmp.output_5h_change_pct if cmp else None,
        ),
    ]

    elements: list[dict] = [
        {
            "tag": "table",
            "page_size": 5,
            "row_height": "low",
            "header_style": {
                "text_align": "left",
                "text_size": "normal",
                "background_style": "grey",
                "bold": True,
                "lines": 1,
            },
            "columns": columns,
            "rows": rows,
        }
    ]

    # Day 2+: bold conclusion, unbolded parentheses details
    if cmp is not None:
        elements.append({
            "tag": "markdown",
            "content": f"**结论：与昨日相比额度 {cmp.verdict}**（{cmp.detail_text}）",
        })

    if not today.is_clean:
        elements.append({
            "tag": "markdown",
            "content": "<font color='orange'>⚠️ 注：本次测量检测到窗口重置或并发用量波动，结果可能含额外误差，详见仓库当日原始记录。</font>",
        })

    # Day 5+: embed uploaded 7-day trend chart
    if should_show_chart(history) and image_key:
        elements.append({
            "tag": "img",
            "img_key": image_key,
            "scale_type": "fit_horizontal",
            "preview": True,
            "alt": {
                "tag": "plain_text",
                "content": "近7日单价趋势图",
            },
        })

    elements.append({"tag": "hr"})
    elements.append({
        "tag": "markdown",
        "content": (
            f"算法：[{repo_url}]({repo_url}) ，欢迎查看代码指出错误\n"
            f"<font color='grey'>测量时间：{_fmt_cst_display(today.measured_at_cst)}</font>"
        ),
    })

    return {
        "schema": "2.0",
        "config": {
            "wide_screen_mode": True,
        },
        "header": {
            "title": {
                "tag": "plain_text",
                "content": "今天KimiCode订阅缩水了吗",
            },
            "subtitle": {
                "tag": "plain_text",
                "content": f"测量（{today.plan_label} · {today.model} · {today.date}）",
            },
            "template": header_template,
        },
        "body": {
            "elements": elements,
        },
    }
