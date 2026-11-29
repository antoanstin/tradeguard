-- FUTURE multi-user TradeGuard schema (per-user RLS via Supabase Auth). NOT applied yet.
-- The schema actually in use is db/migrations/001_tradeguard_persistence.sql (single-user, backend-only).
-- Run in the Supabase SQL editor. Every user table has RLS: user_id = auth.uid().

create extension if not exists "pgcrypto";

-- ---------- enums ----------
create type trading_mode   as enum ('paper', 'manual_approval', 'automated');
create type order_side     as enum ('BUY', 'SELL');
create type order_status   as enum ('pending', 'submitted', 'open', 'partially_filled', 'filled',
                                    'cancelled', 'rejected', 'failed');
create type signal_status  as enum ('proposed', 'approved', 'rejected', 'expired', 'executed', 'blocked');
create type exchange_code  as enum ('NSE', 'BSE');

-- ---------- users & config ----------
create table profiles (
  id          uuid primary key references auth.users(id) on delete cascade,
  full_name   text,
  created_at  timestamptz not null default now()
);

create table trading_config (
  user_id               uuid primary key references profiles(id) on delete cascade,
  capital               numeric(14,2) not null check (capital > 0),
  max_daily_loss        numeric(14,2) not null check (max_daily_loss > 0),
  max_loss_per_trade    numeric(14,2) not null check (max_loss_per_trade > 0),
  daily_profit_target   numeric(14,2),
  capital_per_trade_pct numeric(5,2)  not null check (capital_per_trade_pct > 0 and capital_per_trade_pct <= 100),
  max_exposure_pct      numeric(5,2)  not null default 50,
  max_trades_per_day    int           not null default 5,
  mode                  trading_mode  not null default 'paper',
  live_enabled          boolean       not null default false,   -- must be flipped explicitly
  live_enabled_at       timestamptz,
  updated_at            timestamptz   not null default now(),
  check (max_daily_loss <= capital),
  check (max_loss_per_trade <= max_daily_loss)
);

create table broker_connections (
  id                  uuid primary key default gen_random_uuid(),
  user_id             uuid not null references profiles(id) on delete cascade,
  broker              text not null check (broker in ('zerodha', 'upstox', 'angelone')),
  token_encrypted     bytea,            -- AES-GCM ciphertext; key lives only in backend env/KMS
  token_expires_at    timestamptz,
  static_ip           inet,
  permissions_checked boolean not null default false,
  algo_id             text,             -- broker/exchange algo tag where applicable
  connected_at        timestamptz not null default now(),
  unique (user_id, broker)
);

-- ---------- market data ----------
create table instruments (
  id          bigserial primary key,
  symbol      text not null,
  exchange    exchange_code not null,
  name        text,
  isin        text,
  sector      text,
  tick_size   numeric(10,4) not null default 0.05,
  lot_size    int not null default 1,
  active      boolean not null default true,
  unique (symbol, exchange)
);

create table candles (
  instrument_id bigint not null references instruments(id),
  interval      text not null check (interval in ('1m','5m','15m','1h','1d','1w','1M')),
  ts            timestamptz not null,
  open numeric(14,4) not null, high numeric(14,4) not null,
  low  numeric(14,4) not null, close numeric(14,4) not null,
  volume bigint not null,
  source text not null,
  primary key (instrument_id, interval, ts)
) partition by range (ts);
-- create monthly partitions, e.g.:
-- create table candles_2026_12 partition of candles for values from ('2026-12-01') to ('2027-01-01');

create table fundamentals (
  instrument_id   bigint not null references instruments(id),
  period_end      date not null,
  period_type     text not null check (period_type in ('Q','FY')),
  revenue         numeric(18,2),
  net_profit      numeric(18,2),
  eps             numeric(12,4),
  debt_to_equity  numeric(10,4),
  operating_cash_flow numeric(18,2),
  pe_ratio        numeric(10,4),
  source          text not null,
  primary key (instrument_id, period_end, period_type)
);

-- ---------- analysis, models, signals ----------
create table models (
  id           uuid primary key default gen_random_uuid(),
  name         text not null,
  version      text not null,
  metrics      jsonb not null default '{}',
  validated    boolean not null default false,   -- set only by the validation pipeline
  validated_at timestamptz,
  created_at   timestamptz not null default now(),
  unique (name, version)
);

create table analysis_snapshots (
  id            uuid primary key default gen_random_uuid(),
  instrument_id bigint not null references instruments(id),
  as_of         timestamptz not null,
  indicators    jsonb not null,
  risk_score    numeric(5,2) not null check (risk_score between 0 and 100),
  reasons       jsonb not null,
  model_id      uuid references models(id),
  data_source   text not null
);

create table signals (
  id               uuid primary key default gen_random_uuid(),
  user_id          uuid not null references profiles(id) on delete cascade,
  instrument_id    bigint not null references instruments(id),
  side             order_side not null,
  entry_price      numeric(14,4) not null,
  stop_loss        numeric(14,4) not null,
  target           numeric(14,4) not null,
  quantity         int not null check (quantity > 0),
  risk_reward      numeric(8,3) not null,
  est_charges      numeric(12,2) not null,
  probability      numeric(5,4),
  reasons          jsonb not null,
  status           signal_status not null default 'proposed',
  block_reason     text,
  model_id         uuid references models(id),
  created_at       timestamptz not null default now(),
  decided_at       timestamptz,
  expires_at       timestamptz not null
);

-- ---------- orders, trades, positions ----------
create table orders (
  id                uuid primary key default gen_random_uuid(),
  user_id           uuid not null references profiles(id) on delete cascade,
  signal_id         uuid references signals(id),
  idempotency_key   text not null,
  mode              trading_mode not null,
  broker            text not null,           -- 'paper' for simulated
  broker_order_id   text,
  instrument_id     bigint not null references instruments(id),
  side              order_side not null,
  order_type        text not null check (order_type in ('MARKET','LIMIT','SL','SL-M')),
  product           text not null default 'MIS',
  quantity          int not null check (quantity > 0),
  price             numeric(14,4),
  trigger_price     numeric(14,4),
  filled_qty        int not null default 0,
  avg_fill_price    numeric(14,4),
  status            order_status not null default 'pending',
  status_message    text,
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now(),
  unique (user_id, idempotency_key)            -- duplicate-order protection
);

create table positions (
  id              uuid primary key default gen_random_uuid(),
  user_id         uuid not null references profiles(id) on delete cascade,
  instrument_id   bigint not null references instruments(id),
  mode            trading_mode not null,
  side            order_side not null,
  quantity        int not null,
  avg_price       numeric(14,4) not null,
  stop_loss       numeric(14,4) not null,       -- mandatory
  target          numeric(14,4) not null,
  opened_at       timestamptz not null default now(),
  closed_at       timestamptz
);

create table trades (
  id              uuid primary key default gen_random_uuid(),
  user_id         uuid not null references profiles(id) on delete cascade,
  position_id     uuid references positions(id),
  instrument_id   bigint not null references instruments(id),
  mode            trading_mode not null,
  side            order_side not null,
  quantity        int not null,
  entry_price     numeric(14,4) not null,
  exit_price      numeric(14,4) not null,
  gross_pnl       numeric(14,2) not null,
  charges         jsonb not null,               -- brokerage, stt, exchange, sebi, stamp, gst
  net_pnl         numeric(14,2) not null,
  exit_reason     text not null,                -- target | stop_loss | square_off | manual | kill_switch
  strategy        text not null,
  opened_at       timestamptz not null,
  closed_at       timestamptz not null
);

create table daily_pnl (
  user_id       uuid not null references profiles(id) on delete cascade,
  trade_date    date not null,
  mode          trading_mode not null,
  realized_pnl  numeric(14,2) not null default 0,
  charges       numeric(14,2) not null default 0,
  trades_count  int not null default 0,
  wins          int not null default 0,
  suspended     boolean not null default false,
  primary key (user_id, trade_date, mode)
);

create table backtests (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid not null references profiles(id) on delete cascade,
  strategy      text not null,
  params        jsonb not null,
  period_start  date not null,
  period_end    date not null,
  metrics       jsonb not null,        -- net pnl, win rate, max drawdown, sharpe, trades
  equity_curve  jsonb not null,
  created_at    timestamptz not null default now()
);

-- ---------- audit (append-only) ----------
create table audit_log (
  id         bigserial primary key,
  user_id    uuid references profiles(id),
  at         timestamptz not null default now(),
  actor      text not null,          -- 'user' | 'engine' | 'risk_manager' | 'kill_switch'
  event      text not null,
  details    jsonb not null default '{}'
);
revoke update, delete on audit_log from authenticated, anon;

-- ---------- RLS ----------
do $$
declare t text;
begin
  foreach t in array array['trading_config','broker_connections','signals','orders',
                           'positions','trades','daily_pnl','backtests'] loop
    execute format('alter table %I enable row level security', t);
    execute format('create policy own_rows on %I for all using (user_id = auth.uid()) with check (user_id = auth.uid())', t);
  end loop;
end $$;

alter table profiles enable row level security;
create policy own_profile on profiles for all using (id = auth.uid()) with check (id = auth.uid());

alter table audit_log enable row level security;
create policy read_own_audit on audit_log for select using (user_id = auth.uid());
create policy insert_own_audit on audit_log for insert with check (user_id = auth.uid());

-- Broker tokens are read/written by the backend's service role only.
-- Clients get a token-free status view (owner-privileged, filtered to the caller).
revoke all on broker_connections from authenticated, anon;
create view broker_connection_status as
  select id, user_id, broker, token_expires_at, static_ip, permissions_checked, connected_at,
         (token_encrypted is not null and token_expires_at > now()) as connected
  from broker_connections
  where user_id = auth.uid();
grant select on broker_connection_status to authenticated;

create index on orders (user_id, created_at desc);
create index on trades (user_id, closed_at desc);
create index on signals (user_id, status, created_at desc);
