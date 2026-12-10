"""Direct HTTP client for Kimi Code upstream API (https://api.kimi.com/coding/v1)."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Optional

import httpx

from .auth import KimiCredentials, build_device_headers

DEFAULT_API_BASE = os.getenv("KIMI_CODE_BASE_URL", "https://api.kimi.com/coding/v1").rstrip("/")
DEFAULT_MODEL = os.getenv("KIMI_MODEL", "k3.1-pro")


@dataclass(frozen=True)
class QuotaSnapshot:
    label: str
    timestamp_utc: str
    limit_5h: float
    limit_month_total: Optional[float]
    limit_month_code: Optional[float]
    limit_7d: Optional[float]
    reset_5h: Optional[str]
    reset_month_total: Optional[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "timestamp_utc": self.timestamp_utc,
            "limit_5h": self.limit_5h,
            "limit_month_total": self.limit_month_total,
            "limit_month_code": self.limit_month_code,
            "limit_7d": self.limit_7d,
            "reset_5h": self.reset_5h,
            "reset_month_total": self.reset_month_total,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "QuotaSnapshot":
        return cls(
            label=data["label"],
            timestamp_utc=data.get("timestamp_utc", ""),
            limit_5h=float(data["limit_5h"]),
            limit_month_total=float(data["limit_month_total"]) if data.get("limit_month_total") is not None else None,
            limit_month_code=float(data["limit_month_code"]) if data.get("limit_month_code") is not None else None,
            limit_7d=float(data["limit_7d"]) if data.get("limit_7d") is not None else None,
            reset_5h=data.get("reset_5h"),
            reset_month_total=data.get("reset_month_total"),
        )


@dataclass(frozen=True)
class TokenUsage:
    input_other: int
    cache_read: int
    output: int
    reasoning_tokens: int = 0
    cache_creation: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "input_other": self.input_other,
            "cache_read": self.cache_read,
            "output": self.output,
            "reasoning_tokens": self.reasoning_tokens,
            "cache_creation": self.cache_creation,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TokenUsage":
        return cls(
            input_other=int(data["input_other"]),
            cache_read=int(data["cache_read"]),
            output=int(data["output"]),
            reasoning_tokens=int(data.get("reasoning_tokens", 0)),
            cache_creation=int(data.get("cache_creation", 0)),
        )


class KimiDirectClient:
    """Minimal client talking directly to https://api.kimi.com/coding/v1."""

    def __init__(
        self,
        credentials: KimiCredentials,
        *,
        base_url: str = DEFAULT_API_BASE,
        model: str = DEFAULT_MODEL,
        timeout: float = 120.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        headers = {
            **build_device_headers(credentials.device_id),
            "Authorization": f"Bearer {credentials.access_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        self._client = httpx.Client(headers=headers, timeout=timeout)

    def __enter__(self) -> "KimiDirectClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def get_usages(self, label: str, *, settle_seconds: float = 1.5) -> QuotaSnapshot:
        if settle_seconds > 0:
            time.sleep(settle_seconds)

        last_err: Optional[Exception] = None
        for attempt in range(3):
            try:
                resp = self._client.get(f"{self.base_url}/usages")
                resp.raise_for_status()
                payload = resp.json()
                usages = payload.get("usages") or {}
                l5 = usages.get("limit_5h")
                if not l5 or l5.get("used_ratio") is None:
                    raise RuntimeError(f"/usages missing limit_5h.used_ratio: {payload}")

                def _ratio(key: str) -> Optional[float]:
                    entry = usages.get(key)
                    if isinstance(entry, dict) and entry.get("used_ratio") is not None:
                        return float(entry["used_ratio"])
                    return None

                def _reset(key: str) -> Optional[str]:
                    entry = usages.get(key)
                    if isinstance(entry, dict) and entry.get("reset_time"):
                        return str(entry["reset_time"])
                    return None

                return QuotaSnapshot(
                    label=label,
                    timestamp_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    limit_5h=float(l5["used_ratio"]),
                    limit_month_total=_ratio("limit_month_total"),
                    limit_month_code=_ratio("limit_month_code"),
                    limit_7d=_ratio("limit_7d"),
                    reset_5h=_reset("limit_5h"),
                    reset_month_total=_reset("limit_month_total"),
                )
            except Exception as err:
                last_err = err
                if attempt < 2:
                    time.sleep(2.0 * (attempt + 1))
        raise RuntimeError(f"Failed to fetch /usages after retries: {last_err}")

    def chat_completion(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
    ) -> TokenUsage:
        last_err: Optional[Exception] = None
        for attempt in range(3):
            try:
                resp = self._client.post(
                    f"{self.base_url}/chat/completions",
                    json={
                        "model": self.model,
                        "messages": messages,
                        "max_tokens": max_tokens,
                    },
                )
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(3.0 * (attempt + 1))
                    continue
                if resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {resp.status_code} from /chat/completions: {resp.text[:400]}")
                usage = resp.json().get("usage") or {}
                prompt_total = int(usage.get("prompt_tokens") or 0)
                cached = usage.get("cached_tokens")
                if cached is None:
                    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
                cached = int(cached or 0)
                cache_creation = int(
                    usage.get("cache_creation_input_tokens")
                    or (usage.get("prompt_tokens_details") or {}).get("cache_creation_tokens", 0)
                    or 0
                )
                input_other = max(0, prompt_total - cached - cache_creation)
                output = int(usage.get("completion_tokens") or 0)
                reasoning = int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0) or 0)
                return TokenUsage(
                    input_other=input_other,
                    cache_read=cached,
                    output=output,
                    reasoning_tokens=reasoning,
                    cache_creation=cache_creation,
                )
            except Exception as err:
                last_err = err
                if attempt < 2:
                    time.sleep(3.0 * (attempt + 1))
        raise RuntimeError(f"Chat completion failed after retries: {last_err}")
