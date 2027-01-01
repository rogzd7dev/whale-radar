"""One-shot import of Cielo watch-wallet list CSVs: a hot-mappable header parser.

- Header mapping lives in config/cielo_headers.json, so new export formats
  are adapted by editing config, not code.
- Alias column matching (case-insensitive, spaces/BOM stripped); a missing
  required column raises CieloImportError with a trace.
- Row-level errors are never silent: they are collected into
  errors[{line, field, value, reason}] and bad rows are skipped and counted.
- Output: a WalletWatch list; rows with amount+time can also be converted
  into WhaleEvents.
"""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from .events import WalletWatch, WhaleEvent, normalize_address, to_decimal, to_timestamp

DEFAULT_MAPPING_PATH = Path(__file__).resolve().parent.parent / "config" / "cielo_headers.json"


class CieloImportError(Exception):
    pass


def load_header_mapping(path=None) -> dict:
    p = Path(path) if path else DEFAULT_MAPPING_PATH
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def _norm_header(s: str) -> str:
    """Normalize a header: strip BOM/spaces, lowercase, treat underscores and spaces as equivalent, collapse whitespace."""
    return " ".join(s.strip().lstrip("\ufeff").lower().replace("_", " ").split())


def _resolve_columns(fieldnames, mapping: dict) -> dict:
    """Return {canonical_field: actual_column_name}; raise with a trace when a required field is missing."""
    normalized = {}
    for fn in fieldnames or []:
        if fn is None:
            continue
        normalized[_norm_header(fn)] = fn
    resolved: dict[str, str] = {}
    missing_required = []
    for canonical, spec in mapping["fields"].items():
        found = None
        for alias in spec["aliases"]:
            key = _norm_header(alias)
            if key in normalized:
                found = normalized[key]
                break
        if found is not None:
            resolved[canonical] = found
        elif canonical in mapping.get("required", []):
            missing_required.append(canonical)
    if missing_required:
        raise CieloImportError(
            f"CSV missing required columns: {missing_required}; actual headers: {list(fieldnames or [])}")
    return resolved


def parse_cielo_csv(text: str, mapping: dict | None = None) -> dict:
    """Return {wallets:[WalletWatch], events:[WhaleEvent], errors:[...], rows:int}"""
    mapping = mapping or load_header_mapping()
    reader = csv.DictReader(io.StringIO(text))
    resolved = _resolve_columns(reader.fieldnames, mapping)
    wallets: list[WalletWatch] = []
    events: list[WhaleEvent] = []
    errors: list[dict] = []
    rows = 0
    for i, row in enumerate(reader, start=2):  # Line numbers include the header row
        rows += 1
        # DictReader stores surplus cells under None. They mean an unquoted
        # comma shifted the columns, so label, amount and time are unreliable.
        if any((cell or "").strip() for cell in row.get(None) or []):
            errors.append({"line": i, "field": "row", "value": "",
                           "reason": "more cells than the header; use prepare-watchlist"})
            continue
        raw_wallet = (row.get(resolved["wallet"]) or "").strip()
        wallet = normalize_address(raw_wallet)
        if wallet is None:
            errors.append({"line": i, "field": "wallet", "value": raw_wallet,
                           "reason": "invalid address format"})
            continue
        label = (row.get(resolved["label"]) or "").strip() if "label" in resolved else ""
        chain = (row.get(resolved["chain"]) or "").strip() if "chain" in resolved else ""
        tx_hash = (row.get(resolved["tx_hash"]) or "").strip() if "tx_hash" in resolved else ""
        amount = None
        if "amount_usd" in resolved:
            raw_amt = row.get(resolved["amount_usd"])
            amount = to_decimal(raw_amt)
            if raw_amt not in (None, "") and amount is None:
                errors.append({"line": i, "field": "amount_usd", "value": raw_amt,
                               "reason": "amount cannot be parsed"})
        ts = None
        if "timestamp" in resolved:
            raw_ts = row.get(resolved["timestamp"])
            ts = to_timestamp(raw_ts)
            if raw_ts not in (None, "") and ts is None:
                errors.append({"line": i, "field": "timestamp", "value": raw_ts,
                               "reason": "timestamp cannot be parsed"})
        wallets.append(WalletWatch(wallet=wallet, label=label, chain=chain,
                                   last_amount_usd=amount, last_timestamp=ts,
                                   tx_hash=tx_hash))
        if amount is not None and ts is not None:
            events.append(WhaleEvent(
                platform="cielo", market_id=chain or "cielo", side="unknown",
                notional_usd=amount, price=None, size=None, timestamp=ts,
                wallet=wallet, market_title=label, raw_ref=tx_hash))
    return {"wallets": wallets, "events": events, "errors": errors, "rows": rows}
