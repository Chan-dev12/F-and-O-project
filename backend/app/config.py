"""Application settings, read from environment variables (or a local .env file)."""

from __future__ import annotations

from functools import lru_cache

import re

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- Security / web ---------------------------------------------------
    # Shared secret the frontend sends in the X-App-Key header. Leave empty only for local dev.
    app_api_key: str = ""
    secret_key: str = ""  # signs logins and encrypts saved broker keys; falls back to APP_API_KEY
    admin_username: str = ""  # first admin, created at startup when there are no users yet
    admin_password: str = ""
    session_days: int = 14
    # Comma-separated list of allowed browser origins (your Vercel URL, localhost for dev).
    frontend_origins: str = "http://localhost:3000"
    # Optional regex for extra origins, e.g. Vercel preview deployments.
    frontend_origin_regex: str = ""

    # --- Database ---------------------------------------------------------
    # Neon / Render Postgres URL in production. SQLite is for local development only.
    database_url: str = "sqlite:///./fno_agent.db"

    # --- Market data ------------------------------------------------------
    # "angelone" (your Angel One account, free SmartAPI), "upstox", or "demo" (synthetic data)
    data_mode: str = "demo"

    # --- Angel One SmartAPI (free) ------------------------------------------
    # smartapi.angelone.in -> create an app -> API key. Client code = your Angel One login ID.
    # MPIN = your 4-digit login PIN. TOTP secret = the text under the QR code when you enable TOTP.
    angel_api_key: str = ""
    angel_client_code: str = ""
    angel_mpin: str = ""
    angel_totp_secret: str = ""
    angel_instruments_url: str = (
        "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    )
    angel_requests_per_second: float = 3.0
    prepare_workers: int = 4  # symbols loaded side by side when a debate starts

    # --- Real orders (OFF by default) ---------------------------------------
    # Orders are only sent after you preview them and type the confirm phrase. Angel One accepts
    # API orders only from your registered static IP (since 1 Apr 2026), and algo orders must be
    # LIMIT / STOPLOSS_LIMIT (market and IOC orders are not allowed), so that is all we send.
    orders_enabled: bool = False
    order_confirm_phrase: str = "PLACE ORDER"
    max_order_value: float = 200000.0  # hard cap per order, in rupees
    place_stoploss_gtt: bool = True  # also create a GTT stop-loss rule after the entry order

    # --- Alerts (free Telegram bot) -----------------------------------------
    # --- Momentum scanner: alerts when an option premium shoots up (plus a 9:20 opening report) ---
    autowatch_enabled: bool = True  # morning watch list + "entry now" alerts for users who switch it on
    self_ping_enabled: bool = True  # keep a Render free-plan backend awake by calling its own public /health
    self_ping_url: str = ""  # defaults to RENDER_EXTERNAL_URL, which Render sets on every web service
    self_ping_minutes: float = 10.0
    autopilot_enabled: bool = True  # daily autopilot (paper first) for users who switch it on
    market_wrap_enabled: bool = True  # daily market wrap after the close (News tab + Telegram)
    nse_mcp_enabled: bool = True  # NSE's official MCP servers (read-only, informational use only)
    autopilot_unlock_trades: int = 30  # closed autopilot paper trades needed (with net profit) before real orders
    autopilot_last_entry: str = "14:30"  # no new autopilot entries after this time (IST)
    autopilot_first_scan: str = "09:30"  # first look for calls (after the opening 15 minutes)
    autopilot_scan_minutes: int = 5  # look for new calls this often until the last entry time
    autopilot_deep: bool = True  # deep analysis of each new call: web, news, greeks, expiry, candles, the stock's own odds
    autopilot_deep_web: bool = True  # include a Gemini Google Search pass over the whole web (one call per new pick)
    autopilot_suggest_minutes: int = 30  # 'settings that would work' is re-checked at most this often (it costs 3-4 extra scans)
    autopilot_order_minutes: int = 10  # an unfilled real entry order is cancelled after this long
    momentum_enabled: bool = True
    momentum_interval_seconds: int = 60
    momentum_min_pct_5m: float = 15.0     # premium up at least this % in ~5 minutes
    momentum_min_pct_15m: float = 25.0    # ...or this % in ~15 minutes
    momentum_min_premium: float = 5.0     # ignore penny options
    momentum_min_lots: int = 10           # lots that must trade during the jump
    momentum_strikes: int = 4             # strikes each side of the money, per symbol
    momentum_cooldown_minutes: int = 30   # one alert per symbol and side in this time
    momentum_max_symbols: int = 14
    momentum_symbols: str = ""            # extra symbols to watch (NIFTY, BANKNIFTY and your universe are always in)

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""  # a number like 987654321 (NOT the bot's t.me link); per-user chats are set in the app
    trade_manager_interval_seconds: int = 30

    # --- GIFT Nifty (NSE IX, GIFT City): early read on how Nifty may open -------
    # Angel One's API has no NSE IX data. Point GIFT_NIFTY_URL at a JSON feed you are allowed to use and set
    # GIFT_NIFTY_FIELD to the dotted path of the price (e.g. "data.ltp" or "result.0.last"); otherwise enter
    # the level by hand in the app (from the Angel One app or the NSE IX app).
    gift_nifty_url: str = ""
    gift_nifty_field: str = ""
    gift_nifty_refresh_seconds: int = 60

    # --- Web news (free Google News RSS; Gemini classifies the headlines) ------
    news_enabled: bool = True
    news_refresh_minutes: int = 30
    news_symbols_max: int = 12  # how many of your symbols get their own news search
    news_lookback_hours: int = 36  # how far back the agents look at headlines
    news_rss_url: str = "https://news.google.com/rss/search"

    # --- Upstox (optional alternative data source) -----------------------------
    upstox_analytics_token: str = ""
    upstox_base_url: str = "https://api.upstox.com"
    upstox_instruments_url: str = (
        "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
    )
    upstox_product: str = "D"  # D = carry-forward (NRML) for F&O
    upstox_requests_per_second: float = 8.0

    # --- LLM (Google Gemini, free tier) ---------------------------------------
    llm_mode: str = "offline"  # "gemini" (real model) or "offline" (rule-based placeholder)
    # Up to four keys, tried in order. Either a comma list in GEMINI_API_KEYS or
    # GEMINI_API_KEY_1 .. GEMINI_API_KEY_4. Keys from the SAME Google project share one quota.
    gemini_api_keys: str = ""
    gemini_api_key_1: str = ""
    gemini_api_key_2: str = ""
    gemini_api_key_3: str = ""
    gemini_api_key_4: str = ""
    # Models tried in order for every key: main model first, lighter fallback second.
    gemini_models: str = "gemini-3.8-flash,gemini-3.5-flash-lite"
    gemini_judge_models: str = ""  # optional override for the Judge
    gemini_key_cooldown_seconds: int = 65  # rest a key this long after a quota (429) error
    llm_timeout_seconds: int = 90
    offline_stream_delay: float = 0.01  # seconds between streamed chunks in offline mode

    # --- Universe & research ---------------------------------------------
    universe: str = (
        "NIFTY,BANKNIFTY,RELIANCE,HDFCBANK,ICICIBANK,INFY,TCS,SBIN,AXISBANK,LT,BHARTIARTL,ITC"
    )
    index_symbol: str = "NIFTY"
    history_years: int = 6
    warmup_on_start: bool = True  # load instrument list and price history in the background at start-up
    top_n: int = 3
    expiries_per_underlying: int = 2
    risk_free_rate: float = 0.065

    # --- Budget filter defaults -------------------------------------------
    option_stop_pct: float = 30.0  # default stop: premium falls 30% from entry
    target_r: float = 2.0  # default target = 2x the risk
    min_oi_lots: float = 100.0
    min_volume_lots: float = 20.0
    max_spread_pct: float = 5.0
    delta_min: float = 0.25
    delta_max: float = 0.65
    min_dte: int = 3
    max_dte: int = 45
    # Stock options expire monthly, so with a long hold the only expiry after the hold can sit past max_dte
    # (a 20-day hold on 8 Dec skips 29 Dec, 21 days, and 26 Jan, 49 days). Then the nearest expiry up to this is used.
    max_dte_fallback: int = 80
    futures_margin_pct: float = 15.0  # estimate when the margin API is unavailable
    futures_stop_atr: float = 1.5

    # --- Charges (fallback estimate when the Upstox charges API is unavailable) ---
    charges_fixed_per_order: float = 23.6
    charges_pct_turnover: float = 0.12

    # --- Spreads ------------------------------------------------------------
    enable_spreads: bool = True
    credit_spread_iv_hv: float = 1.25  # IV this much above realised vol -> prefer selling premium
    debit_spread_stop_pct: float = 50.0  # exit a debit spread after losing half the debit
    debit_spread_target_pct: float = 75.0  # take profit at 75% of the spread's max value
    credit_spread_target_pct: float = 50.0  # take profit when half the credit is earned
    credit_spread_stop_mult: float = 2.0  # stop when the spread costs 2x the credit to close
    credit_min_pop: float = 0.60  # credit spreads need this historical probability of profit
    credit_min_reward_risk: float = 0.30  # credit spreads earn less than they risk; this is their floor

    # --- Risk gate ----------------------------------------------------------
    daily_loss_limit_pct: float = 3.0
    max_consecutive_losses_per_day: int = 2
    max_open_positions: int = 3
    min_reward_risk: float = 1.8
    max_portfolio_heat_pct: float = 6.0  # total open risk across all positions, % of capital
    avoid_first_minutes: int = 15  # no new entries in the first N minutes after 9:15
    no_new_trades_after: str = "15:00"  # no new entries after this time (IST)
    volatility_sizing: bool = True  # shrink size when volatility is unusually high
    high_vol_size_factor: float = 0.5  # lots are multiplied by this when volatility is "high"
    max_worst_case_pct: float = 5.0  # gap/expiry worst case of an option or spread, % of capital

    # --- Learning -------------------------------------------------------------
    lesson_min_n: int = 4
    lesson_loss_rate: float = 0.7
    lesson_fatal_n: int = 6
    lesson_fatal_loss_rate: float = 0.8

    @property
    def universe_list(self) -> list[str]:
        return [s.strip().upper() for s in self.universe.split(",") if s.strip()]

    @property
    def gemini_keys(self) -> list[str]:
        keys = [k.strip() for k in self.gemini_api_keys.split(",") if k.strip()]
        keys += [k.strip() for k in (self.gemini_api_key_1, self.gemini_api_key_2,
                                     self.gemini_api_key_3, self.gemini_api_key_4) if k.strip()]
        return list(dict.fromkeys(keys))[:4]

    @property
    def gemini_model_list(self) -> list[str]:
        return [m.strip() for m in self.gemini_models.split(",") if m.strip()]

    @property
    def gemini_judge_model_list(self) -> list[str]:
        own = [m.strip() for m in self.gemini_judge_models.split(",") if m.strip()]
        return own or self.gemini_model_list

    @property
    def origins_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.frontend_origins.split(",") if o.strip()]

    @property
    def angel_configured(self) -> bool:
        return bool(self.angel_api_key and self.angel_client_code and self.angel_mpin and self.angel_totp_secret)

    @field_validator("telegram_bot_token", "angel_api_key", "angel_client_code", "angel_totp_secret", "gemini_api_keys",
                     "app_api_key", "secret_key", mode="before", check_fields=False)
    @classmethod
    def _strip_pasted_whitespace(cls, v):
        """Keys pasted into a dashboard often carry a trailing newline or space, which breaks URLs and logins."""
        return v.strip() if isinstance(v, str) else v

    @field_validator("telegram_chat_id", mode="before")
    @classmethod
    def _chat_id_is_a_number(cls, v):
        """A chat id is a number. People often paste the bot's t.me link instead; ignore that (it can never work)."""
        v = (str(v or "")).strip()
        if v and not re.fullmatch(r"-?\d+", v):
            import logging
            logging.getLogger(__name__).warning(
                "TELEGRAM_CHAT_ID=%r is not a chat id (a number like 987654321); ignoring it. "
                "Use 'Connect Telegram' in My settings instead.", v)
            return ""
        return v

    @property
    def telegram_configured(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith(("postgres://", "postgresql://", "postgresql+"))


@lru_cache
def get_settings() -> Settings:
    return Settings()
