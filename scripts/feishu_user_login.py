#!/usr/bin/env python3
"""One-time Feishu OAuth Device-Code login helper (pure Bearer, portable for GitHub Actions).

Unlike local Windows/macOS `lark-cli` (which binds user tokens to OS hardware DPoP keys),
this script requests a pure Bearer `refresh_token` with `offline_access` + IM send scopes
so GitHub Actions on Ubuntu can post daily reports to external 话题群 on your behalf.
"""

from __future__ import annotations

import argparse
import base64
import os
import subprocess
import sys
import time
import webbrowser

import httpx

FEISHU_ACCOUNTS = os.getenv("FEISHU_ACCOUNTS_HOST", "https://accounts.feishu.cn").rstrip("/")
DEFAULT_SCOPES = "im:chat:read im:message im:message.send_as_user im:resource offline_access"


def main() -> int:
    parser = argparse.ArgumentParser(description="Obtain a portable Feishu user refresh_token for CI.")
    parser.add_argument("--app-id", default=os.getenv("FEISHU_APP_ID", ""))
    parser.add_argument("--app-secret", default=os.getenv("FEISHU_APP_SECRET", ""))
    parser.add_argument("--scope", default=DEFAULT_SCOPES)
    parser.add_argument("--set-gh-repo", default="", help="Optional owner/repo to set secrets via `gh secret set`")
    args = parser.parse_args()

    app_id = args.app_id or input("FEISHU_APP_ID (cli_xxx): ").strip()
    app_secret = args.app_secret or input("FEISHU_APP_SECRET: ").strip()
    if not app_id or not app_secret:
        print("Error: FEISHU_APP_ID and FEISHU_APP_SECRET are required.", file=sys.stderr)
        return 1

    basic = base64.b64encode(f"{app_id}:{app_secret}".encode("utf-8")).decode("ascii")

    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            f"{FEISHU_ACCOUNTS}/oauth/v1/device_authorization",
            headers={
                "Authorization": f"Basic {basic}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={"client_id": app_id, "scope": args.scope},
        )
        data = resp.json()
        if resp.status_code >= 400 or data.get("error"):
            print(f"Device authorization failed (HTTP {resp.status_code}): {data}", file=sys.stderr)
            return 1

        verify_url = data.get("verification_uri_complete") or data.get("verification_uri")
        device_code = data["device_code"]
        interval = max(int(data.get("interval", 5)), 2)
        expires_in = int(data.get("expires_in", 600))
        deadline = time.time() + expires_in

        print("请在浏览器或飞书内打开以下链接确认授权（签发 GitHub Actions 专用纯 Bearer 用户凭证）：\n")
        print(f"  {verify_url}\n")
        try:
            webbrowser.open(verify_url)
        except Exception:
            pass

        while time.time() < deadline:
            time.sleep(interval)
            tok = client.post(
                f"{FEISHU_ACCOUNTS}/oauth/v3/token",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "device_code": device_code,
                    "client_id": app_id,
                    "client_secret": app_secret,
                },
            )
            tdata = tok.json()
            if tok.status_code == 200 and tdata.get("refresh_token"):
                refresh_token = tdata["refresh_token"]
                if args.set_gh_repo:
                    for name, val in [
                        ("FEISHU_APP_ID", app_id),
                        ("FEISHU_APP_SECRET", app_secret),
                        ("FEISHU_USER_REFRESH_TOKEN", refresh_token),
                    ]:
                        subprocess.run(
                            ["gh", "secret", "set", name, "--repo", args.set_gh_repo],
                            input=val,
                            text=True,
                            check=True,
                        )
                    print(f"✅ 已直接将 FEISHU_APP_ID / FEISHU_APP_SECRET / FEISHU_USER_REFRESH_TOKEN 写入 {args.set_gh_repo} Secrets！")
                else:
                    print("✅ 授权成功！请将以下 Secret 填入 GitHub 仓库：\n")
                    print(f"FEISHU_USER_REFRESH_TOKEN={refresh_token}")
                return 0

            err = tdata.get("error", "")
            if err == "authorization_pending":
                continue
            if err == "slow_down":
                interval += 2
                continue
            print(f"❌ 授权失败 (HTTP {tok.status_code}): {tdata}", file=sys.stderr)
            return 1

    print("❌ 授权超时，请重新运行脚本。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
