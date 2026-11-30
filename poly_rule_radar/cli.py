"""CLI runner for PolyRuleRadar (scan, demo, watch)."""

import argparse
import hashlib
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from .alerts import configured_channels, dispatch_alert, format_bulletin_alert, format_x_post, load_seen, save_seen
from .dashboard import render_dashboard_html, render_rss_feed
from .market_data import (
    curl_json,
    fetch_clob_book,
    fetch_top_disputed_markets,
    fetch_top_disputed_markets_strict,
    GAMMA_BASE,
    lookup_market_by_qid,
    lookup_market_by_qid_strict,
    parse_json_field,
)
from .onchain import (
    PolygonRPC,
    SEL_GET_UPDATES,
    SEL_QUESTIONS,
    UMA_CTF_ADAPTER,
    decode_question,
    decode_updates,
)

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state"
DIST_DIR = ROOT / "dist"
SEEN_PATH = STATE_DIR / "seen_events.json"
CURSOR_PATH = STATE_DIR / "cursor.json"
PENDING_ALERTS_PATH = STATE_DIR / "pending_alerts.json"
LEDGER_PATH = STATE_DIR / "paper_ledger.json"
SNAPSHOT_PATH = DIST_DIR / "latest_snapshot.json"
HTML_PATH = DIST_DIR / "index.html"
RSS_PATH = DIST_DIR / "feed.xml"
PARENT_DATA_DIR = ROOT.parent / "data"
MAX_ALERT_RETRY_ATTEMPTS = 10


def _load_cursor_state() -> Dict[str, Any]:
    """Load cursor & unresolved gap metadata; fail loudly on corrupt or missing-field files instead of resetting to 0."""
    bak = CURSOR_PATH.with_suffix(CURSOR_PATH.suffix + ".bak")
    if not CURSOR_PATH.exists() and not bak.exists():
        return {"last_scanned_block": 0, "unresolved_gap_blocks": 0, "recorded_gap_ranges": []}
    data = load_seen(CURSOR_PATH)
    if "last_scanned_block" not in data:
        raise ValueError("cursor.json missing required 'last_scanned_block' field")
    raw_blk = data["last_scanned_block"]
    raw_gap = data.get("unresolved_gap_blocks", 0)
    raw_ranges = data.get("recorded_gap_ranges", [])
    if not isinstance(raw_blk, int) or isinstance(raw_blk, bool) or raw_blk < 0:
        raise ValueError(f"Invalid last_scanned_block in cursor.json: {raw_blk!r}")
    if not isinstance(raw_gap, int) or isinstance(raw_gap, bool) or raw_gap < 0:
        raise ValueError(f"Invalid unresolved_gap_blocks in cursor.json: {raw_gap!r}")
    if not isinstance(raw_ranges, list):
        raise ValueError("Invalid recorded_gap_ranges in cursor.json")
    for rng in raw_ranges:
        if (
            not isinstance(rng, list)
            or len(rng) != 2
            or any(not isinstance(x, int) or isinstance(x, bool) or x < 0 for x in rng)
            or rng[0] > rng[1]
        ):
            raise ValueError(f"Invalid gap range entry in cursor.json: {rng!r}")
    return {"last_scanned_block": raw_blk, "unresolved_gap_blocks": raw_gap, "recorded_gap_ranges": raw_ranges}


def _load_cursor() -> int:
    return int(_load_cursor_state()["last_scanned_block"])


def _save_cursor(block_num: int, unresolved_gap_blocks: int = 0, recorded_gap_ranges: list = None) -> None:
    save_seen(
        CURSOR_PATH,
        {
            "last_scanned_block": int(block_num),
            "unresolved_gap_blocks": int(max(0, unresolved_gap_blocks)),
            "recorded_gap_ranges": recorded_gap_ranges if recorded_gap_ranges is not None else [],
        },
    )


def _merge_legacy_delivered(seen: Dict[str, Any], qid: str, ts: int, dedup_key: str) -> Dict[str, Any]:
    """Backward-compatible dedup migration: honor legacy 'qid:timestamp' entries without re-alerting."""
    rec = seen.get(dedup_key)
    delivered: List[str] = []
    discovered_utc = ""
    if isinstance(rec, dict):
        delivered.extend(c for c in rec.get("delivered", []) if isinstance(c, str))
        discovered_utc = str(rec.get("discovered_utc", ""))

    legacy_key = f"{qid}:{ts}"
    legacy = seen.get(legacy_key)
    if isinstance(legacy, dict):
        delivered.extend(c for c in legacy.get("delivered", []) if isinstance(c, str))
        if not discovered_utc:
            discovered_utc = str(legacy.get("discovered_utc", ""))
    elif legacy is True:
        # Very old boolean seen schema -> treat all currently configured channels as already delivered
        delivered.extend(configured_channels())

    return {"discovered_utc": discovered_utc, "delivered": sorted(set(delivered))}


def _is_valid_prob(val: Any, *, allow_zero: bool = True, allow_one: bool = True) -> bool:
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return False
    f = float(val)
    if not math.isfinite(f):
        return False
    lo_ok = (f >= 0.0) if allow_zero else (f > 0.0)
    hi_ok = (f <= 1.0) if allow_one else (f < 1.0)
    return lo_ok and hi_ok


def _validate_ledger_row(row: Any) -> None:
    if not isinstance(row, dict):
        raise ValueError("Ledger row must be a JSON object")
    mid = row.get("market_id")
    if not isinstance(mid, str) or not mid.strip():
        raise ValueError(f"Ledger row missing valid market_id: {mid!r}")
    side = row.get("side")
    if not isinstance(side, str) or side.upper() not in ("YES", "NO"):
        raise ValueError(f"Ledger row invalid side: {side!r}")
    status = row.get("status")
    if not isinstance(status, str) or not status.strip():
        raise ValueError(f"Ledger row missing valid status: {status!r}")
    if not _is_valid_prob(row.get("entry_price"), allow_zero=False, allow_one=False):
        raise ValueError(f"Ledger row invalid entry_price: {row.get('entry_price')!r}")
    if "current_price" in row and row["current_price"] is not None:
        if not _is_valid_prob(row["current_price"], allow_zero=True, allow_one=True):
            raise ValueError(f"Ledger row invalid current_price: {row['current_price']!r}")
    if "mtm_pnl_pct" in row and row["mtm_pnl_pct"] is not None:
        pnl = row["mtm_pnl_pct"]
        if not isinstance(pnl, (int, float)) or isinstance(pnl, bool) or not math.isfinite(float(pnl)):
            raise ValueError(f"Ledger row non-finite mtm_pnl_pct: {pnl!r}")


def load_ledger() -> List[Dict[str, Any]]:
    bak = LEDGER_PATH.with_suffix(LEDGER_PATH.suffix + ".bak")
    if not LEDGER_PATH.exists() and not bak.exists():
        return []
    last_err = None
    for candidate in (LEDGER_PATH, bak):
        if not candidate.exists():
            continue
        try:
            data = json.loads(candidate.read_text())
            if not isinstance(data, list):
                raise ValueError(f"Expected JSON list of dicts in {candidate}")
            for row in data:
                _validate_ledger_row(row)
            return data
        except Exception as exc:
            last_err = exc
    raise ValueError(f"Corrupt paper ledger {LEDGER_PATH} (and backup): {last_err}")


def update_ledger_marks(ledger: List[Dict[str, Any]], live_fetch: bool = True) -> List[Dict[str, Any]]:
    updated = []
    for row in ledger:
        item = dict(row)
        item["mark_stale"] = False
        ep_ok = _is_valid_prob(item.get("entry_price"), allow_zero=False, allow_one=False)
        if not ep_ok:
            item["mark_stale"] = True
            item["mtm_pnl_pct"] = None

        if live_fetch and item.get("status") == "OPEN":
            try:
                m = curl_json(f"{GAMMA_BASE}/markets/{item['market_id']}", timeout=12)
                prices = parse_json_field(m.get("outcomePrices")) or []
                if len(prices) == 2 and isinstance(item.get("side"), str) and item["side"].upper() in ("YES", "NO"):
                    raw_mark = prices[0] if item["side"].upper() == "YES" else prices[1]
                    if isinstance(raw_mark, bool) or raw_mark is None:
                        item["mark_stale"] = True
                    else:
                        mark = float(raw_mark)
                        if not (math.isfinite(mark) and 0.0 <= mark <= 1.0):
                            item["mark_stale"] = True
                        else:
                            item["current_price"] = round(mark, 4)
                            if ep_ok:
                                pnl = round(((mark - float(item["entry_price"])) / float(item["entry_price"])) * 100.0, 2)
                                if math.isfinite(pnl):
                                    item["mtm_pnl_pct"] = pnl
                                else:
                                    item["mark_stale"] = True
                                    item["mtm_pnl_pct"] = None
                            else:
                                item["mark_stale"] = True
                                item["mtm_pnl_pct"] = None
                else:
                    item["mark_stale"] = True
            except Exception:
                item["mark_stale"] = True
        else:
            cp_raw = item.get("current_price")
            cp_ok = _is_valid_prob(cp_raw, allow_zero=True, allow_one=True)
            if ep_ok and cp_ok:
                pnl = round(((float(cp_raw) - float(item["entry_price"])) / float(item["entry_price"])) * 100.0, 2)
                if math.isfinite(pnl):
                    item["mtm_pnl_pct"] = pnl
                else:
                    item["mark_stale"] = True
                    item["mtm_pnl_pct"] = None
            else:
                item["mark_stale"] = True
                item["mtm_pnl_pct"] = None
        # Final guard: never return NaN/Inf current_price or mtm_pnl_pct with mark_stale=False
        cp_final = item.get("current_price")
        if cp_final is not None and not _is_valid_prob(cp_final, allow_zero=True, allow_one=True):
            item["mark_stale"] = True
            item["current_price"] = None
            item["mtm_pnl_pct"] = None
        pnl_final = item.get("mtm_pnl_pct")
        if pnl_final is not None and (not isinstance(pnl_final, (int, float)) or isinstance(pnl_final, bool) or not math.isfinite(float(pnl_final))):
            item["mark_stale"] = True
            item["mtm_pnl_pct"] = None
        updated.append(item)
    return updated


def run_demo() -> Dict[str, Any]:
    """Build dashboard & sample alert cards offline from verified cached scans."""
    bscan_path = PARENT_DATA_DIR / "bulletin_blindspots_scan.json"
    sscan_path = PARENT_DATA_DIR / "structural_arb_scan.json"
    latest_block = 0
    bulletin_alerts: List[Dict[str, Any]] = []
    active_disputes: List[Dict[str, Any]] = []

    if bscan_path.exists():
        bdata = json.loads(bscan_path.read_text())
        latest_block = bdata.get("latest_block", 0)
        for it in bdata.get("official_unresolved", []):
            g = it.get("gamma") or {}
            upds = it.get("official_updates") or []
            if not upds:
                continue
            last_u = upds[-1]
            txt = last_u.get("update", "")
            if "All markets associated with event" in txt and "will refer to" in txt:
                continue
            prices = g.get("prices") or []
            if len(prices) >= 2 and (float(prices[0]) >= 0.99 or float(prices[0]) <= 0.01):
                continue
            clob = it.get("clob") or {}
            yes_b = clob.get("Yes") or {}
            no_b = clob.get("No") or {}
            bulletin_alerts.append(
                {
                    "market_id": g.get("id"),
                    "question": g.get("question") or it["onchain"]["ancillary_head"][:100],
                    "slug": g.get("slug", ""),
                    "v24": float(g.get("volume24hr") or 0),
                    "uma_status": g.get("umaResolutionStatus"),
                    "fees_enabled": g.get("feesEnabled"),
                    "gamma_clarifications": g.get("clarifications"),
                    "api_blindspot": g.get("clarifications") is None,
                    "yes_bid": yes_b.get("bid"),
                    "yes_ask": yes_b.get("ask"),
                    "no_bid": no_b.get("bid"),
                    "no_ask": no_b.get("ask"),
                    "update_ts": last_u.get("timestamp", 0),
                    "update_utc": datetime.fromtimestamp(last_u.get("timestamp", 0), tz=timezone.utc).strftime(
                        "%Y-%m-%d %H:%M:%SZ"
                    ),
                    "update_text": txt,
                }
            )
        bulletin_alerts.sort(key=lambda x: x["v24"], reverse=True)

    if sscan_path.exists():
        sdata = json.loads(sscan_path.read_text())
        for d in sdata.get("disputed_candidates", []):
            active_disputes.append(
                {
                    "market_id": d.get("id"),
                    "question": d.get("question"),
                    "uma_status": d.get("umaStatus"),
                    "v24": float(d.get("v24") or 0),
                    "liq": float(d.get("liq") or 0),
                    "fees_enabled": d.get("feesEnabled"),
                    "yes_bid": (d.get("live_yes") or {}).get("bid"),
                    "yes_ask": (d.get("live_yes") or {}).get("ask"),
                    "no_bid": (d.get("live_no") or {}).get("bid"),
                    "no_ask": (d.get("live_no") or {}).get("ask"),
                }
            )
        active_disputes.sort(key=lambda x: x["v24"], reverse=True)

    ledger = update_ledger_marks(load_ledger(), live_fetch=False)
    snapshot = {
        "mode": "demo_cached",
        "scanned_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ"),
        "latest_block": latest_block,
        "paper_ledger": ledger,
        "bulletin_alerts": bulletin_alerts,
        "active_disputes": active_disputes,
    }
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_PATH.write_text(json.dumps(snapshot, indent=2))
    HTML_PATH.write_text(render_dashboard_html(snapshot))
    RSS_PATH.write_text(render_rss_feed(snapshot))

    print(f"[demo] Built dashboard -> {HTML_PATH}")
    print(f"[demo] Loaded {len(ledger)} ledger entries | {len(bulletin_alerts)} BulletinBoard alerts | {len(active_disputes)} UMA disputes")
    if bulletin_alerts:
        print("\n--- SAMPLE TELEGRAM / DISCORD ALERT ---")
        print(format_bulletin_alert(bulletin_alerts[0]))
        print("\n--- SAMPLE X / TWITTER POST ---")
        print(format_x_post(bulletin_alerts[0]))
    return snapshot


def run_live_scan(lookback_blocks: int = 80000, send_alerts: bool = True) -> Dict[str, Any]:
    """Run cursor-backed Polygon BulletinBoard + UMA dispute scan with per-market fault isolation & persistent retry queue."""
    rpc = PolygonRPC()
    latest_block = rpc.block_number()
    cursor_state = _load_cursor_state()
    cursor_block = int(cursor_state["last_scanned_block"])
    prev_unresolved_gap = int(cursor_state["unresolved_gap_blocks"])
    recorded_ranges = [tuple(r) for r in cursor_state.get("recorded_gap_ranges", []) if isinstance(r, (list, tuple)) and len(r) == 2]
    scan_gap_blocks = 0
    new_gap_range = None
    if cursor_block > 0 and cursor_block < latest_block:
        raw_from = min(latest_block - lookback_blocks, cursor_block + 1)
        clamped_from = max(1, raw_from, latest_block - 120000)
        if clamped_from > cursor_block + 1:
            scan_gap_blocks = clamped_from - (cursor_block + 1)
            new_gap_range = (cursor_block + 1, clamped_from - 1)
        from_block = clamped_from
    else:
        from_block = max(1, latest_block - lookback_blocks)
    # Deduplicate overlapping gap ranges so retrying after a failed scan NEVER double-counts (179,998 -> 359,996)!
    if new_gap_range is not None:
        merged_ranges = sorted(set(recorded_ranges + [new_gap_range]))
        collapsed: List[List[int]] = []
        for s_b, e_b in merged_ranges:
            if collapsed and s_b <= collapsed[-1][1] + 1:
                collapsed[-1][1] = max(collapsed[-1][1], e_b)
            else:
                collapsed.append([s_b, e_b])
        recorded_gap_out = collapsed
        total_unresolved_gap = max(prev_unresolved_gap, sum(e_b - s_b + 1 for s_b, e_b in collapsed))
    else:
        recorded_gap_out = [list(r) for r in recorded_ranges]
        total_unresolved_gap = prev_unresolved_gap
    print(
        f"[scan] Polygon block #{latest_block} (scanning {from_block}..{latest_block}, "
        f"cursor={cursor_block}, gap={scan_gap_blocks}, cumulative_gap={total_unresolved_gap})"
    )

    seen = load_seen(SEEN_PATH)
    pending_alerts = load_seen(PENDING_ALERTS_PATH)
    new_delivered_count = 0
    retried_this_run = set()

    # Drain persistent pending retry queue first AND persist immediately so subsequent RPC failure cannot cause duplicates!
    if send_alerts and pending_alerts:
        want_channels = configured_channels()
        pending_mutated = False
        for pkey in list(pending_alerts.keys()):
            entry = pending_alerts.get(pkey)
            if not isinstance(entry, dict):
                pending_alerts.pop(pkey, None)
                pending_mutated = True
                continue
            rec = seen.get(pkey)
            if not isinstance(rec, dict):
                rec = {"discovered_utc": str(entry.get("discovered_utc", "")), "delivered": []}
            missing = [c for c in entry.get("missing_channels", []) if c in want_channels and c not in rec.get("delivered", [])]
            if not missing:
                pending_alerts.pop(pkey, None)
                pending_mutated = True
                continue
            attempts = int(entry.get("attempts", 0))
            if attempts >= MAX_ALERT_RETRY_ATTEMPTS:
                retried_this_run.add(pkey)
                continue
            retried_this_run.add(pkey)
            res = dispatch_alert(str(entry.get("msg", "")), only_channels=missing)
            pending_mutated = True
            if res["delivered"]:
                rec["delivered"] = sorted(set(rec.get("delivered", []) + res["delivered"]))
                seen[pkey] = rec
                new_delivered_count += 1
            still_missing = [c for c in missing if c not in res["delivered"]]
            if not still_missing:
                pending_alerts.pop(pkey, None)
            else:
                entry["missing_channels"] = still_missing
                entry["attempts"] = attempts + 1
                pending_alerts[pkey] = entry
            # Persist per-item immediately so an exception on a subsequent item NEVER loses this delivery (fixes P1 #15)!
            save_seen(SEEN_PATH, seen)
            save_seen(PENDING_ALERTS_PATH, pending_alerts)
            pending_mutated = False
        if pending_mutated:
            save_seen(SEEN_PATH, seen)
            save_seen(PENDING_ALERTS_PATH, pending_alerts)

    logs = rpc.get_bulletin_logs(from_block, latest_block, UMA_CTF_ADAPTER)
    by_qid: Dict[str, List[Dict[str, Any]]] = {}
    for lg in logs:
        qid = lg["topics"][1]
        owner = "0x" + lg["topics"][2][-40:].lower()
        by_qid.setdefault(qid, []).append({"block": int(lg["blockNumber"], 16), "owner": owner})

    bulletin_alerts: List[Dict[str, Any]] = []
    failed_markets = 0

    for qid, posts in by_qid.items():
        try:
            q_raw = rpc.eth_call(UMA_CTF_ADAPTER, SEL_QUESTIONS + qid[2:].zfill(64))
            qd = decode_question(q_raw)
        except Exception:
            failed_markets += 1
            continue
        if qd["resolved"]:
            continue
        creator = qd["creator"]
        if not any(p["owner"] == creator for p in posts):
            continue
        try:
            u_raw = rpc.eth_call(UMA_CTF_ADAPTER, SEL_GET_UPDATES + qid[2:].zfill(64) + creator[2:].zfill(64))
            upds = decode_updates(u_raw)
        except Exception:
            failed_markets += 1
            continue
        if not upds:
            continue

        # Per-market Gamma lookup + numeric parsing inside fault-isolated try/except
        try:
            gm_opt, gamma_ok = lookup_market_by_qid_strict(qid)
            if not gamma_ok:
                failed_markets += 1
            gm = gm_opt or {}
            if gm.get("closed"):
                continue
            prices = parse_json_field(gm.get("outcomePrices")) or []
            if len(prices) >= 2 and (float(prices[0]) >= 0.99 or float(prices[0]) <= 0.01):
                continue
            v24_val = float(gm.get("volume24hr") or 0)
            raw_fs = gm.get("feeSchedule")
            fs = raw_fs if isinstance(raw_fs, dict) else {}
            if gm.get("feesEnabled"):
                raw_rate = fs.get("rate")
                if raw_rate is not None:
                    rate_f = float(raw_rate)
                    if not math.isfinite(rate_f) or rate_f < 0:
                        raise ValueError(f"Invalid feeSchedule.rate: {raw_rate!r}")
                    fee_rate_val = rate_f
                else:
                    fee_rate_val = None
            else:
                fee_rate_val = 0.0 if gm.get("feesEnabled") is False else None
            toks = parse_json_field(gm.get("clobTokenIds")) or []
        except Exception:
            failed_markets += 1
            continue

        yes_b, no_b = {}, {}
        if len(toks) == 2:
            try:
                yes_b = fetch_clob_book(toks[0])
                no_b = fetch_clob_book(toks[1])
            except Exception:
                pass

        # P1 #16 fix: Process ALL updates for this questionID (never silently drop earlier updates!)
        for upd in upds:
            txt = upd["update"]
            if "All markets associated with event" in txt and "will refer to" in txt:
                continue
            item = {
                "market_id": gm.get("id"),
                "question": gm.get("question") or qd["ancillaryData"][:100],
                "slug": gm.get("slug", ""),
                "v24": v24_val,
                "uma_status": gm.get("umaResolutionStatus"),
                "fees_enabled": gm.get("feesEnabled"),
                "fee_rate": fee_rate_val,
                "gamma_clarifications": gm.get("clarifications"),
                "api_blindspot": (gm.get("clarifications") is None) if gm else None,
                "yes_bid": yes_b.get("bid"),
                "yes_ask": yes_b.get("ask"),
                "no_bid": no_b.get("bid"),
                "no_ask": no_b.get("ask"),
                "update_ts": upd["timestamp"],
                "update_utc": datetime.fromtimestamp(upd["timestamp"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ"),
                "update_text": txt,
            }
            bulletin_alerts.append(item)

            # Content-hashed key with legacy 'qid:ts' migration; never bypass retry cap or double-retry in same run!
            txt_hash = hashlib.sha256(txt.encode("utf-8")).hexdigest()[:12]
            dedup_key = f"{qid}:{upd['timestamp']}:{txt_hash}"
            rec = _merge_legacy_delivered(seen, qid, upd["timestamp"], dedup_key)
            if not rec["discovered_utc"]:
                rec["discovered_utc"] = item["update_utc"]
            want_channels = configured_channels()
            missing_channels = [c for c in want_channels if c not in rec.get("delivered", [])]
            prev_attempts = int((pending_alerts.get(dedup_key) or {}).get("attempts", 0))
            if (
                send_alerts
                and item["v24"] >= 1000
                and missing_channels
                and dedup_key not in retried_this_run
                and prev_attempts < MAX_ALERT_RETRY_ATTEMPTS
            ):
                retried_this_run.add(dedup_key)
                msg = format_bulletin_alert(item)
                res = dispatch_alert(msg, only_channels=missing_channels)
                if res["delivered"]:
                    rec["delivered"] = sorted(set(rec.get("delivered", []) + res["delivered"]))
                    new_delivered_count += 1
                    print(f"[DELIVERED] id={item['market_id']} v24=${item['v24']:,.0f} channels={res['delivered']}")
                still_missing = [c for c in missing_channels if c not in res["delivered"]]
                if still_missing:
                    pending_alerts[dedup_key] = {
                        "discovered_utc": rec["discovered_utc"],
                        "msg": msg,
                        "missing_channels": still_missing,
                        "attempts": prev_attempts + 1,
                    }
                    print(f"[WARN DELIVERY FAILED] id={item['market_id']} failed={res['failed']} (queued in pending_alerts.json)")
                else:
                    pending_alerts.pop(dedup_key, None)
                seen[dedup_key] = rec
                # Persist immediately per dispatched alert so an exception on a later alert NEVER loses delivery state (fixes P1 #15)!
                save_seen(SEEN_PATH, seen)
                save_seen(PENDING_ALERTS_PATH, pending_alerts)
            else:
                seen[dedup_key] = rec

    bulletin_alerts.sort(key=lambda x: (x["v24"], x["update_ts"]), reverse=True)
    save_seen(SEEN_PATH, seen)
    save_seen(PENDING_ALERTS_PATH, pending_alerts)
    if failed_markets == 0:
        _save_cursor(latest_block, unresolved_gap_blocks=total_unresolved_gap, recorded_gap_ranges=recorded_gap_out)
    elif total_unresolved_gap > prev_unresolved_gap or recorded_gap_out != [list(r) for r in recorded_ranges]:
        _save_cursor(cursor_block, unresolved_gap_blocks=total_unresolved_gap, recorded_gap_ranges=recorded_gap_out)

    # Active high-volume UMA disputes (propagate Gamma failure into scan_complete!)
    raw_disputes, gamma_disputes_ok = fetch_top_disputed_markets_strict(pages=4, limit=100)
    active_disputes: List[Dict[str, Any]] = []
    tok_map: Dict[str, Dict[str, Any]] = {}
    tids = []
    for m in raw_disputes[:15]:
        toks = parse_json_field(m.get("clobTokenIds")) or []
        if len(toks) == 2:
            tids.extend(toks)
    with ThreadPoolExecutor(max_workers=10) as ex:
        futs = {ex.submit(fetch_clob_book, tid): tid for tid in set(tids)}
        for fut in as_completed(futs):
            tid = futs[fut]
            try:
                tok_map[tid] = fut.result()
            except Exception:
                tok_map[tid] = {}
    for m in raw_disputes[:15]:
        toks = parse_json_field(m.get("clobTokenIds")) or []
        yb = tok_map.get(toks[0], {}) if len(toks) == 2 else {}
        nb = tok_map.get(toks[1], {}) if len(toks) == 2 else {}
        active_disputes.append(
            {
                "market_id": m.get("id"),
                "question": m.get("question"),
                "uma_status": m.get("umaResolutionStatus"),
                "v24": float(m.get("volume24hr") or 0),
                "liq": float(m.get("liquidityNum") or 0),
                "fees_enabled": m.get("feesEnabled"),
                "yes_bid": yb.get("bid"),
                "yes_ask": yb.get("ask"),
                "no_bid": nb.get("bid"),
                "no_ask": nb.get("ask"),
            }
        )
    active_disputes.sort(key=lambda x: x["v24"], reverse=True)

    ledger = update_ledger_marks(load_ledger(), live_fetch=True)
    save_seen(LEDGER_PATH, ledger)

    snapshot = {
        "mode": "live",
        "scanned_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ"),
        "latest_block": latest_block,
        "scan_complete": (failed_markets == 0 and total_unresolved_gap == 0 and gamma_disputes_ok),
        "failed_markets": failed_markets,
        "scan_gap_blocks": total_unresolved_gap,
        "gamma_disputes_ok": gamma_disputes_ok,
        "pending_retries": len(pending_alerts),
        "paper_ledger": ledger,
        "bulletin_alerts": bulletin_alerts,
        "active_disputes": active_disputes,
    }
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_PATH.write_text(json.dumps(snapshot, indent=2))
    HTML_PATH.write_text(render_dashboard_html(snapshot))
    RSS_PATH.write_text(render_rss_feed(snapshot))
    print(f"[scan] Done. Delivered={new_delivered_count} | FailedMkts={failed_markets} | BulletinBoard={len(bulletin_alerts)} | Disputes={len(active_disputes)} | Dashboard -> {HTML_PATH}")
    return snapshot


def main() -> None:
    ap = argparse.ArgumentParser(prog="poly-rule-radar", description="Polymarket On-Chain BulletinBoard & UMA Dispute Radar")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo", help="Build dashboard & sample alerts offline from cached verified scan")
    p_scan = sub.add_parser("scan", help="Run live Polygon BulletinBoard & UMA dispute scan")
    p_scan.add_argument("--lookback", type=int, default=80000, help="Polygon blocks to scan (~80k = ~45h)")
    p_scan.add_argument("--no-dispatch", action="store_true", help="Do not send Telegram/Discord webhooks")
    p_watch = sub.add_parser("watch", help="Continuously poll Polygon and dispatch new alerts")
    p_watch.add_argument("--interval", type=int, default=300, help="Seconds between polls")
    p_watch.add_argument("--lookback", type=int, default=12000, help="Polygon blocks per poll (~6.5h)")
    args = ap.parse_args()

    if args.cmd == "demo":
        run_demo()
    elif args.cmd == "scan":
        run_live_scan(lookback_blocks=args.lookback, send_alerts=not args.no_dispatch)
    elif args.cmd == "watch":
        while True:
            try:
                run_live_scan(lookback_blocks=args.lookback, send_alerts=True)
            except Exception as e:
                print(f"[watch] error: {e}")
            time.sleep(args.interval)
