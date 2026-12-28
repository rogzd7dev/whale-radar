"""Polymarket public read-only client (Gamma + CLOB public endpoints, all GET, no signing, no order placement)."""
from __future__ import annotations

from decimal import Decimal

from .events import WhaleEvent, normalize_address, to_decimal, to_timestamp
from .transport import require_ok, urllib_transport

GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = "https://clob.polymarket.com"
DATA_BASE = "https://data-api.polymarket.com"


class PolymarketClient:
    def __init__(self, transport=urllib_transport, gamma_base=GAMMA_BASE,
                 clob_base=CLOB_BASE, data_base=DATA_BASE):
        self.transport = transport
        self.gamma_base = gamma_base.rstrip("/")
        self.clob_base = clob_base.rstrip("/")
        self.data_base = data_base.rstrip("/")

    # ---------- Market metadata ----------
    def list_markets(self, limit: int = 100, active: bool = True) -> list[dict]:
        status, payload = self.transport(
            "GET", f"{self.gamma_base}/markets",
            params={"limit": limit, "active": str(active).lower()})
        require_ok(status, payload, "gamma /markets")
        if not isinstance(payload, list):
            raise ValueError("gamma /markets returned a non-list")
        return [parse_market(m) for m in payload]

    # ---------- Large trades (Data API public trades) ----------
    def fetch_trades(self, min_notional_usd=None, limit: int = 100) -> list[WhaleEvent]:
        params: dict = {"limit": limit}
        if min_notional_usd is not None:
            params["filterType"] = "CASH"
            params["filterAmount"] = str(min_notional_usd)
        status, payload = self.transport("GET", f"{self.data_base}/trades", params=params)
        require_ok(status, payload, "data /trades")
        if not isinstance(payload, list):
            raise ValueError("data /trades returned a non-list")
        return [e for e in (parse_trade(t) for t in payload) if e is not None]


def parse_market(m: dict) -> dict:
    return {
        "market_id": str(m.get("conditionId") or m.get("id") or ""),
        "title": str(m.get("question") or ""),
        "slug": str(m.get("slug") or ""),
        "liquidity_usd": to_decimal(m.get("liquidityNum") if m.get("liquidityNum") is not None
                                    else m.get("liquidity")),
        "volume_usd": to_decimal(m.get("volumeNum") if m.get("volumeNum") is not None
                                 else m.get("volume")),
        "active": bool(m.get("active", False)),
    }


def parse_trade(t: dict) -> WhaleEvent | None:
    """Data API trade -> WhaleEvent. When key fields (amount/time) are missing,
    return None and let the caller count and trace it."""
    size = to_decimal(t.get("size"))
    price = to_decimal(t.get("price"))
    ts = to_timestamp(t.get("timestamp"))
    if size is None or price is None or ts is None:
        return None
    side_raw = str(t.get("side", "")).upper()
    side = "buy" if side_raw == "BUY" else ("sell" if side_raw == "SELL" else "unknown")
    return WhaleEvent(
        platform="polymarket",
        market_id=str(t.get("conditionId") or t.get("asset") or ""),
        side=side,
        notional_usd=size * price,
        price=price,
        size=size,
        timestamp=ts,
        wallet=normalize_address(t.get("proxyWallet")) if t.get("proxyWallet") else None,
        market_title=str(t.get("title") or ""),
        raw_ref=str(t.get("transactionHash") or ""),
    )
