"""Polymarket Data API v2 structure tests (zero real network).

Fixtures mirror the live v2 response measured on 2026-12-30:
envelope {"data": [...], "pagination": {...}} with snake_case fields
(proxy_wallet, condition_id, token_id, transaction_hash) and numeric
size/price. Non-ASCII title characters are built with chr() so this
file itself stays plain ASCII.
"""
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from whale_radar.polymarket import PolymarketClient, extract_trade_rows, parse_trade

W1 = "0x1111111111111111111111111111111111111111"
W2_MIXED = "0x43fE168DE3F5DF382afb995AF44f5a9aBeD98e0f"
W2 = "0x43fe168de3f5df382afb995af44f5a9abed98e0f"
DEGREE_TITLE = "Will the highest temperature in Warsaw be 9" + chr(0xB0) + "C on December 31?"
CJK_TITLE = "Market " + chr(0x4E2D) + chr(0x6587) + " title"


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


def v2_row(**overrides):
    row = {
        "proxy_wallet": W2,
        "side": "BUY",
        "token_id": "711049779884273014508524488082790171452307949454161744318943818806131163136",
        "condition_id": "0x0192709e2b7fab49cbaa4b06988d34bca8000000000000000000000000000000",
        "size": 5.0,
        "price": 0.64,
        "timestamp": 1798626169,
        "title": "Bitcoin Up or Down",
        "slug": "btc-updown-5m-1798626000",
        "event_slug": "btc-updown-5m-1798626000",
        "outcome": "Up",
        "outcome_index": 0,
        "name": "",
        "pseudonym": "Bold-Pause",
        "transaction_hash": "0x7565d90e6c038f9101a162fe2683e634e4d10bbd305577c6f4606ad0ddbc8965",
    }
    row.update(overrides)
    return row


def v2_envelope(rows, has_more=False):
    return {"data": rows,
            "pagination": {"limit": len(rows), "offset": 0,
                           "has_more": has_more, "next_cursor": "cursor-token" if has_more else None}}


class TestPolymarketV2(unittest.TestCase):
    def test_v2_envelope_parse_buy(self):
        t = mock_transport({"/v2/trades": (200, v2_envelope([v2_row()]))})
        evs = PolymarketClient(transport=t).fetch_trades()
        self.assertEqual(len(evs), 1)
        ev = evs[0]
        self.assertEqual(ev.notional_usd, Decimal("3.2"))
        self.assertEqual(ev.side, "buy")
        self.assertEqual(ev.wallet, W2)
        self.assertEqual(ev.market_id, "0x0192709e2b7fab49cbaa4b06988d34bca8000000000000000000000000000000")
        self.assertEqual(ev.raw_ref, "0x7565d90e6c038f9101a162fe2683e634e4d10bbd305577c6f4606ad0ddbc8965")
        self.assertEqual(ev.timestamp, 1798626169)
        self.assertEqual(ev.market_title, "Bitcoin Up or Down")

    def test_v2_url_is_v2_endpoint(self):
        t = mock_transport({"/v2/trades": (200, v2_envelope([]))})
        PolymarketClient(transport=t).fetch_trades(limit=7)
        self.assertTrue(t.calls[0]["url"].endswith("/v2/trades"))
        self.assertEqual(t.calls[0]["params"]["limit"], 7)

    def test_v2_user_param_forwarded_normalized(self):
        t = mock_transport({"/v2/trades": (200, v2_envelope([]))})
        PolymarketClient(transport=t).fetch_trades(user=W2_MIXED)
        self.assertEqual(t.calls[0]["params"]["user"], W2)

    def test_v2_bad_user_rejected(self):
        c = PolymarketClient(transport=mock_transport({}))
        with self.assertRaises(ValueError):
            c.fetch_trades(user="not-an-address")

    def test_v2_empty_data(self):
        t = mock_transport({"/v2/trades": (200, v2_envelope([]))})
        self.assertEqual(PolymarketClient(transport=t).fetch_trades(), [])

    def test_v2_has_more_envelope_still_parses(self):
        t = mock_transport({"/v2/trades": (200, v2_envelope([v2_row()], has_more=True))})
        evs = PolymarketClient(transport=t).fetch_trades()
        self.assertEqual(len(evs), 1)

    def test_v2_bad_row_skipped(self):
        rows = [v2_row(), v2_row(size=None), v2_row(price=None), v2_row(timestamp=None)]
        t = mock_transport({"/v2/trades": (200, v2_envelope(rows))})
        evs = PolymarketClient(transport=t).fetch_trades()
        self.assertEqual(len(evs), 1)

    def test_v2_sell_side(self):
        ev = parse_trade(v2_row(side="SELL"))
        self.assertEqual(ev.side, "sell")

    def test_v2_non_ascii_titles_do_not_crash(self):
        rows = [v2_row(title=DEGREE_TITLE), v2_row(title=CJK_TITLE)]
        t = mock_transport({"/v2/trades": (200, v2_envelope(rows))})
        evs = PolymarketClient(transport=t).fetch_trades()
        self.assertEqual(len(evs), 2)
        self.assertEqual(evs[0].market_title, DEGREE_TITLE)
        self.assertEqual(evs[1].market_title, CJK_TITLE)

    def test_v2_unexpected_payload_raises(self):
        with self.assertRaises(ValueError):
            extract_trade_rows({"error": "unexpected"})
        with self.assertRaises(ValueError):
            extract_trade_rows("garbage")

    def test_legacy_v1_row_still_parses(self):
        legacy = {"proxyWallet": W1, "side": "BUY", "size": 1000, "price": 0.5,
                  "timestamp": 1766736000, "conditionId": "0xabc", "title": "M",
                  "transactionHash": "0xtx"}
        ev = parse_trade(legacy)
        self.assertEqual(ev.notional_usd, Decimal("500.0"))
        self.assertEqual(ev.wallet, W1)
        self.assertEqual(ev.market_id, "0xabc")
        self.assertEqual(ev.raw_ref, "0xtx")

    def test_legacy_bare_list_payload_accepted(self):
        t = mock_transport({"/v2/trades": (200, [v2_row()])})
        evs = PolymarketClient(transport=t).fetch_trades()
        self.assertEqual(len(evs), 1)


if __name__ == "__main__":
    unittest.main()
