"""Polymarket public read-only client (Gamma + CLOB public endpoints, all GET, no signing, no order placement).

Data API trades run on v2 (measured live on 2026-12-30): the legacy
data-api /trades endpoint answers HTTP 410 with a "Data API v1 has
been retired" body pointing at /v2/. The v2 endpoint /v2/trades wraps
rows in an envelope {"data": [...], "pagination": {"limit", "offset",
"has_more", "next_cursor"}} and uses snake_case field names
(proxy_wallet, condition_id, token_id, transaction_hash); size and
price arrive as JSON numbers. The limit / offset / user /
filterType / filterAmount parameters behave as before (all verified
against the live endpoint). parse_trade reads the v2 names first and
keeps the retired v1 camelCase names as a fallback, and fetch_trades
accepts both the v2 envelope and a bare list payload, so recorded
v1-era fixtures keep parsing unchanged.
"""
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

    # ---------- Large trades (Data API v2 public trades) ----------
    def fetch_trades(self, min_notional_usd=None, limit: int = 100,
                     user: str | None = None) -> list[WhaleEvent]:
        params: dict = {"limit": limit}
        if min_notional_usd is not None:
            params["filterType"] = "CASH"
            params["filterAmount"] = str(min_notional_usd)
        if user is not None:
            wallet = normalize_address(user)
            if wallet is None:
                raise ValueError("user is not a valid EVM address")
            params["user"] = wallet
        status, payload = self.transport("GET", f"{self.data_base}/v2/trades", params=params)
        require_ok(status, payload, "data /v2/trades")
        rows = extract_trade_rows(payload)
        return [e for e in (parse_trade(t) for t in rows) if e is not None]


def extract_trade_rows(payload) -> list:
    """v2 envelope -> row list. A bare list (legacy v1 payload shape,
    still used by recorded fixtures) is passed through unchanged."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        return payload["data"]
    raise ValueError("data /v2/trades returned an unexpected payload shape")


def _first(t: dict, *names):
    for name in names:
        value = t.get(name)
        if value is not None:
            return value
    return None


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
    """Data API v2 trade -> WhaleEvent. Field names are the v2
    snake_case ones; the retired v1 camelCase names are accepted as a
    fallback so older recorded payloads keep parsing. When key fields
    (amount/time) are missing, return None and let the caller count
    and trace it."""
    size = to_decimal(t.get("size"))
    price = to_decimal(t.get("price"))
    ts = to_timestamp(t.get("timestamp"))
    if size is None or price is None or ts is None:
        return None
    side_raw = str(t.get("side", "")).upper()
    side = "buy" if side_raw == "BUY" else ("sell" if side_raw == "SELL" else "unknown")
    wallet_raw = _first(t, "proxy_wallet", "proxyWallet")
    return WhaleEvent(
        platform="polymarket",
        market_id=str(_first(t, "condition_id", "conditionId", "token_id", "asset") or ""),
        side=side,
        notional_usd=size * price,
        price=price,
        size=size,
        timestamp=ts,
        wallet=normalize_address(wallet_raw) if wallet_raw else None,
        market_title=str(t.get("title") or ""),
        raw_ref=str(_first(t, "transaction_hash", "transactionHash") or ""),
    )
