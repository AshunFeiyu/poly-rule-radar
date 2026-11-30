"""Static dark-mode interactive HTML dashboard generator for PolyRuleRadar."""

import hashlib
import html
from typing import Any, Dict, List


def render_dashboard_html(snapshot: Dict[str, Any]) -> str:
    scanned_at = html.escape(snapshot.get("scanned_at_utc", ""))
    latest_block = snapshot.get("latest_block", 0)
    ledger: List[Dict[str, Any]] = snapshot.get("paper_ledger", [])
    blindspots: List[Dict[str, Any]] = snapshot.get("bulletin_alerts", [])
    disputes: List[Dict[str, Any]] = snapshot.get("active_disputes", [])

    def esc(v: Any) -> str:
        return html.escape(str(v if v is not None else "-"))

    ledger_rows = []
    for row in ledger:
        pnl = row.get("mtm_pnl_pct")
        pnl_cls = "pos" if (pnl is not None and pnl >= 0) else "neg"
        pnl_txt = f"{pnl:+.2f}%" if pnl is not None else "-"
        stale_tag = " <span class='badge warn'>STALE</span>" if row.get("mark_stale") else ""
        ledger_rows.append(
            f"<tr>"
            f"<td><span class='badge {esc(row.get('status_badge', 'live'))}'>{esc(row.get('status', 'OPEN'))}</span></td>"
            f"<td><strong>{esc(row.get('market_id'))}</strong><br><span class='muted'>{esc(row.get('title'))}</span></td>"
            f"<td>{esc(row.get('side'))} @ ${row.get('entry_price', 0):.4f}</td>"
            f"<td>${row.get('current_price', 0):.4f}{stale_tag}</td>"
            f"<td class='{pnl_cls}'><strong>{pnl_txt}</strong></td>"
            f"<td>{esc(row.get('ev_r_txt'))}</td>"
            f"<td class='muted'>{esc(row.get('thesis'))}</td>"
            f"</tr>"
        )

    blindspot_cards = []
    for item in blindspots[:12]:
        bs_val = item.get("api_blindspot")
        bs_badge = (
            "<span class='badge hot'>API BLINDSPOT</span>"
            if bs_val is True
            else ("<span class='badge muted-b'>SYNCED</span>" if bs_val is False else "<span class='badge warn'>API UNKNOWN</span>")
        )
        fe = item.get("fees_enabled")
        fr = item.get("fee_rate")
        if fe is True:
            fee_txt = f"Maker 0 bps / Taker {float(fr)*100:.1f}% dyn" if fr is not None else "Maker 0 bps / Taker dynamic"
        elif fe is False:
            fee_txt = "0 bps BOTH"
        else:
            fee_txt = "Unknown"
        blindspot_cards.append(
            f"<div class='card'>"
            f"<div class='card-head'><div>{bs_badge} <span class='badge'>{esc(item.get('uma_status') or 'active')}</span> "
            f"<span class='muted'>id={esc(item.get('market_id'))} · Vol24h ${float(item.get('v24') or 0):,.0f}</span></div>"
            f"<div class='muted'>{esc(item.get('update_utc'))}</div></div>"
            f"<h3>{esc(item.get('question'))}</h3>"
            f"<div class='metrics'><span>YES: <b>{esc(item.get('yes_bid'))} / {esc(item.get('yes_ask'))}</b></span>"
            f"<span>NO: <b>{esc(item.get('no_bid'))} / {esc(item.get('no_ask'))}</b></span>"
            f"<span>Fees: <b>{fee_txt}</b></span></div>"
            f"<blockquote>{esc((item.get('update_text') or '')[:420])}</blockquote>"
            f"</div>"
        )

    dispute_rows = []
    for d in disputes[:12]:
        fe = d.get("fees_enabled")
        fee_label = "Maker 0 bps / Taker dynamic" if fe is True else ("0 bps" if fe is False else "Unknown")
        dispute_rows.append(
            f"<tr>"
            f"<td><span class='badge warn'>{esc(str(d.get('uma_status', '')).upper())}</span></td>"
            f"<td><strong>{esc(d.get('market_id'))}</strong> · {esc(d.get('question'))}</td>"
            f"<td>${float(d.get('v24') or 0):,.0f}</td>"
            f"<td>${float(d.get('liq') or 0):,.0f}</td>"
            f"<td>{esc(d.get('yes_bid'))} / {esc(d.get('yes_ask'))}</td>"
            f"<td>{esc(d.get('no_bid'))} / {esc(d.get('no_ask'))}</td>"
            f"<td class='muted'>{fee_label}</td>"
            f"</tr>"
        )

    scan_warn = ""
    if snapshot.get("scan_complete") is False:
        scan_warn = (
            f"<div style='background:rgba(251,191,36,0.12);border:1px solid var(--amber);border-radius:10px;padding:10px 14px;margin-bottom:18px;font-size:13px;color:var(--amber);'>"
            f"Partial Scan Warning: failed_markets={esc(snapshot.get('failed_markets', 0))}, scan_gap_blocks={esc(snapshot.get('scan_gap_blocks', 0))}.</div>"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>PolyRuleRadar — On-Chain Polygon BulletinBoard &amp; UMA Dispute Monitor</title>
<style>
  :root {{ --bg:#0b101b; --panel:#121929; --border:#22304a; --text:#e6edf7; --muted:#8fa3bf; --accent:#4ea1ff; --green:#34d399; --red:#f87171; --amber:#fbbf24; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.5; }}
  .wrap {{ max-width:1180px; margin:0 auto; padding:28px 20px 60px; }}
  header {{ display:flex; justify-content:space-between; align-items:flex-end; flex-wrap:wrap; gap:16px; border-bottom:1px solid var(--border); padding-bottom:18px; margin-bottom:26px; }}
  h1 {{ margin:0; font-size:26px; letter-spacing:-0.3px; }}
  .sub {{ color:var(--muted); font-size:14px; margin-top:4px; }}
  .stats {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:14px; margin-bottom:28px; }}
  .stat {{ background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:16px; }}
  .stat .k {{ color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:0.6px; }}
  .stat .v {{ font-size:22px; font-weight:700; margin-top:6px; }}
  h2 {{ font-size:18px; margin:28px 0 12px; display:flex; align-items:center; gap:8px; }}
  table {{ width:100%; border-collapse:collapse; background:var(--panel); border:1px solid var(--border); border-radius:12px; overflow:hidden; font-size:13.5px; }}
  th, td {{ padding:11px 12px; border-bottom:1px solid var(--border); text-align:left; vertical-align:top; }}
  th {{ color:var(--muted); font-weight:600; font-size:12px; text-transform:uppercase; background:#0f1624; }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:700; background:#1e2c45; color:var(--accent); }}
  .badge.hot {{ background:rgba(248,113,113,0.16); color:var(--red); }}
  .badge.warn {{ background:rgba(251,191,36,0.16); color:var(--amber); }}
  .badge.live {{ background:rgba(52,211,153,0.16); color:var(--green); }}
  .badge.closed {{ background:rgba(78,161,255,0.16); color:var(--accent); }}
  .pos {{ color:var(--green); }} .neg {{ color:var(--red); }} .muted {{ color:var(--muted); font-size:12.5px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(340px,1fr)); gap:14px; }}
  .card {{ background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:16px; }}
  .card-head {{ display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:8px; }}
  .card h3 {{ margin:0 0 10px; font-size:15px; }}
  .metrics {{ display:flex; flex-wrap:wrap; gap:14px; font-size:13px; margin-bottom:10px; }}
  blockquote {{ margin:0; padding:10px 12px; border-left:3px solid var(--accent); background:#0d1422; color:#c9d7eb; font-size:12.5px; border-radius:0 8px 8px 0; }}
  footer {{ margin-top:42px; padding-top:16px; border-top:1px solid var(--border); color:var(--muted); font-size:12.5px; display:flex; justify-content:space-between; flex-wrap:wrap; gap:10px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>PolyRuleRadar</h1>
      <div class="sub">Zero-latency Polygon <code>UmaCtfAdapter.BulletinBoard</code> API-Blindspot &amp; UMA Dispute Monitor (Research Only)</div>
    </div>
    <div class="sub">Polygon Block <code>#{latest_block}</code> · Updated <code>{scanned_at}</code></div>
  </header>
  {scan_warn}
  <section class="stats">
    <div class="stat"><div class="k">Core Technical Moat</div><div class="v">Polygon Direct RPC</div><div class="muted">Catches clarifications hidden from Gamma API</div></div>
    <div class="stat"><div class="k">Historical Paper Case</div><div class="v pos">+10.95% (90m)</div><div class="muted">2026-11-27 #7023983 paper mark $0.685 → $0.760</div></div>
    <div class="stat"><div class="k">On-Chain Clarifications</div><div class="v">{len(blindspots)}</div><div class="muted">Non-sports active BulletinBoard alerts</div></div>
    <div class="stat"><div class="k">Active UMA Disputes</div><div class="v">{len(disputes)}</div><div class="muted">Filtered by volume &amp; Maker 0-bps EV</div></div>
  </section>

  <h2>1. Timestamped Paper-Trade Verification Ledger</h2>
  <table>
    <thead><tr><th>Status</th><th>Market</th><th>Entry (Maker)</th><th>Mark</th><th>MTM</th><th>Est. EV</th><th>Rule-Lawyer Edge</th></tr></thead>
    <tbody>{''.join(ledger_rows) if ledger_rows else '<tr><td colspan="7" class="muted">No entries yet.</td></tr>'}</tbody>
  </table>

  <h2>2. Polygon On-Chain BulletinBoard Clarifications (API Blindspot Feed)</h2>
  <div class="grid">{''.join(blindspot_cards) if blindspot_cards else '<div class="muted">No non-trivial active clarifications in current window.</div>'}</div>

  <h2>3. Active High-Volume UMA Proposed / Disputed Markets</h2>
  <table>
    <thead><tr><th>UMA</th><th>Market</th><th>24h Vol</th><th>Liquidity</th><th>YES Bid/Ask</th><th>NO Bid/Ask</th><th>Fee Regime</th></tr></thead>
    <tbody>{''.join(dispute_rows) if dispute_rows else '<tr><td colspan="7" class="muted">No active disputed markets above threshold.</td></tr>'}</tbody>
  </table>

    <footer>
    <div>PolyRuleRadar · Open-Source Research Tool (Non-Custodial, Read-Only, No Auto-Execution)</div>
    <div><a href="feed.xml" style="color:var(--accent);text-decoration:none;">RSS Feed</a> · <a href="latest_snapshot.json" style="color:var(--accent);text-decoration:none;">JSON API</a> · Built for Polymarket Builders Program</div>
  </footer>
</div>
</body>
</html>
"""


def render_rss_feed(snapshot: Dict[str, Any], site_url: str = "https://polymarket.com") -> str:
    """Generate a standard RSS 2.0 feed of on-chain BulletinBoard clarifications & disputes."""
    updated = html.escape(snapshot.get("scanned_at_utc", ""))
    items_xml: List[str] = []
    for it in snapshot.get("bulletin_alerts", [])[:20]:
        title = html.escape(f"[BulletinBoard] {it.get('question', '')} (id={it.get('market_id')})")
        link = html.escape(f"https://polymarket.com/market/{it.get('slug', '')}" if it.get("slug") else site_url)
        txt_hash = hashlib.sha256(str(it.get("update_text", "")).encode("utf-8")).hexdigest()[:12]
        guid = html.escape(f"bulletin-{it.get('market_id')}-{it.get('update_ts')}-{txt_hash}")
        desc = html.escape(
            f"API Blindspot={it.get('api_blindspot')} | Vol24h=${float(it.get('v24') or 0):,.0f} | "
            f"YES={it.get('yes_bid')}/{it.get('yes_ask')} | Update ({it.get('update_utc')}): {it.get('update_text', '')[:500]}"
        )
        items_xml.append(
            f"    <item>\n"
            f"      <title>{title}</title>\n"
            f"      <link>{link}</link>\n"
            f"      <guid isPermaLink=\"false\">{guid}</guid>\n"
            f"      <description>{desc}</description>\n"
            f"    </item>"
        )
    for d in snapshot.get("active_disputes", [])[:10]:
        title = html.escape(f"[UMA {str(d.get('uma_status', '')).upper()}] {d.get('question', '')} (id={d.get('market_id')})")
        guid = html.escape(f"dispute-{d.get('market_id')}-{d.get('uma_status')}")
        desc = html.escape(
            f"24h Vol=${float(d.get('v24') or 0):,.0f} | Liq=${float(d.get('liq') or 0):,.0f} | "
            f"YES={d.get('yes_bid')}/{d.get('yes_ask')} | NO={d.get('no_bid')}/{d.get('no_ask')}"
        )
        items_xml.append(
            f"    <item>\n"
            f"      <title>{title}</title>\n"
            f"      <link>{html.escape(site_url)}</link>\n"
            f"      <guid isPermaLink=\"false\">{guid}</guid>\n"
            f"      <description>{desc}</description>\n"
            f"    </item>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0">\n'
        '  <channel>\n'
        '    <title>PolyRuleRadar — On-Chain Polygon BulletinBoard &amp; UMA Disputes</title>\n'
        f'    <link>{html.escape(site_url)}</link>\n'
        f'    <description>Zero-latency Polygon UmaCtfAdapter clarifications &amp; active UMA disputes (Updated {updated})</description>\n'
        + "\n".join(items_xml)
        + "\n  </channel>\n</rss>\n"
    )

