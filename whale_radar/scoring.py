"""Tiered activity scoring: pure functions; every threshold comes from config, nothing is hardcoded.

Input: WhaleEvent + market liquidity (optional) + wallet label table (optional).
Output: ScoreResult{score, tier, hits[(rule_id, detail)]} - every rule hit is traced.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .events import WhaleEvent

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "scoring.json"


@dataclass
class ScoreResult:
    score: int
    tier: str
    hits: list = field(default_factory=list)  # [(rule_id, detail), ...]

    def to_dict(self) -> dict:
        return {"score": self.score, "tier": self.tier,
                "hits": [{"rule": r, "detail": d} for r, d in self.hits]}


def load_scoring_config(path=None) -> dict:
    p = Path(path) if path else DEFAULT_CONFIG_PATH
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def score_event(event: WhaleEvent, config: dict,
                market_liquidity_usd: Decimal | None = None,
                wallet_labels: dict | None = None) -> ScoreResult:
    hits: list = []
    score = 0

    # 1) Notional tiers: take the highest tier hit (config is ordered by min_usd descending)
    tier = "ignore"
    brackets = sorted(config["notional_brackets"],
                      key=lambda b: Decimal(str(b["min_usd"])), reverse=True)
    for b in brackets:
        if event.notional_usd >= Decimal(str(b["min_usd"])):
            score += int(b["points"])
            tier = str(b["tier"])
            hits.append(("notional_bracket",
                         f"{b['rule']} -> +{b['points']} tier={tier}"))
            break

    # 2) Size relative to the market: notional / liquidity
    if market_liquidity_usd is not None and market_liquidity_usd > 0:
        ratio = event.notional_usd / market_liquidity_usd
        rbrackets = sorted(config.get("relative_size_brackets", []),
                             key=lambda b: Decimal(str(b["min_ratio"])), reverse=True)
        for b in rbrackets:
            if ratio >= Decimal(str(b["min_ratio"])):
                score += int(b["points"])
                hits.append(("relative_size",
                             f"{b['rule']} (ratio={ratio:.4f}) -> +{b['points']}"))
                break
    else:
        hits.append(("relative_size", "no liquidity data, skipped"))

    # 3) Wallet labels
    label = config.get("default_wallet_label", "unknown")
    if wallet_labels and event.wallet:
        label = wallet_labels.get(event.wallet, label)
    pts = int(config.get("wallet_label_points", {}).get(label, 0))
    score += pts
    hits.append(("wallet_label", f"label={label} -> {pts:+d}"))

    return ScoreResult(score=score, tier=tier, hits=hits)
