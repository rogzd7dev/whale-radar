"""Internal unified event structure and normalization helpers. Pure data layer: no network, no signing."""
from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from decimal import Decimal, InvalidOperation

_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")


def is_evm_address(value) -> bool:
    return isinstance(value, str) and bool(_ADDRESS_RE.match(value.strip()))


def normalize_address(value):
    """Normalize an EVM address to lowercase; return None when invalid (no exception - callers trace it)."""
    if not isinstance(value, str):
        return None
    v = value.strip()
    if not _ADDRESS_RE.match(v):
        return None
    return v.lower()


def to_decimal(value):
    """Convert amount-like fields to Decimal: strip $, commas and spaces; return None on failure.
    NaN and infinity are failures too: they cannot be compared or summed."""
    if value is None:
        return None
    s = str(value).strip().replace("$", "").replace(",", "").replace(" ", "")
    if s == "":
        return None
    try:
        number = Decimal(s)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def to_timestamp(value):
    """Normalize a timestamp to epoch seconds (int). Accepts epoch seconds/milliseconds and ISO8601 strings. Returns None on failure."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            v = int(value)
        except (ValueError, OverflowError):  # NaN or infinity
            return None
        if v > 10_000_000_000:  # Milliseconds
            v //= 1000
        return v
    s = str(value).strip()
    if s == "":
        return None
    if s.isdecimal():
        v = int(s)
        if v > 10_000_000_000:
            v //= 1000
        return v
    # ISO8601, e.g. 2026-12-26T10:00:00Z / 2026-12-26 10:00:00
    from datetime import datetime, timezone

    txt = s.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(txt)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


@dataclass
class WhaleEvent:
    """Unified activity event. notional_usd is booked with Decimal to avoid float error."""

    platform: str            # polymarket / hyperliquid / cielo / replay
    market_id: str
    side: str                # buy / sell / long / short / unknown
    notional_usd: Decimal
    price: Decimal | None
    size: Decimal | None
    timestamp: int           # Epoch seconds
    wallet: str | None       # Normalized lowercase address; may be None
    market_title: str = ""
    raw_ref: str = ""        # Source trace (e.g. original tx hash / trade id)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["notional_usd"] = str(self.notional_usd)
        d["price"] = None if self.price is None else str(self.price)
        d["size"] = None if self.size is None else str(self.size)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "WhaleEvent":
        return cls(
            platform=str(d.get("platform") or "unknown"),
            market_id=str(d.get("market_id") or ""),
            side=str(d.get("side") or "unknown"),
            notional_usd=to_decimal(d.get("notional_usd")) or Decimal("0"),
            price=to_decimal(d.get("price")),
            size=to_decimal(d.get("size")),
            timestamp=to_timestamp(d.get("timestamp")) or 0,
            wallet=normalize_address(d.get("wallet")) if d.get("wallet") else None,
            market_title=str(d.get("market_title") or ""),
            raw_ref=str(d.get("raw_ref") or ""),
        )


@dataclass
class WalletWatch:
    """A wallet watchlist entry (a Cielo import product)."""

    wallet: str
    label: str = ""
    chain: str = ""
    last_amount_usd: Decimal | None = None
    last_timestamp: int | None = None
    tx_hash: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["last_amount_usd"] = None if self.last_amount_usd is None else str(self.last_amount_usd)
        return d
