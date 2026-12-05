"""Market snapshot for Solana token checks, from the CoinGecko on-chain API (Analyst plan).

Display only. It never changes a verdict, an alert or a practice trade. Every public function
swallows its own errors and returns something empty, so a CoinGecko problem can only ever hide
the block, never break the card it sits under.

Env (all optional except the key):
  CG_SNAPSHOT_ENABLED     1/true to turn it on. Default off.
  COINGECKO_API_KEY       Pro/Analyst key, sent as the x-cg-pro-api-key header. Never logged.
  CG_SNAPSHOT_TIMEOUT_S   Hard budget for the whole snapshot, from prefetch start. Default 2.5.
  CG_SNAPSHOT_TTL_S       Per-token cache. Default 90.
  CG_SNAPSHOT_RPM         Own request limiter (separate from any GeckoTerminal public bucket). Default 300.
  CG_SNAPSHOT_DAILY_CAP   Max CoinGecko calls per UTC day from this module. Default 12000.

Typical use:
  h = cgsnap.prefetch(mint, chain)        # starts in the background, returns at once
  ... build the verdict as usual ...
  text = cgsnap.attach(card_text, h)      # waits only for what is left of the budget
"""
import html
import json
import urllib.request
import os
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

try:
    import requests
except Exception:  # demo CLI can run without requests
    requests = None

BASE = "https://pro-api.coingecko.com/api/v3"
ATTR_URL = "https://www.coingecko.com/en/api?utm_source=netrosignal&utm_medium=referral"
ATTRIBUTION_HTML = f'<i>Powered by <a href="{html.escape(ATTR_URL)}">CoinGecko API</a></i>'
ATTRIBUTION_TEXT = "Powered by CoinGecko API"
SOL_MINT = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
POOL_LABEL = re.compile(r"^(lp|.*\bpool\b.*|.*\bamm\b.*|.*bonding.*|.*curve.*|raydium.*|meteora.*|orca.*|pump.*)$", re.I)
TG_LIMIT = 3700  # bot.py cuts at 4000 raw chars; keep room for text callers add after the card (wizard progress, practice hint)

_POOL = ThreadPoolExecutor(max_workers=12, thread_name_prefix="cgsnap-http")   # HTTP calls only, never waits on others
_OUTER = ThreadPoolExecutor(max_workers=4, thread_name_prefix="cgsnap")        # one per snapshot; waits on _POOL
_OUTER_DEV = ThreadPoolExecutor(max_workers=4, thread_name_prefix="cgsnap-dev") # dev check; waits on _POOL
_LOCK = threading.Lock()
_CACHE = {}      # mint -> (t, data)
_INFLIGHT = {}   # mint -> Handle
_CALLS = deque()
_DAY = {"day": None, "n": 0}
_BREAK = {"fails": 0, "until": 0.0}
LAST = {"ok": True}  # did CoinGecko answer last time (200 or 404)?
STATS = {"checks": 0, "cache_hits": 0, "calls": 0, "errors": 0, "timeouts": 0, "skipped_limit": 0}


def _env(name, default):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


def _f(name, default):
    try: return float(_env(name, default))
    except Exception: return float(default)


def key(): return _env("COINGECKO_API_KEY", "") or None
def enabled(): return _env("CG_SNAPSHOT_ENABLED", "0").lower() in ("1", "true", "yes", "on") and bool(key())


def is_solana_mint(token, chain=None):
    if chain and str(chain).lower() not in ("sol", "solana"): return False
    return bool(token) and not str(token).startswith("0x") and bool(SOL_MINT.fullmatch(str(token)))


# ---------- HTTP with own limiter, daily cap and breaker ----------
def _take_slot():
    now = time.time(); rpm = int(_f("CG_SNAPSHOT_RPM", 300)); cap = int(_f("CG_SNAPSHOT_DAILY_CAP", 12000))
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with _LOCK:
        if _BREAK["until"] > now: return False
        if _DAY["day"] != day: _DAY["day"], _DAY["n"] = day, 0
        while _CALLS and now - _CALLS[0] > 60: _CALLS.popleft()
        if len(_CALLS) >= rpm or _DAY["n"] >= cap:
            STATS["skipped_limit"] += 1; return False  # never wait: skipping only hides a line
        _CALLS.append(now); _DAY["n"] += 1; STATS["calls"] += 1
        return True


def _note(ok):
    with _LOCK:
        if ok: _BREAK["fails"] = 0; return
        STATS["errors"] += 1; _BREAK["fails"] += 1
        if _BREAK["fails"] >= 3: _BREAK["until"] = time.time() + 600; _BREAK["fails"] = 0  # 3 in a row: rest 10 min


def _get(path, params=None, timeout=2.4):
    k = key()
    if not k: return None
    if not _take_slot(): LAST["ok"] = False; return None
    hdr = {"x-cg-pro-api-key": k, "accept": "application/json", "user-agent": "netro-signal-snapshot/1.0"}
    try:
        if requests is not None:
            r = requests.get(BASE + path, params=params or {}, headers=hdr, timeout=(1.2, timeout))
            if r.status_code != 200:
                LAST["ok"] = r.status_code == 404; _note(r.status_code == 404); return None  # 404 = unknown token, not an outage
            d = r.json()
        else:
            import json, urllib.request
            from urllib.parse import urlencode
            url = BASE + path + (("?" + urlencode(params)) if params else "")
            with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=timeout) as r:
                d = json.loads(r.read())
        LAST["ok"] = True; _note(True); return d
    except Exception:
        LAST["ok"] = False; _note(False); return None


# ---------- fetch ----------
def _num(x):
    try:
        v = float(x)
        return v if v == v else None
    except Exception:
        return None


def _ts(s):
    try: return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except Exception: return None


def _ohlcv_plan(age_s):
    """(timeframe, aggregate, bucket_seconds) so 1000 candles cover the pool's whole life, or None if too old."""
    for tf, agg, sec in (("minute", 1, 60), ("minute", 5, 300), ("minute", 15, 900), ("hour", 1, 3600),
                         ("hour", 4, 14400), ("hour", 12, 43200), ("day", 1, 86400)):
        if age_s <= sec * 990: return tf, agg, sec
    return None


def _ohlcv(pool, mint, created):
    if not pool or not created: return None
    plan = _ohlcv_plan(max(60, time.time() - created))
    if not plan: return None
    tf, agg, sec = plan
    d = _get(f"/onchain/networks/solana/pools/{pool}/ohlcv/{tf}",
             {"aggregate": agg, "limit": 1000, "currency": "usd", "token": mint})
    rows = (((d or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
    rows = sorted(r for r in rows if isinstance(r, list) and len(r) >= 5)
    return {"rows": rows, "bucket": sec, "created": created} if rows else None


def rpc_url():
    """Optional Solana RPC used only to double-check the dev wallet balance live.
    CG_SNAPSHOT_RPC_URL wins; else HELIUS_API_KEY (already used by the bot). Never logged."""
    u = _env("CG_SNAPSHOT_RPC_URL", "")
    if u: return u
    k = _env("HELIUS_API_KEY", "")
    return ("https://mainnet.helius-rpc.com/?api-key=" + k) if k else None


def _rpc(method, params, timeout=1.5):
    u = rpc_url()
    if not u: return None
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    try:
        if requests is not None:
            r = requests.post(u, json=body, timeout=(0.8, timeout))
            if r.status_code != 200: return None
            j = r.json()
        else:
            req = urllib.request.Request(u, data=json.dumps(body).encode(), headers={"content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as resp: j = json.loads(resp.read())
        STATS["rpc_calls"] = STATS.get("rpc_calls", 0) + 1
        return j.get("result") if "error" not in j else None
    except Exception:
        return None


def dev_balance(dev, mint, accounts=None):
    """Dev wallet's holding of `mint`, straight from chain.
    Returns {"raw": int, "supply": int, "decimals": int, "pct": float, "accounts": [pubkeys]} or None if unknown.
    With `accounts` given, reads just those token accounts (one batched call) instead of scanning the wallet."""
    sup = _POOL.submit(_rpc, "getTokenSupply", [mint])
    if accounts:
        acc = _POOL.submit(_rpc, "getMultipleAccounts", [list(accounts)[:100], {"encoding": "jsonParsed"}])
    else:
        acc = _POOL.submit(_rpc, "getTokenAccountsByOwner", [dev, {"mint": mint}, {"encoding": "jsonParsed"}])
    a, s = acc.result(), sup.result()
    try:
        sv = (s or {}).get("value") or {}
        supply, dec = int(sv.get("amount") or 0), int(sv.get("decimals") or 0)
        if a is None or supply <= 0: return None
        raw, keys = 0, []
        for i, x in enumerate(a.get("value") or []):
            if x is None: continue                      # closed account = 0
            acct = x.get("account", x)
            info = acct["data"]["parsed"]["info"]
            if info.get("mint") != mint or info.get("owner") != dev: continue
            raw += int(info["tokenAmount"]["amount"])
            keys.append(x.get("pubkey") or (list(accounts)[i] if accounts else None))
        return {"raw": raw, "supply": supply, "decimals": dec, "pct": 100.0 * raw / supply, "accounts": [k for k in keys if k]}
    except Exception:
        return None


def _dev_live_pct(dev, mint):
    b = dev_balance(dev, mint)
    return b["pct"] if b else None


def _dev_sold(dev, mint):
    """True if the dev wallet's recent swaps include selling this token. None if unknown."""
    j = _get(f"/onchain/networks/solana/wallets/{dev}/trades")
    if j is None: return None
    for x in j.get("data") or []:
        a = x.get("attributes") or {}
        if a.get("from_token_address") == mint: return True
    return False


def fetch(mint):
    """Raw-ish snapshot data for one Solana mint. Returns a dict (possibly mostly empty). Never raises."""
    out = {"mint": mint, "t": time.time()}
    try:
        futs = {
            "info": _POOL.submit(_get, f"/onchain/networks/solana/tokens/{mint}/info"),
            "pools": _POOL.submit(_get, f"/onchain/networks/solana/tokens/{mint}/pools"),
            "holders": _POOL.submit(_get, f"/onchain/networks/solana/tokens/{mint}/top_holders", {"holders": 20}),
            "trades": _POOL.submit(_get, f"/onchain/networks/solana/tokens/{mint}/trades"),
        }
        pools = (futs["pools"].result() or {}).get("data") or []
        P = []
        for p in pools:
            a = p.get("attributes") or {}
            dex = (((p.get("relationships") or {}).get("dex") or {}).get("data") or {}).get("id")
            P.append({"address": a.get("address"), "reserve": _num(a.get("reserve_in_usd")), "created": _ts(a.get("pool_created_at")),
                      "price": _num(a.get("token_price_usd")), "dex": dex, "name": a.get("name"),
                      "chg": a.get("price_change_percentage") or {}, "tx": a.get("transactions") or {}, "vol": a.get("volume_usd") or {}})
        out["pools"] = P
        top = max((p for p in P if p["reserve"] is not None), key=lambda p: p["reserve"], default=(P[0] if P else None))
        first = min((p for p in P if p["created"]), key=lambda p: p["created"], default=None)
        out["top"], out["first_pool"] = top, first
        o = {}
        if top and top.get("address"):
            o["top"] = _POOL.submit(_ohlcv, top["address"], mint, top.get("created"))
        if first and first.get("address") and (not top or first["address"] != top.get("address")):
            o["first"] = _POOL.submit(_ohlcv, first["address"], mint, first.get("created"))
        out["info"] = info = ((futs["info"].result() or {}).get("data") or {}).get("attributes")
        dev = (info or {}).get("developer_address")
        if dev:
            o["dev_live"] = _OUTER_DEV.submit(dev_balance, dev, mint)
            cgp = _num((info or {}).get("developer_holding_percentage"))
            if cgp is not None and cgp < 0.5:   # only look for a sell when the dev looks (nearly) out
                o["dev_sold"] = _POOL.submit(_dev_sold, dev, mint)
        out["holders"] = (((futs["holders"].result() or {}).get("data") or {}).get("attributes") or {}).get("holders")
        out["trades"] = [x.get("attributes") or {} for x in ((futs["trades"].result() or {}).get("data") or [])]
        out["ohlcv_top"] = o["top"].result() if "top" in o else None
        out["ohlcv_first"] = o["first"].result() if "first" in o else out["ohlcv_top"]
        out["dev_live"] = o["dev_live"].result() if "dev_live" in o else None
        out["dev_live_pct"] = (out["dev_live"] or {}).get("pct")
        out["dev_sold"] = o["dev_sold"].result() if "dev_sold" in o else None
    except Exception:
        STATS["errors"] += 1
    return out


# ---------- words ----------
def usd(x):
    if x is None: return "?"
    a = abs(x)
    if a >= 1e9: return f"${x / 1e9:.1f}B"
    if a >= 1e6: return f"${x / 1e6:.1f}M"
    if a >= 1e3: return f"${x / 1e3:.0f}K" if a >= 1e4 else f"${x / 1e3:.1f}K"
    return f"${x:,.0f}"


def age_words(sec):
    if sec is None: return None
    m = sec / 60
    if m < 60: return f"{max(1, int(m))} min"
    h = m / 60
    if h < 48: return f"{int(h)}h"
    d = h / 24
    if d < 60: return f"{int(d)} days"
    if d < 730: return f"{int(d / 30)} months"
    return f"{d / 365:.1f} years"


def line_liquidity(d):
    top = d.get("top") or {}; info = d.get("info") or {}
    lp = info.get("launchpad_details") or {}
    age = age_words(time.time() - top["created"]) if top.get("created") else None
    if lp and lp.get("completed") is False:
        g = _num(lp.get("graduation_percentage"))
        s = "💧 Still on the launchpad curve" + (f" ({g:.0f}% of the way to a real pool)" if g is not None else "")
        return s + (f" · {age} old" if age else "")
    if top.get("reserve") is None: return None
    return f"💧 {usd(top['reserve'])} in the top pool" + (f" · pool is {age} old" if age else "")


def line_security(d):
    i = d.get("info") or {}
    if not i: return None
    parts, bad = [], False
    m, f, hp = str(i.get("mint_authority") or "").lower(), str(i.get("freeze_authority") or "").lower(), i.get("is_honeypot")
    if hp is True: parts.append("flagged as a possible honeypot"); bad = True
    if m == "yes": parts.append("creator can still mint more"); bad = True
    elif m == "no": parts.append("no one can mint more")
    if f == "yes": parts.append("creator can freeze wallets"); bad = True
    elif f == "no": parts.append("no one can freeze wallets")
    if not parts: return None
    s = " · ".join(parts)
    return ("⚠️ " if bad else "🔐 ") + s[0].upper() + s[1:]


def line_sells(d, now=None):
    now = now or time.time()
    T = []
    for a in d.get("trades") or []:
        if a.get("is_anomalous"): continue
        k, v, t = a.get("kind"), _num(a.get("volume_in_usd")), _ts(a.get("block_timestamp"))
        if k in ("buy", "sell") and v is not None and t: T.append((t, k, v))
    hour = [x for x in T if now - x[0] <= 3600]
    if len(hour) >= 8: use, label = hour, "Last hour"
    elif len(T) >= 8: use, label = T, f"Last {len(T)} trades"
    else: return None
    s = sum(v for _, k, v in use if k == "sell"); b = sum(v for _, k, v in use if k == "buy"); tot = s + b
    if tot <= 0: return None
    sh = s / tot
    if sh >= 0.6: return f"📉 {label}: more selling than buying ({sh:.0%} of {usd(tot)} was sells)"
    if sh <= 0.4: return f"📈 {label}: more buying than selling ({1 - sh:.0%} of {usd(tot)} was buys)"
    return f"↔️ {label}: buying and selling about even ({usd(tot)} traded)"


FRESH_DEV_S = 6 * 3600   # CoinGecko's dev % can lag on brand-new tokens (seen both ways in tests)


def line_dev(d):
    i = d.get("info") or {}
    if not i.get("developer_address"): return None
    live = d.get("dev_live_pct")
    if live is not None: pct = live
    else:
        pct = _num(i.get("developer_holding_percentage"))
        top = d.get("top") or {}
        created = top.get("created")
        if pct is None or not created or time.time() - created < FRESH_DEV_S: return None   # too fresh to trust without a live check
    sold = d.get("dev_sold") is True
    if pct < 0.005:
        return "👤 Dev sold out, holds 0% now" if sold else "👤 Dev wallet holds 0% now"
    s = f"{pct:.1f}" if pct >= 1 else f"{pct:.2f}"
    return ("⚠️" if pct >= 5 else "👤") + f" Dev still holds {s}%" + (" (has sold some)" if sold else "")


def _mult(r):
    return f"{r:.0f}x" if r >= 10 else f"{r:.1f}x".replace(".0x", "x")


def line_run(d):
    """'Up 6x from its first price · down 40% from its high'. None when the data can't be trusted."""
    first, top = d.get("ohlcv_first"), d.get("ohlcv_top")
    if not first or not first.get("rows"): return None
    rows = first["rows"]
    # coverage: the first candle must sit near the pool's start, or "first price" would be a lie
    if rows[0][0] > first["created"] + 3 * first["bucket"] + 120: return None
    p0 = _num(rows[0][1])
    now = _num(((d.get("top") or {}).get("price"))) or (_num(top["rows"][-1][4]) if top and top.get("rows") else None)
    if not p0 or p0 <= 0 or not now or now <= 0: return None
    r = now / p0
    if r > 1e5 or r < 1e-5: return None
    closes = [c for c in (_num(x[4]) for x in rows + ((top or {}).get("rows") or [])) if c]
    hi = max(closes + [now]) if closes else now
    if r >= 2: s = f"🚀 Up {_mult(r)} from its first price"
    elif r >= 1.2: s = f"🚀 Up {r - 1:.0%} from its first price"
    elif r > 0.8: s = "➖ About level with its first price"
    else: s = f"📉 Down {1 - r:.0%} from its first price"
    if hi > 0 and now < 0.7 * hi and hi / p0 >= 1.5: s += f" · down {1 - now / hi:.0%} from its high"
    return s


ESTABLISHED_AGE_S = 30 * 86400
ESTABLISHED_HOLDERS = 50000


def established(d):
    """Old or widely held tokens: big top-10 shares there are usually treasuries and exchanges, so no warning sign."""
    top = d.get("top") or {}; info = d.get("info") or {}
    n = _num(((info.get("holders") or {}).get("count")))
    old = top.get("created") and time.time() - top["created"] >= ESTABLISHED_AGE_S
    return bool(old or (n is not None and n >= ESTABLISHED_HOLDERS))


def line_holders(d):
    H = d.get("holders") or []; info = d.get("info") or {}
    warn = lambda pct: "⚠️" if pct >= 50 and not established(d) else "👥"
    cnt = ((info.get("holders") or {}).get("count"))
    tail = f" · {int(cnt):,} holders" if isinstance(cnt, (int, float)) and cnt > 0 else ""
    if H:
        labelled = any(h.get("label") for h in H)
        keep = [h for h in H if not (h.get("label") and POOL_LABEL.match(str(h["label"]).strip()))]
        dropped = len(keep) < len(H)
        top = sum(_num(h.get("percentage")) or 0 for h in keep[:10])
        if top <= 0: return None
        note = "pools left out" if dropped else ("no pool label found, may include a pool" if not labelled else "no pools in the top 10")
        return warn(top) + f" Top 10 wallets hold {top:.0f}% ({note}){tail}"
    t10 = _num(((info.get("holders") or {}).get("distribution_percentage") or {}).get("top_10"))
    if t10: return warn(t10) + f" Top 10 wallets hold {t10:.0f}% (pools included){tail}"
    return None


LINES = (line_liquidity, line_security, line_sells, line_dev, line_run, line_holders)


def lines(d):
    out = []
    for fn in LINES:
        try:
            s = fn(d)
            if s: out.append(s)
        except Exception:
            pass
    return out


def render_html(d):
    L = lines(d or {})
    if not L: return ""
    return "\n".join(["📊 <b>Market snapshot</b>"] + [html.escape(x, quote=False) for x in L] + [ATTRIBUTION_HTML])


def render_text(d):
    L = lines(d or {})
    if not L: return ""
    return "\n".join(["📊 Market snapshot"] + L + [ATTRIBUTION_TEXT])


# ---------- prefetch / attach ----------
class Handle:
    shown = False

    def __init__(self, mint, fut=None, data=None):
        self.mint, self.fut, self.data, self.t0 = mint, fut, data, time.time()


def _run(mint):
    d = fetch(mint)
    with _LOCK:
        if lines(d): _CACHE[mint] = (time.time(), d)
        _INFLIGHT.pop(mint, None)
    return d


def prefetch(token, chain=None):
    """Start fetching (or reuse cache). Returns a Handle, or None when off / not a Solana mint. Never raises."""
    try:
        if not enabled() or not is_solana_mint(token, chain): return None
        ttl = _f("CG_SNAPSHOT_TTL_S", 90)
        with _LOCK:
            STATS["checks"] += 1
            c = _CACHE.get(token)
            if c and time.time() - c[0] < ttl:
                STATS["cache_hits"] += 1; return Handle(token, data=c[1])
            if len(_CACHE) > 2000:
                for k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:500]: _CACHE.pop(k, None)
            h = _INFLIGHT.get(token)
            if h: return Handle(token, fut=h.fut)
            h = Handle(token, fut=_OUTER.submit(_run, token)); _INFLIGHT[token] = h
            return h
    except Exception:
        return None


def block(h, timeout=None):
    """Snapshot HTML for a Handle, waiting only for what's left of the budget. '' when nothing to show."""
    if h is None: return ""
    try:
        if h.data is None and h.fut is not None:
            left = (timeout if timeout is not None else _f("CG_SNAPSHOT_TIMEOUT_S", 2.5)) - (time.time() - h.t0)
            try: h.data = h.fut.result(timeout=max(0.0, left))
            except Exception:
                STATS["timeouts"] += 1; return ""
        return render_html(h.data)
    except Exception:
        return ""


def attach(text, h, timeout=None):
    """Append the snapshot to an HTML card, keeping its str subclass (e.g. gate.Html). Unchanged on any problem."""
    if h is None: return text
    try:
        b = block(h, timeout)
        if not b: return text
        new = str(text) + "\n\n" + b
        if len(new) > TG_LIMIT: return text
        h.shown = True
        return type(text)(new) if isinstance(text, str) else new
    except Exception:
        return text


def stats():
    with _LOCK:
        return dict(STATS, calls_today=_DAY["n"], breaker_open=_BREAK["until"] > time.time())


# ---------- bot glue: never raises, so a snapshot problem can't break a check ----------
def safe_prefetch(token, chain=None):
    try:
        return prefetch(token, chain)
    except Exception:
        return None


def safe_attach(text, h, g=None):
    """Append the block only for Solana results (gate's resolved chain wins over the guess)."""
    try:
        if h is None: return text
        ch = (g or {}).get("chain") if isinstance(g, dict) else None
        if ch and str(ch).lower() != "solana": return text
        return attach(text, h)
    except Exception:
        return text


def data_for(mint, timeout=4.0):
    """Snapshot data for other features (Why it moved, dev watch): cache, in-flight, or a fresh fetch.
    Works whenever a key is set, regardless of CG_SNAPSHOT_ENABLED. Returns dict or None on timeout."""
    try:
        if not key() or not is_solana_mint(mint): return None
        ttl = _f("CG_SNAPSHOT_TTL_S", 90)
        with _LOCK:
            c = _CACHE.get(mint)
            if c and time.time() - c[0] < ttl: return c[1]
            h = _INFLIGHT.get(mint)
            if not h:
                h = Handle(mint, fut=_OUTER.submit(_run, mint)); _INFLIGHT[mint] = h
        return h.fut.result(timeout=timeout)
    except Exception:
        return None


WHY_CB, WATCH_CB = "mv:", "dw:a:"
WHY_LABEL, WATCH_LABEL = "📈 Why it moved", "🔔 Dev sell alert"


def _flag(name): return _env(name, "0").lower() in ("1", "true", "yes", "on")


def watchable(d):
    """Dev watch needs a dev wallet we could read live on chain and a bag worth watching."""
    live = (d or {}).get("dev_live") or {}
    return bool((d or {}).get("info", {}) and (d.get("info") or {}).get("developer_address")
                and live.get("pct") is not None and live["pct"] >= _f("DEVWATCH_MIN_PCT", 0.5))


def buttons(h, g=None):
    """One row of extra buttons for a check card, only when the snapshot actually showed. [] otherwise."""
    try:
        if h is None or not h.shown or not h.data: return []
        ch = (g or {}).get("chain") if isinstance(g, dict) else None
        if ch and str(ch).lower() != "solana": return []
        row = []
        if _flag("CG_WHY_ENABLED"): row.append((WHY_LABEL, WHY_CB + h.mint))
        if _flag("DEVWATCH_ENABLED") and watchable(h.data): row.append((WATCH_LABEL, WATCH_CB + h.mint))
        return row
    except Exception:
        return []


def with_buttons(cb, row, after_first=False):
    """Merge our row into a card's callback buttons without moving existing ones around.
    cb may be None, one flat row, or a list of rows. after_first keeps a wizard's main button on top."""
    if not row: return cb
    if not cb: return list(row)
    if isinstance(cb[0], list):
        return (cb[:1] + [list(row)] + cb[1:]) if after_first else ([list(row)] + list(cb))
    return list(row) + list(cb)
