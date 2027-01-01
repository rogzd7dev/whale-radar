"""Hyperliquid Info read-only client.

The Info API is the official read-only query interface (queries are carried
in POST bodies). This client locks the query types it may send with an
allowlist: only market/trade/position read-only queries are allowed; any
action/order-placement type raises immediately. The code contains no
signing or order-placement path.
"""
from __future__ import annotations

from decimal import Decimal

from .events import WhaleEvent, normalize_address, to_decimal, to_timestamp
from .transport import require_ok, urllib_transport

INFO_URL = "https://api.hyperliquid.xyz/info"

ALLOWED_INFO_TYPES = frozenset({
    "userFills", "userFillsByTime", "clearinghouseState", "openOrders",
    "allMids", "l2Book", "candleSnapshot", "meta", "spotMeta",
    "userFunding", "historicalOrders",
})


class HyperliquidClient:
    def __init__(self, transport=urllib_transport, info_url=INFO_URL):
        self.transport = transport
        self.info_url = info_url

    def info(self, query: dict):
        qtype = query.get("type")
        if qtype not in ALLOWED_INFO_TYPES:
            raise ValueError(f"Non-whitelisted Info query type blocked: {qtype!r}")
        status, payload = self.transport("POST", self.info_url, json_body=query)
        require_ok(status, payload, f"hyperliquid info {qtype}")
        return payload

    def fetch_user_fills(self, wallet: str, start_time_ms: int | None = None) -> list[WhaleEvent]:
        addr = normalize_address(wallet)
        if addr is None:
            raise ValueError(f"invalid wallet address: {wallet!r}")
        query: dict = {"type": "userFillsByTime" if start_time_ms is not None else "userFills", "user": addr}
        if start_time_ms is not None:
            query["startTime"] = int(start_time_ms)
        payload = self.info(query)
        if not isinstance(payload, list):
            raise ValueError("userFills returned a non-list")
        return [e for e in (parse_fill(f, addr) for f in payload) if e is not None]

    def fetch_positions(self, wallet: str) -> list[dict]:
        addr = normalize_address(wallet)
        if addr is None:
            raise ValueError(f"invalid wallet address: {wallet!r}")
        payload = self.info({"type": "clearinghouseState", "user": addr})
        out = []
        for ap in (payload or {}).get("assetPositions", []):
            pos = ap.get("position", {})
            szi = to_decimal(pos.get("szi"))
            entry = to_decimal(pos.get("entryPx"))
            if szi is None:
                continue
            notional = abs(szi) * entry if entry is not None else None
            out.append({
                "coin": str(pos.get("coin", "")),
                "size": szi,
                "side": "long" if szi > 0 else ("short" if szi < 0 else "flat"),
                "entry_px": entry,
                "notional_usd": notional,
                "unrealized_pnl": to_decimal(pos.get("unrealizedPnl")),
                "wallet": addr,
            })
        return out


def parse_fill(f: dict, wallet: str) -> WhaleEvent | None:
    px = to_decimal(f.get("px"))
    sz = to_decimal(f.get("sz"))
    ts = to_timestamp(f.get("time"))
    if px is None or sz is None or ts is None:
        return None
    side_raw = str(f.get("side", "")).upper()  # A=ask (sell), B=bid (buy)
    side = "buy" if side_raw == "B" else ("sell" if side_raw == "A" else "unknown")
    return WhaleEvent(
        platform="hyperliquid",
        market_id=str(f.get("coin", "")),
        side=side,
        notional_usd=px * sz,
        price=px,
        size=sz,
        timestamp=ts,
        wallet=normalize_address(wallet),
        market_title=str(f.get("coin", "")),
        raw_ref=str(f.get("hash") or f.get("tid") or ""),
    )
