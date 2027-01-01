"""Turn a wallet-list CSV into clean files, and activity results into scan input.

prepare-watchlist (offline) writes four files:
  watchlist.csv     one row per usable EVM address, first occurrence kept
  rejected.csv      rows that were not imported, with a fixed reason
  unsupported.csv   other chains and names that need a full address
  summary.json      counts; data_rows always equals the sum of the four outcomes

scan-input (offline) reads the check-cielo result and writes a JSON file with
separate Polymarket and Hyperliquid address lists.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

from .cielo_import import FORMAT_STATUS, decode_cielo_bytes, import_cielo_csv
from .events import normalize_address
from .verify import ACTIVE, SCOPE_NOTE, _cell

WATCHLIST_FIELDS = ("address", "label", "list", "alerts", "needs_review")
SKIPPED_FIELDS = ("line", "reason", "value_masked")
_BASE58 = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}\Z")
_NAME = re.compile(r"[^\s,;|]+\.(eth|sol)\Z", re.I)


def mask(value: str) -> str:
    return f"{value[:6]}...{value[-4:]}" if len(value) > 12 else "(hidden)"


def _unsupported(line: str):
    """Recognise a row that is fine but cannot be used here."""
    for cell in re.split(r"[,;\t|]", line):
        cell = cell.strip().strip('"').strip()
        if _NAME.match(cell):
            return "name_needs_full_address", cell
        if _BASE58.match(cell) and re.search(r"\d", cell) and re.search(r"[A-Z]", cell):
            return "other_chain_address", mask(cell)
    return None


def build(text: str) -> dict:
    """Raises SecretDetectedError or ValueError without returning any rows."""
    result = import_cielo_csv(text)
    lines = text.lstrip("\ufeff").replace("\x00", "").splitlines()
    rejected, unsupported, duplicates = [], [], 0
    for bad in result.bad_rows:
        line = lines[bad.line_no - 1]
        other = _unsupported(line) if bad.reason == "invalid_wallet_address" else None
        if other:
            unsupported.append((bad.line_no, *other))
            continue
        duplicates += bad.reason == "duplicate_wallet"
        found = re.search(r"0x[0-9a-zA-Z]+", line)
        rejected.append((bad.line_no, bad.reason, mask(found[0]) if found else "(hidden)"))
    watchlist = [(r.wallet, r.label, r.list_name, r.alerts,
                  "label and list could not be separated" if r.label_list_ambiguous else "")
                 for r in result.records]
    return {"watchlist": watchlist, "rejected": rejected, "unsupported": unsupported,
            "summary": {
                "data_rows": len(watchlist) + len(rejected) + len(unsupported),
                "imported": len(watchlist),
                "duplicates": duplicates,
                "invalid": len(rejected) - duplicates,
                "unsupported": len(unsupported),
                "needs_review": sum(1 for w in watchlist if w[4]),
                "format_status": FORMAT_STATUS}}


def _write_csv(path: Path, header, rows) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows([_cell(c) for c in row] for row in rows)


def add_prepare_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("input", help="wallet-list CSV; never a private key export")
    p.add_argument("--out-dir", required=True, help="folder for the four output files")


def run_prepare(args) -> int:
    """0 = at least one usable address; 1 = refused or nothing usable; 2 = no file."""
    try:
        data = Path(args.input).read_bytes()
    except OSError:
        print("Error: input file cannot be opened", file=sys.stderr)
        return 2
    try:
        built = build(decode_cielo_bytes(data))
    except ValueError as e:  # includes SecretDetectedError; never contains input text
        print(f"Error: {e}", file=sys.stderr)
        return 1
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    _write_csv(out / "watchlist.csv", WATCHLIST_FIELDS, built["watchlist"])
    _write_csv(out / "rejected.csv", SKIPPED_FIELDS, built["rejected"])
    _write_csv(out / "unsupported.csv", SKIPPED_FIELDS, built["unsupported"])
    text = json.dumps(built["summary"], indent=2)
    (out / "summary.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    print(SCOPE_NOTE)
    return 0 if built["watchlist"] else 1


def scan_input(rows, limit: int) -> dict:
    """Active addresses only. Polymarket trades sit under the proxy wallet, so
    the address that was actually queried is used."""
    picked = {"polymarket": [], "hyperliquid": []}
    for r in rows:
        address = normalize_address(r.get("queried_address"))
        platform = picked.get(r.get("platform"))
        if r.get("status") == ACTIVE and address and platform is not None and address not in platform:
            platform.append(address)
    # An empty list would make the scanner read the latest public trades instead.
    return {"sources": [n for n, k in (("Polymarket", "polymarket"), ("Hyperliquid", "hyperliquid"))
                        if picked[k]],
            "polymarket_addresses": picked["polymarket"],
            "hyperliquid_addresses": picked["hyperliquid"],
            "limit_per_address": limit, "min_notional_usd": 0}


def add_scan_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("input", help="CSV written by check-cielo --out")
    p.add_argument("--out", required=True, help="JSON output path")
    p.add_argument("--limit", type=int, choices=range(1, 201), default=50, metavar="1-200",
                   help="trades or fills per address (default 50)")


def run_scan_input(args) -> int:
    try:
        with open(args.input, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
    except OSError:
        print("Error: input file cannot be opened", file=sys.stderr)
        return 2
    except (ValueError, csv.Error):
        print("Error: input is not a readable CSV", file=sys.stderr)
        return 1
    if not {"platform", "status", "queried_address"} <= set(reader.fieldnames or ()):
        print("Error: input is not a check-cielo result", file=sys.stderr)
        return 1
    built = scan_input(rows, args.limit)
    if not built["sources"]:
        print("Error: no active address, nothing to scan", file=sys.stderr)
        return 1
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(built, indent=2) + "\n", encoding="utf-8")
    print(f"polymarket_addresses={len(built['polymarket_addresses'])} "
          f"hyperliquid_addresses={len(built['hyperliquid_addresses'])}")
    return 0
