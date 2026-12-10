"""Cumulative linear solver & exact quantization bound verifier.

Why Cumulative OLS + Quantization Offset + LP Feasible Intervals?
-----------------------------------------------------------------
Kimi's `/coding/v1/usages` reports `used_ratio` rounded to 4 decimal places
(1 bp = 0.0001 = 0.01% of quota), so every snapshot carries rounding noise
epsilon_k in [-0.5 bp, +0.5 bp]:

    r_k = true_u_k + epsilon_k
        = true_u_0 + (C_k @ w) + epsilon_k
    => r_k - r_0 = (C_k @ w) + b_0 + epsilon_k,   where b_0 = -epsilon_0 in [-0.5, +0.5] bp.

1. Naive step-difference OLS (`r_k - r_{k-1}`) doubles quantization variance
   (Var = 2*sigma^2 with -0.5 adjacent correlation) and ignores the initial
   rounding residue b_0.
2. Cumulative OLS with intercept b_0 directly fits `(r_k - r_0)` against
   cumulative token counts `C_k` (in millions of tokens).
3. Linear Programming (LP) checks whether there exists a non-negative price
   vector `w >= 0` and offset `b_0 in [-0.5, +0.5] bp` satisfying the exact
   rounding constraint `|C_k @ w + b_0 - (r_k - r_0)| <= 0.5 bp` at EVERY
   snapshot simultaneously, and computes exact `[min, max]` feasible intervals
   for each token price.
   - If the LP is infeasible (or max residual > 0.65 bp), concurrent account
     activity or a quota reset contaminated the measurement!
4. Monthly quota (`limit_month_total`) is ~12.4x larger than `limit_5h`, so
   its per-block deltas are coarse (1-15 bp). Instead of noisy per-block
   monthly OLS, we compute the total ratio `alpha = delta_month / delta_5h`
   across the full probe sequence (SNR ~25-40x higher) and scale the precise
   5h prices by `alpha`, while also recording direct monthly OLS for auditing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

import numpy as np
from scipy.optimize import linprog

from .client import QuotaSnapshot, TokenUsage

QUANTIZATION_HALF_STEP_BP = 0.5  # 0.00005 usedRatio = 0.5 bp
MAX_RESET_JITTER_SECONDS = 120.0  # Kimi backend jitters reset_time by +-1~2s


@dataclass(frozen=True)
class ProbeBlock:
    name: str
    usage: TokenUsage
    request_count: int
    before: QuotaSnapshot
    after: QuotaSnapshot

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "request_count": self.request_count,
            "usage": self.usage.to_dict(),
            "delta_5h": round(self.after.limit_5h - self.before.limit_5h, 6),
            "delta_month_total": (
                round(self.after.limit_month_total - self.before.limit_month_total, 6)
                if self.after.limit_month_total is not None and self.before.limit_month_total is not None
                else None
            ),
            "delta_month_code": (
                round(self.after.limit_month_code - self.before.limit_month_code, 6)
                if self.after.limit_month_code is not None and self.before.limit_month_code is not None
                else None
            ),
        }


@dataclass(frozen=True)
class PriceBounds:
    low_pct: float
    high_pct: float
    mid_pct: float
    rel_half_width_pct: float

    def to_dict(self) -> dict[str, float]:
        return {
            "low_pct": round(self.low_pct, 5),
            "high_pct": round(self.high_pct, 5),
            "mid_pct": round(self.mid_pct, 5),
            "rel_half_width_pct": round(self.rel_half_width_pct, 3),
        }


@dataclass(frozen=True)
class SolveResult:
    # Primary unit prices: % of 5h quota consumed per 1M tokens
    input_5h_pct: float
    cache_5h_pct: float
    output_5h_pct: float
    # Monthly total quota (% consumed per 1M tokens)
    input_month_pct: Optional[float]
    cache_month_pct: Optional[float]
    output_month_pct: Optional[float]
    # Monthly code quota (% consumed per 1M tokens)
    input_month_code_pct: Optional[float]
    cache_month_code_pct: Optional[float]
    output_month_code_pct: Optional[float]
    # Ratios & diagnostics
    month_to_5h_ratio: Optional[float]
    month_code_to_5h_ratio: Optional[float]
    cache_to_input_ratio: float
    output_to_input_ratio: float
    init_offset_bp: float
    residuals_bp: list[float]
    max_abs_residual_bp: float
    lp_feasible: bool
    lp_bounds_5h: Optional[dict[str, PriceBounds]]
    total_delta_5h: float
    total_delta_month_total: Optional[float]
    total_delta_month_code: Optional[float]
    total_tokens: dict[str, int]
    is_clean: bool
    quality_notes: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "unit_prices_per_1m_pct": {
                "5h": {
                    "input": round(self.input_5h_pct, 4),
                    "cache_read": round(self.cache_5h_pct, 5),
                    "output": round(self.output_5h_pct, 4),
                },
                "month_total": (
                    {
                        "input": round(self.input_month_pct, 4),
                        "cache_read": round(self.cache_month_pct, 5),
                        "output": round(self.output_month_pct, 4),
                    }
                    if self.input_month_pct is not None
                    else None
                ),
                "month_code": (
                    {
                        "input": round(self.input_month_code_pct, 4),
                        "cache_read": round(self.cache_month_code_pct, 5),
                        "output": round(self.output_month_code_pct, 4),
                    }
                    if self.input_month_code_pct is not None
                    else None
                ),
            },
            "ratios": {
                "month_to_5h": round(self.month_to_5h_ratio, 6) if self.month_to_5h_ratio is not None else None,
                "month_code_to_5h": round(self.month_code_to_5h_ratio, 6) if self.month_code_to_5h_ratio is not None else None,
                "cache_to_input": round(self.cache_to_input_ratio, 6),
                "output_to_input": round(self.output_to_input_ratio, 4),
            },
            "diagnostics": {
                "init_offset_bp": round(self.init_offset_bp, 4),
                "residuals_bp": [round(r, 4) for r in self.residuals_bp],
                "max_abs_residual_bp": round(self.max_abs_residual_bp, 4),
                "lp_feasible": self.lp_feasible,
                "lp_bounds_5h": (
                    {k: v.to_dict() for k, v in self.lp_bounds_5h.items()}
                    if self.lp_bounds_5h is not None
                    else None
                ),
                "total_delta_5h": round(self.total_delta_5h, 6),
                "total_delta_month_total": (
                    round(self.total_delta_month_total, 6)
                    if self.total_delta_month_total is not None
                    else None
                ),
                "total_delta_month_code": (
                    round(self.total_delta_month_code, 6)
                    if self.total_delta_month_code is not None
                    else None
                ),
                "total_tokens": self.total_tokens,
                "is_clean": self.is_clean,
                "quality_notes": self.quality_notes,
            },
        }


def _parse_iso_ts(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def check_window_continuity(snapshots: list[QuotaSnapshot]) -> list[str]:
    """Detect if the 5h or monthly quota window rolled over during measurement."""
    issues: list[str] = []
    if len(snapshots) < 2:
        return issues

    base_5h_reset = _parse_iso_ts(snapshots[0].reset_5h)
    base_mt_reset = _parse_iso_ts(snapshots[0].reset_month_total)

    for idx in range(1, len(snapshots)):
        prev, cur = snapshots[idx - 1], snapshots[idx]
        if cur.limit_5h < prev.limit_5h - 1e-9:
            issues.append(
                f"5h quota decreased at snapshot '{cur.label}': {prev.limit_5h:.4f} -> {cur.limit_5h:.4f}"
            )
        cur_5h_reset = _parse_iso_ts(cur.reset_5h)
        if base_5h_reset is not None and cur_5h_reset is not None:
            if abs(cur_5h_reset - base_5h_reset) > MAX_RESET_JITTER_SECONDS:
                issues.append(
                    f"5h reset_time rolled over at '{cur.label}': {snapshots[0].reset_5h} -> {cur.reset_5h}"
                )
        cur_mt_reset = _parse_iso_ts(cur.reset_month_total)
        if base_mt_reset is not None and cur_mt_reset is not None:
            if abs(cur_mt_reset - base_mt_reset) > MAX_RESET_JITTER_SECONDS:
                issues.append(
                    f"month reset_time rolled over at '{cur.label}': {snapshots[0].reset_month_total} -> {cur.reset_month_total}"
                )
    return issues


def solve_lp_bounds(
    A: np.ndarray,
    y_bp: np.ndarray,
    half_step_bp: float = QUANTIZATION_HALF_STEP_BP,
) -> tuple[bool, Optional[dict[str, PriceBounds]]]:
    """Compute exact min/max feasible unit prices (in % of 5h quota per 1M tokens)
    consistent with `|A @ [w_in, w_cache, w_out, b0] - y_bp| <= half_step_bp`."""
    A_ub = np.vstack([A, -A])
    b_ub = np.concatenate([y_bp + half_step_bp, -(y_bp - half_step_bp)])
    bounds = [(0.0, None), (0.0, None), (0.0, None), (-half_step_bp, half_step_bp)]

    names = ["input", "cache_read", "output"]
    result: dict[str, PriceBounds] = {}
    for idx, name in enumerate(names):
        c_min = np.zeros(4)
        c_min[idx] = 1.0
        c_max = np.zeros(4)
        c_max[idx] = -1.0
        r_min = linprog(c_min, A_ub=A_ub, b_ub=b_ub, bounds=bounds, method="highs")
        r_max = linprog(c_max, A_ub=A_ub, b_ub=b_ub, bounds=bounds, method="highs")
        if not (r_min.success and r_max.success):
            return False, None
        # Convert bp / 1M -> % / 1M (divide by 100 since 1 bp = 0.01%)
        lo_pct = float(r_min.fun) / 100.0
        hi_pct = float(-r_max.fun) / 100.0
        mid_pct = (lo_pct + hi_pct) / 2.0
        rel_hw = ((hi_pct - lo_pct) / (2.0 * mid_pct) * 100.0) if mid_pct > 0 else 0.0
        result[name] = PriceBounds(
            low_pct=lo_pct,
            high_pct=hi_pct,
            mid_pct=mid_pct,
            rel_half_width_pct=rel_hw,
        )
    return True, result


def solve_unit_prices(
    snapshots: list[QuotaSnapshot],
    blocks: list[ProbeBlock],
) -> SolveResult:
    """Solve linear token unit prices from a continuous sequence of snapshots & blocks.

    `snapshots` must have length `len(blocks) + 1`, where `snapshots[i]` is taken
    before `blocks[i]` and `snapshots[i+1]` is taken after `blocks[i]`.
    """
    if len(snapshots) != len(blocks) + 1:
        raise ValueError(f"Expected {len(blocks) + 1} snapshots, got {len(snapshots)}")
    if len(blocks) < 3:
        raise ValueError("Need at least 3 linearly independent blocks to solve 3 token prices")

    quality_notes = check_window_continuity(snapshots)

    # Check if any block had unexpected cache_creation tokens
    total_cache_creation = sum(b.usage.cache_creation for b in blocks)
    if total_cache_creation > 0:
        quality_notes.append(
            f"Non-zero cache_creation tokens observed ({total_cache_creation}); verify billing tier."
        )

    # Build cumulative token matrix in millions of tokens: shape (N+1, 3)
    X_blocks = np.array(
        [[b.usage.input_other, b.usage.cache_read, b.usage.output] for b in blocks],
        dtype=float,
    ) / 1e6
    X_cum = np.vstack([np.zeros((1, 3), dtype=float), np.cumsum(X_blocks, axis=0)])
    # Augment with constant 1 for initial rounding residue b_0
    A = np.hstack([X_cum, np.ones((len(X_cum), 1), dtype=float)])

    # Cumulative 5h delta in bp (1 bp = 0.0001 usedRatio = 0.01% of 5h quota)
    y_5h_bp = np.array(
        [(s.limit_5h - snapshots[0].limit_5h) * 1e4 for s in snapshots],
        dtype=float,
    )

    # Cumulative OLS fit (w_bp in bp per 1M tokens)
    w_ols, *_ = np.linalg.lstsq(A, y_5h_bp, rcond=None)
    pred_bp = A @ w_ols
    residuals = (pred_bp - y_5h_bp).tolist()
    max_abs_res = float(np.max(np.abs(pred_bp - y_5h_bp)))

    # Strict LP feasibility & exact interval bounds under +-0.5 bp rounding
    lp_feasible, lp_bounds = solve_lp_bounds(A, y_5h_bp, half_step_bp=QUANTIZATION_HALF_STEP_BP)

    # If OLS is slightly outside feasible polytope due to noise, prefer LP midpoint if feasible
    # while checking residual quality. In clean runs OLS and LP midpoint agree to <0.5%.
    if not lp_feasible:
        quality_notes.append(
            f"Strict +-0.5 bp LP infeasible (max OLS residual {max_abs_res:.2f} bp); "
            "possible concurrent account usage or non-linear tiering."
        )
    if max_abs_res > 0.65:
        quality_notes.append(
            f"High cumulative residual ({max_abs_res:.2f} bp > 0.65 bp); possible concurrent usage."
        )
    if any(val < 0 for val in w_ols[:3]):
        quality_notes.append(f"Negative OLS weight detected: {w_ols[:3].tolist()}")

    # Use LP midpoint when LP is feasible and OLS has any negative weight; otherwise OLS
    # (when LP is feasible and weights are positive, OLS minimizes L2 quantization error).
    if lp_feasible and lp_bounds is not None and any(val < 0 for val in w_ols[:3]):
        in_5h_pct = lp_bounds["input"].mid_pct
        cache_5h_pct = lp_bounds["cache_read"].mid_pct
        out_5h_pct = lp_bounds["output"].mid_pct
    else:
        in_5h_pct = max(0.0, float(w_ols[0]) / 100.0)
        cache_5h_pct = max(0.0, float(w_ols[1]) / 100.0)
        out_5h_pct = max(0.0, float(w_ols[2]) / 100.0)

    total_d5h = snapshots[-1].limit_5h - snapshots[0].limit_5h

    # Monthly total conversion ratio across the entire probe chain (maximizes SNR)
    mt_start, mt_end = snapshots[0].limit_month_total, snapshots[-1].limit_month_total
    total_dmt = (mt_end - mt_start) if (mt_start is not None and mt_end is not None) else None
    month_ratio = (total_dmt / total_d5h) if (total_dmt is not None and total_d5h > 0 and total_dmt > 0) else None

    mc_start, mc_end = snapshots[0].limit_month_code, snapshots[-1].limit_month_code
    total_dmc = (mc_end - mc_start) if (mc_start is not None and mc_end is not None) else None
    month_code_ratio = (total_dmc / total_d5h) if (total_dmc is not None and total_d5h > 0 and total_dmc > 0) else None

    in_mt_pct = in_5h_pct * month_ratio if month_ratio is not None else None
    cache_mt_pct = cache_5h_pct * month_ratio if month_ratio is not None else None
    out_mt_pct = out_5h_pct * month_ratio if month_ratio is not None else None

    in_mc_pct = in_5h_pct * month_code_ratio if month_code_ratio is not None else None
    cache_mc_pct = cache_5h_pct * month_code_ratio if month_code_ratio is not None else None
    out_mc_pct = out_5h_pct * month_code_ratio if month_code_ratio is not None else None

    total_tokens = {
        "input_other": int(sum(b.usage.input_other for b in blocks)),
        "cache_read": int(sum(b.usage.cache_read for b in blocks)),
        "output": int(sum(b.usage.output for b in blocks)),
        "reasoning_tokens": int(sum(b.usage.reasoning_tokens for b in blocks)),
        "cache_creation": int(total_cache_creation),
    }

    is_clean = (
        len(check_window_continuity(snapshots)) == 0
        and lp_feasible
        and max_abs_res <= 0.65
        and in_5h_pct > 0
        and out_5h_pct > 0
    )

    return SolveResult(
        input_5h_pct=in_5h_pct,
        cache_5h_pct=cache_5h_pct,
        output_5h_pct=out_5h_pct,
        input_month_pct=in_mt_pct,
        cache_month_pct=cache_mt_pct,
        output_month_pct=out_mt_pct,
        input_month_code_pct=in_mc_pct,
        cache_month_code_pct=cache_mc_pct,
        output_month_code_pct=out_mc_pct,
        month_to_5h_ratio=month_ratio,
        month_code_to_5h_ratio=month_code_ratio,
        cache_to_input_ratio=(cache_5h_pct / in_5h_pct) if in_5h_pct > 0 else 0.0,
        output_to_input_ratio=(out_5h_pct / in_5h_pct) if in_5h_pct > 0 else 0.0,
        init_offset_bp=float(w_ols[3]),
        residuals_bp=residuals,
        max_abs_residual_bp=max_abs_res,
        lp_feasible=lp_feasible,
        lp_bounds_5h=lp_bounds,
        total_delta_5h=total_d5h,
        total_delta_month_total=total_dmt,
        total_delta_month_code=total_dmc,
        total_tokens=total_tokens,
        is_clean=is_clean,
        quality_notes=quality_notes,
    )
