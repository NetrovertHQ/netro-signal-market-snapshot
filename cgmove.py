"""'Why did this move?' note for a Solana token, from the CoinGecko on-chain API.

Says only what the data shows: price moves, volume against normal, buys vs sells, big recent trades,
new pools, and wider market context (SOL, whole market, trending pools, top gainers, category volume).
No guesses about news or causes we can't see. If nothing stands out it says so.

Env: CG_WHY_ENABLED (default off), COINGECKO_API_KEY. Uses cgsnap's HTTP client, limiter and cache.
"""
import html
import threading
import time

import cgsnap as S

TTL_S = 120          # per-token note cache
CTX_TTL_S = 600      # shared market context cache
TIMEOUT_S = 4.0
_LOCK = threading.Lock()
_CACHE = {}          # mint -> (t, note_html)
_CTX = {"t": 0, "d": None}
_LAST_TAP = {}       # (chat, mint) -> t

FAIL_HTML = "😕 Couldn't load why it moved right now. Try again in a bit."
NO_DATA_HTML = "🤷 I don't have market data for why this token moved yet."
EVM_HTML = "Why it moved works for Solana tokens for now."
OFF_HTML = "Why it moved is paused right now. Paste the address again for a fresh check."


def enabled(): return S._flag("CG_WHY_ENABLED") and bool(S.key())


def _pct(x):
    v = S._num(x)
    return None if v is None else v


def _fmt_pct(v):
    if v is None: return None
    if abs(v) >= 1000: return f"{v / 100 + 1:.0f}x" if v > 0 else f"{v:.0f}%"
    return f"{v:+.0f}%" if abs(v) >= 1 else f"{v:+.1f}%"


def _ago(sec):
    m = max(1, int(sec // 60))
    if m < 60: return f"{m} min ago"
    h = m // 60
    return f"{h}h ago" if h < 48 else f"{h // 24} days ago"


# ---------- data ----------
def context():
    """Market-wide context, shared by all tokens, refreshed every 10 min. Missing pieces are just None."""
    with _LOCK:
        if _CTX["d"] is not None and time.time() - _CTX["t"] < CTX_TTL_S: return _CTX["d"]
    f = {
        "global": S._POOL.submit(S._get, "/global"),
        "sol": S._POOL.submit(S._get, "/simple/price", {"ids": "solana", "vs_currencies": "usd", "include_24hr_change": "true"}),
        "gainers": S._POOL.submit(S._get, "/coins/top_gainers_losers", {"vs_currency": "usd", "duration": "24h"}),
        "trending": S._POOL.submit(S._get, "/onchain/networks/solana/trending_pools", {"duration": "1h"}),
        "cats": S._POOL.submit(S._get, "/onchain/categories", {"sort": "h24_volume_usd_desc"}),
    }
    r = {k: v.result() for k, v in f.items()}
    d = {}
    try: d["market_24h"] = S._num(((r["global"] or {}).get("data") or {}).get("market_cap_change_percentage_24h_usd"))
    except Exception: pass
    try: d["sol_24h"] = S._num(((r["sol"] or {}).get("solana") or {}).get("usd_24h_change"))
    except Exception: pass
    try: d["gainers"] = [x.get("id") for x in (r["gainers"] or {}).get("top_gainers") or []]
    except Exception: pass
    try:
        d["trending"] = [((p.get("relationships") or {}).get("base_token") or {}).get("data", {}).get("id", "").split("_", 1)[-1]
                         for p in (r["trending"] or {}).get("data") or []]
    except Exception: pass
    try:
        d["cats"] = {c.get("id"): {"name": (c.get("attributes") or {}).get("name"),
                                   "vol_h24": S._num(((c.get("attributes") or {}).get("volume_change_percentage") or {}).get("h24"))}
                     for c in (r["cats"] or {}).get("data") or []}
    except Exception: pass
    if any(r.values()):
        with _LOCK: _CTX.update(t=time.time(), d=d)
    return d


def daily_volumes(pool, mint):
    j = S._get(f"/onchain/networks/solana/pools/{pool}/ohlcv/day", {"limit": 8, "currency": "usd", "token": mint})
    try:
        rows = sorted(((j or {}).get("data") or {}).get("attributes", {}).get("ohlcv_list") or [])
        return [float(r[5]) for r in rows]
    except Exception:
        return []


def gather(mint, timeout=TIMEOUT_S):
    """Everything the note needs. None when CoinGecko didn't answer in time."""
    t0 = time.time()
    d = S.data_for(mint, timeout=timeout)
    if d is None: return None
    top = d.get("top") or {}
    left = max(0.5, timeout - (time.time() - t0))
    fv = S._POOL.submit(daily_volumes, top["address"], mint) if top.get("address") else None
    fc = S._POOL.submit(context)
    out = dict(d)
    try: out["daily_vol"] = fv.result(timeout=left) if fv else []
    except Exception: out["daily_vol"] = []
    try: out["ctx"] = fc.result(timeout=max(0.2, timeout - (time.time() - t0)))
    except Exception: out["ctx"] = {}
    return out


# ---------- words ----------
def analyse(d, now=None):
    """Returns (lines, signals). Each signal is a short phrase for the 'what stands out' line."""
    now = now or time.time()
    top = d.get("top") or {}; info = d.get("info") or {}; ctx = d.get("ctx") or {}
    lines, sig = [], []
    chg = top.get("chg") or {}
    age = (now - top["created"]) if top.get("created") else None
    win = {"m5": 300, "h1": 3600, "h6": 21600, "h24": 86400}
    # windows longer than the pool's life just repeat the same number
    moves = [(k, _pct(chg.get(k))) for k in ("m5", "h1", "h6", "h24") if k == "m5" or age is None or age >= win[k] * 0.9 or k == "h1"]
    shown = [f"{_fmt_pct(v)} {k.replace('m5', '5m').replace('h1', '1h').replace('h6', '6h').replace('h24', '24h')}" for k, v in moves if v is not None]
    if shown: lines.append("💹 Price: " + " · ".join(shown))

    vol = top.get("vol") or {}
    v1, v24 = S._num(vol.get("h1")), S._num(vol.get("h24"))
    dv = d.get("daily_vol") or []
    prev = [x for x in dv[:-1] if x > 0][-7:]
    vol_bits = []
    if v1 is not None and v24 and v24 > 0 and age is not None and age >= 2 * 86400:
        pace = v1 / (v24 / 24)
        if pace >= 2: vol_bits.append(f"last hour {pace:.1f}x its usual hourly pace"); sig.append("volume well above normal")
        elif pace <= 0.4 and v24 > 10000: vol_bits.append("last hour much quieter than usual")
    elif v1 is not None and age is not None and 6 * 3600 <= age < 2 * 86400:
        v6 = S._num(vol.get("h6"))
        if v6 and v6 > 0:
            pace = v1 / (v6 / 6)
            if pace >= 2: vol_bits.append(f"last hour {pace:.1f}x its pace over the last 6h"); sig.append("volume picking up fast")
    if v24 is not None and len(prev) >= 3 and (age is None or age >= 4 * 86400):
        avg = sum(prev) / len(prev)
        if avg > 0:
            r = v24 / avg
            if r >= 2: vol_bits.append(f"24h volume {r:.1f}x its 7-day average"); sig.append("volume well above normal") if "volume well above normal" not in sig else None
            elif r <= 0.5: vol_bits.append(f"24h volume about half its 7-day average or less")
    if vol_bits: lines.append("📊 Volume: " + ", ".join(vol_bits))
    elif v24 is not None:
        if age is not None and age < 86400: lines.append(f"📊 Volume: {S.usd(v24)} since the pool opened")
        elif len(prev) >= 3 or (age or 0) >= 2 * 86400: lines.append(f"📊 Volume: {S.usd(v24)} in 24h, about normal")
        else: lines.append(f"📊 Volume: {S.usd(v24)} in 24h")

    tx = (top.get("tx") or {}).get("h1") or {}
    b, s = tx.get("buys"), tx.get("sells")
    if isinstance(b, int) and isinstance(s, int) and b + s >= 10:
        enough = b + s >= 30
        share = b / (b + s)
        who = f" ({tx.get('buyers')} buyers, {tx.get('sellers')} sellers)" if tx.get("buyers") is not None and tx.get("sellers") is not None else ""
        lines.append(f"🔁 Last hour: {b} buys vs {s} sells{who}")
        if enough and share >= 0.65: sig.append("more buying than selling")
        elif enough and share <= 0.35: sig.append("more selling than buying")

    liq = top.get("reserve") or 0
    big_min = max(5000.0, 0.03 * liq)
    big = []
    for a in d.get("trades") or []:
        v, t = S._num(a.get("volume_in_usd")), S._ts(a.get("block_timestamp"))
        if a.get("is_anomalous") or v is None or not t or now - t > 3600: continue
        if v >= big_min and a.get("kind") in ("buy", "sell"): big.append((v, a["kind"], t))
    big.sort(reverse=True)
    if big:
        lines.append("🐋 Big trades: " + ", ".join(f"{S.usd(v)} {k} ({_ago(now - t)})" for v, k, t in big[:3]))
        sig.append("a few big trades")

    toprs = top.get("reserve") or 0
    newp = [p for p in d.get("pools") or [] if p.get("created") and now - p["created"] <= 86400
            and (p.get("reserve") or 0) >= max(1000.0, 0.1 * toprs)]   # ignore tiny copycat pools
    lp = info.get("launchpad_details") or {}
    if newp and len(d.get("pools") or []) > 1 or (newp and lp.get("completed")):
        p = min(newp, key=lambda p: p["created"])
        dex = (p.get("dex") or "a dex").replace("-", " ")
        lines.append(f"🆕 New pool on {dex} opened {_ago(now - p['created'])} ({S.usd(p.get('reserve'))} in it)")
        sig.append("a new pool")

    ctx_bits = []
    mint = d.get("mint")
    if mint and mint in (ctx.get("trending") or []):
        ctx_bits.append(f"#{ctx['trending'].index(mint) + 1} on Solana trending pools right now"); sig.append("it's trending")
    cid = info.get("coingecko_coin_id")
    if cid and cid in (ctx.get("gainers") or []):
        ctx_bits.append("on CoinGecko's top gainers today"); sig.append("it's a top gainer today")
    sol, mkt = ctx.get("sol_24h"), ctx.get("market_24h")
    if sol is not None and abs(sol) >= 3:
        ctx_bits.append(f"SOL {_fmt_pct(sol)} today")
        h24 = _pct(chg.get("h24"))
        if h24 is not None and (h24 < 0) == (sol < 0) and abs(h24) >= 5 and (age or 0) >= 7 * 86400: sig.append("SOL moving the same way")
    if mkt is not None and abs(mkt) >= 3: ctx_bits.append(f"whole market {_fmt_pct(mkt)}")
    for cat in info.get("gt_category_ids") or []:
        c = (ctx.get("cats") or {}).get(cat)
        if c and c.get("vol_h24") is not None and abs(c["vol_h24"]) >= 50:
            ctx_bits.append(f"{c['name']} volume {_fmt_pct(c['vol_h24'])} in 24h"); break
    if ctx_bits: lines.append("🌍 Wider market: " + ", ".join(ctx_bits))
    return lines, list(dict.fromkeys(sig))


def big_move(d):
    chg = (d.get("top") or {}).get("chg") or {}
    h1, h6, h24 = (_pct(chg.get(k)) for k in ("h1", "h6", "h24"))
    return any(v is not None and abs(v) >= t for v, t in ((h1, 10), (h6, 20), (h24, 30)))


def render(d, now=None):
    """Telegram HTML for the note. '' when there's nothing at all."""
    if not d or not (d.get("top") or {}).get("address"): return ""
    lines, sig = analyse(d, now)
    if not lines: return ""
    sym = ((d.get("info") or {}).get("symbol") or "this token").lstrip("$")
    head = f"📈 <b>Why did ${html.escape(sym[:16])} move?</b>"
    if sig: verdict = "👉 What stands out: " + ", ".join(sig[:3]) + "."
    elif big_move(d): verdict = "👉 No clear reason in the data for this move."
    else: verdict = "👉 No clear reason in the data. Nothing unusual right now."
    body = "\n".join(html.escape(x, quote=False) for x in lines)
    return f"{head}\n\n{body}\n\n{html.escape(verdict, quote=False)}\n\n<i>From market data only, not news.</i>\n{S.ATTRIBUTION_HTML}"


def note(mint, timeout=TIMEOUT_S):
    """(html, ok). ok=False means show the retry button."""
    if not S.is_solana_mint(mint): return EVM_HTML, True
    if not enabled(): return OFF_HTML, True
    with _LOCK:
        c = _CACHE.get(mint)
        if c and time.time() - c[0] < TTL_S: return c[1], True
    d = gather(mint, timeout)
    if d is None: return FAIL_HTML, False
    if not (d.get("top") or {}).get("address"):
        return (NO_DATA_HTML, True) if S.LAST["ok"] else (FAIL_HTML, False)
    h = render(d)
    if not h: return NO_DATA_HTML, True
    with _LOCK:
        _CACHE[mint] = (time.time(), h)
        if len(_CACHE) > 1000:
            for k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:300]: _CACHE.pop(k, None)
    return h, True


def on_tap(chat, data):
    """Callback 'mv:<mint>' -> (html, callback_rows). Retry button on failure. 1 tap per 4s per token per user."""
    mint = data.split(":", 1)[1] if ":" in data else ""
    k = (chat, mint)
    if time.time() - _LAST_TAP.get(k, 0) < 4: return None, None
    _LAST_TAP[k] = time.time()
    if len(_LAST_TAP) > 5000: _LAST_TAP.clear()
    h, ok = note(mint)
    return h, (None if ok else [("🔄 Retry why it moved", "mv:" + mint)])
