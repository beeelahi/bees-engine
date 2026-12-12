-- Trade plans (paper). Run once in the Supabase SQL editor, after the accounts migration.
--
-- Who can do what (row level security; the website still holds only the public key, no service key anywhere):
--   * public.plan_roles says which accounts are the 'owner' (Bilal) and the 'bot' (the server's own login). Nobody
--     can read or change it from the website: rows are added here, in the SQL editor, by the project owner.
--   * the owner submits plans, reads his own plans and the engine's answers, confirms a reviewed plan, asks to cancel.
--   * the bot reads the owner's plans, writes its answers (plan_results) and moves a plan's status along.
--   * everyone else (any other signed-up user, or a visitor) sees and can do nothing here.
--   * 'paper' is the only mode the table accepts.

create table if not exists public.plan_roles (
  user_id uuid primary key references auth.users (id) on delete cascade,
  role    text not null check (role in ('owner', 'bot'))
);
alter table public.plan_roles enable row level security;
revoke all on public.plan_roles from anon, authenticated;

create or replace function public.plan_role() returns text
language sql stable security definer set search_path = '' as $$
  select role from public.plan_roles where user_id = (select auth.uid())
$$;
revoke all on function public.plan_role() from public, anon;
grant execute on function public.plan_role() to authenticated;

create table if not exists public.trade_plans (
  id         uuid primary key default gen_random_uuid(),
  user_id    uuid not null default auth.uid() references auth.users (id) on delete cascade,
  text       text not null check (char_length(text) between 10 and 8000),
  max_loss   numeric not null check (max_loss > 0 and max_loss <= 1000000),
  account    numeric check (account is null or (account > 0 and account <= 100000000)),
  leverage   numeric check (leverage is null or (leverage >= 1 and leverage <= 50)),
  mode       text not null default 'paper' check (mode = 'paper'),
  status     text not null default 'submitted' check (status in
               ('submitted', 'review', 'rejected', 'confirmed', 'active', 'cancel_requested', 'cancelled', 'done', 'stopped', 'ended')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists trade_plans_user on public.trade_plans (user_id, created_at desc);

create table if not exists public.plan_results (
  plan_id    uuid primary key references public.trade_plans (id) on delete cascade,
  user_id    uuid not null references auth.users (id) on delete cascade,
  result     jsonb not null check (pg_column_size(result) < 1000000),
  updated_at timestamptz not null default now()
);

alter table public.trade_plans  enable row level security;
alter table public.plan_results enable row level security;
revoke all on public.trade_plans, public.plan_results from anon;
grant select, insert, delete on public.trade_plans to authenticated;
grant update (status) on public.trade_plans to authenticated;           -- only the status can ever be changed
grant select, insert, update on public.plan_results to authenticated;

-- owner: own plans only
drop policy if exists "owner reads plans" on public.trade_plans;
create policy "owner reads plans" on public.trade_plans for select to authenticated
  using (user_id = (select auth.uid()) and (select public.plan_role()) = 'owner');
drop policy if exists "owner submits plans" on public.trade_plans;
create policy "owner submits plans" on public.trade_plans for insert to authenticated
  with check (user_id = (select auth.uid()) and (select public.plan_role()) = 'owner' and status = 'submitted' and mode = 'paper');
drop policy if exists "owner confirms or cancels" on public.trade_plans;
create policy "owner confirms or cancels" on public.trade_plans for update to authenticated
  using (user_id = (select auth.uid()) and (select public.plan_role()) = 'owner' and status in ('review', 'confirmed', 'active'))
  with check (user_id = (select auth.uid()) and status in ('confirmed', 'cancel_requested'));
drop policy if exists "owner deletes finished plans" on public.trade_plans;
create policy "owner deletes finished plans" on public.trade_plans for delete to authenticated
  using (user_id = (select auth.uid()) and (select public.plan_role()) = 'owner'
         and status in ('submitted', 'review', 'rejected', 'cancelled', 'done', 'stopped', 'ended'));
drop policy if exists "owner reads results" on public.plan_results;
create policy "owner reads results" on public.plan_results for select to authenticated
  using (user_id = (select auth.uid()) and (select public.plan_role()) = 'owner');

-- bot: reads the owner's plans, moves the status, writes results
drop policy if exists "bot reads plans" on public.trade_plans;
create policy "bot reads plans" on public.trade_plans for select to authenticated
  using ((select public.plan_role()) = 'bot');
drop policy if exists "bot moves status" on public.trade_plans;
create policy "bot moves status" on public.trade_plans for update to authenticated
  using ((select public.plan_role()) = 'bot') with check ((select public.plan_role()) = 'bot');
drop policy if exists "bot writes results" on public.plan_results;
create policy "bot writes results" on public.plan_results for all to authenticated
  using ((select public.plan_role()) = 'bot')
  with check ((select public.plan_role()) = 'bot'
              and exists (select 1 from public.trade_plans t where t.id = plan_id and t.user_id = plan_results.user_id));

-- no table can be used as free storage: at most 200 plans per account
create or replace function public.plans_limit() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  if (select count(*) from public.trade_plans where user_id = new.user_id) >= 200 then
    raise exception 'plan limit reached (200): delete finished plans first';
  end if;
  return new;
end $$;
drop trigger if exists trade_plans_limit on public.trade_plans;
create trigger trade_plans_limit before insert on public.trade_plans for each row execute function public.plans_limit();

drop trigger if exists trade_plans_touch on public.trade_plans;
create trigger trade_plans_touch before update on public.trade_plans for each row execute function public.touch_updated_at();
drop trigger if exists plan_results_touch on public.plan_results;
create trigger plan_results_touch before update on public.plan_results for each row execute function public.touch_updated_at();

-- After running this file, add the two accounts (find their ids under Authentication > Users):
--   insert into public.plan_roles (user_id, role) values ('<your user id>', 'owner'), ('<bot user id>', 'bot');
