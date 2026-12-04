# The Bench: three agents argue every trade

You enter your capital and how much you can lose. The app keeps only trades that fit (cash stocks, stock
options, index options, futures), tests every strategy on every symbol, and then three Gemini agents debate:

1. **Decision Maker** proposes one trade with evidence from the tests and live prices, or says there's no setup.
2. **Betrayer** argues against it: events, time decay, expensive options, thin backtests, price drift, and
   **your own lessons from past losses**.
3. **Judge** decides TAKE, WAIT (with a trigger) or SKIP. Hard risk rules run in code first and cannot be argued past.

You can **pause the debate and ask questions** ("what if I hold for 5 days?"). The numbers are recalculated
before the agents answer. Every call is journaled and scored afterwards, which feeds **lessons** and a
**weekly report** (win rate, average R, Judge lift, Betrayer accuracy, which strategies work).

It connects to **your Angel One account** (free SmartAPI): live prices, option chains with Greeks and OI,
funds, positions, holdings, and **guarded orders** that are only sent after you preview them and type a
confirmation. A **trade manager** watches stops and targets and alerts you in the app and on **Telegram**, and a
**Gemini assistant** (the round button at the bottom right) answers questions about your account and debates.

Everything runs on free tiers: Angel One SmartAPI, Gemini API free tier, Render free web service,
Neon free Postgres, Vercel Hobby, Telegram bots. (Upstox and a demo mode are still supported.)

**What a 10-year F&O risk manager would add, and this app now has:** defined-risk spreads (debit and credit)
chosen by how expensive options are, open-interest analysis (PCR, max pain, call/put walls, futures build-up),
portfolio heat (total open risk) and Greeks, volatility-scaled sizing, a worst-case (gap) check, your real
day P&L from Angel One in the daily loss lock, and no new entries in the first 15 minutes or after 3 pm.
See [docs/COMPARISON.md](docs/COMPARISON.md) for how this compares with other AI trading bots.

```
backend/    FastAPI + LangGraph (deploy to Render)
frontend/   Next.js (deploy to Vercel)
render.yaml Render blueprint for the backend
```

> Not financial advice. The system is built to say no often. Paper trade for at least ~100 logged decisions
> before risking real money, and check the weekly report to see whether the Judge and Betrayer actually help.

---

## 1. Run it on your laptop (5 minutes, no keys needed)

Demo data and offline agents let you see the whole app before you sign up for anything.

```bash
# backend
cd backend
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env                                   # leave DATA_MODE=demo, LLM_MODE=offline
uvicorn app.main:app --reload --port 8000

# frontend (second terminal)
cd frontend
npm install
cp .env.example .env.local                             # NEXT_PUBLIC_API_URL=http://localhost:8000
npm run dev                                            # open http://localhost:3000
```

On the Lessons page, click **Add demo history** to fill six weeks of simulated trades so Lessons and the
Weekly report have data. Run the tests with `cd backend && pytest -q`.

---

## 2. Get the free keys

### Angel One SmartAPI (your demat account: data, account and orders)
1. Log in at **smartapi.angelone.in** with your Angel One client ID, then **Add App**:
   - **App name:** anything, e.g. `TradeAnalysis`.
   - **Redirect URL:** your Vercel URL (e.g. `https://your-app.vercel.app`). The backend logs in with client
     code + MPIN + TOTP, so this URL is never called, but it must be a real `https://` address (localhost is rejected).
   - **Postback URL:** leave blank.
   - **Primary static IP:** the IP your *orders* will come from. Angel One checks it only for place/modify/cancel
     order and GTT calls; quotes, candles, Greeks, funds and positions work from any IP, including Render.
     One IP can be linked to only one client code, and you can change it at most once a calendar week.
     If you only want analysis and alerts, enter your current home IP (search "what is my ip").
2. Copy the **API key** → `ANGEL_API_KEY`.
3. In the SmartAPI dashboard, **enable TOTP** and copy the text secret shown under the QR code → `ANGEL_TOTP_SECRET`.
   The backend generates the 6-digit code itself, so no daily manual login is needed.
4. `ANGEL_CLIENT_CODE` = your Angel One client ID, `ANGEL_MPIN` = your 4-digit MPIN.
5. Set `DATA_MODE=angelone`. Keep `ORDERS_ENABLED=false` until you have tested the whole flow in paper mode.

**Real orders and the static IP.** Since 1 April 2026 Angel One accepts API orders only from the registered static
IP. Render's free plan has no static IP, so from Render the order ticket works in **paper mode only**. To send real
orders, run the backend on a machine with your registered IP (your home PC if your ISP gives a fixed IP, or a small
VPS) and set `ORDERS_ENABLED=true` there. Orders are LIMIT only (market and IOC orders are not allowed for algos),
each one needs a fresh preview plus the typed phrase `PLACE ORDER`, and `MAX_ORDER_VALUE` caps every order.

### Telegram alerts (optional, free)
1. In Telegram, message **@BotFather** → `/newbot` → copy the token → `TELEGRAM_BOT_TOKEN`.
2. Send your new bot any message, then open `https://api.telegram.org/bot<token>/getUpdates` and copy the
   number after `"chat":{"id":` → `TELEGRAM_CHAT_ID`.
3. Use **Account → Test Telegram** in the app to check it.

### Upstox Analytics Token (optional alternative data source)
1. You need an Upstox account. Open **account.upstox.com/developer/apps** and create an app (any name;
   redirect URL `http://127.0.0.1` is fine because the app never places orders).
2. Open the **Analytics** tab and click **Generate Token**, then confirm.
3. Copy the token. It is read-only, free, and valid for one year. Only one can be active per account, so
   generating a new one revokes the old one.

### Gemini API keys (the agents)
1. Go to **aistudio.google.com/apikey** and create a key.
2. Up to four keys are supported (`GEMINI_API_KEY_1` to `_4`). They are tried in order: a key that hits its
   quota rests for about a minute, and an invalid key is skipped. **Keys in the same Google project share one
   quota**, so a second key only adds capacity if it is in a different project. Check Google's terms before
   spreading usage across projects.
3. Default models: `gemini-3.8-flash`, falling back to `gemini-3.5-flash-lite`. Change `GEMINI_MODELS` if
   Google renames them.
4. Free-tier prompts may be used by Google to improve its products, so don't put anything private in your
   symbols or questions.

---

## 3. Create the database (Neon, free, never expires)

Render's free Postgres is deleted after 30 days, so use Neon instead.

1. Sign up at **neon.com** and click **New project**.
   - Name: `bench`. Postgres version: latest. **Region: AWS Asia Pacific (Singapore)**, which is close to India
     and to Render's Singapore region.
2. On the project dashboard, click **Connect**. Choose database `neondb`, role `neondb_owner`, and turn
   **Connection pooling off** (the direct connection is simplest for this app).
3. Copy the connection string. It looks like:
   `postgresql://neondb_owner:XXXX@ep-cool-name-123456.ap-southeast-1.aws.neon.tech/neondb?sslmode=require`
4. That string becomes `DATABASE_URL` on Render. **You don't create any tables yourself.** On first start the
   backend creates its tables (`runs`, `run_events`, `decisions`, `trades`, `lessons`, `calendar_events`,
   `weekly_reports`, `iv_history`, `alerts`, `broker_orders`, `news_items`, `budget_changes`) plus LangGraph's checkpoint tables, which make paused debates survive restarts.

### Access the database
- **In the browser:** Neon dashboard, then **SQL Editor**.
- **From a terminal:** `psql "postgresql://neondb_owner:XXXX@ep-...neon.tech/neondb?sslmode=require"`
- **Desktop app:** DBeaver, TablePlus or pgAdmin. New PostgreSQL connection, paste the same details, SSL = require.

Useful queries:
```sql
-- your journal
select created_at, contract, mode, entry_price, exit_price, pnl, r_multiple from trades order by created_at desc limit 20;
-- every call the agents made, with the scored outcome
select created_at, underlying, decision, decided_by, contract, outcome_r from decisions order by created_at desc limit 30;
-- lessons the Betrayer is checking
select text, n, loss_rate, avg_r, severity, muted from lessons where active order by loss_rate desc;
-- upcoming events you entered
select * from calendar_events where date >= current_date order by date;
```
**Backups:** the free plan has only a limited restore history, so keep your own copy now and then:
`pg_dump "<connection string>" > bench-backup.sql`.

---

## 4. Deploy the backend to Render (free)

1. Push this folder to a GitHub repository.
2. In Render: **New > Blueprint**, pick the repo. Render reads `render.yaml` and creates `bench-backend`
   (free plan, root directory `backend`). Choose the **Singapore** region if asked.
3. Fill in the environment variables it asks for:
   | Variable | Value |
   |---|---|
   | `DATABASE_URL` | your Neon connection string |
   | `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_MPIN`, `ANGEL_TOTP_SECRET` | from step 2 |
   | `ORDERS_ENABLED` | `false` on Render (no static IP there) |
   | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | optional, for alerts on your phone |
   | `GEMINI_API_KEY_1` … `_4` | your Gemini keys (only the first is required) |
   | `FRONTEND_ORIGINS` | your Vercel URL, e.g. `https://bench-yourname.vercel.app` (add after step 5) |
   | `APP_API_KEY` | generated automatically; copy it from the Environment tab |
4. Deploy, then open `https://<your-service>.onrender.com/health`. You should see `"data_mode": "angelone"`, `"broker_live": true`,
   `"llm_mode": "gemini"` and `"database": "postgres"`.

Manual setup instead of the blueprint: New > Web Service, root directory `backend`,
build `pip install -r requirements.txt`, start `uvicorn app.main:app --host 0.0.0.0 --port $PORT`,
health check `/health`, instance type Free, plus the variables above.

**Free-plan notes:** the service sleeps after 15 minutes without traffic and takes about a minute to wake,
so open the app a minute before you need it. It has 512 MB RAM and a small CPU share; three candidates per
run fit comfortably. A paused debate survives the sleep because its state lives in Neon.

---

## 5. Deploy the frontend to Vercel (free Hobby plan)

1. In Vercel: **Add New > Project**, import the same repo.
2. Set **Root Directory** to `frontend`. Framework: Next.js (detected).
3. Add the environment variable `NEXT_PUBLIC_API_URL` = `https://<your-service>.onrender.com` (no trailing slash).
4. Deploy. Copy the Vercel URL into Render's `FRONTEND_ORIGINS` and redeploy the backend.
5. Open the app. The first time, it asks you to **create the admin account** (username, password and the
   `APP_API_KEY` from Render, which proves you own the server). Or set `ADMIN_USERNAME` and `ADMIN_PASSWORD` on Render
   to create it automatically. Then add other users under **your initial (top right) → Users**.

The Hobby plan is for personal, non-commercial use, which fits a personal trading desk.

---

## How it works

| Stage | Where | What happens |
|---|---|---|
| Budget filter | `engine/budget.py`, `engine/sizing.py` | Cost per lot (premium × lot size, margin, or share price), loss at the default stop, lots = min(max loss ÷ risk per lot, capital incl. tolerance ÷ cost per lot). Drops illiquid strikes, wide spreads, delta outside 0.25–0.65, expiries too close or far. |
| Strategy tests | `engine/lab.py`, `backtest.py`, `setups.py`, `context.py`, `option_tests.py` | Six strategies × long/short on 6 years of daily candles (entry next open, ATR stop, 2R target, time stop, costs). Each gets a grade A–D and a verdict: working / weak / not working / too few trades. Plus trend, volatility, gap risk, relative strength, similar past days, implied vs historical move, odds of breakeven and target, time decay, IV vs HV. |
| Angel One | `market/angelone.py`, `market/broker.py` | SmartAPI login with TOTP, instrument master (lot sizes, expiries), candles, FULL quotes with depth and OI, option Greeks (computed locally when Angel has none), OI build-up, charges and margin APIs, funds, positions, holdings, LIMIT orders and GTT stop-losses. |
| Spreads | `engine/spreads.py` | Bull call / bear put (debit) and bull put / bear call (credit) for the setup's direction. Legs picked from the implied move and delta; sized on the defined worst case; fixed exits; odds and expected value from the stock's own history to expiry. Credit spreads are preferred when IV ÷ HV ≥ 1.25. |
| Open interest | `engine/oi.py` | PCR, max pain, call wall, put wall, fresh OI, futures build-up → a bias score the agents must respect. |
| Risk gate | `agents/risk_gate.py` | Max loss, reward:risk (probability of profit for credit spreads), worst case on a gap, portfolio heat, daily loss lock (journal and live Angel One P&L), losing streak, open positions, no doubling up, days to expiry, opening rush and late-day block. |
| Orders | `api/orders.py`, `components/OrderTicket.tsx` | Preview (legs, margin, re-run risk gate, entry zone, market hours) → typed confirmation → LIMIT orders (+ GTT stop). Paper mode records paper orders. |
| Trade manager | `manager.py`, `notify.py` | Every 30 s: stop, target, +1R trail-to-breakeven, time stop, WAIT triggers, daily loss. Alerts in the app and on Telegram; paper trades are closed automatically, real trades only alerted. |
| Account | `api/account.py`, `engine/portfolio.py`, `app/account` | Funds, day P&L vs lock, portfolio heat, Greeks by underlying, positions, holdings, orders. |
| News | `news.py`, `api/news.py`, News & events page | Every 30 minutes (06:00-23:00 IST) searches Google News RSS for India, world and your symbols; Gemini (or keyword rules) rates each headline's impact, direction, symbols and any scheduled date. Dated events go into the calendar, recent high/medium headlines go to the agents, and high-impact news touching an open trade raises an alert. Headlines and links only. |
| Budget edits | `POST /runs/{id}/budget`, `graph.py` (`apply_budget`) | Change capital, max loss, target, stretch or holding period while the debate runs. Applied before the next agent turn (at once when paused); the current proposal is re-sized, and if it no longer fits it ends as "No trade". Finished debates re-run with the new budget. |
| Logins and users | `auth.py`, `contexts.py`, `api/users.py`, `/login`, `/settings`, `/admin` | Username + password (PBKDF2 hashes, signed 14-day sessions). The admin adds users; nobody can sign up alone. Every user has their own debates, journal, lessons, alerts, Telegram chat and Angel One keys (encrypted with `SECRET_KEY`, checked by a test login before saving). Users without keys get demo data and a paper account. Shared: the events calendar, web news and GIFT Nifty. |
| GIFT Nifty | `market/giftnifty.py`, tile in the top strip | Level and implied Nifty gap at the open. From a JSON feed you're allowed to use (`GIFT_NIFTY_URL` + `GIFT_NIFTY_FIELD`) or typed in (click the tile). Angel One's API has no NSE IX data. Agents see it before the open; the Betrayer objects to a 0.7%+ gap against the trade. |
| Assistant | `api/assistant.py`, `components/Assistant.tsx` | Gemini chat with your live app data (account, open trades, last debate, lessons, prices of symbols you mention). Never places orders. |
| Live prices | `market/live.py` | Polls LTP every 2 s (spreads priced from both legs) for everything being debated. Every agent turn starts with a fresh snapshot, and the screen shows what each agent saw. |
| Debate | `agents/graph.py`, `brains.py`, `prompts.py` | LangGraph state machine. Decision Maker, then verifier (cited numbers must match the report; sizing and expected value recomputed in code at the live price), Betrayer (lessons auto-added), rebuttal for fatal points, risk gate, Judge. |
| Pause and ask | `graph.py` (`interrupt`), `agents/whatif.py` | Pause before any turn (and automatically before the verdict). Questions about hold days, risk %, stop %, target R or capital are recalculated before the agents answer. |
| Gemini fallback | `agents/llm.py` | Up to 4 keys × 2 models. Quota errors rest a key; mid-stream failures clear the lane and retry. |
| Lessons | `learning/lessons.py`, `tags.py` | Tags every trade (strategy, setup, event before results, days to expiry, IV rich, trend, override…). A tag pattern with ≥4 trades, ≥70% losses and negative R becomes a lesson; strong ones are fatal. |
| Weekly report | `learning/report.py`, `outcomes.py` | Scores every proposal after its holding period using 15-minute candles, then reports win rate, average R, Judge lift, skip saves, Betrayer accuracy by category, strategy table and calibration. |

**Events calendar:** results dates aren't in the free data, so add the ones you care about on the
Events calendar page. The Betrayer checks them, and lessons learn patterns like "buying calls the day before results".

**Rules you can change** (environment variables): `DAILY_LOSS_LIMIT_PCT` (3), `MAX_CONSECUTIVE_LOSSES_PER_DAY` (2),
`MAX_OPEN_POSITIONS` (3), `MIN_REWARD_RISK` (1.8), `OPTION_STOP_PCT` (30), `TARGET_R` (2), `HISTORY_YEARS` (6),
`MAX_PORTFOLIO_HEAT_PCT` (6), `MAX_WORST_CASE_PCT` (5), `AVOID_FIRST_MINUTES` (15), `NO_NEW_TRADES_AFTER` (15:00),
`VOLATILITY_SIZING` (true), `HIGH_VOL_SIZE_FACTOR` (0.5), `ENABLE_SPREADS` (true), `CREDIT_SPREAD_IV_HV` (1.25),
`CREDIT_MIN_POP` (0.60), `MAX_ORDER_VALUE` (200000), `NEWS_ENABLED` (true), `NEWS_REFRESH_MINUTES` (30),
`NEWS_SYMBOLS_MAX` (12), `UNIVERSE`, `TOP_N`. See `backend/.env.example`.

**Known limits:** NSE holidays are not modelled in day counts; IV percentile appears after about 60 trading days
of logged IV; spread outcomes are replayed from leg closes (spread highs and lows can't be combined); Angel One's
option Greeks cover live contracts only (the app computes the rest). Real orders need the static IP registered
with Angel One and `ORDERS_ENABLED=true`. Nothing here predicts the market: the edge, if any, comes from saying
no often, sizing small and cutting losses on time.
