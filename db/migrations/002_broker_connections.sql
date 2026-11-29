-- Broker connections (Phase 7). Backend-only, like every other table.
-- The broker access token is stored ENCRYPTED (Fernet, key in backend/.env TOKEN_ENCRYPTION_KEY),
-- so even someone reading this table cannot use the token without the backend's key.
create table if not exists public.broker_connections (
  broker              text primary key,                -- 'zerodha'
  broker_user_id      text,
  broker_user_name    text,
  token_encrypted     text,                            -- null when disconnected
  expires_at          timestamptz,                     -- Kite: 06:00 IST the next day
  connected_at        timestamptz,
  static_ip_confirmed boolean not null default false,  -- user confirms IP registered with the broker
  algo_rules_read     boolean not null default false,  -- user confirms they read broker/SEBI API rules
  updated_at          timestamptz not null default now()
);

alter table public.broker_connections enable row level security;
revoke all on public.broker_connections from anon, authenticated;
