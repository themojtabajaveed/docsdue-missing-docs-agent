-- Supabase / Postgres schema for Missing-Docs Agent. Synthetic data only. Safe to re-run (if not exists).
create table if not exists clients (
  id uuid primary key default gen_random_uuid(),
  external_id text unique, name text not null, client_type text not null check (client_type in ('sole_trader_sa','ltd_year_end','vat_quarterly')),
  flags jsonb not null default '{}', period_start date, period_months int, contact_email text, company_number text,
  is_synthetic boolean not null default true, created_at timestamptz default now());
create table if not exists documents (
  id uuid primary key default gen_random_uuid(), client_id uuid references clients on delete cascade,
  file_path text not null, mime_type text, source text, received_at timestamptz default now(),
  status text not null default 'received' check (status in ('received','extracted','needs_review','accepted','rejected')));
create table if not exists extractions (
  id uuid primary key default gen_random_uuid(), document_id uuid references documents on delete cascade,
  provider text, model text, prompt_version text,
  doc_type text, doc_date date, total_gbp numeric(12,2), counterparty text, period text,
  confidence jsonb not null default '{}',   -- per-field 0..1
  raw jsonb, created_at timestamptz default now());
create table if not exists checklist_results (
  id uuid primary key default gen_random_uuid(), client_id uuid references clients on delete cascade,
  rule_id text not null, status text not null check (status in ('complete','missing','unclear')),
  detail text, severity text, source text, computed_at timestamptz default now());
create table if not exists chases (
  id uuid primary key default gen_random_uuid(), client_id uuid references clients on delete cascade,
  missing_items jsonb not null, draft_subject text, draft_body text,
  status text not null default 'draft' check (status in ('draft','approved','sent','cancelled','resolved')),
  approved_by text, approved_at timestamptz, sent_at timestamptz, next_reminder_at timestamptz, reminder_count int default 0);
create table if not exists audit_log (
  id bigserial primary key, ts timestamptz default now(), actor text not null,  -- 'system','llm:<model>','user:<id>'
  action text not null, client_id uuid, document_id uuid, payload jsonb);

-- Security: Row Level Security ON with no policies = the public anon key can read/write nothing.
-- Only the backend (service_role key, which bypasses RLS) touches these tables. Add policies later if a client-facing app needs them.
alter table clients enable row level security; alter table documents enable row level security; alter table extractions enable row level security;
alter table checklist_results enable row level security; alter table chases enable row level security; alter table audit_log enable row level security;
-- One current checklist row per client+rule so syncing is an upsert
create unique index if not exists checklist_client_rule on checklist_results (client_id, rule_id);
