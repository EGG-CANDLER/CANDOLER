-- ============================================================
-- CANDOLER — Migration 004: Add detections column to egg_scans
-- Run this migration in the Supabase SQL Editor AFTER deploying
-- the updated backend code. It is idempotent (safe to re-run).
-- ============================================================

alter table public.egg_scans
    add column if not exists detections jsonb default null;
