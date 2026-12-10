"""Kimi Code OAuth authentication & device header builder."""

from __future__ import annotations

import json
import os
import platform
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import httpx

OAUTH_HOST = os.getenv("KIMI_OAUTH_HOST", "https://auth.kimi.com").rstrip("/")
OAUTH_CLIENT_ID = "17e5f671-d194-4dfb-9706-5516cb48c098"
CLIENT_VERSION = os.getenv("KIMI_CLIENT_VERSION", "2.9.1")


@dataclass(frozen=True)
class KimiCredentials:
    access_token: str
    refresh_token: Optional[str]
    device_id: str
    expires_at: float
    rotated_refresh_token: Optional[str] = None


def build_device_headers(device_id: str) -> dict[str, str]:
    sys_name = platform.system()
    if sys_name == "Darwin":
        plat = "darwin"
        model = f"macOS {platform.release()} {platform.machine()}"
    elif sys_name == "Windows":
        plat = "win32"
        model = f"Windows {platform.release()} {platform.machine()}"
    else:
        plat = "linux"
        model = f"Linux {platform.release()} {platform.machine()}"

    return {
        "User-Agent": f"kimi-code-cli/{CLIENT_VERSION}",
        "X-Msh-Platform": plat,
        "X-Msh-Version": CLIENT_VERSION,
        "X-Msh-Device-Name": platform.node() or "kimi-plan-calculator",
        "X-Msh-Device-Model": model,
        "X-Msh-Os-Version": platform.release() or "unknown",
        "X-Msh-Device-Id": device_id,
    }


def refresh_access_token(
    refresh_token: str,
    device_id: str,
    *,
    timeout: float = 30.0,
) -> KimiCredentials:
    """Exchange a Kimi refresh_token for a fresh access_token (and rotated refresh_token)."""
    headers = {
        **build_device_headers(device_id),
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    data = {
        "client_id": OAUTH_CLIENT_ID,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    }
    resp = httpx.post(f"{OAUTH_HOST}/api/oauth/token", headers=headers, data=data, timeout=timeout)
    if resp.status_code != 200:
        raise RuntimeError(
            f"OAuth token refresh failed (HTTP {resp.status_code}): {resp.text[:300]}"
        )
    payload = resp.json()
    access_token = payload.get("access_token")
    if not access_token:
        raise RuntimeError(f"OAuth refresh response missing access_token: {list(payload.keys())}")
    new_refresh = payload.get("refresh_token") or refresh_token
    expires_in = float(payload.get("expires_in", 900))
    return KimiCredentials(
        access_token=access_token,
        refresh_token=new_refresh,
        device_id=device_id,
        expires_at=time.time() + expires_in,
        rotated_refresh_token=new_refresh if new_refresh != refresh_token else None,
    )


def resolve_credentials(
    *,
    refresh_token: Optional[str] = None,
    access_token: Optional[str] = None,
    device_id: Optional[str] = None,
    rotated_token_out: Optional[Path] = None,
) -> KimiCredentials:
    """Resolve Kimi credentials from env vars or local ~/.kimi-code/credentials.

    Priority:
      1. Explicit / env KIMI_ACCESS_TOKEN (if provided directly without refresh).
      2. Explicit / env KIMI_REFRESH_TOKEN + KIMI_DEVICE_ID (refreshes via OAuth;
         writes rotated refresh_token to `rotated_token_out` if provided).
      3. Local ~/.kimi-code/credentials/kimi-code.json (uses access_token if still valid;
         avoids refreshing local CLI token unless explicitly allowed via KIMI_ALLOW_LOCAL_REFRESH=1).
    """
    access_token = access_token or os.getenv("KIMI_ACCESS_TOKEN")
    refresh_token = refresh_token or os.getenv("KIMI_REFRESH_TOKEN")
    device_id = device_id or os.getenv("KIMI_DEVICE_ID")

    if access_token:
        return KimiCredentials(
            access_token=access_token,
            refresh_token=refresh_token,
            device_id=device_id or str(uuid.uuid4()),
            expires_at=time.time() + 600,
        )

    if refresh_token:
        if not device_id:
            raise RuntimeError(
                "KIMI_DEVICE_ID is required when using KIMI_REFRESH_TOKEN "
                "(refresh tokens are bound to their issuing device_id)."
            )
        creds = refresh_access_token(refresh_token, device_id)
        if rotated_token_out and creds.rotated_refresh_token:
            rotated_token_out.parent.mkdir(parents=True, exist_ok=True)
            rotated_token_out.write_text(creds.rotated_refresh_token, encoding="utf-8")
        return creds

    # Fallback to local ~/.kimi-code installation for local dry-runs
    kimi_home = Path(os.getenv("KIMI_CODE_HOME", str(Path.home() / ".kimi-code")))
    cred_path = kimi_home / "credentials" / "kimi-code.json"
    dev_path = kimi_home / "device_id"
    if cred_path.exists():
        raw = json.loads(cred_path.read_text(encoding="utf-8"))
        local_dev_id = dev_path.read_text(encoding="utf-8").strip() if dev_path.exists() else str(uuid.uuid4())
        exp = float(raw.get("expires_at", 0))
        if raw.get("access_token") and exp - time.time() > 120:
            return KimiCredentials(
                access_token=raw["access_token"],
                refresh_token=raw.get("refresh_token"),
                device_id=local_dev_id,
                expires_at=exp,
            )
        if os.getenv("KIMI_ALLOW_LOCAL_REFRESH") == "1" and raw.get("refresh_token"):
            creds = refresh_access_token(raw["refresh_token"], local_dev_id)
            raw["access_token"] = creds.access_token
            raw["refresh_token"] = creds.refresh_token
            raw["expires_at"] = int(creds.expires_at)
            cred_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
            return creds
        raise RuntimeError(
            "Local ~/.kimi-code access_token is expired. Set KIMI_REFRESH_TOKEN + KIMI_DEVICE_ID "
            "(recommended: dedicated CI device via scripts/kimi_login.py) or open Kimi Code locally."
        )

    raise RuntimeError(
        "No Kimi credentials found. Set KIMI_REFRESH_TOKEN and KIMI_DEVICE_ID "
        "(see scripts/kimi_login.py)."
    )
