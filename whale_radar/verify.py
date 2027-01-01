"""check-cielo: look up whether listed EVM addresses show activity on
Polymarket or Hyperliquid. Public read-only queries, no keys, no signing.

This is the only command that uses the network. It sends the addresses you
give it to the public Polymarket and Hyperliquid APIs and nowhere else.

One result per address and platform:
  active             the API returned trades, fills or open positions
  no_activity_found  every query succeeded and returned nothing
  no_profile         Polymarket has no profile and no trades for the address
  check_failed       a query failed or returned something unexpected

A failed or unreadable response is never reported as "no activity".
"active" means activity exists, not that it is recent: read
last_activity_utc.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .events import normalize_address, to_timestamp
from .hyperliquid import HyperliquidClient
from .polymarket import PolymarketClient, extract_trade_rows
from .transport import TransportError, urllib_transport

ACTIVE = "active"
NO_ACTIVITY = "no_activity_found"
NO_PROFILE = "no_profile"
FAILED = "check_failed"
STATUSES = (ACTIVE, NO_ACTIVITY, NO_PROFILE, FAILED)
PLATFORMS = ("polymarket", "hyperliquid")

MAX_ATTEMPTS = 3
RETRY_WAITS = (2.0, 10.0)
MIN_INTERVAL = 0.2
# Hyperliquid allows a request weight of 1200 per minute per IP. userFills costs
# 20 plus an amount that grows with the rows returned (assumed 1 per 20 rows).
HL_WEIGHT_PER_SECOND = 15.0
TRADE_LIMIT = 100
RECENT_DAYS = 30

ADDRESS_HEADERS = ("address", "wallet", "wallet address", "public address")
FIELDS = ("address", "platform", "label", "list", "status", "last_activity_utc",
          "days_since_last_activity", "records_returned", "open_positions",
          "queried_address", "checked_at_utc", "detail")
SCOPE_NOTE = ("Only Polymarket and Hyperliquid activity is supported. "
              "A valid EVM address does not mean it is active on either.")


class CheckError(Exception):
    """A query did not give a usable answer. The message is safe to print."""


class PoliteTransport:
    """Adds pacing and up to three attempts to a transport. Other statuses are
    returned as they are, so the caller can tell 404 from a failure."""

    def __init__(self, transport=urllib_transport, sleep=time.sleep, clock=time.monotonic):
        self.transport, self.sleep, self.clock = transport, sleep, clock
        self.next_at: dict[str, float] = {}
        self.last_payload = None

    def __call__(self, method, url, params=None, json_body=None):
        host = url.split("/")[2]
        self.last_payload = None
        for attempt in range(MAX_ATTEMPTS):
            wait = self.next_at.get(host, 0.0) - self.clock()
            if wait > 0:
                self.sleep(wait)
            status, payload = None, None
            try:
                status, payload = self.transport(method, url, params=params, json_body=json_body)
            except TransportError:
                pass
            self.next_at[host] = self.clock() + self._pause(json_body, payload)
            if status is not None and status != 429 and status < 500:
                self.last_payload = payload
                return status, payload
            if attempt < MAX_ATTEMPTS - 1:
                self.sleep(RETRY_WAITS[attempt])
        reason = "network error" if status is None else f"HTTP {status}"
        raise CheckError(f"{reason} after {MAX_ATTEMPTS} attempts")

    @staticmethod
    def _pause(json_body, payload) -> float:
        if json_body is None:
            return MIN_INTERVAL
        weight = 2 if json_body.get("type") == "clearinghouseState" else 20
        if isinstance(payload, list):
            weight += len(payload) / 20
        return max(MIN_INTERVAL, weight / HL_WEIGHT_PER_SECOND)


def _utc(ts) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _result(address, platform, now) -> dict:
    row = dict.fromkeys(FIELDS, "")
    row.update(address=address, platform=platform, queried_address=address,
               checked_at_utc=_utc(now))
    return row


def _run(row, check, now) -> dict:
    """Run one platform check. Any problem becomes check_failed for this row only."""
    try:
        last = check(row)
        if last is not None:
            if last > now + 3600:
                raise CheckError("activity time is in the future")
            row["last_activity_utc"] = _utc(last)
            row["days_since_last_activity"] = max(0, int((now - last) // 86400))
    except CheckError as e:
        row["detail"] = str(e)
    except TransportError:
        row["detail"] = "API refused the query"
    except Exception as e:  # unexpected response shape: a failure, not inactivity
        row["detail"] = f"unexpected response ({type(e).__name__})"
    else:
        return row
    row.update(status=FAILED, last_activity_utc="", days_since_last_activity="",
               records_returned="", open_positions="")
    return row


def check_polymarket(address: str, transport, now: float) -> dict:
    client = PolymarketClient(transport=transport)

    def check(row):
        # Trades sit under a proxy wallet, so a main address looks inactive
        # unless it is resolved first. A proxy address resolves to itself.
        status, profile = transport("GET", f"{client.gamma_base}/public-profile",
                                    params={"address": address})
        target = address
        if status == 200:
            target = normalize_address(profile.get("proxyWallet")) if isinstance(profile, dict) else None
            if target is None:
                raise CheckError("profile response has no proxy wallet")
        elif status != 404:
            raise CheckError(f"profile query returned HTTP {status}")
        row["queried_address"] = target
        events = client.fetch_trades(user=target, limit=TRADE_LIMIT)
        returned = len(extract_trade_rows(transport.last_payload))
        if len(events) != returned:
            raise CheckError("some trades could not be read")
        if any(e.wallet != target for e in events):
            raise CheckError("API returned trades for another wallet")
        row["records_returned"] = returned
        if events:
            row["status"] = ACTIVE
            return max(e.timestamp for e in events)
        row["status"] = NO_PROFILE if status == 404 else NO_ACTIVITY
        return None

    return _run(_result(address, "polymarket", now), check, now)


def check_hyperliquid(address: str, transport, now: float) -> dict:
    client = HyperliquidClient(transport=transport)

    def check(row):
        fills = client.fetch_user_fills(address)
        returned = len(transport.last_payload)
        if len(fills) != returned:
            raise CheckError("some fills could not be read")
        positions = client.fetch_positions(address)
        state = transport.last_payload
        # fetch_positions turns a missing list into "no positions": check it here.
        if not isinstance(state, dict) or not isinstance(state.get("assetPositions"), list):
            raise CheckError("position response has no position list")
        if len(positions) != len(state["assetPositions"]):
            raise CheckError("some positions could not be read")
        opened = sum(1 for p in positions if p["size"] != 0)
        row["records_returned"], row["open_positions"] = returned, opened
        row["status"] = ACTIVE if fills or opened else NO_ACTIVITY
        return max((e.timestamp for e in fills), default=None)

    return _run(_result(address, "hyperliquid", now), check, now)


CHECKS = {"polymarket": check_polymarket, "hyperliquid": check_hyperliquid}


def load_addresses(text: str) -> tuple[list[dict], list[int]]:
    """Read a CSV with an address column. Returns unique entries and the line
    numbers without a valid EVM address. Skipped values are never echoed: they
    could be a private key pasted by mistake."""
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff"), newline=""))
    header = [h.strip().lower().replace("_", " ") for h in next(reader, [])]
    col = next((header.index(h) for h in ADDRESS_HEADERS if h in header), None)
    if col is None:
        raise ValueError("no address column; expected one of: " + ", ".join(ADDRESS_HEADERS))
    entries: dict[str, dict] = {}
    skipped = []
    line = reader.line_num + 1
    for cells in reader:
        start, line = line, reader.line_num + 1
        if not any(c.strip() for c in cells):
            continue
        address = normalize_address(cells[col]) if col < len(cells) else None
        # A row with a different cell count is usable only for its address.
        named = dict(zip(header, cells)) if len(cells) == len(header) else {}
        if address is None:
            skipped.append(start)
        else:
            entries.setdefault(address, {
                "address": address, "label": named.get("label", "").strip(),
                "list": (named.get("list") or named.get("list name") or "").strip()})
    return list(entries.values()), skipped


def check_all(entries, platforms=PLATFORMS, transport=None, now=time.time, progress=None) -> list[dict]:
    transport = transport or PoliteTransport()
    rows = []
    for i, entry in enumerate(entries, 1):
        for platform in platforms:
            row = CHECKS[platform](entry["address"], transport, now())
            row["label"], row["list"] = entry.get("label", ""), entry.get("list", "")
            rows.append(row)
        if progress:
            progress(i, len(entries))
    return rows


def _recent(row) -> bool:
    days = row["days_since_last_activity"]
    return days != "" and days < RECENT_DAYS


def summarize(rows) -> dict:
    out = {"addresses": len({r["address"] for r in rows}), "checks": len(rows)}
    for p in PLATFORMS:
        mine = [r for r in rows if r["platform"] == p]
        if mine:
            out[p] = {s: sum(r["status"] == s for r in mine) for s in STATUSES}
            out[p]["active_last_30_days"] = sum(_recent(r) for r in mine)
    out["active_on_any"] = len({r["address"] for r in rows if r["status"] == ACTIVE})
    out["active_on_any_last_30_days"] = len({r["address"] for r in rows if _recent(r)})
    out["check_failed_percent"] = round(
        100 * sum(r["status"] == FAILED for r in rows) / len(rows), 1) if rows else 0.0
    return out


def _cell(value) -> str:
    text = str(value)
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("input", nargs="?", help="CSV with an address column, such as watchlist.csv")
    p.add_argument("--address", action="append", default=[], help="public EVM address; can be repeated")
    p.add_argument("--platform", choices=PLATFORMS, help="check one platform only")
    p.add_argument("--out", help="write one row per address and platform to CSV")
    p.add_argument("--summary", help="write the counts to JSON")


def run(args, transport=None) -> int:
    """0 = at least one check completed; 1 = nothing usable; 2 = bad arguments."""
    if not args.input and not args.address:
        print("Error: give a CSV file or --address", file=sys.stderr)
        return 2
    entries, skipped = [], []
    if args.input:
        try:
            entries, skipped = load_addresses(Path(args.input).read_text(encoding="utf-8-sig"))
        except OSError:
            print("Error: input file cannot be opened", file=sys.stderr)
            return 2
        except (ValueError, csv.Error) as e:
            reason = "file is not UTF-8" if isinstance(e, UnicodeError) else e
            print(f"Error: {reason}", file=sys.stderr)
            return 1
    known = {e["address"] for e in entries}
    for n, raw in enumerate(args.address, 1):
        address = normalize_address(raw)
        if address is None:
            print(f"Error: --address number {n} is not a valid EVM address", file=sys.stderr)
            return 2
        if address not in known:
            known.add(address)
            entries.append({"address": address})
    if skipped:
        print(f"skipped_lines={','.join(map(str, skipped))} (no valid EVM address)", file=sys.stderr)
    if not entries:
        print("Error: no valid EVM address to check", file=sys.stderr)
        return 1

    rows = check_all(entries, (args.platform,) if args.platform else PLATFORMS, transport,
                     progress=lambda i, n: print(f"checked {i}/{n}", file=sys.stderr))
    for r in rows:
        print(f"{r['address']} {r['platform']} {r['status']} last={r['last_activity_utc'] or 'none'} "
              f"records_returned={r['records_returned']}" + (f" ({r['detail']})" if r["detail"] else ""))
    summary = summarize(rows)
    summary["skipped_lines"] = len(skipped)
    print(json.dumps(summary, indent=2))
    print(SCOPE_NOTE)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        with open(args.out, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(FIELDS)
            w.writerows([_cell(r[k]) for k in FIELDS] for r in rows)
    if args.summary:
        Path(args.summary).parent.mkdir(parents=True, exist_ok=True)
        Path(args.summary).write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return 1 if all(r["status"] == FAILED for r in rows) else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="check-cielo", description=SCOPE_NOTE)
    add_arguments(p)
    return run(p.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
