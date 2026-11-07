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

Everything runs on free tiers: Upstox Analytics Token, Gemini API free tier, Render free web service,
Neon free Postgres, Vercel Hobby.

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

### Upstox Analytics Token (market data)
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
   `weekly_reports`, `iv_history`) plus LangGraph's checkpoint tables, which make paused debates survive restarts.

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
   | `UPSTOX_ANALYTICS_TOKEN` | the Upstox token |
   | `GEMINI_API_KEY_1` … `_4` | your Gemini keys (only the first is required) |
   | `FRONTEND_ORIGINS` | your Vercel URL, e.g. `https://bench-yourname.vercel.app` (add after step 5) |
   | `APP_API_KEY` | generated automatically; copy it from the Environment tab |
4. Deploy, then open `https://<your-service>.onrender.com/health`. You should see `"data_mode": "upstox"`,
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
5. Open the app, click **Settings** in the sidebar, and paste the `APP_API_KEY` from Render. It's stored in that
   browser only.

The Hobby plan is for personal, non-commercial use, which fits a personal trading desk.

---

## How it works

| Stage | Where | What happens |
|---|---|---|
| Budget filter | `engine/budget.py`, `engine/sizing.py` | Cost per lot (premium × lot size, margin, or share price), loss at the default stop, lots = min(max loss ÷ risk per lot, capital incl. tolerance ÷ cost per lot). Drops illiquid strikes, wide spreads, delta outside 0.25–0.65, expiries too close or far. |
| Strategy tests | `engine/lab.py`, `backtest.py`, `setups.py`, `context.py`, `option_tests.py` | Six strategies × long/short on 6 years of daily candles (entry next open, ATR stop, 2R target, time stop, costs). Each gets a grade A–D and a verdict: working / weak / not working / too few trades. Plus trend, volatility, gap risk, relative strength, similar past days, implied vs historical move, odds of breakeven and target, time decay, IV vs HV. |
| Live prices | `market/live.py` | Polls Upstox LTP every 2 s for everything being debated. Every agent turn starts with a fresh snapshot, and the screen shows what each agent saw. |
| Debate | `agents/graph.py`, `brains.py`, `prompts.py` | LangGraph state machine. Decision Maker, then verifier (cited numbers must match the report; sizing and expected value recomputed in code at the live price), Betrayer (lessons auto-added), rebuttal for fatal points, risk gate, Judge. |
| Pause and ask | `graph.py` (`interrupt`), `agents/whatif.py` | Pause before any turn (and automatically before the verdict). Questions about hold days, risk %, stop %, target R or capital are recalculated before the agents answer. |
| Gemini fallback | `agents/llm.py` | Up to 4 keys × 2 models. Quota errors rest a key; mid-stream failures clear the lane and retry. |
| Lessons | `learning/lessons.py`, `tags.py` | Tags every trade (strategy, setup, event before results, days to expiry, IV rich, trend, override…). A tag pattern with ≥4 trades, ≥70% losses and negative R becomes a lesson; strong ones are fatal. |
| Weekly report | `learning/report.py`, `outcomes.py` | Scores every proposal after its holding period using 15-minute candles, then reports win rate, average R, Judge lift, skip saves, Betrayer accuracy by category, strategy table and calibration. |

**Events calendar:** results dates aren't in the free data, so add the ones you care about on the
Events calendar page. The Betrayer checks them, and lessons learn patterns like "buying calls the day before results".

**Rules you can change** (environment variables): `DAILY_LOSS_LIMIT_PCT` (3), `MAX_CONSECUTIVE_LOSSES_PER_DAY` (2),
`MAX_OPEN_POSITIONS` (3), `MIN_REWARD_RISK` (1.8), `OPTION_STOP_PCT` (30), `TARGET_R` (2), `HISTORY_YEARS` (6),
`UNIVERSE`, `TOP_N`.

**Known limits:** futures margin is an estimate (the margin calculator isn't available to the read-only token),
NSE holidays are not modelled in day counts, and IV percentile only appears after about 60 trading days of IV
history have been logged. The app never places orders.
#   F - a n d - O - p r o j e c t  
 