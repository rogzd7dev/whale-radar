"""Data-layer mock parsing tests: Polymarket + Hyperliquid (zero real network)."""
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from whale_radar.hyperliquid import HyperliquidClient
from whale_radar.polymarket import PolymarketClient
from whale_radar.transport import TransportError

W1 = "0x1111111111111111111111111111111111111111"


def mock_transport(routes):
    calls = []

    def t(method, url, params=None, json_body=None):
        calls.append({"method": method, "url": url, "params": params, "json": json_body})
        for key, resp in routes.items():
            if key in url:
                return resp
        return 404, {"error": "not found"}

    t.calls = calls
    return t


class TestPolymarket(unittest.TestCase):
    def test_parse_trade_buy(self):
        t = mock_transport({"/trades": (200, [{
            "proxyWallet": W1, "side": "BUY", "size": 1000, "price": 0.5,
            "timestamp": 1766736000, "conditionId": "0xabc", "title": "M",
            "transactionHash": "0xtx"}])})
        evs = PolymarketClient(transport=t).fetch_trades()
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0].notional_usd, Decimal("500.0"))
        self.assertEqual(evs[0].side, "buy")
        self.assertEqual(evs[0].wallet, W1)

    def test_parse_trade_sell_and_bad_row_skipped(self):
        t = mock_transport({"/trades": (200, [
            {"proxyWallet": W1, "side": "SELL", "size": 10, "price": 1,
             "timestamp": 1766736000},
            {"proxyWallet": W1, "side": "BUY", "size": None, "price": 1,
             "timestamp": 1766736000}])})
        evs = PolymarketClient(transport=t).fetch_trades()
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0].side, "sell")

    def test_min_notional_filter_params(self):
        t = mock_transport({"/trades": (200, [])})
        PolymarketClient(transport=t).fetch_trades(min_notional_usd=50000)
        self.assertEqual(t.calls[0]["params"]["filterAmount"], "50000")
        self.assertEqual(t.calls[0]["method"], "GET")

    def test_http_error_raises(self):
        t = mock_transport({})
        with self.assertRaises(TransportError):
            PolymarketClient(transport=t).fetch_trades()

    def test_list_markets_parse(self):
        t = mock_transport({"/markets": (200, [{
            "conditionId": "0xm", "question": "Q?", "liquidityNum": 123456.7,
            "volumeNum": 999, "active": True}])})
        ms = PolymarketClient(transport=t).list_markets()
        self.assertEqual(ms[0]["liquidity_usd"], Decimal("123456.7"))
        self.assertEqual(ms[0]["market_id"], "0xm")


class TestHyperliquid(unittest.TestCase):
    def test_parse_fill_bid_is_buy(self):
        t = mock_transport({"info": (200, [{
            "coin": "BTC", "px": "97000", "sz": "0.5", "side": "B",
            "time": 1766736000000, "hash": "0xh"}])})
        evs = HyperliquidClient(transport=t).fetch_user_fills(W1)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0].side, "buy")
        self.assertEqual(evs[0].notional_usd, Decimal("48500"))
        self.assertEqual(evs[0].timestamp, 1766736000)  # Milliseconds already normalized

    def test_parse_fill_ask_is_sell(self):
        t = mock_transport({"info": (200, [{
            "coin": "ETH", "px": "3000", "sz": "2", "side": "A",
            "time": 1766736000000}])})
        evs = HyperliquidClient(transport=t).fetch_user_fills(W1)
        self.assertEqual(evs[0].side, "sell")

    def test_positions_long_short(self):
        t = mock_transport({"info": (200, {"assetPositions": [
            {"position": {"coin": "BTC", "szi": "1.5", "entryPx": "90000",
                          "unrealizedPnl": "100"}},
            {"position": {"coin": "ETH", "szi": "-4", "entryPx": "3000",
                          "unrealizedPnl": "-5"}}]})})
        pos = HyperliquidClient(transport=t).fetch_positions(W1)
        self.assertEqual(pos[0]["side"], "long")
        self.assertEqual(pos[0]["notional_usd"], Decimal("135000"))
        self.assertEqual(pos[1]["side"], "short")

    def test_disallowed_info_type_blocked(self):
        c = HyperliquidClient(transport=mock_transport({}))
        with self.assertRaises(ValueError):
            c.info({"type": "action", "action": {"type": "order"}})

    def test_bad_wallet_rejected(self):
        c = HyperliquidClient(transport=mock_transport({}))
        with self.assertRaises(ValueError):
            c.fetch_user_fills("not-an-address")


if __name__ == "__main__":
    unittest.main()
