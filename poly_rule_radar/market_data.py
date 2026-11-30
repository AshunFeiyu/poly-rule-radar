"""Gamma API, CLOB orderbook depth, dynamic taker fee, and binary Kelly EV engine."""

import json
import math
import subprocess
from typing import Any, Dict, List, Optional, Tuple

GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = "https://clob.polymarket.com"


def curl_json(url: str, timeout: int = 15) -> Any:
    raw = subprocess.check_output(
        ["curl", "-fsSL", "--retry", "2", "--max-time", str(timeout), url],
        text=True,
        stderr=subprocess.DEVNULL,
    )
    return json.loads(raw)


def parse_json_field(val: Any) -> Any:
    if isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            return None
    return val


def calc_vwap_fill(levels: List[Dict[str, Any]], target_usdc: float) -> Tuple[Optional[float], float]:
    spent = 0.0
    shares = 0.0
    for lv in levels:
        p = float(lv["price"])
        sz = float(lv["size"])
        lv_usdc = p * sz
        if spent + lv_usdc >= target_usdc:
            need = target_usdc - spent
            shares += need / p
            spent = target_usdc
            break
        spent += lv_usdc
        shares += sz
    avg = spent / shares if shares > 0 else None
    return avg, spent


def fetch_clob_book(token_id: str) -> Dict[str, Any]:
    bk = curl_json(f"{CLOB_BASE}/book?token_id={token_id}", timeout=12)
    bids = sorted(bk.get("bids", []), key=lambda x: -float(x["price"]))
    asks = sorted(bk.get("asks", []), key=lambda x: float(x["price"]))
    bb = float(bids[0]["price"]) if bids else None
    ba = float(asks[0]["price"]) if asks else None
    d2b = sum(float(x["price"]) * float(x["size"]) for x in bids if bb and float(x["price"]) >= bb - 0.02)
    d2a = sum(float(x["price"]) * float(x["size"]) for x in asks if ba and float(x["price"]) <= ba + 0.02)
    avg500, fill500 = calc_vwap_fill(asks, 500.0)
    return {
        "bid": bb,
        "ask": ba,
        "depth_2c_bid": round(d2b, 1),
        "depth_2c_ask": round(d2a, 1),
        "avg500": round(avg500, 4) if avg500 else None,
        "fill500": round(fill500, 1),
    }


def taker_fee_bps(entry_price: float, fee_rate: float) -> float:
    """Polymarket dynamic taker fee per dollar spent: rate * (1 - p) * 10000."""
    if fee_rate <= 0 or entry_price <= 0 or entry_price >= 1:
        return 0.0
    return round(fee_rate * (1.0 - entry_price) * 10000.0, 2)


def binary_kelly_ev(
    entry_price: float,
    win_prob: float,
    fee_bps: float = 0.0,
    kelly_fraction: float = 0.25,
    risk_cap_pct: float = 1.0,
) -> Dict[str, float]:
    """Exact binary payout ($1 vs $0) Kelly & EV math."""
    c = entry_price
    if c <= 0 or c >= 1:
        return {"ev_r": -1.0, "rr_gross": 0.0, "full_kelly_pct": 0.0, "frac_kelly_pct": 0.0, "rec_risk_pct": 0.0}
    b = (1.0 - c) / c
    cost_r = fee_bps / 10000.0
    win_net = b - cost_r
    loss_net = 1.0 + cost_r
    q = 1.0 - win_prob
    ev_r = win_prob * win_net - q * loss_net
    raw_k = max(0.0, (win_prob * win_net - q * loss_net) / (win_net * loss_net)) if win_net > 0 else 0.0
    frac_k = raw_k * kelly_fraction
    rec = min(frac_k * 100.0, risk_cap_pct) if ev_r >= 0.05 else 0.0
    return {
        "ev_r": round(ev_r, 4),
        "rr_gross": round(b, 4),
        "full_kelly_pct": round(raw_k * 100.0, 2),
        "frac_kelly_pct": round(frac_k * 100.0, 2),
        "rec_risk_pct": round(rec, 2),
    }


def lookup_market_by_qid_strict(qid: str) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Returns (market_dict_or_None, gamma_fetch_ok) so callers never mistake network failures for missing markets."""
    try:
        res = curl_json(f"{GAMMA_BASE}/markets?question_ids={qid}", timeout=12)
        if isinstance(res, list):
            return (res[0] if res else None), True
        return None, False
    except Exception:
        return None, False


def lookup_market_by_qid(qid: str) -> Optional[Dict[str, Any]]:
    gm, _ = lookup_market_by_qid_strict(qid)
    return gm


def fetch_top_disputed_markets_strict(pages: int = 4, limit: int = 100) -> Tuple[List[Dict[str, Any]], bool]:
    disputed: List[Dict[str, Any]] = []
    seen = set()
    all_ok = True
    for page in range(pages):
        url = f"{GAMMA_BASE}/markets?active=true&closed=false&order=volume24hr&ascending=false&limit={limit}&offset={page * limit}"
        try:
            batch = curl_json(url, timeout=18)
        except Exception:
            all_ok = False
            break
        if not isinstance(batch, list):
            all_ok = False
            break
        if not batch:
            break
        for m in batch:
            try:
                mid = m.get("id")
                if mid in seen:
                    continue
                seen.add(mid)
                ust = m.get("umaResolutionStatus")
                if ust not in ("disputed", "proposed"):
                    continue
                prices = parse_json_field(m.get("outcomePrices"))
                if not isinstance(prices, list) or len(prices) != 2 or any(isinstance(p, bool) or p is None for p in prices):
                    all_ok = False
                    continue
                p_yes = float(prices[0])
                p_no = float(prices[1])
                if not (math.isfinite(p_yes) and math.isfinite(p_no) and 0.0 <= p_yes <= 1.0 and 0.0 <= p_no <= 1.0):
                    all_ok = False
                    continue
                liq = float(m.get("liquidityNum") or 0)
                v24 = float(m.get("volume24hr") or 0)
                if 0.03 <= p_yes <= 0.97 and (v24 >= 2000 or liq >= 5000):
                    disputed.append(m)
            except Exception:
                all_ok = False
                continue
    return disputed, all_ok


def fetch_top_disputed_markets(pages: int = 4, limit: int = 100) -> List[Dict[str, Any]]:
    disputed, _ = fetch_top_disputed_markets_strict(pages=pages, limit=limit)
    return disputed
