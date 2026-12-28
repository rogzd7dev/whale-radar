"""Scoring tier boundaries + replay determinism tests."""
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from whale_radar.events import WhaleEvent
from whale_radar.replay import load_events_from_text, replay
from whale_radar.scoring import load_scoring_config, score_event

CFG = load_scoring_config()
W1 = "0x1111111111111111111111111111111111111111"


def ev(notional, ts=1766736000, wallet=W1, market="m1"):
    return WhaleEvent(platform="polymarket", market_id=market, side="buy",
                      notional_usd=Decimal(str(notional)), price=Decimal("0.5"),
                      size=Decimal("1"), timestamp=ts, wallet=wallet)


class TestScoring(unittest.TestCase):
    def test_tier_mega_boundary(self):
        self.assertEqual(score_event(ev(1_000_000), CFG).tier, "mega")
        self.assertEqual(score_event(ev(999_999), CFG).tier, "whale")

    def test_tier_whale_boundary(self):
        self.assertEqual(score_event(ev(200_000), CFG).tier, "whale")
        self.assertEqual(score_event(ev(199_999), CFG).tier, "notable")

    def test_tier_watch_and_ignore(self):
        self.assertEqual(score_event(ev(10_000), CFG).tier, "watch")
        self.assertEqual(score_event(ev(9_999), CFG).tier, "ignore")
        self.assertEqual(score_event(ev(9_999), CFG).score, 0)

    def test_relative_size_points(self):
        r = score_event(ev(100_000), CFG, market_liquidity_usd=Decimal("1000000"))
        # ratio=0.10 -> +25; notional 100k -> notable +20
        self.assertEqual(r.score, 45)

    def test_relative_size_skipped_without_liquidity(self):
        r = score_event(ev(100_000), CFG)
        self.assertTrue(any(h[0] == "relative_size" and "skipped" in h[1] for h in r.hits))

    def test_wallet_label_bonus_and_penalty(self):
        labels = {W1: "smart_money"}
        r = score_event(ev(50_000), CFG, wallet_labels=labels)
        self.assertEqual(r.score, 20 + 20)
        labels2 = {W1: "exchange"}
        r2 = score_event(ev(50_000), CFG, wallet_labels=labels2)
        self.assertEqual(r2.score, 20 - 10)

    def test_hits_trace_complete(self):
        r = score_event(ev(300_000), CFG, market_liquidity_usd=Decimal("3000000"))
        rules = [h[0] for h in r.hits]
        self.assertEqual(rules, ["notional_bracket", "relative_size", "wallet_label"])

    def test_config_override_thresholds(self):
        cfg = {"notional_brackets": [{"min_usd": 5, "points": 3, "tier": "tiny",
                                      "rule": ">=5"}],
               "relative_size_brackets": [], "wallet_label_points": {}}
        r = score_event(ev(10), cfg)
        self.assertEqual((r.tier, r.score), ("tiny", 3))


class TestReplay(unittest.TestCase):
    SAMPLE = "\n".join([
        '{"platform":"polymarket","market_id":"m1","side":"buy","notional_usd":"250000","timestamp":1766736060,"wallet":"%s"}' % W1,
        '{"platform":"polymarket","market_id":"m1","side":"buy","notional_usd":"1500000","timestamp":1766736000,"wallet":"%s"}' % W1,
        '{"platform":"hyperliquid","market_id":"BTC","side":"sell","notional_usd":"5000","timestamp":1766736030,"wallet":"%s"}' % W1,
    ])

    def test_replay_orders_by_timestamp(self):
        out = replay(load_events_from_text(self.SAMPLE), CFG)
        ts = [i["event"]["timestamp"] for i in out["items"]]
        self.assertEqual(ts, sorted(ts))
        self.assertEqual(out["count"], 3)

    def test_replay_tier_counts_and_total(self):
        out = replay(load_events_from_text(self.SAMPLE), CFG)
        self.assertEqual(out["tier_counts"], {"mega": 1, "whale": 1, "ignore": 1})
        self.assertEqual(out["total_notional_usd"], "1755000")

    def test_replay_deterministic(self):
        evs = load_events_from_text(self.SAMPLE)
        a = replay(evs, CFG)
        b = replay(list(reversed(evs)), CFG)
        self.assertEqual(a["items"], b["items"])  # Identical item by item after sorting
        self.assertEqual(a, replay(evs, CFG))

    def test_replay_top_is_highest_score(self):
        out = replay(load_events_from_text(self.SAMPLE), CFG, top_n=1)
        self.assertEqual(out["top"][0]["event"]["notional_usd"], "1500000")
        self.assertEqual(out["top"][0]["result"]["tier"], "mega")

    def test_replay_csv_input(self):
        csv_text = ("platform,market_id,side,notional_usd,price,size,timestamp,wallet\n"
                    f"polymarket,m1,buy,60000,0.5,120000,1766736000,{W1}\n")
        evs = load_events_from_text(csv_text, "x.csv")
        self.assertEqual(len(evs), 1)
        self.assertEqual(replay(evs, CFG)["tier_counts"], {"notable": 1})


if __name__ == "__main__":
    unittest.main()
