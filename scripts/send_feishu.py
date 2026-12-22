#!/usr/bin/env python3
"""Deliver the daily Kimi Code quota report (and 7-day trend chart) to a Feishu user DM or group.

Auto-detects target type from `FEISHU_CHAT_ID`:
  - `ou_...` -> `receive_id_type=open_id` (personal DM)
  - `oc_...` -> `receive_id_type=chat_id` (group / 话题群)

Authentication strategy:
  1. For personal DM (`ou_...`), prefers Bot `tenant_access_token` (never expires,
     triggers real Feishu push notifications) when `FEISHU_APP_ID` + `FEISHU_APP_SECRET`
     are set, and automatically falls back to User OAuth (`FEISHU_USER_REFRESH_TOKEN`)
     if the bot lacks `im:message:send_as_bot`.
  2. For group chats (`oc_...`), prefers User OAuth (`FEISHU_USER_REFRESH_TOKEN`) if set
     (supporting rotation via `--rotated-token-out`), else falls back to Bot API / `lark-cli`.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Optional

import httpx

from kimi_plan_calculator.report import (
    REPO_URL,
    render_combined_card,
    render_feishu_card_payload,
    render_feishu_post_payload,
    should_show_chart,
)
from kimi_plan_calculator.storage import HistoryEntry, load_history

FEISHU_ACCOUNTS = os.getenv("FEISHU_ACCOUNTS_HOST", "https://accounts.feishu.cn").rstrip("/")
FEISHU_OPEN_API = os.getenv("FEISHU_OPEN_API_HOST", "https://open.feishu.cn").rstrip("/")


def _clean_secret(val: str) -> str:
    return val.lstrip("\ufeff").strip()


def _receive_id_type(target_id: str) -> str:
    if target_id.startswith("ou_"):
        return "open_id"
    if target_id.startswith("on_"):
        return "union_id"
    return "chat_id"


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


def _get_tenant_access_token(app_id: str, app_secret: str) -> str:
    resp = httpx.post(
        f"{FEISHU_OPEN_API}/open-apis/auth/v3/tenant_access_token/internal",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        json={"app_id": app_id, "app_secret": app_secret},
        timeout=30.0,
    )
    data = resp.json()
    if resp.status_code != 200 or data.get("code", 0) != 0 or not data.get("tenant_access_token"):
        raise RuntimeError(f"Feishu tenant_access_token failed (HTTP {resp.status_code}): {data}")
    return str(data["tenant_access_token"])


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


def _build_payload(
    *, msg_format: str, reports: list[tuple[list[HistoryEntry], Path]],
    repo_url: str, upload: Callable[[Path], str],
) -> tuple[str, dict]:
    rendered = [
        (history, upload(chart) if should_show_chart(history) and chart.exists() else None)
        for history, chart in reports
    ]
    if len(rendered) > 1:
        return "interactive", render_combined_card(rendered, repo_url=repo_url)
    history, image_key = rendered[0]
    if msg_format == "post":
        return "post", render_feishu_post_payload(history, repo_url=repo_url, image_key=image_key)
    return "interactive", render_feishu_card_payload(history, repo_url=repo_url, image_key=image_key)


def _send_via_open_api(
    *,
    mode: str,
    access_token: str,
    reports,
    target_id: str,
    post_out: Path,
    repo_url: str,
    msg_format: str = "card",
) -> dict:
    auth_headers = {"Authorization": f"Bearer {access_token}"}

    def upload(chart_file: Path) -> str:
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
        print(f"Uploaded trend chart ({mode}): image_key={image_key}")

        return image_key

    msg_type, payload_obj = _build_payload(
        msg_format=msg_format, reports=reports, repo_url=repo_url, upload=upload
    )
    post_out.parent.mkdir(parents=True, exist_ok=True)
    post_out.write_text(json.dumps(payload_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    rid_type = _receive_id_type(target_id)
    msg = httpx.post(
        f"{FEISHU_OPEN_API}/open-apis/im/v1/messages",
        params={"receive_id_type": rid_type},
        headers={**auth_headers, "Content-Type": "application/json"},
        json={
            "receive_id": target_id,
            "msg_type": msg_type,
            "content": json.dumps(payload_obj, ensure_ascii=False),
        },
        timeout=30.0,
    )
    if msg.status_code >= 400:
        raise RuntimeError(f"Feishu message send ({mode}) HTTP {msg.status_code}: {msg.text[:800]}")
    mbody = msg.json()
    if mbody.get("code", 0) != 0:
        raise RuntimeError(f"Feishu message send ({mode}) API error: {mbody}")
    return {
        "ok": True,
        "mode": mode,
        "msg_type": msg_type,
        "receive_id_type": rid_type,
        "message_id": (mbody.get("data") or {}).get("message_id"),
    }


def _send_via_lark_cli(
    *,
    reports,
    target_id: str,
    identity: str,
    post_out: Path,
    repo_url: str,
    msg_format: str = "card",
    dry_run: bool,
) -> None:
    def upload(chart_file: Path) -> str:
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

        return image_key

    msg_type, payload_obj = _build_payload(
        msg_format=msg_format, reports=reports, repo_url=repo_url, upload=upload
    )
    post_out.parent.mkdir(parents=True, exist_ok=True)
    post_out.write_text(json.dumps(payload_obj, ensure_ascii=False), encoding="utf-8")

    rel_post = os.path.relpath(post_out.resolve(), Path.cwd().resolve()).replace("\\", "/")
    target_flag = "--user-id" if target_id.startswith("ou_") else "--chat-id"
    send_cmd = [
        "im", "+messages-send",
        "--as", identity,
        target_flag, target_id,
        "--msg-type", msg_type,
        "--content", f"@{rel_post}",
        "--format", "json",
    ]
    if dry_run:
        send_cmd.append("--dry-run")

    send_out = _run_lark(send_cmd)
    print(send_out)


def main() -> int:
    parser = argparse.ArgumentParser(description="Deliver daily report to Feishu DM (ou_xxx) or group (oc_xxx).")
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--chart-path", default="charts/latest_7d.png")
    parser.add_argument("--include-flash", action="store_true")
    parser.add_argument("--post-out", default="out/card_feishu.json")
    parser.add_argument("--rotated-token-out", default=None)
    parser.add_argument("--chat-id", default=os.getenv("FEISHU_CHAT_ID", ""))
    parser.add_argument("--identity", default=os.getenv("FEISHU_IDENTITY", "auto"), choices=["auto", "bot", "user"])
    parser.add_argument("--msg-format", default=os.getenv("FEISHU_MSG_FORMAT", "card"), choices=["card", "post"])
    parser.add_argument("--repo-url", default=os.getenv("REPO_URL", REPO_URL))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    target_id = _clean_secret(args.chat_id)
    if not target_id:
        raise RuntimeError("FEISHU_CHAT_ID is required (oc_xxx for group or ou_xxx for DM).")

    history = load_history(Path(args.data_dir))
    if not history:
        raise RuntimeError("data/history.json is empty; run `kimi-plan-calculator measure` first.")

    user_refresh = _clean_secret(os.getenv("FEISHU_USER_REFRESH_TOKEN", ""))
    app_id = _clean_secret(os.getenv("FEISHU_APP_ID", ""))
    app_secret = _clean_secret(os.getenv("FEISHU_APP_SECRET", ""))
    reports = [(history, Path(args.chart_path))]
    if args.include_flash:
        flash = load_history(Path(args.data_dir) / "k3.2-flash")
        if not flash or flash[-1].date != history[-1].date:
            raise RuntimeError("Both models need measurements for the same day")
        reports.append((flash, Path(args.chart_path).with_name("k3.2-flash_7d.png")))
    post_out = Path(args.post_out)
    rotated_out = Path(args.rotated_token_out) if args.rotated_token_out else None

    if args.dry_run and app_id and app_secret:
        msg_type, payload_obj = _build_payload(
            msg_format=args.msg_format, reports=reports, repo_url=args.repo_url,
            upload=lambda _: "img_dry_run_placeholder",
        )
        post_out.parent.mkdir(parents=True, exist_ok=True)
        post_out.write_text(json.dumps(payload_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({
            "ok": True,
            "dry_run": True,
            "msg_type": msg_type,
            "receive_id_type": _receive_id_type(target_id),
            "payload": payload_obj,
        }, ensure_ascii=False, indent=2))
        return 0

    if app_id and app_secret:
        is_dm = target_id.startswith("ou_")
        if (args.identity == "bot") or (args.identity == "auto" and is_dm):
            try:
                tat = _get_tenant_access_token(app_id, app_secret)
                res = _send_via_open_api(
                    mode="bot_api",
                    access_token=tat,
                    reports=reports,
                    target_id=target_id,
                    post_out=post_out,
                    repo_url=args.repo_url,
                    msg_format=args.msg_format,
                )
                print(json.dumps(res, ensure_ascii=False))
                return 0
            except Exception as bot_err:
                if not user_refresh or args.identity == "bot":
                    raise
                print(f"Bot DM send failed ({bot_err}); falling back to user_oauth...")

        if user_refresh:
            uat = _refresh_feishu_user_token(app_id, app_secret, user_refresh, rotated_out)
            res = _send_via_open_api(
                mode="user_oauth",
                access_token=uat,
                reports=reports,
                target_id=target_id,
                post_out=post_out,
                repo_url=args.repo_url,
                msg_format=args.msg_format,
            )
            print(json.dumps(res, ensure_ascii=False))
            return 0

    _send_via_lark_cli(
        reports=reports,
        target_id=target_id,
        identity="user" if args.identity == "auto" else args.identity,
        post_out=post_out,
        repo_url=args.repo_url,
        msg_format=args.msg_format,
        dry_run=args.dry_run,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
