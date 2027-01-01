"""Tests for the four CLI subcommands: happy paths, missing-argument errors, empty files, Cielo header variants, HTML output."""
import csv
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cli

W1 = "0x1111111111111111111111111111111111111111"
W2 = "0x2222222222222222222222222222222222222222"
SAMPLE_CIELO = ROOT / "samples" / "sample_cielo.csv"
SAMPLE_EVENTS = ROOT / "samples" / "sample_events.jsonl"
TOP91 = ROOT / "samples" / "top91_smart_money.csv"


def run(argv):
    """Run the CLI and return (exit_code, stdout, stderr); argparse errors are captured as SystemExit."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = cli.main(argv)
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
    return code, out.getvalue(), err.getvalue()


class TestImportCielo(unittest.TestCase):
    def test_sample_ok(self):
        code, out, _ = run(["import-cielo", str(SAMPLE_CIELO)])
        self.assertEqual(code, 0)
        self.assertIn("wallets_imported=2", out)
        self.assertIn("events_converted=2", out)
        self.assertIn("wallet <- Wallet Address", out)
        self.assertIn("amount_usd <- Amount", out)

    def test_out_json_written(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "imp.json"
            code, out, _ = run(["import-cielo", str(SAMPLE_CIELO), "--out", str(target)])
            self.assertEqual(code, 0)
            self.assertTrue(target.exists())
            import json
            payload = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(len(payload["wallets"]), 2)
            self.assertEqual(payload["mapping"]["wallet"], "Wallet Address")

    def test_missing_file_exit_nonzero(self):
        code, _, err = run(["import-cielo", "/nonexistent/nope.csv"])
        self.assertEqual(code, 2)
        self.assertIn("does not exist", err)

    def test_missing_arg_exit_nonzero(self):
        code, _, _ = run(["import-cielo"])
        self.assertEqual(code, 2)

    def test_header_variant_underscore_case(self):
        text = ("WALLET_ADDRESS,LABEL,NETWORK,AMOUNT_USD,TIMESTAMP,TX_HASH\n"
                f"{W1},Whale,Polygon,1000,1766736000,0x1\n")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "v.csv"
            p.write_text(text, encoding="utf-8")
            code, out, _ = run(["import-cielo", str(p)])
            self.assertEqual(code, 0)
            self.assertIn("wallets_imported=1", out)

    def test_header_variant_spaces(self):
        text = ("Wallet Address, Label , Network, Amount, Time, Hash\n"
                f"{W1},Whale,Polygon,1000,1766736000,0x1\n")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "v.csv"
            p.write_text(text, encoding="utf-8")
            code, out, _ = run(["import-cielo", str(p)])
            self.assertEqual(code, 0)
            self.assertIn("wallets_imported=1", out)

    def test_header_chinese(self):
        text = f"address,label,chain,amount,time,tx_hash\n{W1},Whale,Polygon,1000,1766736000,0x1\n"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "v.csv"
            p.write_text(text, encoding="utf-8")
            code, out, _ = run(["import-cielo", str(p)])
            self.assertEqual(code, 0)
            self.assertIn("wallets_imported=1", out)

    def test_empty_file_exit_nonzero(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "empty.csv"
            p.write_text("", encoding="utf-8")
            code, _, _ = run(["import-cielo", str(p)])
            self.assertNotEqual(code, 0)

    def test_missing_required_column_exit_nonzero(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.csv"
            p.write_text("foo,bar\n1,2\n", encoding="utf-8")
            code, _, err = run(["import-cielo", str(p)])
            self.assertEqual(code, 1)
            self.assertIn("missing required columns", err)


class TestWatchSample(unittest.TestCase):
    def test_top91_offline(self):
        code, out, _ = run(["watch-sample", "--addresses", str(TOP91)])
        self.assertEqual(code, 0)
        self.assertIn("addresses=91", out)
        self.assertIn("events_total=3", out)
        # The mock sample events use placeholder wallets that do not intersect the real top91 addresses, so this is honestly 0
        self.assertIn("addresses_with_activity=0", out)

    def test_activity_counts_for_matching_wallets(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "addrs.csv"
            p.write_text(f"wallet,label\n{W1},A\n{W2},B\n", encoding="utf-8")
            out_csv = Path(d) / "watch.csv"
            code, out, _ = run(["watch-sample", "--addresses", str(p),
                                "--events", str(SAMPLE_EVENTS), "--out", str(out_csv)])
            self.assertEqual(code, 0)
            self.assertIn("addresses_with_activity=2", out)
            with open(out_csv, encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(rows[0]["events"], "1")
            self.assertEqual(rows[0]["total_notional_usd"], "250000")
            self.assertEqual(rows[1]["total_notional_usd"], "45000")

    def test_missing_addresses_arg(self):
        code, _, _ = run(["watch-sample"])
        self.assertEqual(code, 2)

    def test_missing_addresses_file(self):
        code, _, _ = run(["watch-sample", "--addresses", "/nonexistent/x.csv"])
        self.assertEqual(code, 2)

    def test_empty_addresses_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "empty.csv"
            p.write_text("", encoding="utf-8")
            code, _, _ = run(["watch-sample", "--addresses", str(p)])
            self.assertNotEqual(code, 0)

    def test_top91_loader_count(self):
        addrs = cli.load_address_set(TOP91)
        self.assertEqual(len(addrs), 91)
        self.assertTrue(all(a["address"].startswith("0x") for a in addrs))


class TestScoreReport(unittest.TestCase):
    def test_report_outputs(self):
        with tempfile.TemporaryDirectory() as d:
            oc, om = Path(d) / "s.csv", Path(d) / "s.md"
            code, out, _ = run(["score-report", "--out-csv", str(oc), "--out-md", str(om)])
            self.assertEqual(code, 0)
            self.assertIn("events_scored=3", out)
            with open(oc, encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 3)
            tiers = {r["wallet"]: r["tier"] for r in rows}
            self.assertEqual(tiers[W1], "whale")          # 250,000
            self.assertEqual(tiers[W2], "watch")          # 45,000 -> watch? 45k>=10k
            md = om.read_text(encoding="utf-8")
            self.assertIn("Scoring Report", md)
            self.assertIn("notional_bracket", md)  # Rule hits are traced

    def test_report_with_top91_marks_in_sample_no(self):
        with tempfile.TemporaryDirectory() as d:
            oc, om = Path(d) / "s.csv", Path(d) / "s.md"
            code, _, _ = run(["score-report", "--addresses", str(TOP91),
                              "--out-csv", str(oc), "--out-md", str(om)])
            self.assertEqual(code, 0)
            with open(oc, encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            self.assertTrue(all(r["in_sample"] == "no" for r in rows))

    def test_report_sample_member_gets_smart_money_label(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "addrs.csv"
            p.write_text(f"wallet\n{W1}\n", encoding="utf-8")
            oc, om = Path(d) / "s.csv", Path(d) / "s.md"
            code, _, _ = run(["score-report", "--addresses", str(p),
                              "--out-csv", str(oc), "--out-md", str(om)])
            self.assertEqual(code, 0)
            with open(oc, encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            row1 = [r for r in rows if r["wallet"] == W1][0]
            self.assertEqual(row1["in_sample"], "yes")
            self.assertIn("label=smart_money", row1["hits"])
            self.assertEqual(int(row1["score"]), 35 + 20)  # whale tier 35 + smart_money 20

    def test_missing_out_args(self):
        code, _, _ = run(["score-report"])
        self.assertEqual(code, 2)

    def test_missing_events_file(self):
        with tempfile.TemporaryDirectory() as d:
            code, _, _ = run(["score-report", "--events", "/nonexistent/e.jsonl",
                              "--out-csv", str(Path(d) / "s.csv"),
                              "--out-md", str(Path(d) / "s.md")])
            self.assertEqual(code, 2)


class TestExportHtml(unittest.TestCase):
    def _make_score_csv(self, d) -> Path:
        oc, om = Path(d) / "s.csv", Path(d) / "s.md"
        code, _, _ = run(["score-report", "--out-csv", str(oc), "--out-md", str(om)])
        assert code == 0
        return oc

    def test_html_output_and_key_fields(self):
        with tempfile.TemporaryDirectory() as d:
            oc = self._make_score_csv(d)
            oh = Path(d) / "board.html"
            code, out, _ = run(["export-html", "--input", str(oc), "--out", str(oh)])
            self.assertEqual(code, 0)
            self.assertIn("rows=3", out)
            doc = oh.read_text(encoding="utf-8")
            self.assertIn("whale-radar Score Dashboard", doc)
            self.assertIn(W1, doc)
            self.assertIn("mega", doc)        # The tier of the 1,500,000 row
            self.assertIn("250000", doc)
            self.assertIn("notional_bracket", doc)

    def test_html_self_contained_no_external(self):
        with tempfile.TemporaryDirectory() as d:
            oc = self._make_score_csv(d)
            oh = Path(d) / "board.html"
            code, _, _ = run(["export-html", "--input", str(oc), "--out", str(oh)])
            self.assertEqual(code, 0)
            doc = oh.read_text(encoding="utf-8")
            self.assertNotIn("http://", doc)
            self.assertNotIn("https://", doc)
            self.assertNotIn("<script src", doc)
            self.assertNotIn("<link", doc)

    def test_missing_input_file(self):
        with tempfile.TemporaryDirectory() as d:
            code, _, _ = run(["export-html", "--input", "/nonexistent/s.csv",
                              "--out", str(Path(d) / "b.html")])
            self.assertEqual(code, 2)

    def test_missing_args(self):
        code, _, _ = run(["export-html"])
        self.assertEqual(code, 2)

    def test_bad_csv_missing_fields(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.csv"
            p.write_text("a,b\n1,2\n", encoding="utf-8")
            code, _, _ = run(["export-html", "--input", str(p),
                              "--out", str(Path(d) / "b.html")])
            self.assertEqual(code, 1)


class TestHelp(unittest.TestCase):
    def test_main_help(self):
        code, out, _ = run(["--help"])
        self.assertEqual(code, 0)
        for name in ("import-cielo", "watch-sample", "score-report", "export-html"):
            self.assertIn(name, out)

    def test_each_subcommand_help(self):
        for name in ("import-cielo", "watch-sample", "score-report", "export-html"):
            code, out, _ = run([name, "--help"])
            self.assertEqual(code, 0, name)
            self.assertIn("usage", out.lower())

    def test_no_subcommand_exit_nonzero(self):
        code, _, _ = run([])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
