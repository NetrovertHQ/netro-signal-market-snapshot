# netro-signal-market-snapshot

Market context for [Netro Signal](https://t.me/netrosignal_bot), the Telegram bot that checks a token before you buy it. Built on the CoinGecko on-chain API and Solana.

When someone checks a Solana token, Netro Signal still gives its usual verdict (Buy, Careful or Skip). Under it, this adds:

- a short **Market snapshot**: liquidity, security, sell pressure, the dev's bag, how far it already ran, and who holds the supply
- a **📈 Why it moved** button: a plain note on what the market data shows about the latest move
- a **🔔 Dev sell alert** button: we watch the dev wallet on chain and message you if they sell

Netro Signal has 1,500+ users. The dev bag, "already ran" and holder lines came straight from things they asked for.

> Status: live now in [@netrosignal_bot](https://t.me/netrosignal_bot) (1,500+ users). Each feature can still be switched off with its own flag.

## Screenshots

Screenshots with real market data from Dec 5, 2026.

| Check card | Why it moved | Dev watch | Dev sell alert |
|---|---|---|---|
| ![](screenshots/check_card.png) | ![](screenshots/why_it_moved.png) | ![](screenshots/dev_watch.png) | ![](screenshots/dev_sell_alert.png) |

The dev sell alert screenshot uses a simulated balance drop on a real token.

## What it shows

```
📊 Market snapshot
💧 $26K in the top pool · pool is 29h old
🔐 No one can mint more · no one can freeze wallets
📈 Last hour: more buying than selling (63% of $8.4K was buys)
⚠️ Dev still holds 16.1%
🚀 Up 44x from its first price · down 43% from its high
👥 Top 10 wallets hold 40% (pools left out) · 1,225 holders
Powered by CoinGecko API
```

Any line with missing or shaky data is left out. The block never guesses.

**Why it moved** lists the price move (5m, 1h, 6h, 24h), volume against normal, buys vs sells, big recent trades, new pools, and wider context (SOL, the whole market, Solana trending pools, CoinGecko top gainers, category volume). Then it says what stands out, or "No clear reason in the data". It never guesses at news.

**Dev sell alert** is offered only when we can read the dev wallet on chain and the dev still holds 0.5% or more. You get a message when the dev's bag drops by a quarter or more, with how much went and what's left. Fully out ends the dev watch. Dev watches last 7 days from the last alert, 5 per user. `/devwatch` lists them with stop buttons.

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env        # add your CoinGecko API key (and a Solana RPC for --dev)
python demo.py JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN          # snapshot
python demo.py <mint> --why                                          # Why it moved
python demo.py <mint> --dev                                          # live dev wallet read
python demo.py <mint> --html                                         # exact Telegram HTML
python -m unittest discover -s tests
```

How it plugs into a bot: [docs/INTEGRATION.md](docs/INTEGRATION.md).

## How the CoinGecko API is used

All calls go to `https://pro-api.coingecko.com/api/v3` with the `x-cg-pro-api-key` header.

| Endpoint | Used for |
|---|---|
| `/onchain/networks/solana/tokens/{mint}/info` | mint and freeze authority, honeypot flag, dev wallet and dev %, holders, launchpad progress, categories |
| `/onchain/networks/solana/tokens/{mint}/pools` | top pool, first pool, price, price change, volume, buy and sell counts |
| `/onchain/networks/solana/tokens/{mint}/top_holders` | top 20 holders with labels, so pool wallets can be left out |
| `/onchain/networks/solana/tokens/{mint}/trades` | sell pressure and big recent trades |
| `/onchain/networks/solana/pools/{pool}/ohlcv/{timeframe}` | price history for "already ran", daily volume for "volume vs normal" |
| `/onchain/networks/solana/wallets/{dev}/trades` | did the dev wallet sell this token (only when the dev looks out, or after a drop) |
| `/onchain/networks/solana/trending_pools`, `/onchain/categories`, `/coins/top_gainers_losers`, `/global`, `/simple/price` | wider market context for Why it moved, shared by all tokens and cached for 10 minutes |

Cost: a fresh snapshot is 5 to 7 calls and is cached for 90 seconds. Why it moved adds 1 call when the card is fresh. The dev watcher uses no CoinGecko calls while it waits, and 1 per alert. Everything has its own rate limiter, a daily cap and a cool-off after repeated errors.

Speed: the snapshot starts at the same moment as the bot's own safety check. The bot waits at most 2.5 seconds for it, then sends the verdict either way. Fresh snapshots took 1.2 to 1.9 seconds in tests.

## How Solana is used

Snapshot, buttons and watcher are Solana only for now. Other chains get the normal card with no extra block or buttons.

CoinGecko's dev holding number can lag on brand-new tokens. In testing it showed 0% for a dev who still held 7.6%, and about 0.1% for devs who had already sold. So we read the dev wallet straight from a Solana RPC node (`getTokenAccountsByOwner`, `getTokenSupply`) and trust that over the API number.

The dev watcher remembers the dev's token accounts and reads them all with `getMultipleAccounts`, 100 accounts per call, every ~75 seconds. It re-lists the dev's accounts every 6 hours. A failed read never triggers an alert.

## What was built from Dec 1, 2026

- **Market snapshot** under every Solana token check: liquidity and pool age, security flags, recent sell pressure, plus three lines our users asked for:
  - **Dev bag now**: how much the dev wallet holds and whether it sold
  - **Already ran**: how far it moved from its first price, and from its high
  - **Holder split**: top 10 wallets with pool wallets left out
- **Live dev balance check** on Solana, added after testing showed CoinGecko's dev number lags on new tokens
- **📈 Why it moved**: a sourced note from market data, with "No clear reason in the data" when nothing stands out, a retry when CoinGecko is slow, and a 2 minute cache
- **🔔 Dev sell alert**: tap to start a dev watch, a background checker with batched on-chain reads, alerts with how much was sold and what's left, auto-stop when the dev is out, 7 day expiry, 5 dev watches per user, and `/devwatch` to see and stop them
- A hard 2.5 second budget, caches, its own rate limits, and a separate on/off flag for each feature
- Hooks into the bot's check paths (paste an address, /check, onboarding) without touching the verdict, alerts or practice trading
- 62 offline tests, plus live runs on an established token, a mid-cap meme, a fresh pump.fun launch, a token whose dev sold and one where the dev still holds

## Attribution

Market data from the [CoinGecko API](https://www.coingecko.com/en/api?utm_source=netrosignal&utm_medium=referral). Every snapshot and note ends with "Powered by CoinGecko API", following the [CoinGecko attribution guide](https://brand.coingecko.com/resources/attribution-guide). Netro Signal is not affiliated with CoinGecko.

Not financial advice. Everything here is information only.

## License

MIT
