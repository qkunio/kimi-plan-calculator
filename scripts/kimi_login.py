#!/usr/bin/env python3
"""One-time Kimi OAuth Device-Code login helper for GitHub Actions.

Generates an isolated (KIMI_DEVICE_ID, KIMI_REFRESH_TOKEN) pair bound to a new
UUID so daily CI token refreshes NEVER log out your desktop Kimi Code CLI.
"""

from __future__ import annotations

import sys
import time
import uuid
import webbrowser

import httpx

from kimi_plan_calculator.auth import OAUTH_CLIENT_ID, OAUTH_HOST, build_device_headers


def main() -> int:
    device_id = str(uuid.uuid4())
    headers = {
        **build_device_headers(device_id),
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
    }

    with httpx.Client(headers=headers, timeout=30.0) as client:
        resp = client.post(
            f"{OAUTH_HOST}/api/oauth/device_authorization",
            data={"client_id": OAUTH_CLIENT_ID},
        )
        resp.raise_for_status()
        auth = resp.json()

        verify_url = auth["verification_uri_complete"]
        device_code = auth["device_code"]
        interval = max(int(auth.get("interval", 5)), 2)
        expires_in = int(auth.get("expires_in", 600))
        deadline = time.time() + expires_in

        print("请在浏览器中打开以下链接并确认授权（为 GitHub Actions 签发独立设备凭证）：")
        print(f"\n  {verify_url}\n")
        try:
            webbrowser.open(verify_url)
        except Exception:
            pass

        while time.time() < deadline:
            time.sleep(interval)
            tok = client.post(
                f"{OAUTH_HOST}/api/oauth/token",
                data={
                    "client_id": OAUTH_CLIENT_ID,
                    "device_code": device_code,
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                },
            )
            data = tok.json()
            if tok.status_code == 200 and data.get("access_token"):
                print("✅ 授权成功！请将以下两个值填入 GitHub 仓库 Secrets：\n")
                print(f"KIMI_DEVICE_ID={device_id}")
                print(f"KIMI_REFRESH_TOKEN={data['refresh_token']}")
                print("\n提示：Refresh token 每次刷新会轮换；建议同时配置 GH_SECRETS_TOKEN（仓库 Secrets 读写权限），")
                print("GitHub Actions 每次运行后会自动回写最新的 KIMI_REFRESH_TOKEN。")
                return 0

            err = data.get("error", "")
            if err == "authorization_pending":
                continue
            if err == "slow_down":
                interval += 2
                continue
            print(f"❌ 授权失败: {data}", file=sys.stderr)
            return 1

    print("❌ 授权超时，请重新运行脚本。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
