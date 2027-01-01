"""Offline tests for prepare-watchlist and scan-input. Synthetic data only."""
import contextlib
import csv
import io
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cli
from whale_radar import verify, watchlist

A, B, C = ("0x" + d * 40 for d in "abc")
SOL = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
KEY = "0x" + "4f" * 32
HEADER = "Wallet,Label,List name,Alerts\n"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main([str(a) for a in args])
        return code, out.getvalue() + err.getvalue()

    def prepare(self, text, encoding="utf-8"):
        src = self.dir / "in.csv"
        src.write_bytes(text.encode(encoding))
        return self.cli("prepare-watchlist", src, "--out-dir", self.dir / "out")

    def rows(self, name):
        with open(self.dir / "out" / name, encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))


class PrepareTest(Base):
    def test_every_row_lands_in_exactly_one_file(self):
        code, _ = self.prepare(HEADER + f"{A},Alice,Main,on\n\n{B},Smith, J,Main,on\n{A},again,x,on\n"
                               f"0x123,typo,x,on\n{SOL},sol,x,on\nvitalik.eth,ens,x,on\n")
        self.assertEqual(code, 0)
        w = self.rows("watchlist.csv")
        self.assertEqual([(r["address"], r["label"], r["list"]) for r in w],
                         [(A, "Alice", "Main"), (B, "Smith, J,Main", "")])
        self.assertEqual([bool(r["needs_review"]) for r in w], [False, True])
        self.assertEqual([(r["line"], r["reason"]) for r in self.rows("rejected.csv")],
                         [("5", "duplicate_wallet"), ("6", "invalid_wallet_address")])
        self.assertEqual([(r["line"], r["reason"]) for r in self.rows("unsupported.csv")],
                         [("7", "other_chain_address"), ("8", "name_needs_full_address")])
        s = json.loads((self.dir / "out" / "summary.json").read_text())
        self.assertEqual((s["data_rows"], s["imported"], s["duplicates"], s["invalid"], s["unsupported"]),
                         (6, 2, 1, 1, 2))

    def test_counts_always_add_up(self):
        rng = random.Random(7)
        pool = [A, B, C, SOL, "name.sol", "0x12", "", "plain text"]
        for _ in range(300):
            n = rng.randint(1, 12)
            sep = rng.choice(",;\t|")
            text = sep.join(("Wallet", "Label", "List name", "Alerts")) + "\n" + "".join(
                sep.join((rng.choice(pool), rng.choice(("x", "a" + sep + "b", "\u9cb8")), "L", "on")) + "\n"
                for _ in range(n))
            got = watchlist.build(text)
            s = got["summary"]
            self.assertEqual(s["data_rows"], n)
            self.assertEqual(n, s["imported"] + s["duplicates"] + s["invalid"] + s["unsupported"])

    def test_private_key_refuses_file_and_writes_nothing(self):
        for command in ("prepare", "import"):
            with self.subTest(command):
                text = HEADER + f"{A},{KEY},x,on\n"
                if command == "prepare":
                    code, printed = self.prepare(text)
                else:
                    src = self.dir / "k.csv"
                    src.write_text(text)
                    code, printed = self.cli("import-cielo", src, "--out", self.dir / "out")
                self.assertEqual(code, 1)
                self.assertNotIn("4f4f", printed)
                self.assertIn("line 2", printed)
                self.assertFalse((self.dir / "out").exists())

    def test_skipped_values_are_masked(self):
        self.prepare(HEADER + f"{A},a,b,on\n{SOL},s,x,on\n0x{'9' * 39},t,x,on\n")
        text = "".join((self.dir / "out" / n).read_text() for n in ("rejected.csv", "unsupported.csv"))
        self.assertNotIn(SOL, text)
        self.assertNotIn("9" * 12, text)

    def test_formula_cells_are_neutralised(self):
        self.prepare(HEADER + f"{A},=1+1,@x,on\n")
        self.assertEqual(self.rows("watchlist.csv")[0]["label"], "'=1+1")

    def test_utf16_and_result_feeds_check_cielo(self):
        self.assertEqual(self.prepare(HEADER + f"{A},\u9cb8\u9c7c,L,on\n", "utf-16")[0], 0)
        entries, skipped = verify.load_addresses((self.dir / "out" / "watchlist.csv").read_text(encoding="utf-8"))
        self.assertEqual((entries, skipped), ([{"address": A, "label": "\u9cb8\u9c7c", "list": "L"}], []))

    def test_exit_codes(self):
        self.assertEqual(self.prepare(HEADER + f"{SOL},s,x,on\n")[0], 1)
        self.assertEqual(self.cli("prepare-watchlist", self.dir / "none.csv", "--out-dir", self.dir / "o")[0], 2)


class ScanInputTest(Base):
    def scan(self, rows, *extra):
        src = self.dir / "activity.csv"
        with open(src, "w", newline="") as f:
            w = csv.DictWriter(f, ("address", "platform", "status", "queried_address"))
            w.writeheader()
            w.writerows(rows)
        out = self.dir / "scan.json"
        code, printed = self.cli("scan-input", src, "--out", out, *extra)
        return code, json.loads(out.read_text()) if out.exists() else None

    def row(self, address, platform, status="active", queried=None):
        return {"address": address, "platform": platform, "status": status, "queried_address": queried or address}

    def test_uses_proxy_wallet_and_only_active_addresses(self):
        code, got = self.scan([self.row(A, "polymarket", queried=C), self.row(A, "hyperliquid", "no_activity_found"),
                               self.row(B, "polymarket", "check_failed"), self.row(B, "hyperliquid"),
                               self.row(C, "polymarket")], "--limit", "20")
        self.assertEqual(code, 0)
        self.assertEqual(got, {"sources": ["Polymarket", "Hyperliquid"], "polymarket_addresses": [C],
                               "hyperliquid_addresses": [B], "limit_per_address": 20, "min_notional_usd": 0})

    def test_platform_without_active_address_is_left_out(self):
        self.assertEqual(self.scan([self.row(A, "hyperliquid")])[1]["sources"], ["Hyperliquid"])

    def test_nothing_active_is_an_error(self):
        self.assertEqual(self.scan([self.row(A, "polymarket", "no_profile")]), (1, None))

    def test_other_csv_is_refused(self):
        src = self.dir / "x.csv"
        src.write_text("address\n" + A + "\n")
        self.assertEqual(self.cli("scan-input", src, "--out", self.dir / "y")[0], 1)


if __name__ == "__main__":
    unittest.main()
