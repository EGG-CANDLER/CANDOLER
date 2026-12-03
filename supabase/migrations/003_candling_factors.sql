-- ============================================================
-- CANDOLER — Migration 003: Add candling factors to egg_scans
-- Run this migration in the Supabase SQL Editor AFTER deploying
-- the updated backend code. It is idempotent (safe to re-run).
-- ============================================================

alter table public.egg_scans
    add column if not exists light_condition text default null,
    add column if not exists light_intensity_score double precision default null,
    add column if not exists shell_color text not null default 'unknown',
    add column if not exists shell_thickness text not null default 'unknown',
    add column if not exists image_metrics jsonb not null default '{}'::jsonb;

do $$
begin
    if not exists (
        select 1
        from pg_constraint
        where conname = 'egg_scans_shell_color_check'
          and conrelid = 'public.egg_scans'::regclass
    ) then
        alter table public.egg_scans
            add constraint egg_scans_shell_color_check
            check (shell_color in ('white', 'brown', 'dark_brown', 'unknown'));
    end if;

    if not exists (
        select 1
        from pg_constraint
        where conname = 'egg_scans_shell_thickness_check'
          and conrelid = 'public.egg_scans'::regclass
    ) then
        alter table public.egg_scans
            add constraint egg_scans_shell_thickness_check
            check (shell_thickness in ('thin', 'normal', 'thick', 'unknown'));
    end if;

    if not exists (
        select 1
        from pg_constraint
        where conname = 'egg_scans_light_condition_check'
          and conrelid = 'public.egg_scans'::regclass
    ) then
        alter table public.egg_scans
            add constraint egg_scans_light_condition_check
            check (light_condition is null or light_condition in ('low', 'optimal', 'overexposed'));
    end if;
end
$$;
