-- TradeGuard persistence (single-user, backend-only access).
--
-- Security model: every table has Row Level Security ENABLED and NO policies, and all
-- privileges are revoked from the anon/authenticated roles. The publishable key therefore
-- cannot read or write anything. Only the backend, using the project's SECRET key (kept in
-- backend/.env, never in the browser), can access these tables.
-- When multi-user login is added later, per-user policies replace this (see db/schema.sql).

-- ---------- key/value app state (config, strategy params, data source, active run) ----------
create table if not exists public.app_state (
  key         text primary key,
  value       jsonb not null,
  updated_at  timestamptz not null default now()
);

-- ---------- paper-trading runs (switching data source starts a new run) ----------
create table if not exists public.paper_runs (
  id            text primary key,
  data_source   text not null,              -- demo | replay
  started_at    timestamptz not null default now(),
  config        jsonb,
  last_session  date,
  ended_at      timestamptz
);

create table if not exists public.paper_orders (
  id               text primary key,
  run_id           text not null references public.paper_runs(id) on delete cascade,
  idempotency_key  text not null,
  signal_id        text,
  symbol           text not null,
  side             text not null check (side in ('BUY', 'SELL')),
  quantity         integer not null check (quantity > 0),
  order_type       text not null,
  status           text not null,
  filled_qty       integer not null default 0,
  avg_fill_price   double precision,
  message          text,
  mode             text not null default 'paper',
  created_at       timestamptz not null default now(),
  unique (run_id, idempotency_key)          -- duplicate-order protection survives restarts
);

create table if not exists public.paper_trades (
  id            text primary key,
  run_id        text not null references public.paper_runs(id) on delete cascade,
  symbol        text not null,
  side          text not null check (side in ('BUY', 'SELL')),
  quantity      integer not null,
  entry_price   double precision not null,
  exit_price    double precision not null,
  gross_pnl     double precision not null,
  charges       jsonb not null,
  net_pnl       double precision not null,
  exit_reason   text not null,
  strategy      text not null,
  opened_at     timestamptz not null,
  closed_at     timestamptz not null
);

create table if not exists public.paper_daily (
  run_id        text not null references public.paper_runs(id) on delete cascade,
  trade_date    date not null,
  realized_pnl  double precision not null default 0,
  charges       double precision not null default 0,
  trades        integer not null default 0,
  wins          integer not null default 0,
  suspended     boolean not null default false,
  primary key (run_id, trade_date)
);

-- ---------- append-only audit log ----------
create table if not exists public.audit_log (
  id       bigint generated always as identity primary key,
  run_id   text,
  at       timestamptz not null default now(),
  actor    text not null,
  event    text not null,
  details  jsonb not null default '{}'
);

create or replace function public.audit_log_is_append_only()
returns trigger language plpgsql set search_path = '' as $$
begin
  raise exception 'audit_log is append-only';
end $$;

drop trigger if exists audit_log_no_update on public.audit_log;
create trigger audit_log_no_update before update or delete on public.audit_log
  for each row execute function public.audit_log_is_append_only();

-- ---------- research results ----------
create table if not exists public.backtest_results (
  id          text primary key,
  type        text not null,                -- backtest | walk_forward
  created_at  timestamptz not null default now(),
  net_pnl     double precision,
  trades      integer,
  passed      boolean,
  result      jsonb not null
);

create table if not exists public.ml_models (
  id          text primary key,
  created_at  timestamptz not null default now(),
  kind        text not null,
  validated   boolean not null default false,
  storage_path text,                        -- model file in the private 'ml-models' bucket
  meta        jsonb not null
);

-- ---------- market data archive (grows over time; Yahoo only serves ~60 days of 5-min bars) ----------
create table if not exists public.candles (
  symbol    text not null,
  interval  text not null check (interval in ('1d', '5m')),
  ts        timestamptz not null,
  open      double precision not null,
  high      double precision not null,
  low       double precision not null,
  close     double precision not null,
  volume    bigint not null,
  source    text not null default 'yahoo',
  primary key (symbol, interval, ts)
);

-- ---------- indexes ----------
create index if not exists paper_trades_run_closed_idx on public.paper_trades (run_id, closed_at);
create index if not exists paper_orders_run_created_idx on public.paper_orders (run_id, created_at);
create index if not exists audit_log_run_at_idx on public.audit_log (run_id, at desc);
create index if not exists backtest_results_created_idx on public.backtest_results (created_at desc);
create index if not exists ml_models_created_idx on public.ml_models (created_at desc);

-- ---------- lock everything down to the backend ----------
do $$
declare t text;
begin
  foreach t in array array['app_state','paper_runs','paper_orders','paper_trades','paper_daily',
                           'audit_log','backtest_results','ml_models','candles'] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on public.%I from anon, authenticated', t);
  end loop;
end $$;

-- private bucket for trained model files
insert into storage.buckets (id, name, public)
values ('ml-models', 'ml-models', false)
on conflict (id) do nothing;
