"""Boundary values, unreadable input and repeatable output."""
import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.test_cli import run
from whale_radar.builder_code import build_order_with_builder_code
from whale_radar.cielo_import import _BYTE_ARRAY_RE, SecretDetectedError, scan_text_for_secrets
from whale_radar.events import WhaleEvent, to_decimal, to_timestamp
from whale_radar.hyperliquid import HyperliquidClient
from whale_radar.polymarket import parse_trade
from whale_radar.replay import load_events_from_text

W = "0x1111111111111111111111111111111111111111"
NAN, INF = float("nan"), float("inf")


class TestNumbers(unittest.TestCase):
    def test_non_finite_amounts_are_unreadable(self):
        for value in (NAN, INF, -INF, "NaN", "sNaN", "inf", "-Infinity",
                      Decimal("NaN"), Decimal("Infinity"), True):
            with self.subTest(value=value):
                self.assertIsNone(to_decimal(value))

    def test_normal_amounts_are_unchanged(self):
        for value, expected in ((0, "0"), (1.5, "1.5"), ("$1,234.50", "1234.50"),
                                (Decimal("2.5"), "2.5"), (-3, "-3")):
            self.assertEqual(to_decimal(value), Decimal(expected))

    def test_unusable_times_are_unreadable(self):
        for value in (NAN, INF, True, "\u00b2", "soon"):
            with self.subTest(value=value):
                self.assertIsNone(to_timestamp(value))

    def test_non_finite_trade_is_not_an_event(self):
        good = {"size": 2, "price": 0.5, "timestamp": 1767225600}
        self.assertIsNotNone(parse_trade(good))
        for key in good:
            self.assertIsNone(parse_trade(dict(good, **{key: NAN})))

    def test_order_with_infinite_price_is_refused(self):
        with self.assertRaises(ValueError):
            build_order_with_builder_code(
                market_id="m", side="BUY", price="Infinity", size="1",
                maker=W, builder_code="0x" + "2" * 64)

    def test_null_text_does_not_become_the_word_none(self):
        event = WhaleEvent.from_dict(dict.fromkeys(
            ("platform", "market_id", "side", "market_title", "raw_ref")))
        self.assertEqual((event.platform, event.market_id, event.side,
                          event.market_title, event.raw_ref),
                         ("unknown", "", "unknown", "", ""))

    def test_start_time_zero_uses_the_by_time_query(self):
        sent = []

        def transport(method, url, params=None, json_body=None):
            sent.append(json_body)
            return 200, []

        HyperliquidClient(transport=transport).fetch_user_fills(W, start_time_ms=0)
        self.assertEqual(sent, [{"type": "userFillsByTime", "user": W, "startTime": 0}])


class TestKeyScan(unittest.TestCase):
    def test_wide_number_columns_are_scanned_quickly(self):
        code = ("from whale_radar.cielo_import import scan_text_for_secrets as s;"
                "s((' ' * 9).join(['1'] * 40) + ' x')")
        # A separate process, because a stuck regex cannot be interrupted.
        subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True, timeout=10)

    def test_byte_array_keys_are_still_found(self):
        for sep in (",", ", ", " , ", " ", "   ", ";", "|", "\t"):
            with self.subTest(sep=sep):
                line = "[" + sep.join(["200"] * 64) + "]"
                self.assertTrue(_BYTE_ARRAY_RE.search(line))
                self.assertFalse(_BYTE_ARRAY_RE.search(line.replace("200", "", 1)))
                with self.assertRaises(SecretDetectedError):
                    scan_text_for_secrets(line)


class TestEventFiles(unittest.TestCase):
    GOOD = {"platform": "polymarket", "notional_usd": "60000", "timestamp": 1767225600}

    def test_unreadable_event_names_its_line(self):
        good = json.dumps(self.GOOD)
        for bad in ("{oops", "[]", "{}", json.dumps(dict(self.GOOD, notional_usd="NaN")),
                    json.dumps(dict(self.GOOD, timestamp="soon"))):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "line 3"):
                    load_events_from_text(good + "\n\n" + bad)
        with self.assertRaisesRegex(ValueError, "line 3: timestamp"):
            load_events_from_text("platform,notional_usd,timestamp\np,1,1\np,1,\n", "e.csv")

    def test_unicode_line_separator_inside_a_title(self):
        text = json.dumps(dict(self.GOOD, market_title="a\u2028b"), ensure_ascii=False)
        self.assertEqual(len(load_events_from_text(text)), 1)


class TestCommands(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, name, text, encoding="utf-8"):
        path = self.dir / name
        path.write_bytes(text.encode(encoding))
        return str(path)

    def score(self, events):
        return run(["score-report", "--events", events,
                    "--out-csv", str(self.dir / "s.csv"), "--out-md", str(self.dir / "s.md")])

    def test_bad_event_file_is_an_error_without_traceback(self):
        bad = self.write("e.jsonl", "oops\n")
        wallets = self.write("a.csv", f"address\n{W}\n")
        for code, _, err in (self.score(bad),
                             run(["watch-sample", "--addresses", wallets, "--events", bad])):
            self.assertEqual(code, 1)
            self.assertIn("line 1", err)
        self.assertFalse((self.dir / "s.csv").exists())

    def test_byte_order_mark_does_not_hide_the_first_column(self):
        for name, text in (
                ("e.csv", "platform,market_id,notional_usd,timestamp\npolymarket,m,1,1\n"),
                ("e.jsonl", json.dumps(TestEventFiles.GOOD))):
            code, _, err = self.score(self.write(name, text, "utf-8-sig"))
            self.assertEqual(code, 0, err)
            row = next(csv.DictReader(open_text(self.dir / "s.csv")))
            self.assertEqual(row["platform"], "polymarket")

    def test_titles_cannot_become_formulas_or_break_the_table(self):
        event = dict(TestEventFiles.GOOD, market_title="=1+1|x\ny", side="@s", market_id="+m")
        self.assertEqual(self.score(self.write("e.jsonl", json.dumps(event)))[0], 0)
        row = next(csv.DictReader(open_text(self.dir / "s.csv")))
        self.assertEqual((row["market_title"], row["side"], row["market_id"]),
                         ("'=1+1|x\ny", "'@s", "'+m"))
        last = (self.dir / "s.md").read_text(encoding="utf-8").splitlines()[-1]
        self.assertEqual(last.replace("\\|", "").count("|"), 11)
        wallets = self.write("a.csv", f"address,label,platform\n{W},=2,=3\n")
        out = self.dir / "w.csv"
        run(["watch-sample", "--addresses", wallets, "--out", str(out)])
        row = next(csv.DictReader(open_text(out)))
        self.assertEqual((row["label"], row["platform"]), ("'=2", "'=3"))

    def test_html_refuses_unreadable_amounts(self):
        head = "timestamp,platform,wallet,notional_usd,score,hits,tier\n"
        for row in ("1,p,w,abc,0,h,ignore\n", "1,p,w,NaN,0,h,ignore\n", "1,p,w,1,0\n"):
            with self.subTest(row=row):
                out = self.dir / "h.html"
                code, _, err = run(["export-html", "--input", self.write("s.csv", head + row),
                                    "--out", str(out)])
                self.assertEqual(code, 1)
                self.assertIn("row 1", err)
                self.assertFalse(out.exists())

    def test_import_cielo_reads_utf16_and_reports_shifted_rows(self):
        text = (f"Wallet,Label,List name,Alerts\n{W},Fund A, big one,L,on\n"
                f"0x{'2' * 40},Fund B,L,on,\n")
        out = self.dir / "o.json"
        code, _, err = run(["import-cielo", self.write("c.csv", text, "utf-16"),
                            "--out", str(out)])
        self.assertEqual(code, 0, err)
        result = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual([w["label"] for w in result["wallets"]], ["Fund B"])
        self.assertEqual([(e["line"], e["field"]) for e in result["errors"]], [(2, "row")])

    def test_column_choice_is_the_same_in_every_process(self):
        path = self.write("a.csv", "note,chain,name,wallet,label,platform,address\n"
                                   f"n,c,nm,0x{'3' * 40},lb,pf,{W}\n")
        code = f"import cli; print(cli.load_address_set({path!r}))"
        for seed in range(6):
            out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, text=True, check=True,
                                 capture_output=True,
                                 env=dict(os.environ, PYTHONHASHSEED=str(seed))).stdout
            self.assertEqual(eval(out), [{"address": W, "platform": "pf", "label": "lb"}])


def open_text(path):
    return path.read_text(encoding="utf-8").splitlines(keepends=True)


if __name__ == "__main__":
    unittest.main()
