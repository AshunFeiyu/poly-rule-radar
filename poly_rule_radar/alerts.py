"""Hardened multi-channel alert formatter & dispatcher with HTTP/business delivery verification & atomic state."""

import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def configured_channels() -> List[str]:
    ch: List[str] = []
    if os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"):
        ch.append("telegram")
    if os.environ.get("DISCORD_WEBHOOK_URL"):
        ch.append("discord")
    if os.environ.get("FEISHU_WEBHOOK_URL"):
        ch.append("feishu")
    if os.environ.get("SLACK_WEBHOOK_URL"):
        ch.append("slack")
    return ch


def load_seen(path: Path) -> Dict[str, Any]:
    bak = path.with_suffix(path.suffix + ".bak")
    if not path.exists() and not bak.exists():
        return {}
    last_err: Optional[Exception] = None
    for candidate in (path, bak):
        if not candidate.exists():
            continue
        try:
            data = json.loads(candidate.read_text())
            if not isinstance(data, dict):
                raise ValueError(f"Expected JSON dict in {candidate}, got {type(data).__name__}")
            return data
        except Exception as exc:
            last_err = exc
    raise ValueError(f"Corrupt state file {path} (and backup): {last_err}")


def save_seen(path: Path, seen: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
        except Exception:
            pass
    tmp = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    with open(tmp, "w") as f:
        json.dump(seen, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def format_bulletin_alert(item: Dict[str, Any]) -> str:
    fe = item.get("fees_enabled")
    fee_tag = "0 bps Maker (Taker fee ON)" if fe is True else ("0 bps Maker & Taker" if fe is False else "Fee regime unknown")
    bs = item.get("api_blindspot")
    blindspot_tag = (
        "YES (Gamma API = None!)"
        if bs is True
        else ("Synced" if bs is False else "UNKNOWN (Gamma lookup unavailable)")
    )
    return (
        f"[PolyRuleRadar] ON-CHAIN BULLETINBOARD CLARIFICATION\n"
        f"Market: {item['question']} (id={item['market_id']})\n"
        f"API Blindspot: {blindspot_tag} | UMA: {item.get('uma_status')} | 24h Vol: ${item.get('v24', 0):,.0f}\n"
        f"Live Prices: YES={item.get('yes_bid')}/{item.get('yes_ask')} | NO={item.get('no_bid')}/{item.get('no_ask')}\n"
        f"Fees: {fee_tag}\n"
        f"Official On-Chain Update ({item.get('update_utc')}):\n"
        f"{item.get('update_text', '')[:500]}\n"
        f"Link: https://polymarket.com/market/{item.get('slug', '')}"
    )


def format_x_post(item: Dict[str, Any]) -> str:
    return (
        f"On-chain Polygon BulletinBoard alert via PolyRuleRadar:\n\n"
        f"Market: {item['question']}\n"
        f"Gamma API clarifications: {item.get('gamma_clarifications')} (hidden from standard API scrapers)\n"
        f"24h Vol: ${item.get('v24', 0):,.0f} | Live YES {item.get('yes_bid')}/{item.get('yes_ask')}\n\n"
        f"Official clarification landed on Polygon ({item.get('update_utc')}):\n"
        f"\"{item.get('update_text', '')[:180]}...\"\n\n"
        f"Always use 0-bps Limit Maker orders on fee-enabled markets. #Polymarket #UMA"
    )


def _post_webhook(url: str, payload_obj: dict) -> Tuple[bool, int, str]:
    payload = json.dumps(payload_obj)
    proc = subprocess.run(
        [
            "curl", "-sS", "--max-time", "10",
            "-H", "Content-Type: application/json",
            "-d", payload,
            "-w", "\n%{http_code}",
            url,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return False, 0, proc.stderr.strip()
    parts = proc.stdout.rsplit("\n", 1)
    body = parts[0] if len(parts) == 2 else ""
    try:
        code = int(parts[-1].strip())
    except ValueError:
        code = 0
    return (200 <= code < 300), code, body


def dispatch_alert(text: str, only_channels: Optional[List[str]] = None) -> Dict[str, List[str]]:
    """Send alert to configured (or specified subset of) channels and verify HTTP + business responses."""
    delivered: List[str] = []
    failed: List[str] = []
    allow = set(only_channels) if only_channels is not None else None

    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID")
    if tg_token and tg_chat and (allow is None or "telegram" in allow):
        ok, _, body = _post_webhook(
            f"https://api.telegram.org/bot{tg_token}/sendMessage",
            {"chat_id": tg_chat, "text": text, "disable_web_page_preview": True},
        )
        biz_ok = False
        if ok:
            try:
                biz_ok = bool(json.loads(body).get("ok"))
            except Exception:
                biz_ok = False
        (delivered if biz_ok else failed).append("telegram")

    discord_url = os.environ.get("DISCORD_WEBHOOK_URL")
    if discord_url and (allow is None or "discord" in allow):
        ok, _, _ = _post_webhook(discord_url, {"content": text[:1950]})
        (delivered if ok else failed).append("discord")

    feishu_url = os.environ.get("FEISHU_WEBHOOK_URL")
    if feishu_url and (allow is None or "feishu" in allow):
        ok, _, body = _post_webhook(feishu_url, {"msg_type": "text", "content": {"text": text}})
        biz_ok = False
        if ok:
            try:
                j = json.loads(body)
                biz_ok = (j.get("code") == 0) or (j.get("StatusCode") == 0)
            except Exception:
                biz_ok = False
        (delivered if biz_ok else failed).append("feishu")

    slack_url = os.environ.get("SLACK_WEBHOOK_URL")
    if slack_url and (allow is None or "slack" in allow):
        ok, _, body = _post_webhook(slack_url, {"text": text})
        biz_ok = ok and body.strip().lower() == "ok"
        (delivered if biz_ok else failed).append("slack")

    return {"delivered": delivered, "failed": failed}
