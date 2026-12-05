"""Offline tests: no network, no key needed."""
import os, sys, time, unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import cgsnap as C


def iso(t): return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


NOW = time.time()


def sample(**kw):
    created = NOW - 3 * 86400
    rows = [[created + i * 3600, 0.001 * (1 + i / 10), 0, 0, 0.001 * (1 + i / 10), 100] for i in range(72)]
    d = {
        "top": {"address": "P1", "reserve": 123456.0, "created": created, "price": 0.006, "dex": "raydium"},
        "info": {"mint_authority": "no", "freeze_authority": "no", "is_honeypot": False,
                 "developer_address": "DEV", "developer_holding_percentage": "0.0",
                 "holders": {"count": 1234, "distribution_percentage": {"top_10": "33"}}},
        "holders": [{"label": "LP", "percentage": "12"}] + [{"label": None, "percentage": "4"} for _ in range(12)],
        "trades": [{"kind": "sell" if i % 3 else "buy", "volume_in_usd": "100", "block_timestamp": iso(NOW - 60 * i), "is_anomalous": False} for i in range(20)],
        "ohlcv_first": {"rows": rows, "bucket": 3600, "created": created},
        "ohlcv_top": {"rows": rows, "bucket": 3600, "created": created},
    }
    d.update(kw); return d


class Lines(unittest.TestCase):
    def test_liquidity(self):
        self.assertEqual(C.line_liquidity(sample()), "💧 $123K in the top pool · pool is 3 days old")

    def test_launchpad_curve(self):
        d = sample(); d["info"]["launchpad_details"] = {"completed": False, "graduation_percentage": 35.2}
        self.assertTrue(C.line_liquidity(d).startswith("💧 Still on the launchpad curve (35% of the way"))

    def test_security_clean_and_bad(self):
        self.assertEqual(C.line_security(sample()), "🔐 No one can mint more · no one can freeze wallets")
        d = sample(); d["info"].update(mint_authority="yes", is_honeypot=True)
        self.assertTrue(C.line_security(d).startswith("⚠️ Flagged as a possible honeypot · creator can still mint more"))
        d = sample(); d["info"] = {}
        self.assertIsNone(C.line_security(d))

    def test_sells(self):
        s = C.line_sells(sample(), now=NOW)
        self.assertTrue(s.startswith("📉 Last hour: more selling than buying (65% of $2.0K was sells)"), s)
        self.assertIsNone(C.line_sells(sample(trades=[])))

    def test_sells_ignores_anomalous(self):
        d = sample(); [t.update(is_anomalous=True) for t in d["trades"]]
        self.assertIsNone(C.line_sells(d, now=NOW))

    def test_dev(self):
        self.assertEqual(C.line_dev(sample()), "👤 Dev wallet holds 0% now")
        self.assertEqual(C.line_dev(sample(dev_sold=True)), "👤 Dev sold out, holds 0% now")
        d = sample(); d["info"]["developer_holding_percentage"] = "8.24"
        self.assertEqual(C.line_dev(d), "⚠️ Dev still holds 8.2%")
        d = sample(dev_sold=True); d["info"]["developer_holding_percentage"] = "0.37"
        self.assertEqual(C.line_dev(d), "👤 Dev still holds 0.37% (has sold some)")
        d = sample(); d["info"]["developer_address"] = None
        self.assertIsNone(C.line_dev(d))
        d = sample(); d["info"]["developer_holding_percentage"] = None
        self.assertIsNone(C.line_dev(d))

    def test_dev_live_beats_coingecko(self):
        # CoinGecko said 0% but chain says 7.6%: trust the chain
        self.assertEqual(C.line_dev(sample(dev_live_pct=7.6)), "⚠️ Dev still holds 7.6%")

    def test_dev_fresh_token_without_live_check_is_hidden(self):
        d = sample(); d["top"]["created"] = NOW - 1800
        self.assertIsNone(C.line_dev(d))
        d["dev_live_pct"] = 0.0
        self.assertEqual(C.line_dev(d), "👤 Dev wallet holds 0% now")

    def test_run_up(self):
        self.assertEqual(C.line_run(sample()), "🚀 Up 6x from its first price")

    def test_run_down_from_high(self):
        d = sample(); d["top"]["price"] = 0.004
        self.assertEqual(C.line_run(d), "🚀 Up 4x from its first price · down 51% from its high")  # high close 0.0081

    def test_run_omitted_when_coverage_starts_late(self):
        d = sample(); d["ohlcv_first"] = dict(d["ohlcv_first"], rows=d["ohlcv_first"]["rows"][10:])
        self.assertIsNone(C.line_run(d))

    def test_run_omitted_on_bad_price(self):
        d = sample(); d["top"]["price"] = None; d["ohlcv_top"] = None
        self.assertIsNone(C.line_run(sample(ohlcv_first=None)))

    def test_holders_excludes_lp(self):
        self.assertEqual(C.line_holders(sample()), "👥 Top 10 wallets hold 40% (pools left out) · 1,234 holders")

    def test_holders_unlabelled(self):
        d = sample(holders=[{"label": None, "percentage": "6"} for _ in range(10)])
        self.assertEqual(C.line_holders(d), "⚠️ Top 10 wallets hold 60% (no pool label found, may include a pool) · 1,234 holders")

    def test_holders_fallback_to_info(self):
        self.assertEqual(C.line_holders(sample(holders=None)), "👥 Top 10 wallets hold 33% (pools included) · 1,234 holders")

    def test_empty_data_renders_nothing(self):
        self.assertEqual(C.render_html({}), "")
        self.assertEqual(C.render_html(None), "")

    def test_render_has_attribution_and_escapes(self):
        h = C.render_html(sample())
        self.assertIn("📊 <b>Market snapshot</b>", h)
        self.assertIn('Powered by <a href="https://www.coingecko.com/en/api?utm_source=netrosignal&amp;utm_medium=referral">CoinGecko API</a>', h)
        self.assertNotIn("\u2014", h)

    def test_one_bad_line_does_not_kill_block(self):
        with mock.patch.object(C, "LINES", (lambda d: 1 / 0, C.line_dev)):
            self.assertIn("Dev wallet", C.render_text(sample()))


class Gates(unittest.TestCase):
    def test_off_by_default(self):
        with mock.patch.dict(os.environ, {"COINGECKO_API_KEY": "x"}, clear=False):
            os.environ.pop("CG_SNAPSHOT_ENABLED", None)
            self.assertFalse(C.enabled())
            self.assertIsNone(C.prefetch("JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"))

    def test_needs_key(self):
        with mock.patch.dict(os.environ, {"CG_SNAPSHOT_ENABLED": "1", "COINGECKO_API_KEY": ""}):
            self.assertFalse(C.enabled())

    def test_solana_only(self):
        self.assertTrue(C.is_solana_mint("JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"))
        self.assertTrue(C.is_solana_mint("JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN", "solana"))
        self.assertFalse(C.is_solana_mint("JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN", "base"))
        self.assertFalse(C.is_solana_mint("0x" + "a" * 40))
        with mock.patch.dict(os.environ, {"CG_SNAPSHOT_ENABLED": "1", "COINGECKO_API_KEY": "x"}):
            self.assertIsNone(C.prefetch("0x" + "a" * 40, "base"))


class AttachAndTimeout(unittest.TestCase):
    class Html(str): pass

    def test_attach_none_handle_is_noop(self):
        t = self.Html("card"); self.assertIs(C.attach(t, None), t)

    def test_attach_keeps_type(self):
        h = C.Handle("M", data=sample())
        out = C.attach(self.Html("card"), h)
        self.assertIsInstance(out, self.Html); self.assertTrue(out.startswith("card\n\n📊"))

    def test_attach_respects_length(self):
        h = C.Handle("M", data=sample())
        t = self.Html("x" * 3900)
        self.assertEqual(C.attach(t, h), t)

    def test_timeout_hides_block_fast(self):
        from concurrent.futures import ThreadPoolExecutor
        ex = ThreadPoolExecutor(1); fut = ex.submit(time.sleep, 2)
        h = C.Handle("M", fut=fut); h.t0 = time.time()
        t0 = time.time(); out = C.attach("card", h, timeout=0.3)
        self.assertEqual(out, "card"); self.assertLess(time.time() - t0, 0.6)

    def test_budget_counts_from_prefetch(self):
        from concurrent.futures import ThreadPoolExecutor
        ex = ThreadPoolExecutor(1); fut = ex.submit(time.sleep, 2)
        h = C.Handle("M", fut=fut); h.t0 = time.time() - 5  # verdict already took 5s: no extra wait at all
        t0 = time.time(); C.attach("card", h, timeout=2.5)
        self.assertLess(time.time() - t0, 0.1)

    def test_fetch_never_raises_without_key(self):
        with mock.patch.dict(os.environ, {"COINGECKO_API_KEY": ""}):
            d = C.fetch("JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN")
            self.assertEqual(C.render_html(d), "")


class Limiter(unittest.TestCase):
    def test_rpm_cap_skips_instead_of_waiting(self):
        with mock.patch.dict(os.environ, {"CG_SNAPSHOT_RPM": "2"}):
            C._CALLS.clear(); C._BREAK["until"] = 0
            self.assertTrue(C._take_slot()); self.assertTrue(C._take_slot()); self.assertFalse(C._take_slot())
            C._CALLS.clear()

    def test_breaker_opens_after_three_fails(self):
        C._BREAK.update(fails=0, until=0)
        for _ in range(3): C._note(False)
        self.assertFalse(C._take_slot())
        C._BREAK.update(fails=0, until=0)


if __name__ == "__main__":
    unittest.main()
