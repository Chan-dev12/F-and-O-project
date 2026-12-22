# The Bench: AI-Assisted F&O Trading Desk

**The Bench** is a decision-support platform for Indian equity derivatives (NSE F&O). It turns a trader's budget into a short list of trades that fit, backs each one with quantitative evidence, and puts every proposal through a structured debate between three AI agents before giving a verdict.

It connects to an **Angel One** demat account through the SmartAPI for live market data, account details and optional guarded orders. It sends alerts to **Telegram** and runs on free-tier infrastructure (Render, Vercel, Neon, Gemini).

> **Disclaimer:** This software is for research and education. It is not investment advice and makes no guarantee of profit. Derivatives trading carries a high risk of loss. Paper-trade first, and only risk capital you can afford to lose.

---

## Table of contents

1. [Key capabilities](#key-capabilities)
2. [How a decision is made](#how-a-decision-is-made)
3. [Architecture](#architecture)
4. [Technology stack](#technology-stack)
5. [Quick start (local, no keys)](#quick-start-local-no-keys)
6. [Configuration](#configuration)
7. [Deployment](#deployment)
8. [Using the application](#using-the-application)
9. [Risk controls](#risk-controls)
10. [Project structure](#project-structure)
11. [Testing](#testing)
12. [Known limitations](#known-limitations)

---

## Key capabilities

### Trade discovery
- **Budget-first filtering.** Only trades that fit your capital, maximum loss per trade and lot sizes are considered: index options, stock options, futures, cash equity and defined-risk spreads.
- **Best contracts for your target.** Every contract that fits is ranked by its estimated chance of reaching your profit target before its stop within your holding period. The estimate comes from 1,500 simulated price paths, calibrated to each underlying's own volatility and trend.
- **Strategy laboratory.** Nine strategies, each in a long and a short version, are backtested on up to 6 years of daily data per symbol. Three of them are chart-pattern strategies: classic patterns, reversal candles, and "look-alike" historical charts. Each strategy is graded A–D with an out-of-sample verdict.
- **Market context.** The app reads:
  - trend, volatility regime and gap risk;
  - strength relative to Nifty;
  - similar past days;
  - implied vs. historical volatility;
  - open-interest positioning: PCR, max pain, call/put walls and futures build-up.

### The three-agent debate
- **Decision Maker** proposes a single trade with cited evidence, or declines.
- **Betrayer** argues against it, using events, time decay, option pricing, sample sizes and your own historical mistakes.
- **Judge** returns **TAKE**, **WAIT** (with an explicit trigger) or **SKIP**.
- Hard risk rules run in code before the Judge and cannot be argued past. Every number an agent cites is verified against the data.
- You can pause the debate at any point and ask "what if" questions. The figures are recalculated before the agents answer.

### Single-contract analysis ("Analyze a call")
Search any option, for example `NIFTY 27000 CE 29 DEC`. Suggestions appear as you type, and every listed expiry is available. The analysis includes:
- **An executable plan:** LIMIT entry range, stop, two targets and an exit time.
- **Probabilities:** the chance of reaching target or stop, and the cost of time decay.
- **Contract details:** the option Greeks, moneyness, breakeven and liquidity.
- **Chart context:** chart patterns and look-alike historical charts.
- **News impact:**
  - a news "tilt" built from recent headlines, weighted by impact, freshness and relevance;
  - the probability that the premium is higher at exit, with and without news;
  - upcoming events with their typical moves.
- **Interactive candlestick charts** for the index, stock or option, with plan levels overlaid.
- **One-click paper trading** with automatic exits.

### Autopilot
Each morning you set **capital, stop loss % and target %** (both as a share of capital) on the *Autopilot* page. With no numbers for a day, it skips that day.
1. **Picks** (9:30, again at 11:30 and 13:30 while it has room for more trades): the same engine as *Calls for your capital*. Each call fits the capital and max loss, has a chance of reaching the target before the stop, and makes money on average after charges. Names with an open position, or with results, RBI, Fed or Budget inside the hold, are left out.
2. **Chart** (each completed 15-minute bar): reads support and resistance (daily and 15-minute swings, previous day high/low/close, OI walls), **fair value gaps** and **volume**. For an index it uses the futures' volume. It enters only on a breakout with volume, or on a defended pullback into support or an FVG. It waits when a level sits between price and the target.
3. **AI review**: Gemini weighs the budget, news, market type (trend and volatility of the stock and Nifty) and the chart, then says take or skip. It can only veto. Without Gemini, the same checks run as plain rules.
4. **Guardrails**: trades per day, open positions, last entry time, a pause switch, and the full risk gate.
- **Paper first.** Real orders unlock only after 30 autopilot paper trades on live data that made money after charges. Demo-data trades don't count. You then switch to Real yourself, which needs Angel One, *Allow real orders*, and a server on the static IP registered with Angel One.
- **Real orders.** LIMIT entry; the fill is read back from the order book; unfilled orders are cancelled after 10 minutes. A GTT stop-loss is placed after the fill. The autopilot sells with a LIMIT order at the target or on the exit date, after checking the position is still there.

**Keep the backend awake (free Render plan).** Render puts a free backend to sleep after 15 minutes without visitors, and the next visit waits about a minute while it wakes up. While it sleeps, the autopilot, Auto watch, the trade manager and the market wrap don't run. The *Keep the backend awake* GitHub Action (`.github/workflows/keep-awake.yml`) pings `/health` every 10 minutes, day and night. To turn it on, add a repository variable `BACKEND_URL` (Settings → Secrets and variables → Actions → Variables) set to your backend's address. Render gives each workspace 750 free instance hours a month, and one service awake all month uses 720–744 of them. This only fits if it is your **only** free web service on Render: if the hours run out, Render suspends your free services until the next month. In that case, switch the cron line to market hours only, as noted in the workflow file. After the close, the background jobs do their end-of-day work once, so the server doesn't keep the database awake at night.

### Daily market wrap (News tab + Telegram)
Every weekday at 3:40 pm the backend writes up the day: what Nifty, Bank Nifty and Fin Nifty did, and when the high and low came. It covers what pushed the market up or down: breadth, sectors, top and bottom stocks, India VIX and today's news. Then it gives an outlook for tomorrow:
- how Nifty did on the day after past days like today (same direction, similar size, similar close), against all days;
- the likely range from a typical day's move;
- support and resistance, and the Nifty option writers' walls (PCR, max pain).

Every number is computed in code. Gemini only writes it up in plain words; without Gemini, the same facts are written up by rules. It appears at the top of *News & events*, where you can also press *Build now* for "so far" during the day. It is sent to every linked Telegram chat; each user can turn that off there. Set `MARKET_WRAP_ENABLED=false` to switch it off.

### NSE data (official MCP servers)
NSE runs free MCP servers with no login or key. `bhavcopy` has about 5 years of end-of-day cash-market data: history, breadth, top movers, corporate actions. `live` has a cash-market snapshot 1–3 minutes behind. They have **no F&O data**, so Angel One stays the app's market data. NSE's terms allow the data for information and education only, not real-time trading or commercial use, so nothing that times or places a trade reads it. The backend talks to them directly (`app/market/nse_mcp.py`) and matches arguments to each tool's published input schema at call time, because NSE says tool names and schemas may change. If NSE can't be reached, callers get nothing and carry on, and the client waits 30 minutes before trying again. NSE blocks some regions outside India, so check from **My settings → NSE data → Check connection**, which also lists the tools found. `NSE_MCP_ENABLED=false` switches it off. Demo data never uses it.

### Automation and alerts
- **Auto watch.** Three times a day (9:25, 11:30, 13:30) the app picks the best contracts for your saved budget. For each one it sets an entry price slightly below the market, with stop and target. It sends the list to Telegram, then an **"Entry now"** alert when a premium reaches its entry zone.
- **Momentum scanner.** Every minute during market hours it watches near-the-money options. It alerts on unusual premium spikes that have real traded volume behind them, and explains the likely cause: stock news, market news or price action. A **9:20 opening report** summarises gaps and the biggest gainers.
- **Trade manager.** It monitors open trades for stop, target, trailing to breakeven and time exits. Paper trades are closed automatically; real trades are alerted only.
- **Telegram integration.**
  - One-tap linking from *My settings*.
  - Debate results, entry alerts, risk alerts and high-impact news, each routed to the right user's chat.

### Learning loop
- Every decision is journaled and scored after its holding period.
- Repeated losing patterns become **lessons**, which the Betrayer enforces in later debates.
- A **weekly report** measures win rate, average R (profit as a multiple of planned risk), Judge lift, Betrayer accuracy and per-strategy performance.

### Platform
- **Multi-user.** Admin-managed accounts, each with isolated data, its own Telegram chat and its own Angel One credentials (encrypted at rest).
- **Guarded live orders.** Every order has a preview, a re-run of the risk checks, a typed confirmation and a value cap. Orders are LIMIT only, and live trading is off by default and switched on per user.
- **Gemini assistant** with read-only access to your account and debates.
- **Fast start-up.** Instrument lists and price history are cached daily and pre-loaded in the background, and API rate limits are respected automatically.

---

## How a decision is made

```mermaid
flowchart LR
    A[Your budget<br/>capital · max loss · target · hold] --> B[Budget filter<br/>lots, liquidity, delta, spread]
    B --> C[Target odds<br/>Monte Carlo per contract]
    B --> D[Strategy lab<br/>backtests · context · OI]
    D --> E[Decision Maker]
    E --> F[Verifier<br/>numbers re-checked in code]
    F --> G[Betrayer<br/>+ your lessons]
    G --> H[Risk gate<br/>hard rules]
    H --> I[Judge<br/>TAKE · WAIT · SKIP]
    C --> J[Best contracts<br/>for your target]
    I --> K[Journal → Lessons → Weekly report]
```

---

## Architecture

```mermaid
flowchart TB
    subgraph Client
        UI[Next.js web app<br/>Vercel]
        TG[Telegram]
    end
    subgraph Server[FastAPI backend · Render]
        API[REST API + auth]
        LG[LangGraph debate engine]
        ENG[Quant engine<br/>budget · backtests · odds · OI · patterns]
        BG[Background services<br/>trade manager · momentum scanner · auto watch · news · warm-up]
    end
    DB[(Neon Postgres)]
    AO[Angel One SmartAPI]
    GM[Gemini API]
    NEWS[Google News RSS]

    UI <--> API
    API --> LG --> ENG
    API --> ENG
    BG --> ENG
    LG --> GM
    ENG --> AO
    BG --> AO
    BG --> NEWS
    BG --> TG
    API <--> DB
    LG <--> DB
```

---

## Technology stack

| Layer | Technology |
|---|---|
| Frontend | Next.js 16, React 19, TypeScript, server-sent events for live debate streaming |
| Backend | Python 3.13, FastAPI, LangGraph (state machine with pause/resume), SQLAlchemy |
| Quant engine | pandas, NumPy; Black-Scholes pricing, vectorised Monte Carlo, walk-forward backtests |
| AI | Google Gemini (multi-key, multi-model fallback); a rule-based offline mode needs no keys |
| Market data and broker | Angel One SmartAPI (quotes, depth, OI, Greeks, candles, funds, positions, orders); Upstox and a demo data mode are also supported |
| Database | PostgreSQL (Neon) in production, SQLite locally; LangGraph checkpoints stored in Postgres |
| Hosting | Render (backend), Vercel (frontend) |
| Notifications | Telegram Bot API |

---

## Quick start (local, no keys)

The demo data mode and offline agents let you explore the whole application without any accounts.

**Prerequisites:** Python 3.11+ and Node.js 20+.

```bash
# Backend
cd backend
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env                                  # DATA_MODE=demo, LLM_MODE=offline
uvicorn app.main:app --reload --port 8000

# Frontend (second terminal)
cd frontend
npm install
cp .env.example .env.local                            # NEXT_PUBLIC_API_URL=http://localhost:8000
npm run dev                                           # http://localhost:3000
```

On first launch you are asked to create the admin account. To fill the Lessons and Weekly report pages with simulated history, click **Lessons → Add demo history**.

---

## Configuration

All settings are environment variables. The full list is in `backend/.env.example`. The most important ones:

### Core

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres connection string (Neon). **Required in production.** Without it, data is stored in a temporary file that is erased on every redeploy. |
| `SECRET_KEY` | Signs sessions and encrypts stored broker keys. |
| `APP_API_KEY` | Master key; used once to create the admin account. |
| `ADMIN_USERNAME`, `ADMIN_PASSWORD` | Optional. Creates the admin automatically on start-up. |
| `FRONTEND_ORIGINS` | Your Vercel URL(s), comma-separated (CORS). |
| `DATA_MODE` | `angelone`, `upstox` or `demo`. |
| `LLM_MODE` | `gemini` or `offline`. |

### Angel One

| Variable | Purpose |
|---|---|
| `ANGEL_API_KEY` | SmartAPI app key. |
| `ANGEL_CLIENT_CODE`, `ANGEL_MPIN` | Your client ID and MPIN. |
| `ANGEL_TOTP_SECRET` | TOTP secret; the server generates the login codes itself. |
| `ORDERS_ENABLED` | `false` by default. Real orders also require each user to opt in. |
| `MAX_ORDER_VALUE` | Hard cap per order (default ₹2,00,000). |

### AI and notifications

| Variable | Purpose |
|---|---|
| `GEMINI_API_KEY_1` … `_4` | Up to four keys, tried in order with automatic quota fallback. |
| `GEMINI_MODELS` | Models in order of preference (default `gemini-3.8-flash,gemini-3.5-flash-lite`). |
| `TELEGRAM_BOT_TOKEN` | Full token from @BotFather, in the form `1234567890:AAF…`. Each user links their own chat in the app. |

### Feature switches and tuning

| Variable | Default | Purpose |
|---|---|---|
| `AUTOWATCH_ENABLED` | `true` | Daily watch lists and entry alerts (each user switches it on in the app). |
| `NSE_MCP_ENABLED` | `true` | Use NSE's official MCP servers for informational data (not used with demo data). |
| `MARKET_WRAP_ENABLED` | `true` | Daily market wrap after the close (News tab and Telegram). |
| `AUTOPILOT_ENABLED` | `true` | Daily autopilot engine (each user switches it on and sets each day's numbers). |
| `AUTOPILOT_UNLOCK_TRADES` | `30` | Closed autopilot paper trades, in profit after charges, needed before real orders. |
| `AUTOPILOT_LAST_ENTRY` | `14:30` | No new autopilot entries after this time (IST). |
| `AUTOPILOT_ORDER_MINUTES` | `10` | An unfilled real entry order is cancelled after this many minutes. |
| `MOMENTUM_ENABLED` | `true` | Premium-spike scanner and 9:20 opening report. |
| `MOMENTUM_MIN_PCT_5M` / `_15M` | `15` / `25` | Spike thresholds (% premium change in about 5 or 15 minutes). |
| `NEWS_ENABLED` | `true` | Headline collection and classification. |
| `WARMUP_ON_START` | `true` | Pre-load instruments and price history after start-up. |
| `UNIVERSE` | 10 liquid F&O stocks | Default symbols to scan. |
| `HISTORY_YEARS` | `6` | Backtest history length. |

Risk-rule variables are listed under [Risk controls](#risk-controls).

---

## Deployment

### 1. Database: Neon (free)
1. Create a project at **neon.tech**, choosing the region nearest your backend (for example AWS Singapore).
2. **Connect** → turn **Connection pooling off** → copy the connection string.
3. Use it as `DATABASE_URL` on Render. Tables are created and migrated automatically on start-up.

### 2. Backend: Render
1. **New → Blueprint** and select this repository. `render.yaml` defines the `bench-backend` service, with root directory `backend`.
2. Set the environment variables from [Configuration](#configuration).
3. Deploy and open `https://<service>.onrender.com/health`. Check that it reports `"database": "postgres"` and the expected `data_mode`. When the background pre-load has finished, `warm_up.state` shows `done`.

> Render's free plan sleeps after 15 minutes of inactivity, and the first request then takes 30–60 seconds. Either schedule a free uptime ping to `/health` every 10 minutes (for example with cron-job.org), or use a paid instance. A paid instance also needs no wake-up and has more CPU and memory.

### 3. Frontend: Vercel
1. **Add New → Project**, import the repository and set **Root Directory** to `frontend`.
2. Add `NEXT_PUBLIC_API_URL=https://<service>.onrender.com`, with no trailing slash.
3. Deploy, then add the Vercel URL to `FRONTEND_ORIGINS` on Render and redeploy the backend.

### 4. Angel One SmartAPI
1. At **smartapi.angelone.in**, create an app.
   - Redirect URL: your Vercel URL.
   - Static IP: the IP real orders will come from.
2. Enable TOTP and copy the text secret into `ANGEL_TOTP_SECRET`.
3. Market data, account details and alerts work from any IP. **Real orders are accepted only from the registered static IP.** Render's free plan has no static IP, so live order placement requires a host that has one. Paper trading works everywhere.

### 5. Telegram
1. Create a bot with **@BotFather** (`/newbot`). Copy the **entire** token, including the number before the colon, into `TELEGRAM_BOT_TOKEN`.
2. Each user opens **My settings → Telegram → Connect Telegram** and presses **Start** in the bot. The chat ID is saved automatically and a test message is sent.

---

## Using the application

| Page | What it does |
|---|---|
| **Explore** (home) | Auto watch settings and today's watch list; start a debate with your budget. |
| **Run** | Best contracts for your target; budget filter results; live debate with pause/ask and budget edits; final call with an order line, paper trade or guarded live order. |
| **Analyze a call** | Full analysis of any single option, including news impact, charts and paper trading. |
| **Account** | Funds, day P&L against the loss limit, portfolio heat and Greeks, positions, holdings, orders. |
| **Journal** | Paper and real trades with P&L and R multiple. |
| **Lessons** | Patterns mined from your losses, which the Betrayer enforces. |
| **Report** | Weekly performance and how much the agents add. |
| **News & events** | Classified headlines, the event calendar and live momentum movers. |
| **My settings** | Angel One keys, Telegram, momentum alerts, real-order permission, time zone, password. |

---

## Risk controls

Risk rules are enforced in code and cannot be overridden by the agents:

| Rule | Variable (default) |
|---|---|
| Daily loss lock (journal and live broker P&L) | `DAILY_LOSS_LIMIT_PCT` (3%) |
| Consecutive-loss stop | `MAX_CONSECUTIVE_LOSSES_PER_DAY` (2) |
| Maximum open positions | `MAX_OPEN_POSITIONS` (3) |
| Minimum reward-to-risk | `MIN_REWARD_RISK` (1.8) |
| Option stop distance | `OPTION_STOP_PCT` (30%) |
| Profit target as a multiple of risk | `TARGET_R` (2) |
| Total open risk ("portfolio heat") | `MAX_PORTFOLIO_HEAT_PCT` (6%) |
| Worst-case gap loss | `MAX_WORST_CASE_PCT` (5%) |
| No entries in the opening rush or late in the day | `AVOID_FIRST_MINUTES` (15), `NO_NEW_TRADES_AFTER` (15:00) |
| Smaller positions in high volatility | `VOLATILITY_SIZING` (true), `HIGH_VOL_SIZE_FACTOR` (0.5) |
| Order value cap, LIMIT orders only, typed confirmation | `MAX_ORDER_VALUE`, `ORDER_CONFIRM_PHRASE` |

---

## Project structure

```
backend/
  app/
    agents/       LangGraph debate: graph, prompts, verifier, risk gate, what-if, LLM pool
    api/          REST endpoints: runs, analysis, account, orders, news, users, assistant
    engine/       Quant core: budget filter, backtests, setups, chart patterns, option tests,
                  spreads, OI, pricing, target odds, news impact, single-call analyzer
    learning/     Trade tagging, lessons, outcome scoring, weekly report
    market/       Angel One / Upstox / demo data adapters, broker, live prices, GIFT Nifty
    autowatch.py  Daily watch lists and entry alerts
    scanner.py    Momentum scanner and opening report
    manager.py    Trade manager (stops, targets, trailing, time exits)
    news.py       Headline collection and classification
    notify.py     Alerts and Telegram
  tests/          Pytest suite (demo data, fake broker; no network)
frontend/
  app/            Pages: explore, runs, analyze, account, journal, lessons, report,
                  news & events, settings, admin, login
  components/     Shell, charts, order ticket, assistant, auto watch, movers
docs/             Background notes and comparisons
render.yaml       Render blueprint for the backend
```

---

## Testing

```bash
cd backend
pytest -q
```

The suite runs fully offline, against demo market data and a fake Angel One client. It covers:
- budget sizing, backtests and pattern look-ahead safety;
- probability models;
- the full debate flow, including pause and resume;
- broker adapters, order guards and multi-user isolation;
- news, alerts and Telegram linking;
- auto watch and the momentum scanner.

Frontend type checking and the production build: `cd frontend && npx tsc --noEmit && npm run build`.

---

## Known limitations

- **Probabilities are estimates** from historical price behaviour. They do not predict news shocks or regime changes.
- **Live orders** require Angel One's registered static IP and `ORDERS_ENABLED=true`. The free Render tier supports paper trading only.
- **NSE holidays** are not modelled in day counts. The IV percentile becomes available after about 60 trading days of logged data.
- **Company results dates** are not in the free data feeds. Add them on the News & events calendar so the agents can account for them.
- **Free-tier hosting** has a cold-start delay and limited CPU. See [Deployment](#deployment) for mitigations.

---

*Built for disciplined, evidence-based trading. The system is designed to say "no trade" often, size positions conservatively and cut losses on time.*
