"""'Alert me if the dev sells' for Solana tokens.

A user taps the button under a token check; we remember the dev wallet's token accounts and its balance.
A background thread reads those accounts on chain every ~75s (batched, 100 accounts per RPC call) and
messages the user when the dev's holding drops by DROP_SHARE or more, or to ~0. Fully out = watch ends.
Watches end after EXPIRE_S with no event. Max per user = DEVWATCH_MAX.

Env: DEVWATCH_ENABLED (default off), DEVWATCH_MIN_PCT (0.5), DEVWATCH_MAX (5), DEVWATCH_INTERVAL_S (75),
     plus cgsnap's COINGECKO_API_KEY and Solana RPC (CG_SNAPSHOT_RPC_URL or HELIUS_API_KEY).
Storage: data/devwatch.json next to this file (atomic writes, one lock). Never raises into the caller.
"""
import html
import json
import math
import os
import threading
import time

import cgsnap as S

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "devwatch.json")
LOCK = threading.RLock()
DROP_SHARE = 0.25          # alert when the bag shrinks by a quarter or more since the last alert
OUT_PCT = 0.05             # at or below 0.05% of supply = fully out
EXPIRE_S = 7 * 86400
RESCAN_S = 6 * 3600        # re-list the dev's token accounts (catches a new account in the same wallet)
MAX_CALLS_PER_TICK = 30
BEAT = [0.0]
STATE = {"fails": 0, "pause_until": 0.0, "rpc_calls": 0, "ticks": 0, "alerts": 0}


def enabled(): return S._flag("DEVWATCH_ENABLED") and bool(S.key()) and bool(S.rpc_url())
def limit(): return int(S._f("DEVWATCH_MAX", 5))
def esc(x): return html.escape(str(x), quote=False)
def sym_of(w): return "$" + esc((w.get("sym") or "?").lstrip("$")[:16])
def fmt_pct(p): return "0%" if p < 0.005 else (f"{p:.1f}%" if p >= 1 else f"{p:.2f}%")


# ---------- storage ----------
def _load():
    try:
        with open(PATH) as f: d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(d):
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = f"{PATH}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w") as f: json.dump(d, f)
    os.replace(tmp, PATH)


def _key(chat, mint): return f"{chat}:{mint}"


def mine(chat):
    with LOCK:
        return sorted((w for w in _load().values() if w.get("chat") == chat), key=lambda w: w.get("created", 0))


# ---------- buttons ----------
def STOP(mint, how="s"): return ("✋ Stop dev watch", f"dw:{how}:{mint}")
LIST = ("📋 My dev watches", "dw:l")
def CHECK(mint): return ("🔎 Check it again", f"dw:c:{mint}")


# ---------- user actions ----------
def add(chat, mint, now=None):
    """Tap on 'Dev sell alert'. Returns (html, callback_buttons)."""
    now = now or time.time()
    if not S.is_solana_mint(mint): return "Dev watches work for Solana tokens for now.", None
    if not enabled(): return "Dev watches are paused right now.", None
    with LOCK:
        ws = _load(); w = ws.get(_key(chat, mint))
    if w:
        return (f"👀 A dev watch on {sym_of(w)} is already on. They hold {fmt_pct(100 * w['base_raw'] / w['supply'])} now.",
                [STOP(mint), LIST])
    if len([1 for x in ws.values() if x.get("chat") == chat]) >= limit():
        return (f"You have {limit()} dev watches, the max. Stop one first, then tap again.", [LIST])
    d = S.data_for(mint, timeout=5)
    if d is None: return "😕 Couldn't start the dev watch right now. Try again in a bit.", [("🔄 Retry dev watch", "dw:a:" + mint)]
    info = d.get("info") or {}
    sym = (info.get("symbol") or "?").lstrip("$")
    dev = info.get("developer_address")
    if not dev: return f"I don't know the dev wallet for ${esc(sym)}, so I can't start a dev watch.", None
    b = S.dev_balance(dev, mint)     # always a fresh chain read at tap time, even on an old card
    if not b: time.sleep(0.5); b = S.dev_balance(dev, mint)   # one retry for an RPC blip
    if not b: return "😕 I can't read the dev wallet right now. Try again in a bit.", [("🔄 Retry dev watch", "dw:a:" + mint)]
    if b["pct"] < S._f("DEVWATCH_MIN_PCT", 0.5):
        if b["pct"] < 0.005: return f"👤 The dev on ${esc(sym)} holds 0% now, so there's nothing left to sell. No dev watch needed.", None
        return f"👤 The dev on ${esc(sym)} only holds {fmt_pct(b['pct'])} now, too little for a dev watch.", None
    w = {"chat": chat, "mint": mint, "sym": sym, "dev": dev, "accounts": b["accounts"], "supply": b["supply"],
         "decimals": b["decimals"], "base_raw": b["raw"], "start_raw": b["raw"], "last_raw": b["raw"],
         "created": now, "last_event": now, "last_rescan": now}
    with LOCK:
        ws = _load()
        if _key(chat, mint) in ws: return f"👀 A dev watch on ${esc(sym)} is already on.", [STOP(mint), LIST]
        if len([1 for x in ws.values() if x.get("chat") == chat]) >= limit():
            return (f"You have {limit()} dev watches, the max. Stop one first, then tap again.", [LIST])
        ws[_key(chat, mint)] = w; _save(ws)
    return (f"🔔 <b>Dev watch on ${esc(sym)} is on</b>\n"
            f"They hold {fmt_pct(b['pct'])} of supply now. I'll message you if they sell a quarter of that or more.\n"
            f"<i>This dev watch lasts 7 days. Each alert restarts the clock.</i>", [STOP(mint), LIST])


def stop(chat, mint):
    with LOCK:
        ws = _load(); w = ws.pop(_key(chat, mint), None)
        if w: _save(ws)
    if not w: return "No dev watch on that token.", [LIST]
    return f"✋ Stopped the dev watch on {sym_of(w)}.", [LIST]


def list_view(chat, now=None):
    now = now or time.time()
    ws = mine(chat)
    if not ws:
        return ("🔔 You have no dev watches.\nTap <b>🔔 Dev sell alert</b> under a Solana token check to start one.", None)
    lines = [f"🔔 <b>My dev watches</b> ({len(ws)} of {limit()})", ""]
    for w in ws:
        left = max(0, EXPIRE_S - (now - w.get("last_event", w.get("created", now))))
        days = math.ceil(left / 86400) if left > 0 else 0
        lines.append(f"• {sym_of(w)}: dev holds {fmt_pct(100 * w['last_raw'] / w['supply'])} · "
                     + (f"{days} days left" if days >= 2 else ("1 day left" if days == 1 else "ends today")))
    lines += ["", "I'll message you if a dev sells. Tap one to stop that dev watch."]
    rows, row = [], []
    for w in ws:
        row.append((f"✋ Stop {('$' + (w.get('sym') or '?').lstrip('$'))[:10]}", f"dw:x:{w['mint']}"))
        if len(row) == 2: rows.append(row); row = []
    if row: rows.append(row)
    return "\n".join(lines), rows


def on_tap(chat, data):
    """Callback router for 'dw:' buttons. Returns (html, callback_rows, mode) where mode is 'edit' or 'send'.
    'dw:c:' (check again) is run by the bot itself (it needs the check card), so it is not handled here."""
    parts = data.split(":", 2)
    act = parts[1] if len(parts) > 1 else ""
    mint = parts[2] if len(parts) > 2 else ""
    if act == "a": t, cb = add(chat, mint); return t, cb, "send"
    if act == "s": t, cb = stop(chat, mint); return t, cb, "edit"        # from the confirm message: replace it
    if act == "q": t, cb = stop(chat, mint); return t, cb, "send"        # from an alert: keep the alert visible
    if act == "x":                                                       # from the list: stop, then redraw the list
        stop(chat, mint); t, cb = list_view(chat); return t, cb, "edit"
    if act == "l": t, cb = list_view(chat); return t, cb, "send"
    return None, None, "send"


def command(chat, args=None):
    """/devwatch: list (and stop via buttons). Works even when paused, so users can still see and stop watches."""
    t, cb = list_view(chat)
    if not enabled() and mine(chat): t += "\n\n<i>Dev watches are paused right now. You can still stop the dev watches you have.</i>"
    return t, None, cb


# ---------- background loop ----------
def _read_accounts(keys):
    """{pubkey: account or None}; None overall if the RPC failed."""
    out = {}
    for i in range(0, len(keys), 100):
        chunk = keys[i:i + 100]
        r = S._rpc("getMultipleAccounts", [chunk, {"encoding": "jsonParsed"}], timeout=8)
        STATE["rpc_calls"] += 1
        if r is None: return None
        for k, v in zip(chunk, r.get("value") or []): out[k] = v
    return out


def _amount(acct, dev, mint):
    try:
        info = acct["data"]["parsed"]["info"]
        if info.get("mint") != mint or info.get("owner") != dev: return 0
        return int(info["tokenAmount"]["amount"])
    except Exception:
        return 0


def alert_text(w, before_raw, now_raw, sold):
    sup = w["supply"]; gone = before_raw - now_raw
    gone_pct, now_pct = 100 * gone / sup, 100 * now_raw / sup
    share = gone / before_raw if before_raw else 1
    out = now_pct <= OUT_PCT
    s = sym_of(w)
    if sold:
        head = f"🚨 <b>Dev sold out of {s}</b>" if out else f"🚨 <b>Dev sold {s}</b>"
        what = (f"The dev wallet sold its last {fmt_pct(gone_pct)} of supply." if out
                else f"The dev wallet sold {fmt_pct(gone_pct)} of supply, about {share:.0%} of their bag.")
    else:
        head = f"🚚 <b>Dev moved {s} out</b>"
        what = ((f"The dev wallet sent out its last {fmt_pct(gone_pct)} of supply" if out
                 else f"The dev wallet sent out {fmt_pct(gone_pct)} of supply ({share:.0%} of their bag)")
                + ". No sale showed in its recent swaps, so it may sit in another wallet now.")
    tail = ("They hold 0% now. I've stopped the dev watch on this one." if out
            else f"They hold {fmt_pct(now_pct)} now. The dev watch stays on, I'll tell you if they sell more.")
    cb = [CHECK(w["mint"])] if out else [CHECK(w["mint"]), STOP(w["mint"], "q")]
    return f"{head}\n{what}\n{tail}", cb, out


def tick(send, log=lambda m: None, now=None, read=None, sold_check=None, rescan=None):
    """One pass. Injected read/sold_check/rescan make it testable without network.
    send(chat, html, callback_rows). Never alerts on a failed read."""
    now = now or time.time()
    read = read or _read_accounts
    sold_check = sold_check or S._dev_sold
    rescan = rescan or (lambda dev, mint: S.dev_balance(dev, mint))
    STATE["ticks"] += 1; BEAT[0] = now
    if now < STATE["pause_until"]: return
    with LOCK: ws = _load()
    if not ws: return
    orig = {k: w.get("created") for k, w in ws.items()}
    msgs, changed = [], False
    # expiry
    for k, w in list(ws.items()):
        if now - w.get("last_event", w.get("created", now)) >= EXPIRE_S:
            ws.pop(k); changed = True
            msgs.append((w["chat"], w["mint"], f"⌛ Stopped the dev watch on {sym_of(w)} after 7 quiet days.", [("🔔 Restart dev watch", "dw:a:" + w["mint"])]))
    groups = {}
    for k, w in ws.items(): groups.setdefault((w["dev"], w["mint"]), []).append(k)
    # rescans (few per tick)
    budget = MAX_CALLS_PER_TICK
    for (dev, mint), ks in groups.items():
        w0 = ws[ks[0]]
        if budget > 2 and now - w0.get("last_rescan", 0) >= RESCAN_S:
            b = rescan(dev, mint); budget -= 2
            if b:
                for k in ks:
                    ws[k].update(accounts=b["accounts"] or ws[k]["accounts"], supply=b["supply"], last_rescan=now); changed = True
    keys = sorted({a for w in ws.values() for a in w.get("accounts") or []})[: max(0, budget) * 100]
    cur = read(keys) if keys else {}
    if cur is None:
        STATE["fails"] += 1
        if STATE["fails"] >= 3: STATE["pause_until"] = now + 600; log("devwatch: RPC failing, pausing 10 min")
    else:
        STATE["fails"] = 0
        for (dev, mint), ks in groups.items():
            accts = ws[ks[0]].get("accounts") or []
            if not accts or any(a not in cur for a in accts): continue          # not read this tick
            raw = sum(_amount(cur[a], dev, mint) if cur[a] is not None else 0 for a in accts)
            sold = None
            for k in ks:
                w = ws[k]
                if raw > w["base_raw"]: w["base_raw"] = raw                     # dev bought more: measure later sells from here
                drop = w["base_raw"] - raw
                out = 100 * raw / w["supply"] <= OUT_PCT
                if w["base_raw"] > 0 and (drop >= DROP_SHARE * w["base_raw"] or (out and drop > 0)):
                    if sold is None: sold = bool(sold_check(dev, mint))
                    t, cb, done = alert_text(w, w["base_raw"], raw, sold)
                    msgs.append((w["chat"], w["mint"], t, cb)); STATE["alerts"] += 1
                    if done: ws.pop(k)
                    else: w.update(base_raw=raw, last_event=now)
                w2 = ws.get(k)
                if w2 is not None and w2.get("last_raw") != raw: w2["last_raw"] = raw
                changed = True
    if changed:
        with LOCK:
            fresh = _load()
            for k in orig:
                if k not in fresh or fresh[k].get("created") != orig[k]: continue   # stopped (or re-added) during this pass
                if k in ws: fresh[k] = ws[k]
                else: fresh.pop(k)                          # expired or dev fully out
            _save(fresh)
    for chat, mint, t, cb in msgs:
        try:
            r = send(chat, t, cb)
            if isinstance(r, dict) and r.get("skipped") == "blocked": stop(chat, mint)   # user blocked the bot
        except Exception as e:
            log(f"devwatch send error: {type(e).__name__}")


def _loop(send, log, delay):
    time.sleep(delay)
    while True:
        t0 = time.time()
        try:
            if enabled(): tick(send, log)
            else: BEAT[0] = time.time()
        except Exception as e:
            log(f"devwatch tick error: {type(e).__name__}")
        time.sleep(max(5.0, S._f("DEVWATCH_INTERVAL_S", 75) - (time.time() - t0)))


def start(send, log, delay=45):
    """send(chat, html, callback_rows). Own daemon thread; never touches alert fanout."""
    t = threading.Thread(target=_loop, args=(send, log, delay), daemon=True, name="devwatch")
    t.start()
    return t
