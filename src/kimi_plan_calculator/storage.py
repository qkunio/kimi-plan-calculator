"""Persistence layer for daily measurement artifacts and historical time series."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Optional

from .probe import MeasurementRun
from .solver import SolveResult

CST = timezone(timedelta(hours=8))

CSV_COLUMNS = [
    "date",
    "measured_at_cst",
    "plan_label",
    "model",
    "input_5h_pct",
    "cache_5h_pct",
    "output_5h_pct",
    "input_month_pct",
    "cache_month_pct",
    "output_month_pct",
    "input_month_code_pct",
    "cache_month_code_pct",
    "output_month_code_pct",
    "month_to_5h_ratio",
    "cache_to_input_ratio",
    "output_to_input_ratio",
    "max_abs_residual_bp",
    "lp_feasible",
    "is_clean",
]


@dataclass(frozen=True)
class HistoryEntry:
    date: str  # YYYY-MM-DD (Asia/Shanghai)
    measured_at_cst: str
    plan_label: str
    model: str
    input_5h_pct: float
    cache_5h_pct: float
    output_5h_pct: float
    input_month_pct: Optional[float]
    cache_month_pct: Optional[float]
    output_month_pct: Optional[float]
    input_month_code_pct: Optional[float]
    cache_month_code_pct: Optional[float]
    output_month_code_pct: Optional[float]
    month_to_5h_ratio: Optional[float]
    cache_to_input_ratio: float
    output_to_input_ratio: float
    max_abs_residual_bp: float
    lp_feasible: bool
    is_clean: bool
    lp_bounds_5h: Optional[dict[str, dict[str, float]]] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "measured_at_cst": self.measured_at_cst,
            "plan_label": self.plan_label,
            "model": self.model,
            "input_5h_pct": round(self.input_5h_pct, 4),
            "cache_5h_pct": round(self.cache_5h_pct, 5),
            "output_5h_pct": round(self.output_5h_pct, 4),
            "input_month_pct": round(self.input_month_pct, 4) if self.input_month_pct is not None else None,
            "cache_month_pct": round(self.cache_month_pct, 5) if self.cache_month_pct is not None else None,
            "output_month_pct": round(self.output_month_pct, 4) if self.output_month_pct is not None else None,
            "input_month_code_pct": round(self.input_month_code_pct, 4) if self.input_month_code_pct is not None else None,
            "cache_month_code_pct": round(self.cache_month_code_pct, 5) if self.cache_month_code_pct is not None else None,
            "output_month_code_pct": round(self.output_month_code_pct, 4) if self.output_month_code_pct is not None else None,
            "month_to_5h_ratio": round(self.month_to_5h_ratio, 6) if self.month_to_5h_ratio is not None else None,
            "cache_to_input_ratio": round(self.cache_to_input_ratio, 6),
            "output_to_input_ratio": round(self.output_to_input_ratio, 4),
            "max_abs_residual_bp": round(self.max_abs_residual_bp, 4),
            "lp_feasible": self.lp_feasible,
            "is_clean": self.is_clean,
            "lp_bounds_5h": self.lp_bounds_5h,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "HistoryEntry":
        return cls(
            date=str(d["date"]),
            measured_at_cst=str(d["measured_at_cst"]),
            plan_label=str(d.get("plan_label", "Pro199新套餐")),
            model=str(d.get("model", "k3.1-pro")),
            input_5h_pct=float(d["input_5h_pct"]),
            cache_5h_pct=float(d["cache_5h_pct"]),
            output_5h_pct=float(d["output_5h_pct"]),
            input_month_pct=float(d["input_month_pct"]) if d.get("input_month_pct") is not None else None,
            cache_month_pct=float(d["cache_month_pct"]) if d.get("cache_month_pct") is not None else None,
            output_month_pct=float(d["output_month_pct"]) if d.get("output_month_pct") is not None else None,
            input_month_code_pct=float(d["input_month_code_pct"]) if d.get("input_month_code_pct") is not None else None,
            cache_month_code_pct=float(d["cache_month_code_pct"]) if d.get("cache_month_code_pct") is not None else None,
            output_month_code_pct=float(d["output_month_code_pct"]) if d.get("output_month_code_pct") is not None else None,
            month_to_5h_ratio=float(d["month_to_5h_ratio"]) if d.get("month_to_5h_ratio") is not None else None,
            cache_to_input_ratio=float(d.get("cache_to_input_ratio", 0.0)),
            output_to_input_ratio=float(d.get("output_to_input_ratio", 0.0)),
            max_abs_residual_bp=float(d.get("max_abs_residual_bp", 0.0)),
            lp_feasible=bool(d.get("lp_feasible", True)),
            is_clean=bool(d.get("is_clean", True)),
            lp_bounds_5h=d.get("lp_bounds_5h"),
        )


def make_history_entry(
    result: SolveResult,
    *,
    model: str,
    plan_label: str = "Pro199新套餐",
    now: Optional[datetime] = None,
) -> HistoryEntry:
    ts = now.astimezone(CST) if now else datetime.now(CST)
    return HistoryEntry(
        date=ts.strftime("%Y-%m-%d"),
        measured_at_cst=ts.isoformat(timespec="seconds"),
        plan_label=plan_label,
        model=model,
        input_5h_pct=result.input_5h_pct,
        cache_5h_pct=result.cache_5h_pct,
        output_5h_pct=result.output_5h_pct,
        input_month_pct=result.input_month_pct,
        cache_month_pct=result.cache_month_pct,
        output_month_pct=result.output_month_pct,
        input_month_code_pct=result.input_month_code_pct,
        cache_month_code_pct=result.cache_month_code_pct,
        output_month_code_pct=result.output_month_code_pct,
        month_to_5h_ratio=result.month_to_5h_ratio,
        cache_to_input_ratio=result.cache_to_input_ratio,
        output_to_input_ratio=result.output_to_input_ratio,
        max_abs_residual_bp=result.max_abs_residual_bp,
        lp_feasible=result.lp_feasible,
        is_clean=result.is_clean,
        lp_bounds_5h=(
            {k: v.to_dict() for k, v in result.lp_bounds_5h.items()}
            if result.lp_bounds_5h is not None
            else None
        ),
    )


def load_history(data_dir: Path) -> list[HistoryEntry]:
    history_path = data_dir / "history.json"
    if not history_path.exists():
        return []
    raw = json.loads(history_path.read_text(encoding="utf-8"))
    items = raw if isinstance(raw, list) else raw.get("records", [])
    entries = [HistoryEntry.from_dict(item) for item in items]
    entries.sort(key=lambda e: e.date)
    return entries


def save_measurement(
    data_dir: Path,
    run: MeasurementRun,
    *,
    plan_label: str = "Pro199新套餐",
    now: Optional[datetime] = None,
) -> tuple[HistoryEntry, list[HistoryEntry], Path]:
    """Persist full daily JSON artifact and upsert history.json & history.csv."""
    entry = make_history_entry(run.result, model=run.model, plan_label=plan_label, now=now)

    existing = load_history(data_dir)
    if any(item.model != run.model for item in existing):
        raise ValueError(f"Use a separate data directory for {run.model}: {data_dir} contains another model")

    daily_dir = data_dir / "daily"
    daily_dir.mkdir(parents=True, exist_ok=True)
    daily_path = daily_dir / f"{entry.date}.json"

    daily_payload = {
        "date": entry.date,
        "measured_at_cst": entry.measured_at_cst,
        "plan_label": plan_label,
        "model": run.model,
        "attempt": run.attempt,
        "summary": entry.to_dict(),
        "solve": run.result.to_dict(),
        "snapshots": [s.to_dict() for s in run.snapshots],
        "blocks": [b.to_dict() for b in run.blocks],
    }
    daily_path.write_text(json.dumps(daily_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    history = [e for e in existing if e.date != entry.date]
    history.append(entry)
    history.sort(key=lambda e: e.date)

    history_json_path = data_dir / "history.json"
    history_json_path.write_text(
        json.dumps([e.to_dict() for e in history], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    history_csv_path = data_dir / "history.csv"
    with history_csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for item in history:
            row = item.to_dict()
            writer.writerow({col: row.get(col, "") for col in CSV_COLUMNS})

    return entry, history, daily_path
