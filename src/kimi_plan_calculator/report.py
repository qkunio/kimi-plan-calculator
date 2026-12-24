"""Daily report & Feishu Card JSON 2.0 generator with API-value & full-quota token table."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .storage import HistoryEntry

REPO_URL = "https://github.com/qkunio/kimi-plan-calculator"

# Typical long-context coding workload token mix (sums to 100%):
# 2.5% uncached input + 0.5% output + 97.0% cache read
MIX_UNCACHED_INPUT_SHARE = 0.025
MIX_OUTPUT_SHARE = 0.005
MIX_CACHE_READ_SHARE = 0.970
MIX_CAPTION = "（输入2.5%，输出0.5%，缓存命中率97%）"


@dataclass(frozen=True)
class ModelApiPricing:
    """Official API pricing (CNY per 1M tokens) — used internally for valuation only."""
    input_cny_per_m: float
    output_cny_per_m: float
    cache_read_cny_per_m: float

    @property
    def blended_cny_per_m(self) -> float:
        return (
            MIX_UNCACHED_INPUT_SHARE * self.input_cny_per_m
            + MIX_CACHE_READ_SHARE * self.cache_read_cny_per_m
            + MIX_OUTPUT_SHARE * self.output_cny_per_m
        )


# Official API pricing (CNY per 1M tokens) by model — used internally for valuation only
MODEL_API_PRICING: dict[str, ModelApiPricing] = {
    "k3.1-pro": ModelApiPricing(
        input_cny_per_m=13.00,
        output_cny_per_m=68.00,
        cache_read_cny_per_m=1.30,
    ),
    "k3.2-flash": ModelApiPricing(
        input_cny_per_m=2.00,
        output_cny_per_m=8.00,
        cache_read_cny_per_m=0.04,
    ),
}

# Backwards-compatible aliases for kimi-k3.1-pro official API pricing (1.926 CNY / MTok blended)
API_PRICE_INPUT_CNY_PER_M = MODEL_API_PRICING["k3.1-pro"].input_cny_per_m
API_PRICE_OUTPUT_CNY_PER_M = MODEL_API_PRICING["k3.1-pro"].output_cny_per_m
API_PRICE_CACHE_READ_CNY_PER_M = MODEL_API_PRICING["k3.1-pro"].cache_read_cny_per_m
BLENDED_API_PRICE_CNY_PER_M = MODEL_API_PRICING["k3.1-pro"].blended_cny_per_m

# Official kimi-k3.2-flash API pricing aliases (0.1288 CNY / MTok blended)
FLASH_API_PRICE_INPUT_CNY_PER_M = MODEL_API_PRICING["k3.2-flash"].input_cny_per_m
FLASH_API_PRICE_OUTPUT_CNY_PER_M = MODEL_API_PRICING["k3.2-flash"].output_cny_per_m
FLASH_API_PRICE_CACHE_READ_CNY_PER_M = MODEL_API_PRICING["k3.2-flash"].cache_read_cny_per_m
FLASH_BLENDED_API_PRICE_CNY_PER_M = MODEL_API_PRICING["k3.2-flash"].blended_cny_per_m


def _blended_api_price_for_model(model: str) -> Optional[float]:
    pricing = MODEL_API_PRICING.get(model) or MODEL_API_PRICING.get(model.removeprefix("kimi-"))
    return pricing.blended_cny_per_m if pricing is not None else None

# Reasonable fluctuation tolerance beyond 4-decimal quantization noise
BLENDED_5H_THRESHOLD_PCT = 5.0
BLENDED_MONTH_THRESHOLD_PCT = 10.0

# Backwards-compatible aliases
PRIMARY_SHRINK_THRESHOLD_PCT = BLENDED_5H_THRESHOLD_PCT
MONTH_SHRINK_THRESHOLD_PCT = BLENDED_MONTH_THRESHOLD_PCT

VERDICT_STABLE = "无明显变化（正常波动范围内）"

# Minimum days required before attaching the 7-day trend chart ("前4日不展示")
MIN_DAYS_FOR_CHART = 5


@dataclass(frozen=True)
class QuotaValuation:
    tokens_5h_m: float
    cny_5h: Optional[float]
    tokens_month_m: Optional[float]
    cny_month: Optional[float]


@dataclass(frozen=True)
class FullQuotaCapacities:
    """Full-quota token capacities (in MTok) if 100% of quota were spent on one token type."""
    input_5h_m: float
    cache_5h_m: float
    output_5h_m: float
    input_month_m: Optional[float]
    cache_month_m: Optional[float]
    output_month_m: Optional[float]


@dataclass(frozen=True)
class ComparisonSummary:
    verdict: str  # "缩水了" | "增加了" | "无明显变化（正常波动范围内）"
    # Unit price changes (+ = cost rose / quota shrank)
    input_5h_change_pct: float
    cache_5h_change_pct: float
    output_5h_change_pct: float
    input_month_change_pct: Optional[float]
    cache_month_change_pct: Optional[float]
    output_month_change_pct: Optional[float]
    # Full-quota Token capacity changes (+ = MORE tokens / quota expanded)
    input_5h_cap_change_pct: float
    cache_5h_cap_change_pct: float
    output_5h_cap_change_pct: float
    input_month_cap_change_pct: Optional[float]
    cache_month_cap_change_pct: Optional[float]
    output_month_cap_change_pct: Optional[float]
    cny_5h_delta: Optional[float]
    cny_month_delta: Optional[float]
    detail_text: str
    val_5h_change_pct: float = 0.0
    val_month_change_pct: Optional[float] = None


def _capacity_m(unit_pct_per_m: Optional[float]) -> Optional[float]:
    if unit_pct_per_m is None or unit_pct_per_m <= 0:
        return None
    return 100.0 / unit_pct_per_m


def compute_full_quota_capacities(entry: HistoryEntry) -> FullQuotaCapacities:
    return FullQuotaCapacities(
        input_5h_m=_capacity_m(entry.input_5h_pct) or 0.0,
        cache_5h_m=_capacity_m(entry.cache_5h_pct) or 0.0,
        output_5h_m=_capacity_m(entry.output_5h_pct) or 0.0,
        input_month_m=_capacity_m(entry.input_month_pct),
        cache_month_m=_capacity_m(entry.cache_month_pct),
        output_month_m=_capacity_m(entry.output_month_pct),
    )


def estimate_quota_valuation(entry: HistoryEntry) -> QuotaValuation:
    """Convert unit quota consumption rates into full-quota equivalent Tokens & API CNY value
    under the typical coding mix (2.5% uncached input, 0.5% output, 97% cache read)."""
    q_5h_pct_per_m = (
        MIX_UNCACHED_INPUT_SHARE * entry.input_5h_pct
        + MIX_CACHE_READ_SHARE * entry.cache_5h_pct
        + MIX_OUTPUT_SHARE * entry.output_5h_pct
    )
    tokens_5h_m = (100.0 / q_5h_pct_per_m) if q_5h_pct_per_m > 0 else 0.0
    price = _blended_api_price_for_model(entry.model)
    cny_5h = tokens_5h_m * price if price is not None else None

    tokens_month_m: Optional[float] = None
    cny_month: Optional[float] = None
    if (
        entry.input_month_pct is not None
        and entry.cache_month_pct is not None
        and entry.output_month_pct is not None
    ):
        q_month_pct_per_m = (
            MIX_UNCACHED_INPUT_SHARE * entry.input_month_pct
            + MIX_CACHE_READ_SHARE * entry.cache_month_pct
            + MIX_OUTPUT_SHARE * entry.output_month_pct
        )
        if q_month_pct_per_m > 0:
            tokens_month_m = 100.0 / q_month_pct_per_m
            cny_month = tokens_month_m * price if price is not None else None

    return QuotaValuation(
        tokens_5h_m=tokens_5h_m,
        cny_5h=cny_5h,
        tokens_month_m=tokens_month_m,
        cny_month=cny_month,
    )


def _rel_change_pct(current: Optional[float], previous: Optional[float]) -> Optional[float]:
    if current is None or previous is None or previous <= 0:
        return None
    return (current - previous) / previous * 100.0


def _fmt_delta_phrase(label: str, change_pct: float) -> str:
    if change_pct >= 0:
        return f"{label}增加{change_pct:.2f}%"
    return f"{label}减少{abs(change_pct):.2f}%"


def _fmt_cny_delta(delta: Optional[float]) -> str:
    if delta is None:
        return ""
    if delta >= 0:
        return f"（上涨{delta:.2f}元）"
    return f"（下降{abs(delta):.2f}元）"


def _fmt_tokens_compact(tokens_m: Optional[float]) -> str:
    """Format token count (in MTok) compactly with K / M / B unit."""
    if tokens_m is None or tokens_m <= 0:
        return "—"
    if tokens_m >= 1000.0:
        return f"{tokens_m / 1000.0:.2f}B"
    if tokens_m >= 100.0:
        return f"{tokens_m:.1f}M"
    if tokens_m >= 1.0:
        return f"{tokens_m:.2f}M"
    return f"{tokens_m * 1000.0:.0f}K"


def _fmt_tokens_line(tokens_m: Optional[float]) -> str:
    if tokens_m is None:
        return "N/A"
    return f"{tokens_m:.2f}M Token"


def _fmt_cap_cell_lark_md(tokens_m: Optional[float], cap_change_pct: Optional[float]) -> str:
    """Format table cell as `3.72M（-0.06%）` with red for + (涨) and green for - (跌)."""
    base = _fmt_tokens_compact(tokens_m)
    if base == "—" or cap_change_pct is None:
        return base
    if abs(cap_change_pct) < 0.005:
        return f"{base}（<font color='grey'>0.00%</font>）"
    if cap_change_pct > 0:
        return f"{base}（<font color='red'>+{cap_change_pct:.2f}%</font>）"
    return f"{base}（<font color='green'>{cap_change_pct:.2f}%</font>）"


def _fmt_cap_cell_plain(tokens_m: Optional[float], cap_change_pct: Optional[float]) -> str:
    base = _fmt_tokens_compact(tokens_m)
    if base == "—" or cap_change_pct is None:
        return base
    sign = "+" if cap_change_pct > 0 else ""
    return f"{base}（{sign}{cap_change_pct:.2f}%）"


def _fmt_cst_display(measured_at_cst: str) -> str:
    if "T" in measured_at_cst:
        date_part, rest = measured_at_cst.split("T", 1)
        return f"{date_part} {rest[:5]} (UTC+8)"
    return f"{measured_at_cst} (UTC+8)"


def _blended_5h_tokens_bounds(entry: HistoryEntry) -> Optional[tuple[float, float]]:
    """Return feasible (min_tokens_m, max_tokens_m) for 5h blended quota from LP bounds."""
    bounds = entry.lp_bounds_5h
    if not bounds:
        return None
    b_in = bounds.get("input")
    b_cache = bounds.get("cache_read")
    b_out = bounds.get("output")
    if not (b_in and b_cache and b_out):
        return None
    q_low = (
        MIX_UNCACHED_INPUT_SHARE * b_in["low_pct"]
        + MIX_CACHE_READ_SHARE * b_cache["low_pct"]
        + MIX_OUTPUT_SHARE * b_out["low_pct"]
    )
    q_high = (
        MIX_UNCACHED_INPUT_SHARE * b_in["high_pct"]
        + MIX_CACHE_READ_SHARE * b_cache["high_pct"]
        + MIX_OUTPUT_SHARE * b_out["high_pct"]
    )
    if q_low <= 0 or q_high <= 0:
        return None
    return (100.0 / q_high, 100.0 / q_low)


def _blended_month_tokens_bounds(entry: HistoryEntry) -> Optional[tuple[float, float]]:
    """Propagate 5h LP bounds through month_to_5h_ratio for conservative monthly bounds."""
    b5 = _blended_5h_tokens_bounds(entry)
    if b5 is None or entry.month_to_5h_ratio is None or entry.month_to_5h_ratio <= 0:
        return None
    return (b5[0] / entry.month_to_5h_ratio, b5[1] / entry.month_to_5h_ratio)


def compare_entries(today: HistoryEntry, yesterday: HistoryEntry) -> ComparisonSummary:
    """Compare today's unit quota costs, full-quota token capacities, and API values against yesterday."""
    d_in_5h = _rel_change_pct(today.input_5h_pct, yesterday.input_5h_pct) or 0.0
    d_cache_5h = _rel_change_pct(today.cache_5h_pct, yesterday.cache_5h_pct) or 0.0
    d_out_5h = _rel_change_pct(today.output_5h_pct, yesterday.output_5h_pct) or 0.0

    d_in_mt = _rel_change_pct(today.input_month_pct, yesterday.input_month_pct)
    d_cache_mt = _rel_change_pct(today.cache_month_pct, yesterday.cache_month_pct)
    d_out_mt = _rel_change_pct(today.output_month_pct, yesterday.output_month_pct)

    cap_today = compute_full_quota_capacities(today)
    cap_prev = compute_full_quota_capacities(yesterday)

    cap_in_5h = _rel_change_pct(cap_today.input_5h_m, cap_prev.input_5h_m) or 0.0
    cap_cache_5h = _rel_change_pct(cap_today.cache_5h_m, cap_prev.cache_5h_m) or 0.0
    cap_out_5h = _rel_change_pct(cap_today.output_5h_m, cap_prev.output_5h_m) or 0.0

    cap_in_mt = _rel_change_pct(cap_today.input_month_m, cap_prev.input_month_m)
    cap_cache_mt = _rel_change_pct(cap_today.cache_month_m, cap_prev.cache_month_m)
    cap_out_mt = _rel_change_pct(cap_today.output_month_m, cap_prev.output_month_m)

    val_today = estimate_quota_valuation(today)
    val_prev = estimate_quota_valuation(yesterday)
    val_5h_change_pct = _rel_change_pct(val_today.tokens_5h_m, val_prev.tokens_5h_m) or 0.0
    val_month_change_pct = _rel_change_pct(val_today.tokens_month_m, val_prev.tokens_month_m)
    cny_5h_delta = (
        val_today.cny_5h - val_prev.cny_5h
        if val_today.cny_5h is not None and val_prev.cny_5h is not None
        else None
    )
    cny_month_delta = (
        val_today.cny_month - val_prev.cny_month
        if val_today.cny_month is not None and val_prev.cny_month is not None
        else None
    )

    bounds_5h_today = _blended_5h_tokens_bounds(today)
    bounds_5h_prev = _blended_5h_tokens_bounds(yesterday)
    lp_5h_shrink = (
        True
        if (bounds_5h_today is None or bounds_5h_prev is None)
        else (bounds_5h_today[1] < bounds_5h_prev[0])
    )
    lp_5h_expand = (
        True
        if (bounds_5h_today is None or bounds_5h_prev is None)
        else (bounds_5h_today[0] > bounds_5h_prev[1])
    )

    bounds_m_today = _blended_month_tokens_bounds(today)
    bounds_m_prev = _blended_month_tokens_bounds(yesterday)
    lp_m_shrink = (
        True
        if (bounds_m_today is None or bounds_m_prev is None)
        else (bounds_m_today[1] < bounds_m_prev[0])
    )
    lp_m_expand = (
        True
        if (bounds_m_today is None or bounds_m_prev is None)
        else (bounds_m_today[0] > bounds_m_prev[1])
    )

    sig_5h_shrink = val_5h_change_pct < -BLENDED_5H_THRESHOLD_PCT and lp_5h_shrink
    sig_5h_expand = val_5h_change_pct > BLENDED_5H_THRESHOLD_PCT and lp_5h_expand
    sig_month_shrink = (
        val_month_change_pct is not None
        and val_month_change_pct < -BLENDED_MONTH_THRESHOLD_PCT
        and lp_m_shrink
    )
    sig_month_expand = (
        val_month_change_pct is not None
        and val_month_change_pct > BLENDED_MONTH_THRESHOLD_PCT
        and lp_m_expand
    )

    significant_shrink = sig_5h_shrink or sig_month_shrink
    significant_expand = sig_5h_expand or sig_month_expand

    if significant_shrink and not significant_expand:
        verdict = "缩水了"
    elif significant_expand and not significant_shrink:
        verdict = "增加了"
    elif significant_shrink and significant_expand:
        verdict = "缩水了" if val_5h_change_pct < 0 else "增加了"
    else:
        verdict = VERDICT_STABLE

    parts = [
        _fmt_delta_phrase("5h输入单价", d_in_5h),
        _fmt_delta_phrase("5h缓存单价", d_cache_5h),
        _fmt_delta_phrase("5h输出单价", d_out_5h),
    ]
    if d_in_mt is not None:
        parts.append(_fmt_delta_phrase("月输入单价", d_in_mt))

    return ComparisonSummary(
        verdict=verdict,
        input_5h_change_pct=d_in_5h,
        cache_5h_change_pct=d_cache_5h,
        output_5h_change_pct=d_out_5h,
        input_month_change_pct=d_in_mt,
        cache_month_change_pct=d_cache_mt,
        output_month_change_pct=d_out_mt,
        input_5h_cap_change_pct=cap_in_5h,
        cache_5h_cap_change_pct=cap_cache_5h,
        output_5h_cap_change_pct=cap_out_5h,
        input_month_cap_change_pct=cap_in_mt,
        cache_month_cap_change_pct=cap_cache_mt,
        output_month_cap_change_pct=cap_out_mt,
        cny_5h_delta=cny_5h_delta,
        cny_month_delta=cny_month_delta,
        detail_text="，".join(parts),
        val_5h_change_pct=val_5h_change_pct,
        val_month_change_pct=val_month_change_pct,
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
    """Render plain Markdown summary matching the card layout."""
    if not history:
        raise ValueError("Cannot render report with empty history")

    today = history[-1]
    val = estimate_quota_valuation(today)
    cap = compute_full_quota_capacities(today)
    cmp: Optional[ComparisonSummary] = compare_entries(today, history[-2]) if len(history) >= 2 else None

    lines: list[str] = [
        "【今天KimiCode订阅缩水了吗】",
        f"{today.plan_label} · {today.model} · {today.date}",
    ]

    if cmp is not None:
        lines.append(f"**结论：较昨日额度 {cmp.verdict}**")

    lines.extend([
        "",
        f"5h额度对应 {_fmt_tokens_line(val.tokens_5h_m)}",
    ])
    if val.cny_5h is not None:
        lines.append(f"按API价为 {val.cny_5h:.2f}元{_fmt_cny_delta(cmp.cny_5h_delta if cmp else None)}")
    if val.tokens_month_m is not None:
        lines.extend([
            "",
            f"月额度对应 {_fmt_tokens_line(val.tokens_month_m)}",
        ])
        if val.cny_month is not None:
            lines.append(f"按API价为 {val.cny_month:.2f}元{_fmt_cny_delta(cmp.cny_month_delta if cmp else None)}")
    lines.append(MIX_CAPTION)

    lines.extend([
        "",
        "| 场景 | 5h满额Token | 月满额Token |",
        "| :--- | ---: | ---: |",
        f"| 若全为输入 | {_fmt_cap_cell_plain(cap.input_5h_m, cmp.input_5h_cap_change_pct if cmp else None)} | {_fmt_cap_cell_plain(cap.input_month_m, cmp.input_month_cap_change_pct if cmp else None)} |",
        f"| 若全为缓存 | {_fmt_cap_cell_plain(cap.cache_5h_m, cmp.cache_5h_cap_change_pct if cmp else None)} | {_fmt_cap_cell_plain(cap.cache_month_m, cmp.cache_month_cap_change_pct if cmp else None)} |",
        f"| 若全为输出 | {_fmt_cap_cell_plain(cap.output_5h_m, cmp.output_5h_cap_change_pct if cmp else None)} | {_fmt_cap_cell_plain(cap.output_month_m, cmp.output_month_cap_change_pct if cmp else None)} |",
    ])

    if not today.is_clean:
        lines.append("⚠️ 注：本次测量检测到窗口重置或并发用量波动，结果可能含额外误差，详见仓库当日原始记录。")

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
    """Render Feishu `msg_type=post` fallback payload."""
    if not history:
        raise ValueError("Cannot render Feishu post with empty history")

    today = history[-1]
    val = estimate_quota_valuation(today)
    cmp: Optional[ComparisonSummary] = compare_entries(today, history[-2]) if len(history) >= 2 else None

    rows: list[list[dict[str, str]]] = [
        [{"tag": "text", "text": f"{today.plan_label} · {today.model} · {today.date}"}],
    ]
    if cmp is not None:
        rows.append([{"tag": "text", "text": f"结论：较昨日额度 {cmp.verdict}"}])

    rows.append([{"tag": "text", "text": f"5h额度对应 {_fmt_tokens_line(val.tokens_5h_m)}"}])
    if val.cny_5h is not None:
        rows.append([{"tag": "text", "text": f"按API价为 {val.cny_5h:.2f}元{_fmt_cny_delta(cmp.cny_5h_delta if cmp else None)}"}])
    if val.tokens_month_m is not None:
        rows.append([{"tag": "text", "text": f"月额度对应 {_fmt_tokens_line(val.tokens_month_m)}"}])
        if val.cny_month is not None:
            rows.append([{"tag": "text", "text": f"按API价为 {val.cny_month:.2f}元{_fmt_cny_delta(cmp.cny_month_delta if cmp else None)}"}])
    rows.append([{"tag": "text", "text": MIX_CAPTION}])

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


def render_feishu_card_payload(
    history: list[HistoryEntry],
    *,
    repo_url: str = REPO_URL,
    image_key: Optional[str] = None,
) -> dict:
    """Render Feishu Interactive Card (JSON Schema 2.0):

    Layout:
      Header: 今天KimiCode订阅缩水了吗 | Pro199新套餐 · k3.1-pro · YYYY-MM-DD
      1. **结论：较昨日额度 {verdict}**  (bold; hidden on Day 1)
      2. 5h额度对应 xxx
         按API价为 xxx元（上涨/下降xxx元）
         月额度对应 xxx
         按API价为 xxx元（上涨/下降xxx元）
         （输入2.5%，输出0.5%，缓存命中率97%）
      3. Compact 3-column full-quota Token table:
         场景 | 5h满额Token | 月满额Token
         若全为输入 / 若全为缓存 / 若全为输出 （Day 2+ 括号附 ±x.xx%，涨红跌绿）
      4. 7-day trend chart img (Day 5+)
      5. Footer with repo link & UTC+8 timestamp
    """
    if not history:
        raise ValueError("Cannot render Feishu card with empty history")

    today = history[-1]
    val = estimate_quota_valuation(today)
    cap = compute_full_quota_capacities(today)
    cmp: Optional[ComparisonSummary] = compare_entries(today, history[-2]) if len(history) >= 2 else None

    if cmp is None:
        header_template = "blue"
    elif cmp.verdict == "缩水了":
        header_template = "red"
    elif cmp.verdict == "增加了":
        header_template = "green"
    else:
        header_template = "blue"

    elements: list[dict] = []

    # 1. Bold conclusion (hidden on Day 1)
    if cmp is not None:
        elements.append({
            "tag": "markdown",
            "content": f"**结论：较昨日额度 {cmp.verdict}**",
        })

    # 2. Multi-line 5h & Monthly Token + API CNY valuation (parentheses NOT bold)
    val_lines = [f"5h额度对应 **{_fmt_tokens_line(val.tokens_5h_m)}**"]
    if val.cny_5h is not None:
        val_lines.append(f"按API价为 **{val.cny_5h:.2f}元**{_fmt_cny_delta(cmp.cny_5h_delta if cmp else None)}")
    if val.tokens_month_m is not None:
        val_lines.extend([
            "",
            f"月额度对应 **{_fmt_tokens_line(val.tokens_month_m)}**",
        ])
        if val.cny_month is not None:
            val_lines.append(f"按API价为 **{val.cny_month:.2f}元**{_fmt_cny_delta(cmp.cny_month_delta if cmp else None)}")
    val_lines.append(f"<font color='grey'>{MIX_CAPTION}</font>")
    elements.append({
        "tag": "markdown",
        "content": "\n".join(val_lines),
    })

    # 3. Compact 3-column full-quota Token table (Day 2+ appends colored ±% in parentheses)
    elements.append({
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
        "columns": [
            {"name": "scene", "display_name": "场景", "data_type": "text", "width": "auto"},
            {
                "name": "cap_5h",
                "display_name": "5h满额Token",
                "data_type": "lark_md",
                "width": "auto",
                "horizontal_align": "right",
            },
            {
                "name": "cap_month",
                "display_name": "月满额Token",
                "data_type": "lark_md",
                "width": "auto",
                "horizontal_align": "right",
            },
        ],
        "rows": [
            {
                "scene": "若全为输入",
                "cap_5h": _fmt_cap_cell_lark_md(cap.input_5h_m, cmp.input_5h_cap_change_pct if cmp else None),
                "cap_month": _fmt_cap_cell_lark_md(cap.input_month_m, cmp.input_month_cap_change_pct if cmp else None),
            },
            {
                "scene": "若全为缓存",
                "cap_5h": _fmt_cap_cell_lark_md(cap.cache_5h_m, cmp.cache_5h_cap_change_pct if cmp else None),
                "cap_month": _fmt_cap_cell_lark_md(cap.cache_month_m, cmp.cache_month_cap_change_pct if cmp else None),
            },
            {
                "scene": "若全为输出",
                "cap_5h": _fmt_cap_cell_lark_md(cap.output_5h_m, cmp.output_5h_cap_change_pct if cmp else None),
                "cap_month": _fmt_cap_cell_lark_md(cap.output_month_m, cmp.output_month_cap_change_pct if cmp else None),
            },
        ],
    })

    if not today.is_clean:
        elements.append({
            "tag": "markdown",
            "content": "<font color='orange'>⚠️ 注：本次测量检测到窗口重置或并发用量波动，结果可能含额外误差，详见仓库当日原始记录。</font>",
        })

    # 4. Day 5+: embed 7-day trend chart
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

    # 5. Footer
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
                "content": f"{today.plan_label} · {today.model} · {today.date}",
            },
            "template": header_template,
        },
        "body": {
            "elements": elements,
        },
    }


def render_combined_card(
    reports: list[tuple[list[HistoryEntry], Optional[str]]], *, repo_url: str = REPO_URL
) -> dict:
    """One card with independent model comparisons and a shared capacity table."""
    sections = []
    charts = []
    table = None
    for history, image_key in reports:
        today = history[-1]
        card = render_feishu_card_payload(history, repo_url=repo_url, image_key=image_key)
        sections.append({"tag": "markdown", "content": (
            f"**{today.model}**　<font color='grey'>{_fmt_cst_display(today.measured_at_cst)}</font>"
        )})
        for element in card["body"]["elements"]:
            if element["tag"] == "hr":
                break  # Replace per-model footers with one shared link.
            if element["tag"] == "table":
                if table is None:
                    table = {**element, "page_size": 10, "rows": []}
                    table["columns"][0]["display_name"] = "模型 / 场景"
                for row in element["rows"]:
                    scenario = row["scene"].removeprefix("若全为")
                    table["rows"].append({**row, "scene": f"{today.model} · {scenario}"})
            elif element["tag"] == "img":
                charts.append(element)
            else:
                sections.append(element)
        sections.append({"tag": "hr"})
    if table is None:
        raise ValueError("No model reports to combine")
    first = reports[0][0][-1]
    card["header"]["title"]["content"] = "Kimi Code 额度日报"
    card["header"]["subtitle"]["content"] = f"{first.plan_label} · " + " / ".join(
        history[-1].model for history, _ in reports
    )
    card["header"]["template"] = "blue"
    card["body"]["elements"] = [
        *sections, table, *charts,
        {"tag": "markdown", "content": f"[测算方法与原始数据]({repo_url})"},
    ]
    return card
