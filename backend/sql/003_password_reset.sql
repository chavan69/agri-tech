-- ===========================================================================
-- 02build AgriTech - password reset (Gmail SMTP)
-- Safe to re-run. Adds users.email and the single-use reset token table.
-- ===========================================================================

alter table public.users add column if not exists email text;

comment on column public.users.email is 'Optional login email used for password resets (stored lowercase).';

create unique index if not exists idx_users_email_unique
    on public.users (lower(email))
    where email is not null;

create table if not exists public.password_reset_tokens (
    id         uuid primary key default gen_random_uuid(),
    user_id    uuid not null references public.users (id) on delete cascade,
    token_hash text not null unique,
    expires_at timestamptz not null,
    used_at    timestamptz,
    created_at timestamptz not null default now()
);

comment on table public.password_reset_tokens is
    'SHA-256 hashes of single-use password reset tokens emailed via Gmail SMTP.';

create index if not exists idx_password_reset_tokens_user
    on public.password_reset_tokens (user_id);

create index if not exists idx_password_reset_tokens_expires
    on public.password_reset_tokens (expires_at);

-- Only the service-role API touches this table: enable RLS with no anon policies.
alter table public.password_reset_tokens enable row level security;

-- Make PostgREST/Supabase's API pick up the new column and table immediately.
notify pgrst, 'reload schema';
