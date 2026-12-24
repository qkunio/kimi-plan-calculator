"""Unit tests for solver accuracy, LP bounds, contamination detection, report formatting, and charting."""

from __future__ import annotations

import tempfile
from dataclasses import replace
from datetime import datetime, timezone, timedelta
from pathlib import Path

from kimi_plan_calculator.chart import render_7d_trend_chart
from kimi_plan_calculator.client import QuotaSnapshot, TokenUsage
from kimi_plan_calculator.probe import MeasurementRun
from kimi_plan_calculator.report import (
    compare_entries,
    estimate_quota_valuation,
    render_combined_card,
    render_feishu_card_payload,
    render_feishu_post_payload,
    render_report,
    should_show_chart,
)
from kimi_plan_calculator.solver import ProbeBlock, solve_unit_prices
from kimi_plan_calculator.storage import HistoryEntry, load_history, save_measurement

CST = timezone(timedelta(hours=8))


def _real_2026_12_10_run() -> MeasurementRun:
    """Replay the real verified 2026-12-10 direct API measurement."""
    s0 = QuotaSnapshot("start", "2026-12-10T02:47:30Z", 0.0337, 0.4001, 0.1548, None, "2026-12-10T03:40:59Z", "2026-12-18T05:40:59Z")
    s1 = QuotaSnapshot("after_input", "2026-12-10T02:47:42Z", 0.0451, 0.4010, 0.1557, None, "2026-12-10T03:40:58Z", "2026-12-18T05:40:59Z")
    s2 = QuotaSnapshot("after_cache_12x", "2026-12-10T02:48:20Z", 0.0461, 0.4011, 0.1558, None, "2026-12-10T03:40:58Z", "2026-12-18T05:40:59Z")
    s3 = QuotaSnapshot("after_output", "2026-12-10T02:49:10Z", 0.0531, 0.4016, 0.1564, None, "2026-12-10T03:40:58Z", "2026-12-18T05:40:59Z")
    s4 = QuotaSnapshot("after_mixed_check", "2026-12-10T02:49:38Z", 0.0610, 0.4023, 0.1570, None, "2026-12-10T03:40:58Z", "2026-12-18T05:40:59Z")

    blocks = [
        ProbeBlock("input_block", TokenUsage(42325, 0, 5, reasoning_tokens=2), 1, s0, s1),
        ProbeBlock("cache_block_12x", TokenUsage(1068, 506880, 36), 12, s1, s2),
        ProbeBlock("output_block", TokenUsage(107, 0, 3000, reasoning_tokens=199), 1, s2, s3),
        ProbeBlock("mixed_check", TokenUsage(20766, 0, 1000, reasoning_tokens=200), 1, s3, s4),
    ]
    snaps = [s0, s1, s2, s3, s4]
    res = solve_unit_prices(snaps, blocks)
    return MeasurementRun(model="k3.1-pro", snapshots=snaps, blocks=blocks, result=res, attempt=1)


def test_real_data_cumulative_ols_and_lp_bounds() -> None:
    run = _real_2026_12_10_run()
    res = run.result
    assert res.is_clean is True
    assert res.lp_feasible is True
    assert res.max_abs_residual_bp < 0.1
    assert 26.5 < res.input_5h_pct < 27.3
    assert 0.10 < res.cache_5h_pct < 0.16
    assert 228.0 < res.output_5h_pct < 236.0
    assert res.input_month_pct is not None and 2.0 < res.input_month_pct < 2.4
    assert res.lp_bounds_5h is not None
    assert res.lp_bounds_5h["input"].low_pct <= res.input_5h_pct <= res.lp_bounds_5h["input"].high_pct


def test_detects_concurrent_usage_contamination() -> None:
    run = _real_2026_12_10_run()
    snaps = list(run.snapshots)
    # Inject an unexpected +50 bp jump from concurrent user traffic during mixed_check
    bad_s4 = QuotaSnapshot(
        snaps[4].label, snaps[4].timestamp_utc, snaps[4].limit_5h + 0.0050,
        snaps[4].limit_month_total, snaps[4].limit_month_code, None,
        snaps[4].reset_5h, snaps[4].reset_month_total,
    )
    snaps[4] = bad_s4
    blocks = list(run.blocks)
    blocks[3] = ProbeBlock(blocks[3].name, blocks[3].usage, blocks[3].request_count, snaps[3], bad_s4)
    res = solve_unit_prices(snaps, blocks)
    assert res.is_clean is False
    assert res.lp_feasible is False
    assert res.max_abs_residual_bp > 1.0


def test_detects_window_reset_rollover() -> None:
    run = _real_2026_12_10_run()
    snaps = list(run.snapshots)
    # 5h window rolled over by 5 hours
    rolled = QuotaSnapshot(
        snaps[2].label, snaps[2].timestamp_utc, 0.0010,
        snaps[2].limit_month_total, snaps[2].limit_month_code, None,
        "2026-12-10T08:40:58Z", snaps[2].reset_month_total,
    )
    snaps[2] = rolled
    res = solve_unit_prices(snaps, run.blocks)
    assert res.is_clean is False
    assert any("reset_time rolled over" in n or "decreased" in n for n in res.quality_notes)


def _entry(date: str, in_5h: float, cache_5h: float, out_5h: float, ratio: float = 0.0806) -> HistoryEntry:
    return HistoryEntry(
        date=date,
        measured_at_cst=f"{date}T19:00:00+08:00",
        plan_label="Pro199新套餐",
        model="k3.1-pro",
        input_5h_pct=in_5h,
        cache_5h_pct=cache_5h,
        output_5h_pct=out_5h,
        input_month_pct=in_5h * ratio,
        cache_month_pct=cache_5h * ratio,
        output_month_pct=out_5h * ratio,
        input_month_code_pct=in_5h * ratio,
        cache_month_code_pct=cache_5h * ratio,
        output_month_code_pct=out_5h * ratio,
        month_to_5h_ratio=ratio,
        cache_to_input_ratio=cache_5h / in_5h,
        output_to_input_ratio=out_5h / in_5h,
        max_abs_residual_bp=0.05,
        lp_feasible=True,
        is_clean=True,
    )


def test_report_day1_hides_conclusion_and_chart() -> None:
    hist = [_entry("2026-12-10", 26.90, 0.125, 232.19)]
    assert should_show_chart(hist) is False
    text = render_report(hist, image_key="img_ignored_on_day1")
    assert "【今天KimiCode订阅缩水了吗】" in text
    assert "Pro199新套餐 · k3.1-pro" in text
    assert "测量（" not in text
    assert "结论：" not in text
    assert "img_ignored_on_day1" not in text
    assert "https://github.com/qkunio/kimi-plan-calculator" in text


def test_report_day2_verdicts_and_day5_chart() -> None:
    d1 = _entry("2026-12-10", 26.90, 0.130, 232.00)
    # Within ±5% blended tolerance -> 无明显变化（正常波动范围内）
    d2_flat_up = _entry("2026-12-11", 27.01, 0.131, 232.90)
    assert compare_entries(d2_flat_up, d1).verdict == "无明显变化（正常波动范围内）"
    d2_flat_dn = _entry("2026-12-11", 26.80, 0.129, 231.00)
    assert compare_entries(d2_flat_dn, d1).verdict == "无明显变化（正常波动范围内）"
    # Single noisy metric (+6.87% output) while blended value rises slightly -> MUST NOT claim shrink
    flash_d1 = replace(_entry("2026-12-22", 5.0609, 0.10337, 19.9059, ratio=0.075758), model="k3.2-flash")
    flash_d2 = replace(_entry("2026-12-23", 4.9399, 0.09920, 21.2743, ratio=0.075758), model="k3.2-flash")
    flash_cmp = compare_entries(flash_d2, flash_d1)
    assert flash_cmp.cny_5h_delta is not None and flash_cmp.cny_5h_delta > 0
    assert flash_cmp.verdict == "无明显变化（正常波动范围内）"
    # Overlapping LP bounds suppress false shrink even when point estimate moves >5%
    lp_prev = {
        "input": {"low_pct": 4.8, "high_pct": 5.3},
        "cache_read": {"low_pct": 0.09, "high_pct": 0.11},
        "output": {"low_pct": 16.0, "high_pct": 24.0},
    }
    lp_curr = {
        "input": {"low_pct": 5.0, "high_pct": 5.6},
        "cache_read": {"low_pct": 0.095, "high_pct": 0.12},
        "output": {"low_pct": 19.0, "high_pct": 27.0},
    }
    lp_d1 = replace(flash_d1, lp_bounds_5h=lp_prev)
    lp_d2 = replace(flash_d1, date="2026-12-23", input_5h_pct=5.4, cache_5h_pct=0.11, output_5h_pct=22.0, lp_bounds_5h=lp_curr)
    assert compare_entries(lp_d2, lp_d1).verdict == "无明显变化（正常波动范围内）"
    # Significant cost increase (+15% -> 缩水了)
    d2_shrink = _entry("2026-12-11", 31.00, 0.150, 267.00)
    assert compare_entries(d2_shrink, d1).verdict == "缩水了"
    # Significant cost decrease (-15% -> 增加了)
    d2_expand = _entry("2026-12-11", 22.80, 0.110, 197.00)
    assert compare_entries(d2_expand, d1).verdict == "增加了"

    hist4 = [
        _entry("2026-12-10", 26.90, 0.130, 232.0),
        _entry("2026-12-11", 26.95, 0.132, 232.5),
        _entry("2026-12-12", 26.85, 0.128, 231.8),
        _entry("2026-12-13", 27.00, 0.134, 233.0),
    ]
    assert should_show_chart(hist4) is False
    text4 = render_report(hist4, image_key="img_should_not_appear")
    assert "**结论：较昨日额度 无明显变化（正常波动范围内）**" in text4
    assert "（输入2.5%，输出0.5%，缓存命中率97%）" in text4
    assert "¥13.00" not in text4 and "¥68.00" not in text4
    assert "img_should_not_appear" not in text4

    hist5 = hist4 + [_entry("2026-12-14", 29.50, 0.145, 255.0)]
    assert should_show_chart(hist5) is True
    text5 = render_report(hist5, image_key="img_v3_test_chart")
    assert "**结论：较昨日额度 缩水了**" in text5
    assert "![7日内趋势图](img_v3_test_chart)" in text5

    val = estimate_quota_valuation(d1)
    assert 48.0 < val.tokens_5h_m < 54.0
    assert 92.0 < val.cny_5h < 105.0

    post1 = render_feishu_post_payload([d1], image_key="img_ignored")
    assert post1["zh_cn"]["title"] == "【今天KimiCode订阅缩水了吗】"
    assert not any(row[0].get("tag") == "img" for row in post1["zh_cn"]["content"])
    assert not any("结论：" in row[0].get("text", "") for row in post1["zh_cn"]["content"])

    post5 = render_feishu_post_payload(hist5, image_key="img_v3_test_chart")
    assert any(row[0].get("tag") == "img" and row[0].get("image_key") == "img_v3_test_chart" for row in post5["zh_cn"]["content"])
    assert any("结论：较昨日额度 缩水了" in row[0].get("text", "") for row in post5["zh_cn"]["content"])

    # Card JSON 2.0 tests: Day 1 (table shows full-quota tokens without delta), Day 5 (table shows full-quota tokens with colored ±%)
    card1 = render_feishu_card_payload([d1], image_key="img_ignored")
    assert card1["schema"] == "2.0"
    assert card1["header"]["template"] == "blue"
    assert card1["header"]["subtitle"]["content"] == "Pro199新套餐 · k3.1-pro · 2026-12-10"
    tbls1 = [el for el in card1["body"]["elements"] if el.get("tag") == "table"]
    assert len(tbls1) == 1
    assert [c["display_name"] for c in tbls1[0]["columns"]] == ["场景", "5h满额Token", "月满额Token"]
    assert "（" not in tbls1[0]["rows"][0]["cap_5h"]
    assert not any(el.get("tag") == "img" for el in card1["body"]["elements"])
    assert not any("结论：" in el.get("content", "") for el in card1["body"]["elements"] if el.get("tag") == "markdown")

    card5 = render_feishu_card_payload(hist5, image_key="img_v3_test_chart")
    assert card5["header"]["template"] == "red"
    tbls = [el for el in card5["body"]["elements"] if el.get("tag") == "table"]
    assert len(tbls) == 1
    tbl5 = tbls[0]
    assert [c["display_name"] for c in tbl5["columns"]] == ["场景", "5h满额Token", "月满额Token"]
    assert [r["scene"] for r in tbl5["rows"]] == ["若全为输入", "若全为缓存", "若全为输出"]
    # On hist5, unit price increased -> full-quota Token capacity DROPPED -> green negative delta
    assert "color='green'" in tbl5["rows"][0]["cap_5h"]
    concl_els = [el["content"] for el in card5["body"]["elements"] if el.get("tag") == "markdown" and "结论：" in el.get("content", "")]
    assert concl_els == ["**结论：较昨日额度 缩水了**"]
    val_els = [el["content"] for el in card5["body"]["elements"] if el.get("tag") == "markdown" and "按API价为" in el.get("content", "")]
    assert len(val_els) == 1 and "5h额度对应" in val_els[0] and "\n按API价为" in val_els[0]
    assert "（下降" in val_els[0] and "（输入2.5%，输出0.5%，缓存命中率97%）" in val_els[0]
    assert "13.00" not in val_els[0] and "68.00" not in val_els[0]
    assert any(el.get("tag") == "img" and el.get("img_key") == "img_v3_test_chart" for el in card5["body"]["elements"])


def test_storage_and_chart_rendering(tmp_path: Path) -> None:
    run = _real_2026_12_10_run()
    entry, history, daily_path = save_measurement(
        tmp_path / "data",
        run,
        now=datetime(2026, 12, 10, 10, 50, 0, tzinfo=CST),
    )
    assert daily_path.exists()
    assert len(history) == 1
    assert load_history(tmp_path / "data")[0].date == "2026-12-10"

    flash = replace(run, model="k3.2-flash")
    try:
        save_measurement(tmp_path / "data", flash)
    except ValueError:
        pass
    else:
        raise AssertionError("mixed model history accepted")
    _, flash_history, _ = save_measurement(tmp_path / "data/k3.2-flash", flash)
    assert [item.model for item in load_history(tmp_path / "data")] == ["k3.1-pro"]
    flash_val = estimate_quota_valuation(flash_history[0])
    assert flash_val.cny_5h is not None and flash_val.cny_month is not None
    assert abs(flash_val.cny_5h - flash_val.tokens_5h_m * 0.1288) < 1e-6
    assert abs(flash_val.cny_month - flash_val.tokens_month_m * 0.1288) < 1e-6

    flash_day2 = replace(
        flash_history[0],
        date="2099-12-31",
        input_5h_pct=flash_history[0].input_5h_pct * 0.95,
        cache_5h_pct=flash_history[0].cache_5h_pct * 0.95,
        output_5h_pct=flash_history[0].output_5h_pct * 0.95,
        input_month_pct=flash_history[0].input_month_pct * 0.95,
        cache_month_pct=flash_history[0].cache_month_pct * 0.95,
        output_month_pct=flash_history[0].output_month_pct * 0.95,
    )
    days = flash_history + [flash_day2]
    for render in (render_report, render_feishu_post_payload, render_feishu_card_payload):
        result = str(render(days))
        assert "k3.2-flash" in result and "月额度对应" in result
        assert result.count("按API价为") == 2 and "（上涨" in result

    unknown_days = [replace(flash_history[0], model="unknown-model")]
    assert estimate_quota_valuation(unknown_days[0]).cny_5h is None
    assert "按API价" not in str(render_feishu_card_payload(unknown_days))

    combined = render_combined_card([(history, None), (flash_history, None)])
    assert "k3.1-pro / k3.2-flash" in combined["header"]["subtitle"]["content"]
    elements = combined["body"]["elements"]
    tables = [item for item in elements if item["tag"] == "table"]
    assert len(tables) == 1 and len(tables[0]["rows"]) == 6
    assert str(elements).count("5h额度对应") == 2
    assert str(elements).count("月额度对应") == 2
    assert str(elements).count("按API价为") == 4
    val_blocks = [
        item["content"] for item in elements
        if item.get("tag") == "markdown" and "5h额度对应" in item.get("content", "")
    ]
    assert len(val_blocks) == 2
    assert all(len(block.splitlines()) == 6 and block.count("\n按API价为 **") == 2 for block in val_blocks)

    # Verify 7-day chart renders cleanly to PNG
    hist6 = [
        _entry("2026-12-10", 26.90, 0.125, 232.19),
        _entry("2026-12-11", 26.85, 0.134, 231.72),
        _entry("2026-12-12", 26.92, 0.131, 232.40),
        _entry("2026-12-13", 27.01, 0.136, 233.10),
        _entry("2026-12-14", 26.88, 0.130, 231.95),
        _entry("2026-12-15", 26.94, 0.133, 232.60),
    ]
    out_png = render_7d_trend_chart(hist6, tmp_path / "trend.png")
    assert out_png is not None and out_png.exists() and out_png.stat().st_size > 10_000


if __name__ == "__main__":
    test_real_data_cumulative_ols_and_lp_bounds()
    test_detects_concurrent_usage_contamination()
    test_detects_window_reset_rollover()
    test_report_day1_hides_conclusion_and_chart()
    test_report_day2_verdicts_and_day5_chart()
    with tempfile.TemporaryDirectory() as td:
        test_storage_and_chart_rendering(Path(td))
    print("ALL TESTS PASSED!")
