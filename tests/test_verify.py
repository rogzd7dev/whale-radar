"""check-cielo tests. All responses are mocked: no real network."""
import contextlib
import csv
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from whale_radar import verify as v
from whale_radar.transport import TransportError

MAIN, PROXY, OTHER = ("0x" + c * 40 for c in "123")
NOW = 1_798_700_000
EMPTY = (200, {"data": []})
FLAT = (200, {"assetPositions": []})


def trade(wallet=PROXY, ts=NOW - 86400 * 3, **kw):
    return {"proxy_wallet": wallet, "side": "BUY", "size": 2, "price": 0.5, "timestamp": ts, **kw}


def fill(ts=NOW - 60, **kw):
    return {"coin": "BTC", "px": "10", "sz": "1", "side": "B", "time": ts * 1000, **kw}


class Net:
    """Routes: profile / trades / userFills / clearinghouseState. A list is
    consumed one answer per call; an exception is raised."""

    def __init__(self, **routes):
        self.routes, self.calls, self.slept, self.t = routes, [], [], 0.0
        self.polite = v.PoliteTransport(self, sleep=self.sleep, clock=lambda: self.t)

    def sleep(self, s):
        self.slept.append(s)
        self.t += s

    def __call__(self, method, url, params=None, json_body=None):
        key = json_body["type"] if json_body else ("profile" if "public-profile" in url else "trades")
        self.calls.append((key, params or json_body))
        answer = self.routes[key]
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def pm(self, address=MAIN):
        return v.check_polymarket(address, self.polite, NOW)

    def hl(self, address=MAIN):
        return v.check_hyperliquid(address, self.polite, NOW)


PROFILE = (200, {"proxyWallet": PROXY})


class Polymarket(unittest.TestCase):
    def test_main_address_is_resolved_to_proxy(self):
        n = Net(profile=PROFILE, trades=(200, {"data": [trade(ts=NOW - 86400 * 9), trade()]}))
        r = n.pm()
        self.assertEqual((r["status"], r["queried_address"], r["records_returned"],
                          r["days_since_last_activity"]), ("active", PROXY, 2, 3))
        self.assertEqual(n.calls[1][1]["user"], PROXY)

    def test_empty_and_no_profile(self):
        self.assertEqual(Net(profile=PROFILE, trades=EMPTY).pm()["status"], "no_activity_found")
        self.assertEqual(Net(profile=(404, {}), trades=EMPTY).pm()["status"], "no_profile")

    def test_no_profile_but_trades_is_active(self):
        n = Net(profile=(404, {}), trades=(200, {"data": [trade(MAIN)]}))
        self.assertEqual(n.pm()["status"], "active")

    def test_problems_are_never_no_activity(self):
        ok = (200, {"data": [trade()]})
        cases = {
            "network": dict(profile=TransportError("x"), trades=ok),
            "trades network": dict(profile=PROFILE, trades=TransportError("x")),
            "404 then network": dict(profile=(404, {}), trades=TransportError("x")),
            "500": dict(profile=(500, None), trades=ok),
            "403": dict(profile=(403, "no"), trades=ok),
            "trades 403": dict(profile=PROFILE, trades=(403, "no")),
            "trades 404": dict(profile=PROFILE, trades=(404, "no")),
            "null profile": dict(profile=(200, None), trades=ok),
            "profile without proxy": dict(profile=(200, {}), trades=ok),
            "html": dict(profile=PROFILE, trades=(200, "<html>")),
            "error body": dict(profile=PROFILE, trades=(200, {"error": "x"})),
            "unreadable row": dict(profile=PROFILE, trades=(200, {"data": [{"size": 1}]})),
            "row not an object": dict(profile=PROFILE, trades=(200, {"data": ["x"]})),
            "other wallet": dict(profile=PROFILE, trades=(200, {"data": [trade(OTHER)]})),
            "future": dict(profile=PROFILE, trades=(200, {"data": [trade(ts=NOW + 99999)]})),
        }
        for name, routes in cases.items():
            with self.subTest(name):
                r = Net(**routes).pm()
                self.assertEqual(r["status"], "check_failed")
                self.assertTrue(r["detail"])
                self.assertEqual((r["records_returned"], r["last_activity_utc"]), ("", ""))


class Hyperliquid(unittest.TestCase):
    def pos(self, szi):
        return (200, {"assetPositions": [{"position": {"coin": "BTC", "szi": szi, "entryPx": "1"}}]})

    def test_statuses(self):
        r = Net(userFills=(200, [fill()]), clearinghouseState=FLAT).hl()
        self.assertEqual((r["status"], r["records_returned"], r["days_since_last_activity"]), ("active", 1, 0))
        self.assertEqual(Net(userFills=(200, []), clearinghouseState=FLAT).hl()["status"], "no_activity_found")

    def test_position_without_fills_is_active_with_no_date(self):
        r = Net(userFills=(200, []), clearinghouseState=self.pos("-2")).hl()
        self.assertEqual((r["status"], r["open_positions"], r["last_activity_utc"]), ("active", 1, ""))

    def test_problems_are_never_no_activity(self):
        none = (200, [])
        cases = {
            "network": dict(userFills=TransportError("x"), clearinghouseState=FLAT),
            "positions network": dict(userFills=none, clearinghouseState=TransportError("x")),
            "422": dict(userFills=(422, "x"), clearinghouseState=FLAT),
            "null fills": dict(userFills=(200, None), clearinghouseState=FLAT),
            "null state": dict(userFills=none, clearinghouseState=(200, None)),
            "state without list": dict(userFills=none, clearinghouseState=(200, {})),
            "unreadable fill": dict(userFills=(200, [{"coin": "BTC"}]), clearinghouseState=FLAT),
            "unreadable position": dict(userFills=none, clearinghouseState=self.pos("x")),
        }
        for name, routes in cases.items():
            with self.subTest(name):
                self.assertEqual(Net(**routes).hl()["status"], "check_failed")


class Pacing(unittest.TestCase):
    def test_retry_then_success(self):
        n = Net(profile=[TransportError("x"), (429, None), PROFILE], trades=EMPTY)
        self.assertEqual(n.pm()["status"], "no_activity_found")
        self.assertEqual([c[0] for c in n.calls], ["profile"] * 3 + ["trades"])

    def test_at_most_three_attempts_and_no_retry_on_4xx(self):
        n = Net(profile=TransportError("x"), trades=EMPTY)
        n.pm()
        self.assertEqual(len(n.calls), 3)
        n = Net(profile=(403, None), trades=EMPTY)
        n.pm()
        self.assertEqual(len(n.calls), 1)

    def test_hyperliquid_stays_under_weight_limit(self):
        n = Net(userFills=(200, [fill()] * 2000), clearinghouseState=FLAT)
        for _ in range(30):
            self.assertEqual(n.hl()["status"], "active")
        self.assertLess(30 * (20 + 100 + 2) / (n.t / 60), 1200)


class InputAndCli(unittest.TestCase):
    def run_cli(self, text=None, net=None, extra=(), encoding="utf-8"):
        net = net or Net(profile=PROFILE, trades=(200, {"data": [trade(ts=1)]}),
                         userFills=(200, []), clearinghouseState=FLAT)
        with tempfile.TemporaryDirectory() as d:
            argv = [*extra, "--out", f"{d}/sub/o.csv", "--summary", f"{d}/sub/s.json"]
            if text is not None:
                Path(d, "in.csv").write_bytes(text.encode(encoding))
                argv.insert(0, f"{d}/in.csv")
            p = v.argparse.ArgumentParser()
            v.add_arguments(p)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = v.run(p.parse_args(argv), net.polite)
            made = Path(d, "sub/o.csv")
            raw = made.read_text(encoding="utf-8") if made.exists() else ""
            summary = json.loads(Path(d, "sub/s.json").read_text()) if made.exists() else {}
        return code, out.getvalue() + raw, list(csv.DictReader(io.StringIO(raw))), summary

    def test_loader(self):
        rows, skipped = v.load_addresses(
            f'\ufeffWallet,Label,List name\n{MAIN},"a,\nb",L\n\n{MAIN.upper().replace("X", "x")},dup,\n'
            f'bad,x,y\n{PROXY},one,two,three\n')
        self.assertEqual([(r["address"], r["label"], r["list"]) for r in rows],
                         [(MAIN, "a,\nb", "L"), (PROXY, "", "")])
        self.assertEqual(skipped, [6])

    def test_secret_like_input_is_never_echoed(self):
        secrets = ["ab" * 32, "0x" + "cd" * 32, "5" * 88, "able " * 11 + "able"]
        text = "address,label\n" + "".join(f"{s},n\n" for s in secrets) + f"{MAIN},ok\n"
        code, everything, rows, summary = self.run_cli(text)
        self.assertEqual((code, len(rows), summary["skipped_lines"]), (0, 2, 4))
        for s in secrets:
            self.assertNotIn(s, everything)
        code, everything, _, _ = self.run_cli(extra=["--address", secrets[0]])
        self.assertEqual(code, 2)
        self.assertNotIn(secrets[0], everything)
        code, everything, _, _ = self.run_cli(f"{secrets[0]},x\n")
        self.assertEqual(code, 1)
        self.assertNotIn(secrets[0], everything)

    def test_formula_cells_are_escaped(self):
        _, _, rows, _ = self.run_cli(f"address,label,list\n{MAIN},=1+1,@x\n")
        self.assertEqual((rows[0]["label"], rows[0]["list"]), ("'=1+1", "'@x"))

    def test_one_failure_does_not_stop_the_rest(self):
        net = Net(profile=[TransportError("x")] * 3 + [PROFILE], trades=EMPTY,
                  userFills=(200, []), clearinghouseState=FLAT)
        code, _, rows, s = self.run_cli(f"address\n{MAIN}\n{OTHER}\n", net)
        self.assertEqual(code, 0)
        self.assertEqual([r["status"] for r in rows],
                         ["check_failed"] + ["no_activity_found"] * 3)
        self.assertEqual((s["check_failed_percent"], s["active_on_any"]), (25.0, 0))

    def test_exit_codes(self):
        down = Net(profile=TransportError("x"), trades=EMPTY, userFills=TransportError("x"))
        self.assertEqual(self.run_cli(f"address\n{MAIN}\n", down)[0], 1)
        self.assertEqual(self.run_cli("address\nbad\n")[0], 1)
        self.assertEqual(self.run_cli("")[0], 1)
        self.assertEqual(self.run_cli(f"address\n{MAIN}\n", encoding="utf-16")[0], 1)
        self.assertEqual(self.run_cli()[0], 2)
        self.assertEqual(self.run_cli(extra=["/no/such/file"])[0], 2)

    def test_old_activity_is_active_but_not_recent(self):
        _, _, _, s = self.run_cli(f"address\n{MAIN}\n", extra=["--platform", "polymarket"])
        self.assertEqual((s["polymarket"]["active"], s["polymarket"]["active_last_30_days"]), (1, 0))
        self.assertEqual((s["active_on_any"], s["active_on_any_last_30_days"]), (1, 0))

    def test_recent_boundary_and_address_counted_once(self):
        for days, expected in ((29, 1), (30, 0)):
            ts = NOW - 86400 * days
            net = Net(profile=PROFILE, trades=(200, {"data": [trade(ts=ts)]}),
                      userFills=(200, [fill(ts)]), clearinghouseState=FLAT)
            rows = [net.pm(), net.hl()]
            s = v.summarize(rows)
            self.assertEqual((s["active_on_any"], s["active_on_any_last_30_days"]), (1, expected))


if __name__ == "__main__":
    unittest.main()
