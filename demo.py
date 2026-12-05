"""Netro Signal market snapshot demo.

  python demo.py <solana mint>            Market snapshot (plain text)
  python demo.py <solana mint> --html     the exact Telegram HTML
  python demo.py <solana mint> --why      the 'Why did this move?' note
  python demo.py <solana mint> --dev      live dev wallet read used by the dev sell alert
  python demo.py <solana mint> --json     raw snapshot data

Needs COINGECKO_API_KEY (env or .env next to this file). --dev also needs a Solana RPC
(CG_SNAPSHOT_RPC_URL or HELIUS_API_KEY)."""
import json, os, re, sys, time
from pathlib import Path


def load_env():
    p = Path(__file__).with_name(".env")
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def plain(h):
    return re.sub(r"<[^>]+>", "", h).replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")


def main():
    load_env()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    if not args:
        print(__doc__); sys.exit(2)
    os.environ.setdefault("CG_SNAPSHOT_ENABLED", "1"); os.environ.setdefault("CG_WHY_ENABLED", "1")
    import cgsnap
    if not cgsnap.key():
        print("Set COINGECKO_API_KEY first (see .env.example)."); sys.exit(2)
    mint = args[0]
    if not cgsnap.is_solana_mint(mint):
        print("That doesn't look like a Solana mint address."); sys.exit(2)
    t = time.time()
    if "--why" in flags:
        import cgmove
        h, ok = cgmove.note(mint)
        print(h if "--html" in flags else plain(h))
    elif "--dev" in flags:
        if not cgsnap.rpc_url():
            print("Set CG_SNAPSHOT_RPC_URL or HELIUS_API_KEY for the live dev read."); sys.exit(2)
        d = cgsnap.fetch(mint)
        dev = (d.get("info") or {}).get("developer_address")
        b = d.get("dev_live")
        if not dev: print("CoinGecko has no dev wallet for this token.")
        elif not b: print("Couldn't read the dev wallet on chain right now.")
        else:
            print(f"Dev wallet: {dev}\nHolds {b['pct']:.2f}% of supply across {len(b['accounts'])} token account(s).")
            print("A dev sell alert is offered when this is 0.5% or more.")
    else:
        d = cgsnap.fetch(mint)
        if "--json" in flags:
            print(json.dumps({k: v for k, v in d.items() if k != "trades"}, default=str, indent=2)[:20000]); return
        out = cgsnap.render_html(d) if "--html" in flags else cgsnap.render_text(d)
        print(out or "No snapshot data for this token right now.")
    s = cgsnap.stats()
    print(f"\n[{(time.time() - t) * 1000:.0f} ms, {s['calls']} CoinGecko calls]")


if __name__ == "__main__":
    main()
