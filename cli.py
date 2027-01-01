#!/usr/bin/env python3
"""whale-radar unified CLI: seven ready-to-use subcommands.

  import-cielo   Import a Cielo export CSV (reuses the whale_radar.cielo hot-mapping importer)
  watch-sample   Run the offline watch-sample flow over a sample address set (replay source = local mock/sample events, zero network)
  score-report   Score events with scoring.py tiers and write CSV + Markdown reports (every hit traced)
  export-html    Render a scoring CSV into a self-contained static HTML dashboard (no external links, opens offline)
  prepare-watchlist  Clean a wallet-list CSV into watchlist, rejected and unsupported files (offline; refuses files with private keys)
  scan-input     Turn a check-cielo result into separate Polymarket and Hyperliquid address lists (offline)
  check-cielo    Look up public Polymarket and Hyperliquid activity for a list of addresses (uses the network)

The safety boundary matches the main project: strictly read-only, zero
private keys, zero signing, zero order placement. Only check-cielo uses
the network; the other subcommands read local files. Exit codes: 0 = success; 1 = data/format error (printed
with a trace); 2 = bad arguments or missing file.
"""
from __future__ import annotations

import argparse
import csv
import html
import io
import json
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from whale_radar.cielo import (CieloImportError, _resolve_columns,
                               load_header_mapping, parse_cielo_csv)
from whale_radar.events import normalize_address, to_decimal
from whale_radar.replay import load_events, replay
from whale_radar.scoring import load_scoring_config
from whale_radar import verify, watchlist
from whale_radar.cielo_import import decode_cielo_bytes, scan_text_for_secrets

ROOT = Path(__file__).resolve().parent
DEFAULT_EVENTS = ROOT / "samples" / "sample_events.jsonl"

# Candidate headers for the address column of a sample address-set CSV (matched after normalization: lowercase, ignoring space/underscore differences)
# The first match wins, so the order is fixed (a set would make it random per run).
_ADDRESS_HEADERS = ("address", "publicaddress", "walletaddress", "wallet")
_PLATFORM_HEADERS = ("platform", "chain", "network")
_LABEL_HEADERS = ("label", "displayname", "name", "note")


def _norm(s: str) -> str:
    return " ".join((s or "").strip().lstrip("\ufeff").lower().replace("_", " ").split()).replace(" ", "")


def load_address_set(path) -> list[dict]:
    """Read a sample address-set CSV: locate the address column (supports English
    header variants) and return
    [{address, platform, label, rank}]. Raise ValueError with a trace when
    no address column is found."""
    text = Path(path).read_text(encoding="utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("address set file is empty or has no header")
    colmap = {_norm(fn): fn for fn in reader.fieldnames if fn}
    addr_col = next((colmap[h] for h in _ADDRESS_HEADERS if h in colmap), None)
    if addr_col is None:
        raise ValueError(f"address set has no address column; actual headers: {reader.fieldnames}")
    plat_col = next((colmap[h] for h in _PLATFORM_HEADERS if h in colmap), None)
    label_col = next((colmap[h] for h in _LABEL_HEADERS if h in colmap), None)
    out: list[dict] = []
    for row in reader:
        addr = normalize_address((row.get(addr_col) or "").strip())
        if addr is None:
            continue
        out.append({
            "address": addr,
            "platform": (row.get(plat_col) or "").strip() if plat_col else "",
            "label": (row.get(label_col) or "").strip() if label_col else "",
        })
    return out


# ---------------------------------------------------------------- import-cielo
def cmd_import_cielo(args) -> int:
    p = Path(args.input)
    if not p.exists():
        print(f"Error: input file does not exist: {p}", file=sys.stderr)
        return 2
    mapping = load_header_mapping(args.mapping)
    try:
        text = decode_cielo_bytes(p.read_bytes())
        scan_text_for_secrets(text)
    except ValueError as e:  # reports the line number only, never the content
        print(f"Error: {e}", file=sys.stderr)
        return 1
    reader = csv.DictReader(io.StringIO(text))
    try:
        resolved = _resolve_columns(reader.fieldnames, mapping)
    except CieloImportError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    result = parse_cielo_csv(text, mapping)
    print(f"rows={result['rows']}")
    print(f"wallets_imported={len(result['wallets'])}")
    print(f"events_converted={len(result['events'])}")
    print(f"errors={len(result['errors'])}")
    print("field_mapping:")
    for canonical in sorted(resolved):
        print(f"  {canonical} <- {resolved[canonical]}")
    for e in result["errors"]:
        print(f"  error line={e['line']} field={e['field']} value={e['value']} reason={e['reason']}")
    if args.out:
        payload = {
            "mapping": resolved,
            "rows": result["rows"],
            "wallets": [w.to_dict() for w in result["wallets"]],
            "events": [e.to_dict() for e in result["events"]],
            "errors": result["errors"],
        }
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        print(f"wrote={args.out}")
    return 0


# ---------------------------------------------------------------- watch-sample
def cmd_watch_sample(args) -> int:
    ap = Path(args.addresses)
    ep = Path(args.events)
    for f in (ap, ep):
        if not f.exists():
            print(f"Error: file does not exist: {f}", file=sys.stderr)
            return 2
    try:
        addrs = load_address_set(ap)
        events = load_events(ep)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    by_wallet: dict[str, list] = {}
    for e in events:
        if e.wallet:
            by_wallet.setdefault(e.wallet, []).append(e)
    rows = []
    active = 0
    for a in addrs:
        evs = by_wallet.get(a["address"], [])
        if evs:
            active += 1
        rows.append({
            "address": a["address"],
            "platform": a["platform"],
            "label": a["label"],
            "events": len(evs),
            "buy": sum(1 for e in evs if e.side in ("buy", "long")),
            "sell": sum(1 for e in evs if e.side in ("sell", "short")),
            "total_notional_usd": str(sum((e.notional_usd for e in evs), Decimal("0"))),
            "last_timestamp": max((e.timestamp for e in evs), default=""),
        })
    print(f"addresses={len(addrs)}")
    print(f"events_source={ep} events_total={len(events)}")
    print(f"addresses_with_activity={active}")
    for r in rows:
        print(f"  {r['address']} events={r['events']} buy={r['buy']} sell={r['sell']} "
              f"total_notional_usd={r['total_notional_usd']} last_timestamp={r['last_timestamp']}")
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        with open(args.out, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else
                               ["address", "platform", "label", "events", "buy", "sell",
                                "total_notional_usd", "last_timestamp"])
            w.writeheader()
            w.writerows({**r, "platform": verify._cell(r["platform"]),
                         "label": verify._cell(r["label"])} for r in rows)
        print(f"wrote={args.out}")
    return 0


# ---------------------------------------------------------------- score-report
def cmd_score_report(args) -> int:
    ep = Path(args.events)
    if not ep.exists():
        print(f"Error: event file does not exist: {ep}", file=sys.stderr)
        return 2
    sample: dict[str, dict] = {}
    if args.addresses:
        ap = Path(args.addresses)
        if not ap.exists():
            print(f"Error: address set file does not exist: {ap}", file=sys.stderr)
            return 2
        try:
            sample = {a["address"]: a for a in load_address_set(ap)}
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1
    config = load_scoring_config(args.config)
    # Sample-set addresses are scored with the config's existing smart_money label rule (as defined by the sample set itself; every rule hit is traced)
    wallet_labels = {addr: "smart_money" for addr in sample}
    try:
        events = load_events(ep)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    result = replay(events, config, wallet_labels=wallet_labels, top_n=len(events) or 1)
    rows = []
    for item in result["items"]:
        e, r = item["event"], item["result"]
        rows.append({
            "timestamp": e["timestamp"],
            "platform": verify._cell(e["platform"]),
            "market_id": verify._cell(e["market_id"]),
            "market_title": verify._cell(e["market_title"]),
            "side": verify._cell(e["side"]),
            "wallet": e["wallet"] or "",
            "in_sample": "yes" if (e["wallet"] or "") in sample else "no",
            "notional_usd": e["notional_usd"],
            "score": r["score"],
            "tier": r["tier"],
            "hits": "; ".join(f"{h['rule']}: {h['detail']}" for h in r["hits"]),
        })
    out_csv = Path(args.out_csv)
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with open(out_csv, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["timestamp", "platform", "market_id",
                                          "market_title", "side", "wallet", "in_sample",
                                          "notional_usd", "score", "tier", "hits"])
        w.writeheader()
        w.writerows(rows)
    tier_counts = result["tier_counts"]
    lines = [
        "# whale-radar Scoring Report",
        "",
        f"- Event source: `{ep}`(offline replay, zero network)",
        f"- Scoring config: `{args.config or 'config/scoring.json'}`(all thresholds come from config, nothing hardcoded)",
        f"- Sample address set: `{args.addresses or '(not provided)'}`, sample address count {len(sample)}"
        "(in-sample wallet labels are scored as smart_money ; see per-row hits in the hits column)",
        f"- Total events: {result['count']}, total notional USD: {result['total_notional_usd']}",
        f"- Tier counts: {json.dumps(tier_counts, ensure_ascii=False, sort_keys=True)}",
        "",
        "| timestamp | platform | market | side | wallet | in_sample | notional_usd | score | tier | hits |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        platform, market, side = (
            " ".join(text.replace("|", "\\|").split())
            for text in (r["platform"], r["market_title"] or r["market_id"], r["side"]))
        lines.append(
            f"| {r['timestamp']} | {platform} | {market} "
            f"| {side} | {r['wallet']} | {r['in_sample']} | {r['notional_usd']} "
            f"| {r['score']} | {r['tier']} | {r['hits']} |")
    out_md = Path(args.out_md)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"events_scored={result['count']}")
    print(f"tier_counts={json.dumps(tier_counts, ensure_ascii=False, sort_keys=True)}")
    print(f"total_notional_usd={result['total_notional_usd']}")
    print(f"wrote={out_csv}")
    print(f"wrote={out_md}")
    return 0


# ----------------------------------------------------------------- export-html
def cmd_export_html(args) -> int:
    ip = Path(args.input)
    if not ip.exists():
        print(f"Error: scoring CSV does not exist: {ip}", file=sys.stderr)
        return 2
    with open(ip, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    required = {"timestamp", "platform", "wallet", "notional_usd", "score", "tier", "hits"}
    if rows and not required.issubset(set(rows[0].keys())):
        print(f"Error: scoring CSV missing key fields, requires {sorted(required)}, actual {list(rows[0].keys())}",
              file=sys.stderr)
        return 1
    tier_counts: dict[str, int] = {}
    total = Decimal("0")
    for n, r in enumerate(rows, start=1):
        notional = to_decimal(r["notional_usd"] or "0")
        if notional is None or r["tier"] is None:
            print(f"Error: scoring CSV data row {n} is incomplete or has an unreadable amount",
                  file=sys.stderr)
            return 1
        tier_counts[r["tier"]] = tier_counts.get(r["tier"], 0) + 1
        total += notional
    trs = []
    for r in rows:
        cells = [r.get("timestamp", ""), r.get("platform", ""),
                 r.get("market_title", "") or r.get("market_id", ""), r.get("side", ""),
                 r.get("wallet", ""), r.get("in_sample", ""), r.get("notional_usd", ""),
                 r.get("score", ""), r.get("tier", ""), r.get("hits", "")]
        trs.append("<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in cells) + "</tr>")
    tier_line = " \u00b7 ".join(f"{html.escape(k)}: {v}" for k, v in sorted(tier_counts.items()))
    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>whale-radar Score Dashboard</title>
<style>
body{{font-family:system-ui,sans-serif;margin:24px;background:#0b0e14;color:#dbe2ea}}
h1{{font-size:20px}} table{{border-collapse:collapse;width:100%;font-size:13px}}
th,td{{border:1px solid #2a3342;padding:6px 8px;text-align:left;vertical-align:top}}
th{{background:#16202e}} tr:nth-child(even){{background:#10161f}}
.meta{{color:#8fa3b8;margin-bottom:12px}}
</style>
</head>
<body>
<h1>whale-radar Score Dashboard</h1>
<div class="meta">Source CSV: {html.escape(str(ip))} \u00b7 Events: {len(rows)} \u00b7 total notional USD: {total} \u00b7 Tiers: {tier_line}</div>
<table>
<thead><tr><th>timestamp</th><th>platform</th><th>market</th><th>side</th><th>wallet</th><th>in_sample</th><th>notional_usd</th><th>score</th><th>tier</th><th>hits</th></tr></thead>
<tbody>
{chr(10).join(trs)}
</tbody>
</table>
</body>
</html>
"""
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8")
    print(f"rows={len(rows)}")
    print(f"tier_counts={json.dumps(tier_counts, ensure_ascii=False, sort_keys=True)}")
    print(f"wrote={out}")
    return 0


# ------------------------------------------------------------------------ main
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="whale-radar", description="whale-radar read-only CLI")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("import-cielo", help="Import Cielo export CSV")
    s.add_argument("input", help="Cielo exported CSV file")
    s.add_argument("--mapping", default=None, help="Header mapping JSON(default config/cielo_headers.json)")
    s.add_argument("--out", default=None, help="Write import results (wallets+events+errors) to JSON")
    s.set_defaults(func=cmd_import_cielo)

    s = sub.add_parser("watch-sample", help="run the offline watch-sample flow on a sample address set")
    s.add_argument("--addresses", required=True, help="Sample address set CSV(supports several header variants)")
    s.add_argument("--events", default=str(DEFAULT_EVENTS),
                   help="offline replay event source (default samples/sample_events.jsonl)")
    s.add_argument("--out", default=None, help="write per-address summary to CSV")
    s.set_defaults(func=cmd_watch_sample)

    s = sub.add_parser("score-report", help="Score and output CSV + Markdown report")
    s.add_argument("--events", default=str(DEFAULT_EVENTS),
                   help="Event file JSONL/CSV(default samples/sample_events.jsonl)")
    s.add_argument("--addresses", default=None, help="Sample address set CSV(optional, marks in_sample)")
    s.add_argument("--config", default=None, help="scoring config (default config/scoring.json)")
    s.add_argument("--out-csv", required=True, help="Scoring CSV output path")
    s.add_argument("--out-md", required=True, help="Scoring Markdown report output path")
    s.set_defaults(func=cmd_score_report)

    s = sub.add_parser("export-html", help="Render the scoring CSV as a self-contained static HTML dashboard")
    s.add_argument("--input", required=True, help="score-report output CSV")
    s.add_argument("--out", required=True, help="HTML output path")
    s.set_defaults(func=cmd_export_html)

    s = sub.add_parser("check-cielo", help="Check addresses for public Polymarket and Hyperliquid activity (uses the network)")
    verify.add_arguments(s)
    s.set_defaults(func=verify.run)

    s = sub.add_parser("prepare-watchlist", help="Clean a wallet-list CSV into watchlist, rejected and unsupported files")
    watchlist.add_prepare_arguments(s)
    s.set_defaults(func=watchlist.run_prepare)

    s = sub.add_parser("scan-input", help="Turn a check-cielo result into scan input JSON")
    watchlist.add_scan_arguments(s)
    s.set_defaults(func=watchlist.run_scan_input)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
