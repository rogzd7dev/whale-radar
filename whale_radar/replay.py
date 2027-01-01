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

from .events import WhaleEvent, to_decimal, to_timestamp
from .scoring import ScoreResult, score_event


def load_events(path) -> list[WhaleEvent]:
    with open(path, encoding="utf-8-sig") as f:
        return load_events_from_text(f.read(), str(path))


def _event(raw, line_no: int) -> WhaleEvent:
    """A missing amount or time must not be scored as 0, so it is an error."""
    if not isinstance(raw, dict):
        raise ValueError(f"event file line {line_no}: not an object")
    for name, parse in (("notional_usd", to_decimal), ("timestamp", to_timestamp)):
        if parse(raw.get(name)) is None:
            raise ValueError(f"event file line {line_no}: {name} is missing or unreadable")
    return WhaleEvent.from_dict(raw)


def load_events_from_text(text: str, source_name: str = "") -> list[WhaleEvent]:
    """Raises ValueError with the line number when an event cannot be read."""
    events: list[WhaleEvent] = []
    stripped = text.strip()
    if not stripped:
        return events
    if source_name.endswith(".csv") or stripped.splitlines()[0].count(",") >= 2 and "{" not in stripped[:2]:
        reader = csv.DictReader(io.StringIO(text))
        for row in reader:
            events.append(_event(row, reader.line_num))
    else:
        # Split on newlines only: JSON strings may contain U+2028 and similar.
        for line_no, line in enumerate(text.split("\n"), start=1):
            if line.strip():
                try:
                    raw = json.loads(line)
                except ValueError:
                    raise ValueError(f"event file line {line_no}: not valid JSON") from None
                events.append(_event(raw, line_no))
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
