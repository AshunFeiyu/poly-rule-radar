"""Multi-channel alert formatter & dispatcher (Telegram, Discord, X-ready cards) with dedup."""

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List


def load_seen(path: Path) -> Dict[str, str]:
    if path.exists():
        try:
            return json.loads(path.read_text())
        except Exception:
            return {}
    return {}


def save_seen(path: Path, seen: Dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(seen, indent=2))


def format_bulletin_alert(item: Dict[str, Any]) -> str:
    fee_tag = "0 bps Maker (Taker fee ON)" if item.get("fees_enabled") else "0 bps Maker & Taker"
    blindspot_tag = "YES (Gamma API = None!)" if item.get("api_blindspot") else "Synced"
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


def dispatch_alert(text: str) -> List[str]:
    sent: List[str] = []
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID")
    if tg_token and tg_chat:
        payload = json.dumps({"chat_id": tg_chat, "text": text, "disable_web_page_preview": True})
        subprocess.run(
            [
                "curl", "-fsSL", "--max-time", "10",
                "-H", "Content-Type: application/json",
                "-d", payload,
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
            ],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        sent.append("telegram")

    discord_url = os.environ.get("DISCORD_WEBHOOK_URL")
    if discord_url:
        payload = json.dumps({"content": text[:1950]})
        subprocess.run(
            [
                "curl", "-fsSL", "--max-time", "10",
                "-H", "Content-Type: application/json",
                "-d", payload,
                discord_url,
            ],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        sent.append("discord")

    feishu_url = os.environ.get("FEISHU_WEBHOOK_URL")
    if feishu_url:
        payload = json.dumps({"msg_type": "text", "content": {"text": text}})
        subprocess.run(
            [
                "curl", "-fsSL", "--max-time", "10",
                "-H", "Content-Type: application/json",
                "-d", payload,
                feishu_url,
            ],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        sent.append("feishu")

    slack_url = os.environ.get("SLACK_WEBHOOK_URL")
    if slack_url:
        payload = json.dumps({"text": text})
        subprocess.run(
            [
                "curl", "-fsSL", "--max-time", "10",
                "-H", "Content-Type: application/json",
                "-d", payload,
                slack_url,
            ],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        sent.append("slack")
    return sent
