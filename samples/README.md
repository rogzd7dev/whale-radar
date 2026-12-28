# Samples

## top91_smart_money.csv

91 publicly listed leaderboard wallets — Polymarket 50, Hyperliquid 41 —
extracted from a sealed 100-address research dataset dated 2026-12-26. The
original file held 100 rows: 91 fully analyzed wallets and 9 wallets with no
trades in the observation window; only the 91 analyzed rows are included
here, in the original order.

Columns: `platform`, `rank`, `address`, `label`, `leaderboard_pnl`,
`leaderboard_volume`, `analysis_status` (the analysis window/depth of the
original review, in English).

Release-edition notes: this copy is an English edition prepared for this
repository. Column headers were translated, the categorical
`analysis_status` values were translated, one wallet label originally
written in Chinese appears in pinyin transliteration ("Hanba Xiaolong"),
and the original file's long-form analyst-note columns (trading-style
notes, sector breakdowns, representative trades, verification notes) are
not reproduced here. Wallet addresses, ranks and all numeric figures are
unchanged. The CLI consumes this file directly (`watch-sample`,
`score-report`): the address, platform and label columns are located by
header name.

## sample_cielo.csv

A two-row Cielo-style watchlist export used by the `import-cielo` demo and
the test suite. Header aliases are defined in `config/cielo_headers.json`.

## sample_events.jsonl

Three normalized sample events (placeholder wallets) used by the offline
`watch-sample` / `score-report` demos and tests. Because the wallets are
placeholders, a watch run against `top91_smart_money.csv` honestly reports
zero addresses with activity.
