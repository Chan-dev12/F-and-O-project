# How The Bench compares with other AI trading bots

Researched December 2026. Feature lists change quickly, so check each project's own page before relying on a detail.

## The others, in one line each

| Project | What it is | Market | Cost | Places orders? |
|---|---|---|---|---|
| **ai-hedge-fund** (virattt, GitHub) | Many LLM agents modelled on famous investors (Buffett, Munger and others) plus valuation, sentiment, fundamentals and technical agents, with a backtester. Educational proof of concept; live trading is off by default. | US stocks | Free code; paid data API (Financial Datasets) and LLM keys | Paper by default, opt-in live |
| **TradingAgents** (Tauric Research / UCLA, GitHub + paper) | A "trading firm" of LLM agents: analysts, bull and bear researchers who debate, a trader, a risk team and a portfolio manager. Built on LangGraph. Research use only. | US stocks / crypto | Free code; LLM keys and data APIs | No |
| **OpenAlgo** (Marketcalls) | Self-hosted, open-source (AGPL) bridge with one API for 30+ Indian brokers; connects TradingView, Amibroker, Python, Excel to execution. No AI debate; you bring the strategy. | India (NSE, BSE, MCX) | Free, self-hosted | Yes (your strategy) |
| **Sensibull** | Options platform: strategy builder with payoff charts, option chain, OI analysis (OI change, multi-strike OI), FII/DII data, virtual trading. Analysis tool, no AI agents. | India options | Free plan + paid plans (free on some brokers) | Through your broker |
| **Streak** (Zerodha) | No-code platform to create, backtest, scan and deploy rule-based technical strategies; alerts ask you to confirm the order. | India | Free for Zerodha users | Yes, after you confirm |
| **Creator DIY bots** (blogs, YouTube, Telegram channels) | Typical stack: scrape NSE or a broker API, RSI/MACD/PCR/OI features, sometimes an XGBoost model or an LLM sentiment score, Telegram alerts. Some are sold as source code for $149–249. | Mostly Nifty / BankNifty | Free to a few hundred dollars | Some auto-trade |
| **Paid Telegram "AI signal" groups** | Buy/sell calls for a monthly fee, often without a reproducible track record, risk rules or a stated method. | India | Monthly subscription | You follow manually |

## What is different about yours

1. **An adversary on purpose.** Most bots have one model saying "buy". Yours has a Betrayer whose only job is
   to kill the trade, and a Judge whose default is SKIP. TradingAgents has a bull/bear debate too, but it is a
   US research framework with no Indian F&O data, no budget filter and no broker.
2. **Numbers can't be invented.** Every figure an agent cites is checked against the code's test report; sizing,
   max loss and expected value are recomputed in code at the live price. Creator bots and signal groups
   don't verify their own claims.
3. **Budget first.** Capital, max loss per trade and lot size filter the universe *before* any agent speaks.
   Generic bots suggest trades you can't afford or can't size safely.
4. **Every strategy is tested and labelled** (working / weak / not working / too few trades, with an ⓘ
   explanation), in-sample and out-of-sample, instead of showing one cherry-picked backtest.
5. **It learns from your own losses.** Lessons mined from your journal are raised by the Betrayer every time a
   matching trade comes up. None of the others do this.
6. **You can interrupt the debate** and ask "what if I hold 5 days?"; the numbers are recalculated first.
7. **Free and yours.** Angel One SmartAPI, Gemini free tier, Render, Neon and Vercel; your keys stay on your server.

Where the others are ahead: Sensibull's option analytics (historical OI, multi-strike charts, rich payoff
graphs) are deeper; OpenAlgo supports dozens of brokers; Streak has a polished no-code builder and scanner;
ai-hedge-fund and TradingAgents use fundamentals and news, which this app only covers through your events calendar.

## Added in this update

- **Angel One connection:** live quotes with depth and OI, option Greeks (computed locally when Angel has none),
  futures OI build-up, funds, positions, holdings, charges and margin APIs. Daily auto-login with TOTP.
- **Guarded orders:** preview → typed `PLACE ORDER` → LIMIT orders (+ optional GTT stop-loss). Off by default,
  capped by `MAX_ORDER_VALUE`, blocked by any failed risk check; paper mode when no account is connected.
- **Spreads:** bull call / bear put (debit) and bull put / bear call (credit), chosen by IV vs realised volatility,
  sized on the defined worst case, with fixed exits and historical odds.
- **Open-interest analysis:** PCR, max pain, call and put walls, fresh OI, futures build-up; the Betrayer objects
  when OI leans against the trade.
- **Portfolio risk:** portfolio heat cap, worst-case (gap) cap, Greeks by underlying, volatility-scaled sizing,
  live Angel One day P&L in the daily loss lock, no entries in the first 15 minutes or after 15:00.
- **Trade manager + Telegram:** stop, target, move-stop-to-breakeven at +1R, time stop, WAIT triggers, daily loss.
- **Account page**, **Gemini assistant** (floating chat button), **light/dark Groww-style interface**.

## Improvements still worth adding

1. **Angel One WebSocket feed** (SmartWebSocketV2) instead of polling: lower latency and fewer API calls.
2. **Scheduled daily jobs** with a free GitHub Actions cron calling the backend: log ATM IV every day (IV rank
   after ~60 days), score outcomes, mine lessons, send a morning brief to Telegram.
3. **Results and corporate-action calendar import** so the Betrayer knows about events without manual entry.
4. **Range strategies** (iron condor, short strangle with wings) for sideways, high-IV regimes, and calendar
   spreads when near-month IV is far above next month.
5. **Walk-forward parameter tests and Monte Carlo drawdown** per strategy, so "working" also means "stable".
6. **Expiry-day module:** today the gate simply blocks options with fewer than 3 days left; a dedicated 0-DTE
   ruleset could replace it.
7. **Order follow-up:** read order status, partial fills and rejections back from Angel One into the journal.
8. **Multi-broker through OpenAlgo** if you ever switch brokers.
9. **Post-loss review agent** that writes a short note on every stopped-out trade into the journal.
10. **Installable mobile app (PWA)** with push notifications as an alternative to Telegram.

## Rules that apply to you

- SEBI's retail algo framework is mandatory from 1 April 2026; every algo order carries an Algo-ID. Direct API
  users at or below 10 orders per second get a generic Algo-ID and need no exchange approval per strategy.
  This app sends a handful of manually confirmed orders, far below that.
- Use is limited to you and your immediate family. Selling or sharing it as a "black box" signal service
  would need a SEBI Research Analyst licence.
- Angel One: orders only from your registered static IP; one IP per client code; LIMIT orders for algos.

## Sources

- [virattt/ai-hedge-fund](https://github.com/virattt/ai-hedge-fund) and its [docs index](https://docsearch.algolia.com/mcp/docs/repo/virattt/ai-hedge-fund)
- [TradingAgents on GitHub](https://github.com/TauricResearch/TradingAgents) and the [paper (arXiv 2412.20138)](https://arxiv.org/abs/2412.20138)
- [OpenAlgo docs](https://github.com/marketcalls/openalgo-docs) and [Marketcalls open source](https://www.marketcalls.in/opensource)
- [Sensibull](https://sensibull.com/), [Sensibull on Angel One](https://www.angelone.in/sensibull), [Sensibull OI page update](https://blog.sensibull.com/2024/03/08/enhanced-open-interest-page/)
- [Streak free for Zerodha users](https://zerodha.com/z-connect/streak/streak-is-now-available-for-all-zerodha-users-at-no-cost), [Streak review](https://www.chittorgarh.com/article/zerodha-streak-review-algo-trading-for-retail-investors/516/)
- Creator bots: [XGBoost Nifty options system](https://dev.to/shaktitiwari715-ai/shakti-tiwaris-complete-nifty-options-trading-system-with-xgboost-a-step-by-step-guide-45ii), [local-LLM NSE assistant](https://dev.to/shaktitiwari/ai-for-stock-market-how-i-built-an-ai-trading-assistant-for-nse-using-local-llms-23dm), [Raven Trader forum thread](https://www.hifivision.com/threads/raven-trader-my-fully-autonomous-ai-powered-stock-trading-bot.103940/latest), [bot source-code packages on Telegram](https://t.me/s/python_trading_bots?before=27)
- SEBI framework: [Fyers summary](https://fyers.in/blog/sebi-algo-trading-rules-and-regulations-in-india/), [5paisa news](https://www.5paisa.com/news/sebi-tightens-algo-trading-rules-with-mandatory-2fa-and-audit-trails-from-april-1), [Sahi explainer](https://www.sahi.com/blogs/sebi-algo-trading-rules-2026-what-every-retail-trader-must-know-before-april)
- Angel One static IP: [Angel One SmartAPI changes from 1 April 2026](https://www.angelone.in/news/market-updates/what-s-changing-in-angel-one-s-smartapi-access-from-april-1-2026), [SmartAPI forum: static IP scope](https://smartapi.angelone.in/smartapi/forum/post/18347), [one IP per client code](https://smartapi.angelone.in/smartapi/forum/post/19021)
