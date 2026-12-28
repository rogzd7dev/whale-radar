"""Offline Builder Code adapter layer: construction and listBuilderTrades validation parsing tests."""
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from whale_radar.builder_code import (build_order_with_builder_code, is_bytes32,
                                      parse_builder_trade, parse_builder_trades)

BC = "0x" + "ab" * 32
BC2 = "0x" + "cd" * 32
W1 = "0x1111111111111111111111111111111111111111"
SIG = "0x" + "12" * 65


def good_trade(**over):
    t = {"trade_id": "t1", "market": "0xm", "price": "0.5", "size": "100",
         "side": "BUY", "timestamp": 1766736000, "builder_code": BC,
         "signature": SIG, "maker": W1}
    t.update(over)
    return t


class TestBuildOrder(unittest.TestCase):
    def test_default_zero_fee_unsigned(self):
        o = build_order_with_builder_code(
            market_id="0xm", side="BUY", price="0.5", size="100",
            maker=W1, builder_code=BC)
        self.assertEqual(o["fee_bps"], 0)
        self.assertEqual(o["signed"], False)
        self.assertIsNone(o["signature"])
        self.assertEqual(o["builder_code"], BC)

    def test_fee_configurable(self):
        o = build_order_with_builder_code(
            market_id="0xm", side="SELL", price=1, size=2,
            maker=W1, builder_code=BC, fee_bps=25)
        self.assertEqual(o["fee_bps"], 25)

    def test_fee_out_of_range_rejected(self):
        with self.assertRaises(ValueError):
            build_order_with_builder_code(
                market_id="0xm", side="BUY", price=1, size=1,
                maker=W1, builder_code=BC, fee_bps=1001)
        with self.assertRaises(ValueError):
            build_order_with_builder_code(
                market_id="0xm", side="BUY", price=1, size=1,
                maker=W1, builder_code=BC, fee_bps=-1)

    def test_bad_builder_code_rejected(self):
        for bad in ("0x1234", "ab" * 32, "", "0x" + "zz" * 32):
            with self.assertRaises(ValueError):
                build_order_with_builder_code(
                    market_id="0xm", side="BUY", price=1, size=1,
                    maker=W1, builder_code=bad)

    def test_bad_side_and_maker_rejected(self):
        with self.assertRaises(ValueError):
            build_order_with_builder_code(
                market_id="0xm", side="HOLD", price=1, size=1,
                maker=W1, builder_code=BC)
        with self.assertRaises(ValueError):
            build_order_with_builder_code(
                market_id="0xm", side="BUY", price=1, size=1,
                maker="nope", builder_code=BC)

    def test_is_bytes32(self):
        self.assertTrue(is_bytes32(BC))
        self.assertFalse(is_bytes32("0x" + "ab" * 31))
        self.assertFalse(is_bytes32(None))


class TestParseTrades(unittest.TestCase):
    def test_good_trade_ok(self):
        r = parse_builder_trade(good_trade(), expected_builder_code=BC)
        self.assertTrue(r["ok"])
        self.assertEqual(r["trade"]["notional_usd"], Decimal("50.0"))
        self.assertTrue(r["trade"]["signature_format_ok"])

    def test_builder_mismatch_detected(self):
        r = parse_builder_trade(good_trade(), expected_builder_code=BC2)
        self.assertFalse(r["ok"])
        self.assertTrue(any("does not match" in p for p in r["problems"]))

    def test_missing_field_detected(self):
        t = good_trade()
        del t["price"]
        r = parse_builder_trade(t)
        self.assertFalse(r["ok"])
        self.assertTrue(any("price" in p for p in r["problems"]))

    def test_bad_signature_format_detected(self):
        r = parse_builder_trade(good_trade(signature="0x1234"))
        self.assertFalse(r["ok"])
        self.assertTrue(any("signature" in p for p in r["problems"]))

    def test_bad_builder_format_detected(self):
        r = parse_builder_trade(good_trade(builder_code="0x99"))
        self.assertFalse(r["ok"])

    def test_camelcase_builder_code_field(self):
        t = good_trade()
        t["builderCode"] = t.pop("builder_code")
        r = parse_builder_trade(t, expected_builder_code=BC)
        self.assertTrue(r["ok"])

    def test_list_parse_mixed(self):
        out = parse_builder_trades([good_trade(), good_trade(price=None), "junk"],
                                   expected_builder_code=BC)
        self.assertEqual(len(out["trades"]), 1)
        self.assertEqual(len(out["rejected"]), 2)

    def test_list_non_list_rejected(self):
        with self.assertRaises(ValueError):
            parse_builder_trades({"not": "a list"})


if __name__ == "__main__":
    unittest.main()
