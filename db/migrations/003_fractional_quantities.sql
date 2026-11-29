-- Fractional shares for US stocks (paper trading).
-- NSE quantities stay whole numbers; US quantities can be fractions such as 0.6214.
-- numeric(18,6) stores both exactly. Existing whole-number rows convert without change.
alter table public.paper_orders
  alter column quantity   type numeric(18,6) using quantity::numeric,
  alter column filled_qty type numeric(18,6) using filled_qty::numeric;

alter table public.paper_trades
  alter column quantity type numeric(18,6) using quantity::numeric;
