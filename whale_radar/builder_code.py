"""Offline CLOB V2 Builder Code adapter layer (pure offline, zero private keys, zero signing, zero order placement).

It does exactly two things:
1. Build order data structures (dicts) carrying a bytes32 Builder Code; the
   fee defaults to 0 bps and is configurable. The product is an unsigned
   data structure - this module has no signing or order-placement function.
2. Parse and structurally validate listBuilderTrades responses: required
   field completeness, builder code consistency, and signature fields
   checked only for structure (length/hex format), never cryptographic
   signature verification.
"""
from __future__ import annotations

import re
from decimal import Decimal

from .events import normalize_address, to_decimal, to_timestamp

_BYTES32_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
_SIGNATURE_RE = re.compile(r"^0x[0-9a-fA-F]{130}$")  # Structural format of a 65-byte signature
MAX_FEE_BPS = 1000  # Structural guardrail (legal fee-parameter range 0..1000 bps)

TRADE_REQUIRED_FIELDS = ("trade_id", "market", "price", "size",
                         "side", "timestamp", "builder_code")


def is_bytes32(value) -> bool:
    return isinstance(value, str) and bool(_BYTES32_RE.match(value.strip()))


def normalize_builder_code(value: str) -> str:
    if not is_bytes32(value):
        raise ValueError(f"builder_code is not a valid bytes32: {value!r}")
    return value.strip().lower()


def build_order_with_builder_code(*, market_id: str, side: str, price, size,
                                  maker: str, builder_code: str,
                                  fee_bps: int = 0, expiration: int = 0) -> dict:
    """Build an unsigned order data structure (offline). side: BUY/SELL."""
    if side not in ("BUY", "SELL"):
        raise ValueError(f"side must be BUY/SELL: {side!r}")
    maker_norm = normalize_address(maker)
    if maker_norm is None:
        raise ValueError(f"maker address is invalid: {maker!r}")
    px = to_decimal(price)
    sz = to_decimal(size)
    if px is None or px <= 0:
        raise ValueError(f"price is invalid: {price!r}")
    if sz is None or sz <= 0:
        raise ValueError(f"size is invalid: {size!r}")
    if not isinstance(fee_bps, int) or isinstance(fee_bps, bool) \
            or fee_bps < 0 or fee_bps > MAX_FEE_BPS:
        raise ValueError(f"fee_bps must be 0..{MAX_FEE_BPS} integer: {fee_bps!r}")
    return {
        "market": str(market_id),
        "side": side,
        "price": str(px),
        "size": str(sz),
        "maker": maker_norm,
        "builder_code": normalize_builder_code(builder_code),
        "fee_bps": fee_bps,
        "expiration": int(expiration),
        "signed": False,          # This layer never produces a signed order
        "signature": None,
    }


def parse_builder_trade(raw: dict, expected_builder_code: str | None = None) -> dict:
    """Parse a single listBuilderTrades record and validate its structure.

    Returns {ok: bool, problems: [..], trade: {...}|None}
    """
    problems: list[str] = []
    norm_map = {
        "trade_id": raw.get("trade_id", raw.get("id")),
        "market": raw.get("market", raw.get("market_id")),
        "price": raw.get("price"),
        "size": raw.get("size"),
        "side": raw.get("side"),
        "timestamp": raw.get("timestamp"),
        "builder_code": raw.get("builder_code", raw.get("builderCode")),
        "signature": raw.get("signature"),
        "maker": raw.get("maker"),
        "taker": raw.get("taker"),
    }
    for f in TRADE_REQUIRED_FIELDS:
        if norm_map.get(f) in (None, ""):
            problems.append(f"missing field: {f}")
    bc = norm_map.get("builder_code")
    if bc not in (None, ""):
        if not is_bytes32(str(bc)):
            problems.append("builder_code invalid format (not  bytes32)")
        elif expected_builder_code is not None and \
                str(bc).lower() != normalize_builder_code(expected_builder_code):
            problems.append("builder_code does not match the expected value")
    sig = norm_map.get("signature")
    if sig not in (None, "") and not _SIGNATURE_RE.match(str(sig)):
        problems.append("signature invalid format (not  65 byte hex)")
    px = to_decimal(norm_map.get("price"))
    sz = to_decimal(norm_map.get("size"))
    if norm_map.get("price") not in (None, "") and px is None:
        problems.append("price cannot be parsed")
    if norm_map.get("size") not in (None, "") and sz is None:
        problems.append("size cannot be parsed")
    ts = to_timestamp(norm_map.get("timestamp"))
    if norm_map.get("timestamp") not in (None, "") and ts is None:
        problems.append("timestamp cannot be parsed")
    trade = None
    if not problems:
        trade = {
            "trade_id": str(norm_map["trade_id"]),
            "market": str(norm_map["market"]),
            "side": str(norm_map["side"]).upper(),
            "price": px,
            "size": sz,
            "notional_usd": (px * sz) if (px is not None and sz is not None) else None,
            "timestamp": ts,
            "builder_code": str(bc).lower(),
            "maker": normalize_address(norm_map.get("maker")) if norm_map.get("maker") else None,
            "taker": normalize_address(norm_map.get("taker")) if norm_map.get("taker") else None,
            "signature_format_ok": sig not in (None, ""),
        }
    return {"ok": not problems, "problems": problems, "trade": trade}


def parse_builder_trades(payload, expected_builder_code: str | None = None) -> dict:
    """Parse a listBuilderTrades list response: {trades:[..], rejected:[{index, problems}]}"""
    if not isinstance(payload, list):
        raise ValueError("listBuilderTrades returned a non-list")
    trades, rejected = [], []
    for i, raw in enumerate(payload):
        if not isinstance(raw, dict):
            rejected.append({"index": i, "problems": ["record is not an object"]})
            continue
        r = parse_builder_trade(raw, expected_builder_code)
        if r["ok"]:
            trades.append(r["trade"])
        else:
            rejected.append({"index": i, "problems": r["problems"]})
    return {"trades": trades, "rejected": rejected}
