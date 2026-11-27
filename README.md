# PolyRuleRadar

**Zero-dependency Polygon `UmaCtfAdapter.BulletinBoard` & UMA Dispute Radar for Polymarket Rule-Lawyer Traders.**

> Research & market-integrity monitoring tool only. Non-custodial, read-only, zero automated order placement.

## Why PolyRuleRadar Exists (The Verified API Blindspot)

Most Polymarket analytics bots poll `gamma-api.polymarket.com`, which frequently returns `clarifications: null` even **after** the Polymarket team posts binding rule clarifications directly on-chain to Polygon's `UmaCtfAdapter` (`0x65070BE91477460D8A7AeEb94ef92fe056C2f2A7`, `BulletinBoard.postUpdate`).

**Live Verified Proof (2026-11-27):**
- Market `#7023983` (*FAA Nov 13 ground stop software/configuration error*) showed `clarifications: null` on Gamma API, while `UmaCtfAdapter.getUpdates()` held an official Polymarket clarification (`ts=1795736701`) disqualifying feature-disable claims and anonymous sources.
- Within **90 minutes** of detection (`11:20 UTC` -> `12:55 UTC`), `NO` repriced from **`$0.685` -> `$0.760` (`+10.95%`)**.

## Features
- **Pure-Python On-Chain Listener (Zero `pip` dependencies)**: Built-in Keccak-256 + Polygon JSON-RPC `eth_getLogs` (`AncillaryDataUpdated`) + `eth_call` (`questions`, `getUpdates`).
- **Creator-Verified Filtering**: Ignores spam `BulletinBoard` posts by verifying `event.owner == questions(questionID).creator`.
- **Active UMA Dispute & `reset` Monitor**: Tracks high-volume `proposed` / `disputed` markets across Polymarket.
- **Fee-Aware Orderbook & Kelly Engine**: Models Polymarket's dynamic taker fee ($\text{rate} \times (1 - p)$) vs `0 bps` Limit Maker orders and real `$500` VWAP slippage.
- **Zero-Server GitHub Pages & Multi-Channel Alerts**: Ready for instant GitHub Pages deployment (`/docs`) or 30-minute auto-refresh via `deploy/github-actions-update_radar.yml`, publishing a live static HTML dashboard (`index.html`), standard **RSS 2.0 feed** (`feed.xml`), and public **JSON API** (`latest_snapshot.json`). Optionally dispatches deduplicated alerts to **Feishu, Discord, Slack, or Telegram** via environment variables / GitHub Secrets.

## Quick Start

```bash
# 1. Build offline demo dashboard, RSS feed & sample alert cards from verified snapshot
python3 run_radar.py demo

# 2. Run a live Polygon BulletinBoard + UMA dispute scan (last ~45h = 80,000 blocks)
python3 run_radar.py scan --lookback 80000

# 3. Optional: run continuous polling with Feishu / Discord / Slack / Telegram webhooks
export FEISHU_WEBHOOK_URL="https://open.feishu.cn/open-apis/bot/v2/hook/..."
# or DISCORD_WEBHOOK_URL / SLACK_WEBHOOK_URL / TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID
python3 run_radar.py watch --interval 300
```

## Zero-Cost Live Deployment (GitHub Pages)

### Option A — Instant Live Demo (10 seconds)
1. Go to **Settings -> Pages -> Build and deployment -> Source: Deploy from a branch**.
2. Select branch **`main`** and folder **`/docs`**, then click **Save**.
3. Your live dashboard (`/`), RSS feed (`/feed.xml`), and JSON API (`/latest_snapshot.json`) are live immediately at `https://ashunfeiyu.github.io/poly-rule-radar/`.

### Option B — Automatic 30-Minute Live Refresh (GitHub Actions)
1. In GitHub Web UI, click **Add file -> Create new file**, name it `.github/workflows/update_radar.yml`, and paste the contents of [`deploy/github-actions-update_radar.yml`](deploy/github-actions-update_radar.yml).
2. Switch **Settings -> Pages -> Source** to **GitHub Actions** and run the workflow once.
3. Your dashboard, RSS feed, and JSON API will auto-refresh every 30 minutes for \$0.
