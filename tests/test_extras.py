"""Offline tests for the buttons, 'Why it moved' and dev sell alerts. No network."""
import os, sys, tempfile, time, unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import cgsnap as S, cgmove as M, devwatch as D

NOW = time.time()
MINT = "5xpFkGq6bQ7YdBu55UNcqv75XUH3KMA5FqqtMgSupump"
DEV = "DevWa11et1111111111111111111111111111111111"
ENV = {"COINGECKO_API_KEY": "x", "CG_SNAPSHOT_RPC_URL": "http://rpc.invalid", "CG_SNAPSHOT_ENABLED": "1",
       "CG_WHY_ENABLED": "1", "DEVWATCH_ENABLED": "1"}


def iso(t): return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def snap(dev_pct=8.0, age_days=10, **kw):
    created = NOW - age_days * 86400
    d = {"mint": MINT,
         "top": {"address": "POOL", "reserve": 200000.0, "created": created, "price": 1.0, "dex": "raydium",
                 "chg": {"m5": "1", "h1": "12", "h6": "30", "h24": "60"},
                 "vol": {"h1": "50000", "h24": "240000"},
                 "tx": {"h1": {"buys": 300, "sells": 100, "buyers": 200, "sellers": 60}}},
         "pools": [], "info": {"symbol": "BLEP", "developer_address": DEV, "developer_holding_percentage": "8"},
         "trades": [{"kind": "buy", "volume_in_usd": "20000", "block_timestamp": iso(NOW - 600)}],
         "dev_live": {"raw": 80, "supply": 1000, "decimals": 6, "pct": dev_pct, "accounts": ["ACC1"]},
         "dev_live_pct": dev_pct, "daily_vol": [100000] * 8, "ctx": {}}
    d.update(kw); return d


def quiet(**kw):
    d = snap(**kw)
    d["top"].update(chg={"m5": "0", "h1": "0.2", "h6": "1", "h24": "2"}, vol={"h1": "4000", "h24": "100000"},
                    tx={"h1": {"buys": 50, "sells": 50, "buyers": 30, "sellers": 30}})
    d["trades"] = []; return d


class Buttons(unittest.TestCase):
    def setUp(self): self.e = mock.patch.dict(os.environ, ENV); self.e.start()
    def tearDown(self): self.e.stop()

    def h(self, data, shown=True):
        h = S.Handle(MINT, data=data); h.shown = shown; return h

    def test_both_buttons_one_row(self):
        row = S.buttons(self.h(snap()), {"chain": "solana"})
        self.assertEqual(row, [("📈 Why it moved", "mv:" + MINT), ("🔔 Dev sell alert", "dw:a:" + MINT)])
        self.assertTrue(all(len(d.encode()) <= 64 for _, d in row))

    def test_no_watch_button_when_dev_small_or_unknown(self):
        self.assertEqual([d[:3] for _, d in S.buttons(self.h(snap(dev_pct=0.2)))], ["mv:"])
        d = snap(); d["dev_live"] = None
        self.assertEqual(len(S.buttons(self.h(d))), 1)

    def test_no_buttons_when_snapshot_hidden_or_evm(self):
        self.assertEqual(S.buttons(self.h(snap(), shown=False)), [])
        self.assertEqual(S.buttons(self.h(snap()), {"chain": "base"}), [])
        self.assertEqual(S.buttons(None), [])

    def test_flags_separately(self):
        with mock.patch.dict(os.environ, {"CG_WHY_ENABLED": "0"}):
            self.assertEqual([d[:3] for _, d in S.buttons(self.h(snap()))], ["dw:"])
        with mock.patch.dict(os.environ, {"DEVWATCH_ENABLED": "0"}):
            self.assertEqual([d[:3] for _, d in S.buttons(self.h(snap()))], ["mv:"])

    def test_attach_marks_shown(self):
        h = S.Handle(MINT, data=snap()); S.attach("card", h); self.assertTrue(h.shown)

    def test_merge_keeps_existing_buttons(self):
        row = [("A", "mv:x")]
        self.assertEqual(S.with_buttons(None, row), row)
        self.assertEqual(S.with_buttons([("H", "m:home")], row), [("A", "mv:x"), ("H", "m:home")])
        rows = [[("Buy", "ob:b")], [("Skip", "ob:s")]]
        self.assertEqual(S.with_buttons(rows, row, after_first=True), [[("Buy", "ob:b")], row, [("Skip", "ob:s")]])
        self.assertEqual(S.with_buttons(rows, []), rows)


class Why(unittest.TestCase):
    def setUp(self):
        self.e = mock.patch.dict(os.environ, ENV); self.e.start(); M._CACHE.clear(); M._LAST_TAP.clear()
    def tearDown(self): self.e.stop()

    def test_busy_token_lists_reasons(self):
        h = M.render(snap(ctx={"trending": [MINT], "sol_24h": 1.0}), now=NOW)
        self.assertIn("Why did $BLEP move?", h)
        self.assertIn("Price: +1% 5m · +12% 1h · +30% 6h · +60% 24h", h)
        self.assertIn("5.0x its usual hourly pace", h)
        self.assertIn("300 buys vs 100 sells", h)
        self.assertIn("$20K buy (10 min ago)", h)
        self.assertIn("#1 on Solana trending pools", h)
        self.assertIn("What stands out:", h)
        self.assertIn("Powered by", h); self.assertNotIn("\u2014", h)

    def test_quiet_token_says_no_clear_reason(self):
        h = M.render(quiet(), now=NOW)
        self.assertIn("No clear reason in the data. Nothing unusual right now.", h)

    def test_big_move_without_signal(self):
        d = quiet(); d["top"]["chg"]["h24"] = "-45"
        self.assertIn("No clear reason in the data for this move.", M.render(d, now=NOW))

    def test_young_token_no_fake_baselines(self):
        d = snap(age_days=0.02); h = M.render(d, now=NOW)
        self.assertNotIn("usual hourly pace", h); self.assertNotIn("24h", h.split("Volume")[0])
        self.assertIn("since the pool opened", h)

    def test_young_token_uses_6h_pace(self):
        d = snap(age_days=1); d["top"]["vol"] = {"h1": "30000", "h6": "60000", "h24": "80000"}
        h = M.render(d, now=NOW)
        self.assertIn("last hour 3.0x its pace over the last 6h", h); self.assertIn("volume picking up fast", h)

    def test_tiny_copycat_pool_ignored(self):
        d = quiet(); d["pools"] = [d["top"], {"address": "X", "reserve": 2000, "created": NOW - 3600, "dex": "letsbonk-fun"}]
        self.assertNotIn("New pool", M.render(d, now=NOW))

    def test_timeout_gives_retry(self):
        with mock.patch.object(M, "gather", return_value=None):
            h, cb = M.on_tap(1, "mv:" + MINT)
        self.assertIn("Couldn't load why it moved", h); self.assertEqual(cb, [("🔄 Retry why it moved", "mv:" + MINT)])

    def test_no_data_vs_down(self):
        with mock.patch.object(M, "gather", return_value={"pools": []}):
            S.LAST["ok"] = True; self.assertEqual(M.note(MINT), (M.NO_DATA_HTML, True))
            M._CACHE.clear(); S.LAST["ok"] = False; self.assertEqual(M.note(MINT), (M.FAIL_HTML, False))
        S.LAST["ok"] = True

    def test_cache_and_tap_spam(self):
        with mock.patch.object(M, "gather", return_value=snap()) as g:
            M.on_tap(1, "mv:" + MINT); self.assertEqual(M.on_tap(1, "mv:" + MINT), (None, None))
            M._LAST_TAP.clear(); M.on_tap(1, "mv:" + MINT)
            self.assertEqual(g.call_count, 1)

    def test_evm_and_off(self):
        self.assertEqual(M.note("0x" + "a" * 40)[0], M.EVM_HTML)
        with mock.patch.dict(os.environ, {"CG_WHY_ENABLED": "0"}):
            self.assertEqual(M.note(MINT)[0], M.OFF_HTML)


class DevWatch(unittest.TestCase):
    def setUp(self):
        self.e = mock.patch.dict(os.environ, ENV); self.e.start()
        self.tmp = tempfile.mkdtemp(); D.PATH = os.path.join(self.tmp, "data", "devwatch.json")
        D.STATE.update(fails=0, pause_until=0)
        self.p1 = mock.patch.object(S, "data_for", return_value=snap())
        self.p2 = mock.patch.object(S, "dev_balance", return_value={"raw": 80, "supply": 1000, "decimals": 6, "pct": 8.0, "accounts": ["ACC1"]})
        self.p1.start(); self.p2.start()
    def tearDown(self): self.e.stop(); self.p1.stop(); self.p2.stop()

    def acct(self, amt, owner=DEV):
        return {"data": {"parsed": {"info": {"mint": MINT, "owner": owner, "tokenAmount": {"amount": str(amt)}}}}}

    def test_add_confirm_and_duplicate(self):
        t, cb = D.add(7, MINT)
        self.assertIn("Dev watch on $BLEP is on", t); self.assertIn("hold 8.0% of supply", t)
        self.assertEqual(cb, [("✋ Stop dev watch", "dw:s:" + MINT), ("📋 My dev watches", "dw:l")])
        t2, _ = D.add(7, MINT); self.assertIn("already on", t2)
        self.assertEqual(len(D.mine(7)), 1)

    def test_limit(self):
        for c in "abcde": D.add(7, MINT[:-5] + "pum" + c + c)
        t, cb = D.add(7, MINT); self.assertIn("You have 5 dev watches, the max", t); self.assertEqual(cb, [("📋 My dev watches", "dw:l")])

    def test_dev_already_out_or_small(self):
        with mock.patch.object(S, "dev_balance", return_value={"raw": 0, "supply": 1000, "decimals": 6, "pct": 0.0, "accounts": []}):
            self.assertIn("holds 0% now", D.add(7, MINT)[0])
        with mock.patch.object(S, "dev_balance", return_value={"raw": 3, "supply": 1000, "decimals": 6, "pct": 0.3, "accounts": ["A"]}):
            self.assertIn("too little for a dev watch", D.add(7, MINT)[0])
        self.assertEqual(D.mine(7), [])

    def test_unreadable_dev_or_cg_down(self):
        with mock.patch.object(S, "dev_balance", return_value=None):
            t, cb = D.add(7, MINT); self.assertIn("can't read the dev wallet", t); self.assertEqual(cb[0], ("🔄 Retry dev watch", "dw:a:" + MINT))
        with mock.patch.object(S, "data_for", return_value=None):
            self.assertIn("Couldn't start the dev watch", D.add(7, MINT)[0])
        d = snap(); d["info"]["developer_address"] = None
        with mock.patch.object(S, "data_for", return_value=d):
            self.assertIn("don't know the dev wallet", D.add(7, MINT)[0])

    def test_evm_and_paused(self):
        self.assertIn("Solana tokens", D.add(7, "0x" + "a" * 40)[0])
        with mock.patch.dict(os.environ, {"DEVWATCH_ENABLED": "0"}): self.assertIn("paused", D.add(7, MINT)[0])

    def test_stop_and_list(self):
        D.add(7, MINT)
        t, rows = D.list_view(7); self.assertIn("My dev watches</b> (1 of 5)", t); self.assertIn("$BLEP: dev holds 8.0% · 7 days left", t)
        self.assertEqual(rows, [[("✋ Stop $BLEP", "dw:x:" + MINT)]])
        t, cb, mode = D.on_tap(7, "dw:x:" + MINT); self.assertEqual(mode, "edit"); self.assertIn("no dev watches", t)
        self.assertIn("No dev watch on that token", D.stop(7, MINT)[0])

    def run_tick(self, amt, sold=True, now=None):
        sent = []
        D.tick(lambda c, t, cb: sent.append((c, t, cb)), now=now or NOW + 100, read=lambda keys: {k: (self.acct(amt) if amt is not None else None) for k in keys},
               sold_check=lambda dev, mint: sold, rescan=lambda dev, mint: None)
        return sent

    def test_small_drop_is_quiet(self):
        D.add(7, MINT); self.assertEqual(self.run_tick(70), [])          # 12.5% of the bag
        self.assertEqual(D.mine(7)[0]["last_raw"], 70)

    def test_partial_sell_alert_keeps_watching(self):
        D.add(7, MINT); s = self.run_tick(20)
        self.assertEqual(len(s), 1); t = s[0][1]
        self.assertIn("Dev sold $BLEP", t); self.assertIn("sold 6.0% of supply, about 75% of their bag", t); self.assertIn("hold 2.0% now", t)
        self.assertEqual(s[0][2], [("🔎 Check it again", "dw:c:" + MINT), ("✋ Stop dev watch", "dw:q:" + MINT)])
        self.assertEqual(D.mine(7)[0]["base_raw"], 20)
        self.assertEqual(self.run_tick(20), [])                          # no repeat alert

    def test_full_exit_alert_auto_stops(self):
        D.add(7, MINT); s = self.run_tick(None)                          # account closed
        self.assertIn("Dev sold out of $BLEP", s[0][1]); self.assertIn("stopped the dev watch", s[0][1])
        self.assertEqual(D.mine(7), [])

    def test_moved_not_sold_wording(self):
        D.add(7, MINT); s = self.run_tick(10, sold=False)
        self.assertIn("Dev moved $BLEP out", s[0][1]); self.assertIn("may sit in another wallet", s[0][1])

    def test_failed_read_never_alerts_and_breaker(self):
        D.add(7, MINT)
        for _ in range(3):
            D.tick(lambda *a: self.fail("sent"), now=NOW + 100, read=lambda keys: None, sold_check=lambda *a: True, rescan=lambda *a: None)
        self.assertGreater(D.STATE["pause_until"], NOW)

    def test_dev_buys_more_then_sells(self):
        D.add(7, MINT); self.run_tick(160)
        s = self.run_tick(100); self.assertIn("about 38% of their bag", s[0][1])

    def test_expiry_after_7_quiet_days(self):
        D.add(7, MINT, now=NOW - 8 * 86400)
        s = self.run_tick(80, now=NOW)
        self.assertIn("Stopped the dev watch on $BLEP after 7 quiet days", s[0][1]); self.assertEqual(s[0][2], [("🔔 Restart dev watch", "dw:a:" + MINT)]); self.assertEqual(D.mine(7), [])

    def test_two_users_same_token_one_read(self):
        D.add(7, MINT); D.add(8, MINT); reads = []
        D.tick(lambda *a: None, now=NOW + 100, read=lambda keys: reads.append(keys) or {k: self.acct(80) for k in keys},
               sold_check=lambda *a: True, rescan=lambda *a: None)
        self.assertEqual(reads, [["ACC1"]])

    def test_stop_during_tick_not_resurrected(self):
        D.add(7, MINT)
        def read(keys):
            D.stop(7, MINT); return {k: self.acct(80) for k in keys}
        D.tick(lambda *a: None, now=NOW + 100, read=read, sold_check=lambda *a: True, rescan=lambda *a: None)
        self.assertEqual(D.mine(7), [])

    def test_blocked_user_watch_removed(self):
        D.add(7, MINT)
        D.tick(lambda *a: {"ok": False, "skipped": "blocked"}, now=NOW + 100, read=lambda keys: {k: self.acct(10) for k in keys},
               sold_check=lambda *a: True, rescan=lambda *a: None)
        self.assertEqual(D.mine(7), [])

    def test_atomic_file_written(self):
        D.add(7, MINT); self.assertTrue(os.path.exists(D.PATH))
        self.assertEqual([f for f in os.listdir(os.path.dirname(D.PATH)) if f.endswith(".tmp")], [])


if __name__ == "__main__":
    unittest.main()
