-- ===========================================================================
-- 02build AgriTech - machinery listing photo
-- Safe to re-run. Adds an optional image URL or base64 data URL column.
-- ===========================================================================

alter table public.machinery_listings add column if not exists image text;

comment on column public.machinery_listings.image is
    'Optional listing photo: external URL or compressed base64 data URL.';

-- Make PostgREST/Supabase's API pick up the new column immediately.
notify pgrst, 'reload schema';
