"""Cielo CSV import: header mapping, aliases, abnormal columns, normalization tests."""
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from whale_radar.cielo import CieloImportError, load_header_mapping, parse_cielo_csv

W1 = "0x1111111111111111111111111111111111111111"
W2 = "0xABCDEFabcdefabcdefabcdefabcdefabcdefabcd"

BASE = ("wallet,label,chain,amount_usd,timestamp,tx_hash\n"
        f"{W1},Whale One,Polygon,250000,1766736000,0xaaa\n")


class TestCielo(unittest.TestCase):
    def test_canonical_headers(self):
        out = parse_cielo_csv(BASE)
        self.assertEqual(len(out["wallets"]), 1)
        self.assertEqual(out["wallets"][0].wallet, W1)
        self.assertEqual(out["wallets"][0].last_amount_usd, Decimal("250000"))
        self.assertEqual(len(out["events"]), 1)
        self.assertEqual(out["errors"], [])

    def test_alias_headers_english_export(self):
        text = ("Wallet Address,Name,Network,Amount,Time,Hash\n"
                f"{W1},Whale One,Polygon,\"$250,000\",2026-12-26T10:00:00Z,0xaaa\n")
        out = parse_cielo_csv(text)
        self.assertEqual(len(out["wallets"]), 1)
        self.assertEqual(out["wallets"][0].last_amount_usd, Decimal("250000"))
        self.assertEqual(out["wallets"][0].last_timestamp, 1798279200)

    def test_alias_headers_chinese(self):
        text = f"address,label,chain,amount,time,tx_hash\n{W1},Whale One,Polygon,1000,1766736000,0x1\n"
        out = parse_cielo_csv(text)
        self.assertEqual(len(out["wallets"]), 1)
        self.assertEqual(out["wallets"][0].label, "Whale One")

    def test_address_normalized_lowercase(self):
        text = f"wallet\n{W2}\n"
        out = parse_cielo_csv(text)
        self.assertEqual(out["wallets"][0].wallet, W2.lower())

    def test_missing_required_column_raises(self):
        with self.assertRaises(CieloImportError):
            parse_cielo_csv("label,chain\nx,Polygon\n")

    def test_bad_address_row_error_with_line(self):
        text = f"wallet,amount_usd,timestamp\nnot-an-address,100,1766736000\n{W1},100,1766736000\n"
        out = parse_cielo_csv(text)
        self.assertEqual(len(out["wallets"]), 1)
        self.assertEqual(len(out["errors"]), 1)
        self.assertEqual(out["errors"][0]["line"], 2)
        self.assertEqual(out["errors"][0]["field"], "wallet")

    def test_bad_amount_error_but_wallet_kept(self):
        text = f"wallet,amount_usd,timestamp\n{W1},abc,1766736000\n"
        out = parse_cielo_csv(text)
        self.assertEqual(len(out["wallets"]), 1)
        self.assertEqual(len(out["events"]), 0)
        self.assertEqual(out["errors"][0]["field"], "amount_usd")

    def test_bad_timestamp_error(self):
        text = f"wallet,amount_usd,timestamp\n{W1},100,not-a-time\n"
        out = parse_cielo_csv(text)
        self.assertEqual(out["errors"][0]["field"], "timestamp")

    def test_extra_columns_ignored(self):
        text = f"wallet,foo,bar\n{W1},x,y\n"
        out = parse_cielo_csv(text)
        self.assertEqual(len(out["wallets"]), 1)
        self.assertEqual(out["rows"], 1)

    def test_hot_mapping_custom_alias(self):
        mapping = load_header_mapping()
        mapping["fields"]["wallet"]["aliases"] = ["my_addr_col"]
        out = parse_cielo_csv(f"my_addr_col\n{W1}\n", mapping=mapping)
        self.assertEqual(len(out["wallets"]), 1)

    def test_sample_file(self):
        p = Path(__file__).resolve().parent.parent / "samples" / "sample_cielo.csv"
        out = parse_cielo_csv(p.read_text(encoding="utf-8"))
        self.assertEqual(len(out["wallets"]), 2)
        self.assertEqual(out["errors"], [])


if __name__ == "__main__":
    unittest.main()
