#!/usr/bin/env python3
"""Deliver the daily Kimi Code quota report (and 7-day trend chart) to a Feishu group/话题群.

Supports two authentication modes:
  1. Portable User OAuth (`FEISHU_USER_REFRESH_TOKEN` + `FEISHU_APP_ID` + `FEISHU_APP_SECRET`):
     Refreshes `user_access_token` via Feishu OAuth v3 (`https://accounts.feishu.cn/oauth/v3/token`),
     writes the rotated `refresh_token` to `--rotated-token-out` for GitHub Secrets persistence,
     and sends as YOUR user identity — works for external 话题群 where bots cannot join.
  2. Official Feishu CLI (`lark-cli`, `--identity user|bot`):
     Uses local `lark-cli` login (ideal for local runs or internal groups with a bot).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

import httpx

from kimi_plan_calculator.report import REPO_URL, render_feishu_post_payload, should_show_chart
from kimi_plan_calculator.storage import load_history

FEISHU_ACCOUNTS = os.getenv("FEISHU_ACCOUNTS_HOST", "https://accounts.feishu.cn").rstrip("/")
FEISHU_OPEN_API = os.getenv("FEISHU_OPEN_API_HOST", "https://open.feishu.cn").rstrip("/")


def _lark_bin() -> str:
    for candidate in ("lark-cli", "lark-cli.cmd", "lark-cli.exe"):
        found = shutil.which(candidate)
        if found:
            return found
    raise RuntimeError("lark-cli not found in PATH. Install via: npm install -g @larksuite/cli")


def _run_lark(args: list[str]) -> str:
    cmd = [_lark_bin(), *args]
    env = {
        **os.environ,
        "LARKSUITE_CLI_NO_UPDATE_NOTIFIER": "1",
        "LARKSUITE_CLI_NO_SKILLS_NOTIFIER": "1",
    }
    proc = subprocess.run(
        cmd,
        text=True,
        capture_output=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"lark-cli failed (exit {proc.returncode}): {' '.join(cmd)}\n"
            f"STDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
        )
    return proc.stdout


def _extract_image_key(raw_json: str) -> str:
    payload = json.loads(raw_json)
    key = payload.get("image_key") or (payload.get("data") or {}).get("image_key")
    if not key:
        raise RuntimeError(f"Feishu image upload did not return image_key: {raw_json[:300]}")
    return str(key)


def _refresh_feishu_user_token(
    app_id: str,
    app_secret: str,
    refresh_token: str,
    rotated_token_out: Optional[Path] = None,
) -> str:
    resp = httpx.post(
        f"{FEISHU_ACCOUNTS}/oauth/v3/token",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        json={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": app_id,
            "client_secret": app_secret,
        },
        timeout=30.0,
    )
    data = resp.json()
    if resp.status_code != 200 or not data.get("access_token"):
        raise RuntimeError(f"Feishu user token refresh failed (HTTP {resp.status_code}): {data}")

    new_refresh = data.get("refresh_token")
    if rotated_token_out and new_refresh:
        rotated_token_out.parent.mkdir(parents=True, exist_ok=True)
        rotated_token_out.write_text(str(new_refresh), encoding="utf-8")
    return str(data["access_token"])


def _send_via_user_oauth(
    *,
    history,
    chat_id: str,
    chart_file: Path,
    post_out: Path,
    repo_url: str,
    app_id: str,
    app_secret: str,
    user_refresh_token: str,
    rotated_token_out: Optional[Path],
    dry_run: bool,
) -> None:
    if dry_run:
        image_key = "img_dry_run_placeholder" if (should_show_chart(history) and chart_file.exists()) else None
        post_obj = render_feishu_post_payload(history, repo_url=repo_url, image_key=image_key)
        post_out.parent.mkdir(parents=True, exist_ok=True)
        post_out.write_text(json.dumps(post_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"ok": True, "mode": "user_oauth", "dry_run": True, "chat_id": chat_id, "post": post_obj}, ensure_ascii=False, indent=2))
        return

    access_token = _refresh_feishu_user_token(app_id, app_secret, user_refresh_token, rotated_token_out)
    auth_headers = {"Authorization": f"Bearer {access_token}"}

    image_key: Optional[str] = None
    if should_show_chart(history) and chart_file.exists():
        with chart_file.open("rb") as fh:
            up = httpx.post(
                f"{FEISHU_OPEN_API}/open-apis/im/v1/images",
                headers=auth_headers,
                data={"image_type": "message"},
                files={"image": (chart_file.name, fh, "image/png")},
                timeout=60.0,
            )
        if up.status_code >= 400:
            raise RuntimeError(f"Feishu image upload HTTP {up.status_code}: {up.text[:500]}")
        body = up.json()
        if body.get("code", 0) != 0:
            raise RuntimeError(f"Feishu image upload API error: {body}")
        image_key = _extract_image_key(up.text)
        print(f"Uploaded trend chart as user: image_key={image_key}")

    post_obj = render_feishu_post_payload(history, repo_url=repo_url, image_key=image_key)
    post_out.parent.mkdir(parents=True, exist_ok=True)
    post_out.write_text(json.dumps(post_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    msg = httpx.post(
        f"{FEISHU_OPEN_API}/open-apis/im/v1/messages",
        params={"receive_id_type": "chat_id"},
        headers={**auth_headers, "Content-Type": "application/json"},
        json={
            "receive_id": chat_id,
            "msg_type": "post",
            "content": json.dumps(post_obj, ensure_ascii=False),
        },
        timeout=30.0,
    )
    if msg.status_code >= 400:
        raise RuntimeError(f"Feishu message send HTTP {msg.status_code}: {msg.text[:800]}")
    mbody = msg.json()
    if mbody.get("code", 0) != 0:
        raise RuntimeError(f"Feishu message send API error: {mbody}")
    print(json.dumps({"ok": True, "mode": "user_oauth", "message_id": (mbody.get("data") or {}).get("message_id")}, ensure_ascii=False))


def _send_via_lark_cli(
    *,
    history,
    chat_id: str,
    identity: str,
    chart_file: Path,
    post_out: Path,
    repo_url: str,
    dry_run: bool,
) -> None:
    image_key: Optional[str] = None
    if should_show_chart(history) and chart_file.exists():
        rel_chart = os.path.relpath(chart_file.resolve(), Path.cwd().resolve()).replace("\\", "/")
        if dry_run:
            print(f"[dry-run] Would upload chart via lark-cli: {rel_chart}")
            image_key = "img_dry_run_placeholder"
        else:
            upload_out = _run_lark([
                "im", "images", "create",
                "--as", identity,
                "--data", '{"image_type":"message"}',
                "--file", f"image={rel_chart}",
                "--format", "json",
            ])
            image_key = _extract_image_key(upload_out)
            print(f"Uploaded trend chart via lark-cli ({identity}): image_key={image_key}")

    post_obj = render_feishu_post_payload(history, repo_url=repo_url, image_key=image_key)
    post_out.parent.mkdir(parents=True, exist_ok=True)
    post_out.write_text(json.dumps(post_obj, ensure_ascii=False), encoding="utf-8")

    rel_post = os.path.relpath(post_out.resolve(), Path.cwd().resolve()).replace("\\", "/")
    send_cmd = [
        "im", "+messages-send",
        "--as", identity,
        "--chat-id", chat_id,
        "--msg-type", "post",
        "--content", f"@{rel_post}",
        "--format", "json",
    ]
    if dry_run:
        send_cmd.append("--dry-run")

    send_out = _run_lark(send_cmd)
    print(send_out)


def main() -> int:
    parser = argparse.ArgumentParser(description="Deliver daily report to Feishu group / 话题群.")
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--chart-path", default="charts/latest_7d.png")
    parser.add_argument("--post-out", default="out/post_feishu.json")
    parser.add_argument("--rotated-token-out", default=None)
    parser.add_argument("--chat-id", default=os.getenv("FEISHU_CHAT_ID", ""))
    parser.add_argument("--identity", default=os.getenv("FEISHU_IDENTITY", "user"), choices=["bot", "user"])
    parser.add_argument("--repo-url", default=os.getenv("REPO_URL", REPO_URL))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not args.chat_id:
        raise RuntimeError("FEISHU_CHAT_ID is required (pass --chat-id or set FEISHU_CHAT_ID).")

    history = load_history(Path(args.data_dir))
    if not history:
        raise RuntimeError("data/history.json is empty; run `kimi-plan-calculator measure` first.")

    user_refresh = os.getenv("FEISHU_USER_REFRESH_TOKEN", "").lstrip("\ufeff").strip()
    app_id = os.getenv("FEISHU_APP_ID", "").lstrip("\ufeff").strip()
    app_secret = os.getenv("FEISHU_APP_SECRET", "").lstrip("\ufeff").strip()
    chat_id = args.chat_id.lstrip("\ufeff").strip()

    if user_refresh and app_id and app_secret:
        _send_via_user_oauth(
            history=history,
            chat_id=chat_id,
            chart_file=Path(args.chart_path),
            post_out=Path(args.post_out),
            repo_url=args.repo_url,
            app_id=app_id,
            app_secret=app_secret,
            user_refresh_token=user_refresh,
            rotated_token_out=Path(args.rotated_token_out) if args.rotated_token_out else None,
            dry_run=args.dry_run,
        )
    else:
        _send_via_lark_cli(
            history=history,
            chat_id=chat_id,
            identity=args.identity,
            chart_file=Path(args.chart_path),
            post_out=Path(args.post_out),
            repo_url=args.repo_url,
            dry_run=args.dry_run,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
