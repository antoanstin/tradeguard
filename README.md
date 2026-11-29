# TradeGuard

AI-assisted intraday paper-trading platform for NSE, built around risk management.
**Phases 1, 2, 4 and 5: paper trading on simulated or real historical NSE data, backtesting, walk-forward validation and calibrated ML models. Live trading is disabled.**

Start with [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). It covers architecture, API costs, broker accounts, credentials, SEBI rules, the database and the roadmap.

## Run it

Backend (Python 3.9+):

```bash
cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

```bash
cd backend && .venv/bin/uvicorn app.main:app --port 8000
```

Frontend (Node 20+):

```bash
cd frontend && npm install && npm run dev
```

Open http://localhost:3000 and go to **Setup & Risk** first.

Tests:

```bash
cd backend && .venv/bin/python -m pytest -q tests
```

Environment: `TICK_SECONDS` (default 10: one simulated 5-minute bar every 10 s), `DEMO_SEED`, `CORS_ORIGINS`, and `NEXT_PUBLIC_API_URL` for the frontend.

## What's built

| Area | Where |
|---|---|
| Risk manager: mandatory stop, risk-based sizing (never sizes up after losses), daily loss suspension, max trades, exposure cap, duplicate-order guard, data-quality and market-volatility guards | `backend/app/core/risk.py` |
| Charges: brokerage, STT, exchange, SEBI, stamp duty, GST | `backend/app/core/charges.py` |
| Indicators: SMA, EMA, RSI, MACD, VWAP, ATR, support/resistance | `backend/app/core/indicators.py` |
| Analysis + 0–100 risk score with reasons; eligibility filters (liquidity, fundamentals, unusual moves, volatility) | `backend/app/core/analysis.py` |
| Baseline strategy (EMA/VWAP/RSI/volume, ATR stop, 2R target) | `backend/app/core/strategy.py` |
| Engine: proposals, manual approval, paper auto-execute, stop/target monitoring, 15:15 square-off, STOP ALL, audit log, paper-to-live gate | `backend/app/engine.py` |
| Paper broker with slippage + broker-side idempotency | `backend/app/brokers/paper.py` |
| Simulated NSE market (clearly labelled DEMO) | `backend/app/data/demo.py` |
| Real NSE data from Yahoo Finance (2y daily, ~60d of 5-min bars, fundamentals) with disk cache | `backend/app/data/yahoo.py` |
| Historical replay of real sessions (no price look-ahead), split/bonus reconciliation, BANK NIFTY, sectors | `backend/app/data/replay.py` |
| Data-quality checks (bad OHLC, missing bars, zero volume, suspicious jumps, opening gaps) | `backend/app/data/quality.py` |
| Backtester (same engine, charges, slippage), walk-forward tuning, validation gate, saved results | `backend/app/backtest.py` |
| Configurable strategy parameters | `backend/app/core/strategy.py` (`StrategyParams`) |
| ML: point-in-time features + triple-barrier labels, logistic regression / random forest / gradient boosting, Platt calibration, 80% price ranges, per-prediction explanations, walk-forward evaluation, model registry, engine hook | `backend/app/ml/` |
| Supabase persistence: background writer, retries, restore on startup, price-data archive, model files in Storage | `backend/app/store.py`, `backend/app/persistence.py` |
| Applied Supabase migration (backend-only access, append-only audit) | `db/migrations/001_tradeguard_persistence.sql` |
| Future multi-user schema (per-user RLS, for when login is added) | `db/schema.sql` |
| UI: Dashboard, Stock Explorer (candles/line/volume, VWAP, S/R), Trading, Analytics, Backtest, AI Models, Setup, Learn | `frontend/app/*` |

## Data sources

Switch on **Setup & Risk → Market data source**:
- **Demo simulation:** random prices and placeholder fundamentals. Works offline.
- **Real data · historical replay:** real NSE prices and fundamentals from Yahoo Finance, replayed bar by bar. Works when the market is closed. Downloads are cached in `backend/.cache/` (daily 12 h, intraday 30 min, fundamentals 7 days).
- **Live data:** not yet. It will come from the broker API (Phase 7). Yahoo quotes are delayed and unofficial.

## Backtesting

**Backtest** page: run one backtest with chosen settings, or a **walk-forward** test. Walk-forward tunes settings on a training window, then tests on the next unseen window, and rolls forward. Only the unseen results count.

A strategy is **validated** only if its unseen-data results pass every check: at least 100 trades and 60 sessions, positive net P&L after charges, profit factor ≥ 1.2, t-stat ≥ 2 (unlikely to be luck), drawdown ≤ 10% of capital, and keeping ≥ 50% of its training performance. Passing ticks one item on the live-trading checklist. Results are saved in `backend/.cache/backtests/`.

Yahoo serves only ~60 days of 5-minute bars, so the app **archives** them: each refresh adds new days to the cache. Use **Setup → Add new trading days** regularly (after market close) so the history grows; it keeps your paper record. Validation needs at least 60 unseen sessions, so it can't pass until roughly 100+ sessions are archived.

## Broker connection (Phase 7 · Zerodha Kite)

The **Broker** page connects a Zerodha account through Kite Connect's official login. You sign in on Zerodha's page; the app never sees your password, PIN or OTP.

What's built:
- **Login:** the login link carries a single-use security code that expires after 10 minutes, and the callback is checked before the session is created.
- **Token storage:** the access token is encrypted at rest (key auto-generated in `backend/.env`), saved to Supabase, never sent to the browser, and expires at 06:00 IST each day.
- **Read-only account view:** funds, positions and today's orders.
- **Order adapter (`backend/app/brokers/kite.py`):**
  - entry orders are protected MARKET orders (`market_protection=-1`), product MIS;
  - stop-losses are placed at the broker (SL-M);
  - every order carries a tag, so the same order is never placed twice, even after a restart;
  - after a timeout, the order is looked up rather than resent;
  - it respects Kite's rate limits, and an expired session means "log in again".
- **Live-trading checklist:** stays **locked**. Live order placement (Phase 8, approve every order) isn't built, and the strategy and paper record must also pass.

Setup (once you have an account):
1. Create a Kite Connect app at developers.kite.trade with redirect URL `http://127.0.0.1:8000/api/broker/zerodha/callback`.
2. Put `KITE_API_KEY` and `KITE_API_SECRET` in `backend/.env` and restart the backend.
3. Click **Log in with Zerodha**, once per trading day.

The adapter is tested against a simulated Kite API (`backend/tests/test_kite.py`), not yet against a real account.

## Live trading with manual approval (Phase 8)

The **Live trading** page switches on real-money trading at Zerodha, **only** when every checklist item passes:
- broker connected today;
- static IP and rules confirmed;
- strategy validated by walk-forward;
- 60+ paper days and 100+ paper trades;
- profitable paper record.

You then type a confirmation sentence. The normal settings save can't turn live mode on, and automatic live trading is refused (Phase 9). Live mode uses real-time Zerodha data, which needs the Kite Connect plan with market data.

In live mode (`backend/app/live.py`, `backend/app/data/live.py`):
- **Approval:** every order needs your approval, confirmed with its exact quantity. The app never places a different quantity than you approved.
- **Before placing:** it re-checks data freshness, time (no entries after 15:00), real Zerodha funds (no leverage), price drift and the risk limits.
- **After filling:** a **stop-loss is placed at Zerodha** at once. If that fails, the position is closed immediately and new entries pause.
- **Exits:** they cancel the stop first and never send an exit if the stop had already filled (no reverse positions). Trailing stops are modified at Zerodha.
- **Safety checks:** positions are compared with Zerodha regularly, and any mismatch pauses entries. STOP ALL cancels the app's orders and closes everything.
- **After a restart:** live mode is **off**. Saved positions are re-adopted only if Zerodha confirms them.

All of this is tested against a simulated Zerodha (`backend/tests/test_live.py`, `test_live_market.py`), not a real account.

## Strategy lab

On the **Backtest** page, the strategy lab compares 8 strategies fixed in advance (`backend/app/research.py`):
- the original EMA/VWAP strategy;
- wider-stop and trailing-stop versions of it;
- several **opening-range breakouts** (ORB), some trading only stocks with unusually heavy opening volume ("in play").

It ranks them on older days, picks one winner by a fixed rule, then tests only that winner on the most recent days, which are kept unseen.

**First result (Nov 2026):**
- **F** (30-min breakout, stocks in play only, mid-range stop, 3×ATR trailing stop) won.
- It made **+₹1,220 on the 20 unseen days**, while the original strategy lost ₹1,592 on the same days.
- Every in-play setting was profitable on the development days; looser settings all lost.
- Still **not validated**: only 49 trades, profit concentrated in a few of them, mostly from short trades.

Any candidate can be chosen for **paper** trading. The choice is saved in Supabase and restored on restart.

## AI models

**AI Models** page: train logistic regression, random forest and gradient boosting. Each predicts the calibrated probability that a trade's target is hit before its stop by 15:15, plus an 80% price range. They're evaluated walk-forward on unseen days for both prediction quality (AUC, Brier skill, calibration, range coverage) and paper-trading results after charges. A model is **validated** only if it passes the backtest checks *and* beats the base rate *and* its ranges are honest. The pipeline sets that flag; it can't be set by hand. Any model can drive **paper** proposals for research. Predictions also appear in the Stock Explorer.

- XGBoost is used when its runtime is installed (`brew install libomp`); otherwise scikit-learn's gradient boosting.
- No LSTM: about 60 days of 5-minute data is far too little for a sequence model.
- Fundamentals aren't model inputs, because no point-in-time history exists.

## Login

The app requires a login (Supabase Auth). Only emails listed in `ALLOWED_EMAILS` in `backend/.env` can use it, and every backend request is checked. If that setting is missing, the backend refuses everything rather than running unprotected.

- **First time:** on the login screen, click **"First time? Create your login"** and enter your allowed email and a password of 10+ characters. This only works from the computer running the backend, and only once. The password goes straight to Supabase Auth.
- **Frontend settings** (`frontend/.env.local`): `NEXT_PUBLIC_SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` (the public key, which can't read any table).
- **Optional extra safety:** in Supabase → Authentication → Sign In / Providers, turn off **Allow new users to sign up** once your login exists.

## Supabase (saving your data)

The migration in `db/migrations/` is already applied to the **Stocks and trade marketing** project. To turn saving on:

1. Supabase → **Project Settings → API Keys** → copy a **Secret key** (`sb_secret_…`). The publishable key can't be used: the tables refuse it by design.
2. Put it in `backend/.env` after `SUPABASE_SECRET_KEY=` (the file is git-ignored). Never put it in frontend code.
3. Restart the backend. The header badge turns green: **DB · saved**.

What's saved:
- settings
- each paper run, with its orders, trades and daily P&L
- the audit log (append-only, enforced by a database trigger)
- backtest results
- AI model metadata, with model files in a private Storage bucket
- the growing archive of 5-minute and daily prices

On restart, the backend restores your settings and the active paper run, and resumes the replay at the next unplayed session. On a new machine, it pulls archived prices, backtests and models from Supabase.

## Limitations

- Replay uses today's fundamentals for past dates (no point-in-time data).
- Yahoo data can be wrong. The app reconciles daily vs intraday prices and blocks suspicious data, but verify anything important in official filings.
- Without a Supabase secret key, state is in memory and resets when the backend restarts.
- Open positions aren't restored after a restart mid-session (intraday positions are closed by 15:15 anyway). Live trading will instead reconcile with the broker.
- No ML model yet. "Confidence" is rule-based, not a calibrated probability.

## Next steps

1. Improve the strategy (or add ML models, Phase 4/10) and re-run walk-forward as the data archive grows.
2. Add login (Supabase Auth) and per-user access rules if more than one person will use it.
3. Phase 7+: broker OAuth, encrypted tokens, static IP, then the live manual-approval mode. Each step is gated.
