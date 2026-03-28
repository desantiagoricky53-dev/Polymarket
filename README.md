# Prediction Market AI Sniper

Automated trading bot for **Polymarket** and **Kalshi** prediction markets. Uses Claude to estimate event probabilities, identifies mispriced markets, and executes trades via each platform's API. Includes a Streamlit dashboard and cross-platform arbitrage detection.

**Starts in dry-run mode. No real money trades until you set `DRY_RUN=false`.**

## Disclaimer

This bot uses an LLM to estimate probabilities. Claude has a training data cutoff, cannot access live news, and has no informational edge over prediction markets that aggregate thousands of informed participants with money at stake.

Real-world bot operators have reported: tokens impossible to sell on Polymarket (neg-risk markets — this bot filters them out), FOK orders silently failing on thin books, taker fees eating margins (~1.56% on Polymarket as of 2026, 0% on Kalshi), and edges that vanish in seconds.

This is a research tool. You will likely lose money running it live.

## Architecture

```
bot.py                     Main loop — iterates over enabled exchanges
├── exchange_base.py       Abstract Exchange + MarketInfo + OrderResult
├── exchange_polymarket.py Gamma API (discovery) + py-clob-client (CLOB trading)
├── exchange_kalshi.py     Kalshi REST v2 + kalshi-python SDK (RSA-PSS auth)
├── ai_predictor.py        Claude probability estimation (shared)
├── risk_manager.py        Half-Kelly sizing, stop-loss, exposure limits (shared)
├── arbitrage.py           Cross-platform price gap detection
├── telegram_alerts.py     Optional notifications
├── state_store.py         Redis / in-memory state for dashboard
└── config.py              Environment variable loading

dashboard.py               Streamlit UI — positions, PnL, arb opportunities
```

## Platform Differences

| | Polymarket | Kalshi |
|---|---|---|
| Auth | EIP-712 wallet sigs (Polygon) | RSA-PSS signed REST |
| Settlement | USDC on Polygon | USD fiat |
| Fees (2026) | ~1.56% taker | 0% |
| APIs | Gamma + CLOB + Data | Single REST v2 |
| Market IDs | condition_id + token_ids | ticker |
| Demo env | None | demo-api.kalshi.co |
| Regulation | Unregulated | CFTC regulated |
| Neg-risk tokens | Yes (filtered) | N/A |

The bot abstracts these away — the core logic (scan → predict → size → trade → monitor) is identical regardless of platform.

## Setup

### 1. Configure

```bash
git clone https://github.com/<you>/polymarket-ai-sniper.git
cd polymarket-ai-sniper
cp .env.example .env
```

Edit `.env`:

**For Polymarket:**
- `POLY_PRIVATE_KEY` — Export from Polymarket Settings > Cash > ⋯ > Export Private Key. Remove `0x` prefix.
- `POLY_FUNDER_ADDRESS` — Your Polymarket wallet address.
- `POLY_SIGNATURE_TYPE` — `0` MetaMask, `1` Email/Magic, `2` Gnosis Safe.

**For Kalshi:**
- `KALSHI_API_KEY_ID` — From Kalshi Settings > API > Create New API Key.
- `KALSHI_PRIVATE_KEY_PATH` — Path to the downloaded `.pem` file.
- `KALSHI_HOST` — Use `https://demo-api.kalshi.co/trade-api/v2` for testing, `https://api.elections.kalshi.com/trade-api/v2` for production.

**For both:**
- `ANTHROPIC_API_KEY` — From console.anthropic.com.
- `ENABLED_EXCHANGES` — `polymarket`, `kalshi`, or `polymarket,kalshi`.

### 2. Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Polymarket only (default)
python bot.py

# Kalshi only
ENABLED_EXCHANGES=kalshi python bot.py

# Both simultaneously
ENABLED_EXCHANGES=polymarket,kalshi python bot.py
```

### 3. Run with Docker

```bash
docker compose build
docker compose up -d
```

Services: **redis** (state), **bot** (trading loop), **dashboard** (port 8501).

```bash
docker compose logs -f bot      # Watch the bot
open http://localhost:8501       # Dashboard
```

### 4. Go live

```env
DRY_RUN=false
MAX_BET_SIZE=5
MAX_TOTAL_EXPOSURE=25
```

Start small. Monitor via dashboard and Telegram.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `ENABLED_EXCHANGES` | `polymarket` | Which platforms: `polymarket`, `kalshi`, or both |
| `DRY_RUN` | `true` | Log trades without executing |
| `MAX_BET_SIZE` | `10` | Max USD per trade |
| `MAX_TOTAL_EXPOSURE` | `100` | Max USD across all positions |
| `MIN_EDGE` | `0.08` | Min AI-vs-market probability gap |
| `SCAN_LIMIT` | `50` | Markets to scan per cycle |
| `SCAN_INTERVAL` | `120` | Seconds between cycles |
| `STOP_LOSS` | `0.15` | Exit if position drops 15% |

## How It Works

1. **Scan** — Fetches active markets from each enabled exchange (Gamma API for Polymarket, REST v2 for Kalshi). Filters out neg-risk markets (Polymarket) and extreme prices.

2. **Predict** — Sends each market question to Claude, which returns a probability estimate.

3. **Edge** — Computes `edge = |AI_prob - market_prob|`. Only trades above `MIN_EDGE`.

4. **Size** — Half-Kelly criterion, capped at `MAX_BET_SIZE`. Conservative — halves expected growth to reduce variance.

5. **Risk Check** — Verifies total exposure limit won't be exceeded.

6. **Execute** — Polymarket: FOK market order, GTC limit fallback. Kalshi: limit order via SDK.

7. **Monitor** — Each cycle checks positions for stop-loss exits.

8. **Cross-Platform Arb** — When both exchanges are enabled, fuzzy-matches markets by question text and alerts on price gaps > 5%.

## Cross-Platform Arbitrage

When `ENABLED_EXCHANGES=polymarket,kalshi`, the bot detects markets that exist on both platforms with different prices. Because the platforms settle in different currencies (USDC vs USD) with different mechanisms, automated execution of cross-platform arbs is risky — the bot alerts on opportunities but doesn't auto-execute them.

## Limitations

- **Claude has no live data** — For fast-moving events, markets are better informed.
- **No backtesting framework** — Run dry-run and evaluate before going live.
- **Binary markets only** (Polymarket) — Avoids unsellable token problem.
- **Kalshi liquidity** — Often thinner than Polymarket, wider spreads.
- **Cross-platform arb** — Detection only; execution across USDC/USD settlement systems is complex.

## Deployment

GitHub Actions workflow SSHes to your server on push to `main`. Set these repo secrets:
`SERVER_IP`, `SERVER_USER`, `SERVER_SSH_KEY`, `SERVER_SSH_PORT`.

The `.env` and `.pem` files must already exist on the server — never committed to git.

## License

MIT
