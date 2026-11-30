"""Pure-Python Polygon RPC, Keccak-256, UmaCtfAdapter & OptimisticOracleV2 client."""

import json
import subprocess
import time
from typing import Any, Dict, List, Optional

DEFAULT_RPCS = [
    "https://polygon-bor-rpc.publicnode.com",
    "https://1rpc.io/matic",
    "https://polygon.drpc.org",
]

UMA_CTF_ADAPTER = "0x65070BE91477460D8A7AeEb94ef92fe056C2f2A7"

_RC = [
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
    0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
]
_R = [
    [0, 36, 3, 41, 18],
    [1, 44, 10, 45, 2],
    [62, 6, 43, 15, 61],
    [28, 55, 25, 21, 56],
    [27, 20, 39, 8, 14],
]
_MASK64 = (1 << 64) - 1


def _rol64(x: int, n: int) -> int:
    return ((x << n) | (x >> (64 - n))) & _MASK64


def _keccak_f1600(state: List[List[int]]) -> None:
    for rc in _RC:
        C = [state[x][0] ^ state[x][1] ^ state[x][2] ^ state[x][3] ^ state[x][4] for x in range(5)]
        D = [C[(x - 1) % 5] ^ _rol64(C[(x + 1) % 5], 1) for x in range(5)]
        for x in range(5):
            for y in range(5):
                state[x][y] ^= D[x]
        B = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                B[y][(2 * x + 3 * y) % 5] = _rol64(state[x][y], _R[x][y])
        for x in range(5):
            for y in range(5):
                state[x][y] = B[x][y] ^ ((~B[(x + 1) % 5][y]) & B[(x + 2) % 5][y])
        state[0][0] ^= rc


def keccak256(data: bytes) -> bytes:
    rate = 136
    padded = bytearray(data)
    # Keccak-256 pad10*1: if 1 byte remains in block (len % 136 == 135), combine 0x01 | 0x80 = 0x81
    if len(padded) % rate == rate - 1:
        padded.append(0x81)
    else:
        padded.append(0x01)
        while len(padded) % rate != rate - 1:
            padded.append(0x00)
        padded.append(0x80)
    state = [[0] * 5 for _ in range(5)]
    for i in range(0, len(padded), rate):
        block = padded[i : i + rate]
        for j in range(rate // 8):
            lane = int.from_bytes(block[j * 8 : (j + 1) * 8], "little")
            state[j % 5][j // 5] ^= lane
        _keccak_f1600(state)
    out = bytearray()
    for j in range(4):
        out.extend(state[j % 5][j // 5].to_bytes(8, "little"))
    return bytes(out)


def selector(sig: str) -> str:
    return "0x" + keccak256(sig.encode()).hex()[:8]


TOPIC_ANCILLARY_UPDATED = "0x" + keccak256(b"AncillaryDataUpdated(bytes32,address,bytes)").hex()
SEL_QUESTIONS = selector("questions(bytes32)")
SEL_GET_UPDATES = selector("getUpdates(bytes32,address)")


class PolygonRPC:
    def __init__(self, rpcs: Optional[List[str]] = None, timeout: int = 18):
        self.rpcs = rpcs or list(DEFAULT_RPCS)
        self.timeout = timeout

    def call(self, method: str, params: list) -> Dict[str, Any]:
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        last_err: Optional[Exception] = None
        for url in self.rpcs:
            try:
                raw = subprocess.check_output(
                    [
                        "curl", "-fsSL", "--max-time", str(self.timeout),
                        "-H", "Content-Type: application/json",
                        "-d", payload,
                        url,
                    ],
                    text=True,
                    stderr=subprocess.DEVNULL,
                )
                data = json.loads(raw)
                if "error" in data and "result" not in data:
                    last_err = RuntimeError(f"{url}: {data['error']}")
                    continue
                return data
            except Exception as e:
                last_err = e
                time.sleep(0.2)
        raise RuntimeError(f"All Polygon RPCs failed for {method}: {last_err}")

    def block_number(self) -> int:
        return int(self.call("eth_blockNumber", [])["result"], 16)

    def eth_call(self, to: str, data_hex: str) -> bytes:
        res = self.call("eth_call", [{"to": to, "data": data_hex}, "latest"])
        return bytes.fromhex(res["result"][2:])

    def get_bulletin_logs(
        self,
        from_block: int,
        to_block: int,
        adapter: str = UMA_CTF_ADAPTER,
        chunk_size: int = 9000,
    ) -> List[Dict[str, Any]]:
        logs: List[Dict[str, Any]] = []
        cur = from_block
        while cur <= to_block:
            end = min(cur + chunk_size - 1, to_block)
            res = self.call(
                "eth_getLogs",
                [
                    {
                        "address": adapter,
                        "fromBlock": hex(cur),
                        "toBlock": hex(end),
                        "topics": [TOPIC_ANCILLARY_UPDATED],
                    }
                ],
            )
            logs.extend(res.get("result") or [])
            cur = end + 1
        return logs


MAX_ABI_BYTES = 65536
MAX_ABI_UPDATES = 2048


def decode_bytes_data(hex_data: str) -> str:
    if not hex_data:
        return ""
    body = hex_data[2:] if hex_data.startswith("0x") else hex_data
    if len(body) % 2 != 0:
        raise ValueError("Odd-length hex data")
    raw = bytes.fromhex(body)
    if len(raw) < 64 or (len(raw) % 32) != 0:
        raise ValueError(f"Truncated or unpadded ABI bytes payload: {len(raw)} bytes")
    off = int.from_bytes(raw[0:32], "big")
    if off < 32 or (off % 32) != 0 or off > len(raw) - 32:
        raise ValueError(f"Invalid ABI bytes offset: {off}")
    length = int.from_bytes(raw[off : off + 32], "big")
    padded_len = ((length + 31) // 32) * 32
    if length > MAX_ABI_BYTES or off + 32 + padded_len > len(raw):
        raise ValueError(f"Invalid/truncated ABI bytes length: {length}")
    return raw[off + 32 : off + 32 + length].decode("utf-8", errors="replace")


def decode_question(raw: bytes) -> Dict[str, Any]:
    if len(raw) < 12 * 32 or (len(raw) % 32) != 0:
        raise ValueError(f"Truncated or unpadded questions() ABI output: {len(raw)} bytes")
    words = [int.from_bytes(raw[i * 32 : (i + 1) * 32], "big") for i in range(12)]
    req_ts, reward, bond, liveness, manual_ts = words[0:5]
    resolved, paused, reset, refund = [bool(w) for w in words[5:9]]
    creator = "0x" + raw[10 * 32 + 12 : 11 * 32].hex()
    off = words[11]
    if off < 12 * 32 or (off % 32) != 0 or off > len(raw) - 32:
        raise ValueError(f"Invalid ancillaryData offset in questions(): {off}")
    alen = int.from_bytes(raw[off : off + 32], "big")
    padded_alen = ((alen + 31) // 32) * 32
    if alen > MAX_ABI_BYTES or off + 32 + padded_alen > len(raw):
        raise ValueError(f"Invalid/truncated ancillaryData length: {alen}")
    adata = raw[off + 32 : off + 32 + alen].decode("utf-8", errors="replace")
    return {
        "requestTimestamp": req_ts,
        "reward": reward,
        "proposalBond": bond,
        "liveness": liveness,
        "manualResolutionTimestamp": manual_ts,
        "resolved": resolved,
        "paused": paused,
        "reset": reset,
        "refund": refund,
        "creator": creator.lower(),
        "ancillaryData": adata,
    }


def decode_updates(raw: bytes) -> List[Dict[str, Any]]:
    if not raw:
        raise ValueError("Empty ABI output from getUpdates() (cannot distinguish empty list from RPC error)")
    if len(raw) < 64 or (len(raw) % 32) != 0:
        raise ValueError(f"Truncated or unpadded getUpdates() ABI output: {len(raw)} bytes")
    arr_off = int.from_bytes(raw[0:32], "big")
    if arr_off < 32 or (arr_off % 32) != 0 or arr_off > len(raw) - 32:
        raise ValueError(f"Invalid array offset in getUpdates(): {arr_off}")
    n = int.from_bytes(raw[arr_off : arr_off + 32], "big")
    if n > MAX_ABI_UPDATES:
        raise ValueError(f"getUpdates() length {n} exceeds MAX_ABI_UPDATES={MAX_ABI_UPDATES}")
    base = arr_off + 32
    if base + n * 32 > len(raw):
        raise ValueError(f"Truncated offset table in getUpdates(): n={n}")
    items: List[Dict[str, Any]] = []
    for i in range(n):
        elem_rel = int.from_bytes(raw[base + i * 32 : base + (i + 1) * 32], "big")
        ep = base + elem_rel
        if elem_rel < n * 32 or (elem_rel % 32) != 0 or ep + 64 > len(raw):
            raise ValueError(f"Invalid element offset in getUpdates()[{i}]: {elem_rel}")
        ts = int.from_bytes(raw[ep : ep + 32], "big")
        upd_rel = int.from_bytes(raw[ep + 32 : ep + 64], "big")
        up = ep + upd_rel
        if upd_rel < 64 or (upd_rel % 32) != 0 or up + 32 > len(raw):
            raise ValueError(f"Invalid update bytes offset in getUpdates()[{i}]: {upd_rel}")
        ulen = int.from_bytes(raw[up : up + 32], "big")
        padded_ulen = ((ulen + 31) // 32) * 32
        if ulen > MAX_ABI_BYTES or up + 32 + padded_ulen > len(raw):
            raise ValueError(f"Invalid/truncated update bytes length in getUpdates()[{i}]: {ulen}")
        ubytes = raw[up + 32 : up + 32 + ulen]
        items.append({"timestamp": ts, "update": ubytes.decode("utf-8", errors="replace")})
    return items
