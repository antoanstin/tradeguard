# TradeGuard — AI-Assisted Trading Platform (NSE/BSE)

Architecture, costs, compliance and roadmap. **Read section 0 first.**

---

## 0. An honest note before anything else

You said you are a complete beginner and want to start with **intraday** trading. You should know what the data says:

- SEBI's study of equity intraday traders (FY2022-23) found that **about 7 in 10 individual intraday traders lost money**, and the share was higher among frequent traders and younger traders. Trading costs alone ate a large part of the gains of those who did profit.
- SEBI's F&O studies (published 2023–2025) found that **about 9 in 10 individual F&O traders lost money.** This app does **not** do F&O, deliberately.
- No ML model reliably predicts short-term price moves. Most "AI trading" strategies that look great in backtests fail live because of overfitting, costs and slippage.

So this platform is built to protect your capital first:

1. Paper trading is the default and the only mode turned on.
2. Live modes stay locked until a strategy passes a backtest **and** a minimum paper-trading period (default: 60 trading days, at least 100 trades, positive net P&L after charges, max drawdown within your limit).
3. "No trade" is a valid, frequent and expected output.

A sensible beginner path is: learn → paper trade intraday → consider a small amount of **delivery** (multi-day/long-term) investing in strong companies, where the odds are far better than intraday. The analysis engine (fundamentals + risk score) is useful for that too.

None of this is financial advice. I'm not a SEBI-registered investment adviser, and neither is the software.

---

## 1. Architecture

```
 ┌──────────────────────────── Browser ─────────────────────────────┐
 │ Next.js (TypeScript, Tailwind, TradingView Lightweight Charts)  │
 │ Setup · Dashboard · Explorer · Trading · Analytics · Settings   │
 │ Never holds broker secrets. Talks only to our backend.          │
 └───────────────▲──────────────────────────────────────────────────┘
                 │ HTTPS (JWT from Supabase Auth)
 ┌───────────────┴───────────── FastAPI backend ─────────────────────┐
 │ API layer (REST)                                                 │
 │   ├─ Config service     (capital, limits, mode)                  │
 │   ├─ Market data svc ── provider adapters (Kite / Angel / Upstox │
 │   │                     / yfinance-for-research / demo)          │
 │   │                     + data-quality guard (staleness, gaps)   │
 │   ├─ Analysis engine    indicators, fundamentals, risk score     │
 │   ├─ Strategy/Signals   rule-based first, ML models later        │
 │   ├─ RISK MANAGER  ◄─── every order passes here, no exceptions   │
 │   ├─ Execution engine   idempotency, retries, partial fills      │
 │   │      └─ Broker adapters: Paper | Kite | Upstox | SmartAPI   │
 │   ├─ Kill switch        STOP ALL: cancel opens, square off, lock │
 │   ├─ Backtester         walk-forward, costs + slippage modelled  │
 │   └─ Audit log          append-only record of every decision     │
 │ Scheduler: market-hours loop (09:15–15:30 IST), auto square-off  │
 │ before broker cut-off (~15:15–15:20), daily reset                │
 └───────────────▲───────────────────────────────▲──────────────────┘
                 │                               │
         Supabase Postgres                 Broker / data APIs
   (users, config, orders, trades,      (OAuth login, orders, quotes,
    signals, audit, encrypted tokens)    historical candles, websockets)
```

**Key design rules**

- The risk manager is a separate module with a single entry point, `check_order()`. The execution engine cannot place an order without a passing result. Strategies and ML models only *propose*.
- Broker adapters share one interface (`place_order`, `cancel_order`, `positions`, `orders`), so paper and live run the same code path — paper results stay meaningful.
- Market data carries `source`, `is_live`, `timestamp`. The engine refuses to trade on stale, missing, or demo data in live modes.
- The ML service is a separate Python package. Its outputs are advisory until a model version is marked `validated` by the backtest/paper pipeline.

---

## 2. APIs and their costs (verify before you pay — prices change)

| Purpose | Option | Approx. cost | Notes |
|---|---|---|---|
| Orders + live data + historical candles | **Zerodha Kite Connect** | Personal plan (orders, no data): free. Connect plan (with live + historical data): ~₹500/month | Most mature docs/SDK (`kiteconnect`). Daily login needed (access token expires each day). |
| Orders + data | **Angel One SmartAPI** | Free | Free live + historical data. Good for a zero-cost start. Login needs TOTP. |
| Orders + data | **Upstox API** | API access free/low cost; check current plan | Good v2/v3 API, OAuth2, websocket feed. |
| Research-only historical data | `yfinance` (Yahoo, `.NS` suffix) | Free | Unofficial, can break, delayed. Fine for learning/backtests, **never** for live execution. |
| Professional real-time data | TrueData, Global Datafeeds | ~₹1,500–₹5,000+/month | Only needed later, if broker feeds are insufficient. |
| Fundamentals | Screener.in (export, premium), Tijori, Trendlyne, company filings on NSE/BSE | Free–₹5,000/yr | Screener has no official public API; use CSV exports or filings. |
| Announcements | NSE/BSE corporate announcements, RSS feeds | Free | Respect terms of use; don't hammer NSE's site. |
| News | Broker news, NewsAPI, GDELT | Free tiers | For sentiment, treat as weak signal. |
| Hosting | Vercel (frontend), Render/Railway (backend), Supabase | Free tiers, then ~$7–$25/month each | **Live algo trading needs a static IP** (see §5); Render free tier does not provide one. A small VPS (~₹500–₹1,000/month) with a static IP is often simpler. |

**Cheapest realistic start:** Angel One SmartAPI (free data) + yfinance for research + Supabase free + local backend. ₹0/month.

---

## 3. Broker accounts you need

1. A **demat + trading account** with one supported broker (Zerodha, Angel One or Upstox). Opening needs PAN, Aadhaar, bank account; online KYC.
2. Enable **intraday (MIS)** product on the account. Do **not** enable F&O.
3. Register as an **API developer** with that broker (Kite Connect developer console, SmartAPI portal, or Upstox developer portal) and create an app.
4. Keep enough funds in the trading account yourself. This app never deposits, withdraws or transfers money.

You don't need any of this for Phase 1–6 (paper trading).

---

## 4. Credentials and permissions

| Item | Where it lives | Never |
|---|---|---|
| API key | Backend env var / encrypted DB column | In frontend code or git |
| API secret | Backend env var only | In the UI, chat, logs |
| Access/session token (daily) | Encrypted in DB (`broker_connections.token_encrypted`), AES-GCM with a key from env/KMS | Sent to the browser |
| Broker password, PIN, OTP, TOTP | **Only typed by you on the broker's own login page** | Asked for by this app or by any AI |
| Redirect URL | Registered in broker console, points to backend `/broker/{name}/callback` | — |

Flow: you click "Connect Zerodha" → you're redirected to Kite's login page → you log in there → Kite redirects back with a `request_token` → backend exchanges it (with the secret, server-side) for an access token → token stored encrypted.

Angel One's SmartAPI login uses client code + PIN + TOTP. To keep the "no PIN/OTP through our UI" rule, use their **publisher login (redirect) flow** rather than the direct login API.

---

## 5. Legal and regulatory requirements (India)

**SEBI retail algo framework** (circular of 4 Feb 2025, phased in from late 2025 with exchange implementation standards):

- API orders must come from a **registered static IP** whitelisted with your broker.
- Brokers must tag every API order with an **algo ID**. Algos you write for **your own use** that stay below the exchange's order-rate threshold (around 10 orders/second) don't need exchange registration, but the broker still has to identify them. Above that threshold, the algo has to be registered through the broker.
- Open API access without broker controls is not permitted; OAuth-based access and 2FA are mandatory.
- You may **not** sell or share your algo or signals with others unless you are registered (Research Analyst / Investment Adviser / algo provider empanelled with the exchange). Keep this a personal tool.

**Other rules**

- Exchange rules on order-to-trade ratio, price bands, circuit limits. The risk manager respects circuit limits and avoids stocks near them.
- **Tax:** intraday equity profits count as **speculative business income**, taxed at your slab rate. Speculative losses can only be set off against speculative gains (carry forward up to 4 years). You'll likely need ITR-3; consult a CA.
- STT, stamp duty, exchange and SEBI charges, and GST apply to every trade (see `backend/app/core/charges.py`).

Check your broker's current algo/API terms before enabling live trading. The app enforces a checklist for this (Phase 7).

---

## 6. Database schema (Supabase Postgres)

Full DDL: [`db/schema.sql`](../db/schema.sql). Tables:

| Table | Purpose |
|---|---|
| `profiles` | User (links to `auth.users`) |
| `trading_config` | Capital, max daily loss, per-trade risk %, daily target, max trades, mode, `live_enabled` (false by default) |
| `broker_connections` | Broker name, encrypted token, expiry, permissions verified, static IP |
| `instruments` | Symbol, exchange, sector, lot/tick size, ISIN |
| `candles` | OHLCV per instrument/interval (partitioned by month) |
| `fundamentals` | Quarterly/annual revenue, profit, EPS, D/E, cash flow, P/E |
| `analysis_snapshots` | Indicator values, risk score, reasons (JSON), model version |
| `signals` | Proposed trade: side, entry, stop, target, qty, R:R, charges, status (`proposed/approved/rejected/expired/executed`) |
| `orders` | Every order: idempotency key (unique), broker order id, status, filled qty, avg price, mode |
| `trades` | Fills / round trips with gross P&L, charges, net P&L |
| `positions` | Open positions with stop/target being monitored |
| `daily_pnl` | One row per day for analytics, plus a `suspended` flag |
| `models` | ML model versions, metrics, `validated` flag |
| `backtests` | Strategy, params, period, metrics, equity curve |
| `audit_log` | Append-only (no UPDATE/DELETE grants) record of every decision, order and kill-switch event |

Row Level Security on every table: `user_id = auth.uid()`.

---

## 7. AI/ML approach (realistic)

1. **Baseline first:** rule-based strategy (EMA trend + VWAP + RSI filter + volume confirmation, ATR-based stop). Everything ML must beat this *after costs*.
2. **Features:** returns over several windows, RSI, MACD, EMA/SMA distances, VWAP distance, ATR, volume z-score, NIFTY/BANKNIFTY regime, sector strength, fundamental quality score.
3. **Models:** logistic regression → Random Forest → XGBoost classifying "hits target before stop within N bars". LSTM only if it beats XGBoost in walk-forward tests (usually it doesn't for this data size).
4. **Validation:** walk-forward (train on rolling window, test on next unseen window), costs + slippage included, no look-ahead. Probability calibration (isotonic/Platt), reported with Brier score and reliability chart.
5. **Outputs:** price *range*, calibrated probability, expected return net of charges, downside, confidence, top feature reasons. Never a single "target price".
6. **Gate:** a model can feed live signals only when `models.validated = true`, set by the pipeline, not by hand.

---

## 8. Roadmap

| Phase | Deliverable | Status |
|---|---|---|
| 1 | UI/UX: setup wizard, dashboard, explorer, trading, analytics pages | **Built (this repo)** |
| 2 | Market data adapters + data-quality guard | **Built**: Yahoo historical replay, fundamentals, quality checks. Live broker feed comes with Phase 7 |
| 3 | Historical analysis + charts (candles, line, volume, indicators) | **Built** (on demo data) |
| 4 | AI analysis: risk score + reasons; ML models | **Built**: rule-based risk score + calibrated ML models with walk-forward validation |
| 5 | Backtesting engine (walk-forward, costs) | **Built**: same-engine backtests, walk-forward, validation gate |
| 6 | Paper trading with full risk manager + kill switch | **Built** |
| 7 | Broker integration (Kite first), OAuth, encrypted tokens, static IP checklist | **Built**: Kite login, encrypted token, read-only account, safe order adapter (tested on a simulated API); live orders locked |
| 8 | Manual approval mode with live broker | **Built** (tested on simulated Zerodha); unlocks only when the full checklist passes |
| 9 | Automated mode (off by default, explicit activation, all limits) | After 8 |
| 10 | Performance reporting, tax/charges export | Ongoing |

**What's in this repo now:** see the top-level `README.md`.
