"""Controlled 4-block orthogonal probe runner for Kimi Code unit pricing."""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from typing import Optional

from .client import KimiDirectClient, QuotaSnapshot, TokenUsage
from .solver import ProbeBlock, SolveResult, solve_unit_prices


@dataclass(frozen=True)
class ProbeConfig:
    # ~55k unique tokens for Block 1 (warmup + pure input_other)
    input_lines: int = int(os.getenv("PROBE_INPUT_LINES", "3600"))
    # 16 consecutive hits on the ~55k cached prefix (~880k cumulative cache_read)
    cache_hits: int = int(os.getenv("PROBE_CACHE_HITS", "16"))
    # ~3000 output tokens for Block 3 (pure output)
    output_max_tokens: int = int(os.getenv("PROBE_OUTPUT_MAX_TOKENS", "3000"))
    # Independent overdetermined mixed verification block (Block 4)
    mixed_input_lines: int = int(os.getenv("PROBE_MIXED_INPUT_LINES", "1200"))
    mixed_output_max_tokens: int = int(os.getenv("PROBE_MIXED_OUTPUT_MAX_TOKENS", "800"))
    # Wait after each block before reading /usages
    settle_seconds: float = float(os.getenv("PROBE_SETTLE_SECONDS", "2.0"))
    # Retries if concurrent user traffic or a 5h window reset contaminates the run
    max_attempts: int = int(os.getenv("PROBE_MAX_ATTEMPTS", "2"))


@dataclass(frozen=True)
class MeasurementRun:
    model: str
    snapshots: list[QuotaSnapshot]
    blocks: list[ProbeBlock]
    result: SolveResult
    attempt: int


def _make_unique_text(prefix_tag: str, lines: int, multiplier: int) -> str:
    run_salt = uuid.uuid4().hex[:6]
    return "\n".join(
        f"{prefix_tag}_{run_salt}_{i}_{uuid.uuid4().hex[:8]}: payload_{i * multiplier}"
        for i in range(lines)
    )


def run_measurement(
    client: KimiDirectClient,
    config: Optional[ProbeConfig] = None,
) -> MeasurementRun:
    """Execute the 4-block orthogonal probe and solve unit prices.

    If concurrent account usage or a 5h quota rollover breaks LP feasibility,
    retries up to `config.max_attempts` times and returns the cleanest run.
    """
    cfg = config or ProbeConfig()
    best_run: Optional[MeasurementRun] = None

    for attempt in range(1, cfg.max_attempts + 1):
        snapshots: list[QuotaSnapshot] = []
        blocks: list[ProbeBlock] = []

        u0 = client.get_usages("start", settle_seconds=cfg.settle_seconds)
        snapshots.append(u0)

        # Block 1: Pure high input_other, tiny output (max_tokens=1), zero cache_read
        shared_prefix = _make_unique_text("inp", cfg.input_lines, 29)
        tok_in = client.chat_completion(
            [
                {"role": "system", "content": shared_prefix},
                {"role": "user", "content": "Reply OK"},
            ],
            max_tokens=1,
        )
        u1 = client.get_usages("after_input", settle_seconds=cfg.settle_seconds)
        snapshots.append(u1)
        blocks.append(ProbeBlock("input_block", tok_in, 1, u0, u1))

        # Block 2: Accumulated high cache_read via N consecutive hits on shared_prefix
        agg_in = agg_cache = agg_out = agg_reason = agg_cc = 0
        for hit_idx in range(cfg.cache_hits):
            tok_hit = client.chat_completion(
                [
                    {"role": "system", "content": shared_prefix},
                    {"role": "user", "content": f"Cache hit {hit_idx}: reply OK"},
                ],
                max_tokens=1,
            )
            agg_in += tok_hit.input_other
            agg_cache += tok_hit.cache_read
            agg_out += tok_hit.output
            agg_reason += tok_hit.reasoning_tokens
            agg_cc += tok_hit.cache_creation
        tok_cache = TokenUsage(
            input_other=agg_in,
            cache_read=agg_cache,
            output=agg_out,
            reasoning_tokens=agg_reason,
            cache_creation=agg_cc,
        )
        u2 = client.get_usages(f"after_cache_{cfg.cache_hits}x", settle_seconds=cfg.settle_seconds)
        snapshots.append(u2)
        blocks.append(ProbeBlock(f"cache_block_{cfg.cache_hits}x", tok_cache, cfg.cache_hits, u1, u2))

        # Block 3: Pure high output, minimal input_other, zero cache_read
        tok_out = client.chat_completion(
            [
                {
                    "role": "user",
                    "content": (
                        "Output integers from 1 to 2000, one integer per line, "
                        "no markdown, no explanation, start immediately with 1."
                    ),
                }
            ],
            max_tokens=cfg.output_max_tokens,
        )
        u3 = client.get_usages("after_output", settle_seconds=cfg.settle_seconds)
        snapshots.append(u3)
        blocks.append(ProbeBlock("output_block", tok_out, 1, u2, u3))

        # Block 4: Independent mixed cross-validation block (detects concurrent traffic / nonlinearity)
        mixed_prefix = _make_unique_text("mix", cfg.mixed_input_lines, 37)
        tok_mix = client.chat_completion(
            [
                {"role": "system", "content": mixed_prefix},
                {
                    "role": "user",
                    "content": "Output integers from 1 to 500, one per line, start immediately with 1.",
                },
            ],
            max_tokens=cfg.mixed_output_max_tokens,
        )
        u4 = client.get_usages("after_mixed_check", settle_seconds=cfg.settle_seconds)
        snapshots.append(u4)
        blocks.append(ProbeBlock("mixed_check", tok_mix, 1, u3, u4))

        result = solve_unit_prices(snapshots, blocks)
        run = MeasurementRun(
            model=client.model,
            snapshots=snapshots,
            blocks=blocks,
            result=result,
            attempt=attempt,
        )
        if best_run is None or (
            run.result.is_clean and not best_run.result.is_clean
        ) or (
            run.result.max_abs_residual_bp < best_run.result.max_abs_residual_bp
        ):
            best_run = run

        if result.is_clean:
            return run

    assert best_run is not None
    return best_run
