# Whale Radar — Read-Only Polymarket & Hyperliquid Whale Monitor

**Live page:** [https://rogzd7dev.github.io/whale-radar/](https://rogzd7dev.github.io/whale-radar/)

A pure-Python (standard library only) toolkit for tracking large-wallet
activity across Polymarket and Hyperliquid. It imports Cielo watchlist
exports with automatic header mapping, normalizes trades into a unified
event model, scores them with a configurable tier rule set, and replays
historical event files deterministically.

Strictly read-only by design: zero private keys, zero signing, zero order
placement. The network layer only issues public read-only queries
(Polymarket Gamma/CLOB/Data public endpoints via GET; the Hyperliquid Info
API, whose query types are locked down by an allowlist). Unit tests run
entirely on mock transports.

## Contents

| Path | Purpose |
| --- | --- |
| `cli.py` | Unified CLI with seven subcommands |
| `whale_radar/` | Core package: read-only clients, event model, scoring, replay, Cielo importer, offline Builder Code adapter |
| `config/scoring.json` | Scoring thresholds (all tiers and weights live here, not in code) |
| `config/cielo_headers.json` | Cielo CSV header alias mapping (adaptable without code changes) |
| `samples/` | Sample Cielo export, sample events, and a 91-wallet smart-money address set |
| `tests/` | Unit tests (mock transports only) |
| `site/` | Product landing page (static HTML) |

## Quick start

```bash
# 1. import a Cielo CSV export (header hot-mapping)
python3 cli.py import-cielo samples/sample_cielo.csv --out import_result.json

# 2. offline watch-sample run over an address set (local sample events, zero network)
python3 cli.py watch-sample --addresses samples/top91_smart_money.csv \
    --events samples/sample_events.jsonl --out watch_summary.csv

# 3. score events and write CSV + Markdown reports (every rule hit traced)
python3 cli.py score-report --events samples/sample_events.jsonl \
    --addresses samples/top91_smart_money.csv \
    --out-csv score_report.csv --out-md score_report.md

# 4. render a scoring CSV as a self-contained static HTML dashboard
python3 cli.py export-html --input score_report.csv --out dashboard.html
```

### Check a wallet list

```bash
# 1. clean a wallet-list CSV (offline)
python3 cli.py prepare-watchlist my_list.csv --out-dir result

# 2. look up public activity for each address (uses the network)
python3 cli.py check-cielo result/watchlist.csv \
    --out result/activity.csv --summary result/activity_summary.json

# 3. write the active addresses as separate Polymarket and Hyperliquid lists (offline)
python3 cli.py scan-input result/activity.csv --out result/scan_input.json
```

Step 1 writes `watchlist.csv`, `rejected.csv`, `unsupported.csv` and
`summary.json`. Every data row ends up in exactly one of the three CSV files.
Never put a private key or seed phrase in the file: if one is found, the
whole file is refused and nothing is written.

`check-cielo` is the only command that uses the network. It sends the
addresses you give it to the public Polymarket and Hyperliquid APIs and
reports whether they show any activity. A failed query is reported as
`check_failed`, never as "no activity".

Only Polymarket and Hyperliquid are supported. Addresses from other chains
are listed in `unsupported.csv`. The wallet-list format was checked against
one real Cielo export with 4 rows (31 December 2026), so please review the
result for larger or unusual files.

Requires Python 3.12+. No installation step and no dependencies.
Exit codes: 0 = success, 1 = data/format error (printed with a trace),
2 = bad arguments or missing file.

## How it works

- **Cielo import** — `whale_radar/cielo.py` maps export headers through
  `config/cielo_headers.json` (case-insensitive aliases, BOM/space tolerant).
  Row-level problems are collected into an `errors` list with line numbers;
  bad rows are skipped and counted, never silently dropped. A row with more
  cells than the header (an unquoted comma in a label) is reported as an
  error; `prepare-watchlist` can read such rows.
- **Event model** — Polymarket and Hyperliquid fills are normalized into one
  `WhaleEvent` structure. Amounts are `Decimal`, timestamps are epoch
  seconds, addresses are lowercased.
- **Scoring** — `whale_radar/scoring.py` is a pure function of an event plus
  the thresholds in `config/scoring.json` (notional tiers, size relative to
  market liquidity, wallet labels). Every rule hit is recorded in the result.
- **Replay** — `whale_radar/replay.py` replays local JSONL/CSV event files in
  `(timestamp, original row order)` so the same input always produces the
  same output, with per-tier counts and totals. An event without a readable
  amount or time stops the run with its line number.
- **Builder Code adapter** — `whale_radar/builder_code.py` builds *unsigned*
  order data structures carrying a bytes32 Builder Code and structurally
  validates `listBuilderTrades` responses. It contains no signing or
  order-submission code path.

## Samples

- `samples/sample_cielo.csv` — a two-row Cielo-style export for `import-cielo`.
- `samples/sample_events.jsonl` — three sample events for watch/score runs.
- `samples/top91_smart_money.csv` — 91 leaderboard wallets (Polymarket 50,
  Hyperliquid 41) with rank, PnL and volume figures. See
  `samples/README.md` for provenance and for how this English release
  edition differs from the original research file.

## Tests

```bash
python3 -m unittest discover -s tests
```

181 tests, all offline against mock transports and local fixtures.

## License

MIT License

## Links & Contact

- **Updates & Direct Contact (X)**: https://x.com/amberintel
- **GitHub Profile**: https://github.com/rogzd7dev
