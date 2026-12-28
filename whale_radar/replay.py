"""Historical replay engine: read local JSONL/CSV event files and replay scoring in time order.

Zero network, deterministic: the sort key is (timestamp, original row
order), so the same input always yields the same output.
Summary: per-tier counts, total notional, and top events (stable sort by
score descending, notional descending, time ascending).
"""
from __future__ import annotations

import csv
import io
import json
from decimal import Decimal

from .events import WhaleEvent
from .scoring import ScoreResult, score_event


def load_events(path) -> list[WhaleEvent]:
    text = open(path, encoding="utf-8").read()
    return load_events_from_text(text, str(path))


def load_events_from_text(text: str, source_name: str = "") -> list[WhaleEvent]:
    events: list[WhaleEvent] = []
    stripped = text.strip()
    if not stripped:
        return events
    if source_name.endswith(".csv") or stripped.splitlines()[0].count(",") >= 2 and "{" not in stripped[:2]:
        reader = csv.DictReader(io.StringIO(text))
        for row in reader:
            events.append(WhaleEvent.from_dict(dict(row)))
    else:
        for line in text.splitlines():
            line = line.strip()
            if line:
                events.append(WhaleEvent.from_dict(json.loads(line)))
    return events


def replay(events: list[WhaleEvent], config: dict,
           liquidity_by_market: dict | None = None,
           wallet_labels: dict | None = None,
           top_n: int = 10) -> dict:
    # Stable sort: (timestamp, original row order)
    ordered = [e for _, e in sorted(enumerate(events),
                                    key=lambda p: (p[1].timestamp, p[0]))]
    scored: list[tuple[WhaleEvent, ScoreResult]] = []
    tier_counts: dict[str, int] = {}
    total_notional = Decimal("0")
    for e in ordered:
        liq = (liquidity_by_market or {}).get(e.market_id)
        r = score_event(e, config, market_liquidity_usd=liq,
                        wallet_labels=wallet_labels)
        scored.append((e, r))
        tier_counts[r.tier] = tier_counts.get(r.tier, 0) + 1
        total_notional += e.notional_usd

    ranked = sorted(scored,
                    key=lambda p: (-p[1].score, -p[0].notional_usd, p[0].timestamp))
    top = [{"event": e.to_dict(), "result": r.to_dict()} for e, r in ranked[:top_n]]
    return {
        "count": len(scored),
        "tier_counts": tier_counts,
        "total_notional_usd": str(total_notional),
        "items": [{"event": e.to_dict(), "result": r.to_dict()} for e, r in scored],
        "top": top,
    }
