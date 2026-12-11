-- COPY of elliotmai/hive supabase/migrations/20261203080000_catalog.sql, for
-- test_pg_backend.py and for a local Postgres. The Hive migration is the source
-- of truth; change it there first, then copy it here.

-- The registry catalog: every animal the cattle-graph crawler has read from
-- the breed associations (Chianina, Maine-Anjou, Shorthorn, Angus), moving
-- here from Neo4j Aura. Same model as cattle-graph's schema.cypher, as tables:
--
--   animal        one row per real animal, deduplicated across registries.
--                 uid is the International ID (or TMP-... until one is known).
--                 sire_uid / dam_uid are the pedigree: a parent is an animal.
--   registration  one per (association, reg_number); EPDs and the free-form
--                 attributes bag stay JSON so each registry's copy survives.
--   composition   breed percentages.   defect_test   F / C / S per locus.
--   dna_case      DNA case numbers, a fallback dedup key.
--
-- Nothing here is household data, and browsers never read it: no grants to
-- anon or authenticated, and the schema is not exposed to the REST API.
--   catalog_loader  the crawler box's loader: writes everything here.
--   catalog_reader  GalaxyFarm and Hive's servers: read only.
-- Both passwords are set separately, out of migration history.

create schema if not exists catalog;
create extension if not exists pg_trgm with schema extensions;

create table if not exists catalog.animal (
  uid          text primary key,
  intl_id      text,
  name         text,
  name_norm    text,
  sex          text,
  dob          text,          -- as the registry printed it (YYYY-MM-DD when parsed)
  tattoo       text,
  color        text,
  horn_status  text,
  sire_uid     text references catalog.animal(uid) on delete set null deferrable initially deferred,
  dam_uid      text references catalog.animal(uid) on delete set null deferrable initially deferred,
  updated_at   timestamptz not null default now(),
  check (sire_uid is distinct from uid and dam_uid is distinct from uid)
);

create table if not exists catalog.registration (
  association  text not null,
  reg_number   text not null,
  animal_uid   text not null references catalog.animal(uid) on delete cascade deferrable initially deferred,
  name_as_recorded text,      -- the name as this registry spells it
  owner        text,
  breeder      text,
  epds         jsonb,
  attributes   jsonb,
  source_url   text,
  scraped_at   text,
  stub         boolean not null default false,  -- known only from a pedigree, never crawled
  via_cross_ref boolean not null default false, -- learned from another registry's page
  primary key (association, reg_number)
);

create table if not exists catalog.composition (
  animal_uid text not null references catalog.animal(uid) on delete cascade deferrable initially deferred,
  breed      text not null,
  percent    numeric,
  primary key (animal_uid, breed)
);

create table if not exists catalog.defect_test (
  animal_uid text not null references catalog.animal(uid) on delete cascade deferrable initially deferred,
  defect     text not null,
  status     text not null,
  primary key (animal_uid, defect)
);

create table if not exists catalog.dna_case (
  case_id    text primary key,
  animal_uid text not null references catalog.animal(uid) on delete cascade deferrable initially deferred
);

-- Dedup lookups the loader makes on every record.
create index if not exists animal_intl_id      on catalog.animal (intl_id);
create index if not exists animal_name_norm_dob on catalog.animal (name_norm, dob);
create index if not exists animal_tattoo_dob   on catalog.animal (tattoo, dob, sex);
-- Pedigree walks go child -> parent by primary key; these answer "whose sire is he".
create index if not exists animal_sire on catalog.animal (sire_uid);
create index if not exists animal_dam  on catalog.animal (dam_uid);
-- Part-of-name and tattoo search: a straw labelled "Montego Bay" is
-- "ZNT MONTEGO BAY 901W" here. Trigram GIN answers LIKE '%...%' directly.
create index if not exists animal_name_norm_trgm on catalog.animal using gin (name_norm extensions.gin_trgm_ops);
create index if not exists animal_tattoo_trgm    on catalog.animal using gin (tattoo extensions.gin_trgm_ops);
-- Exact and starts-with matches on the name and tattoo, for search ranking.
create index if not exists animal_name_norm_prefix on catalog.animal (name_norm text_pattern_ops);
create index if not exists animal_tattoo           on catalog.animal (tattoo text_pattern_ops);
create index if not exists registration_animal   on catalog.registration (animal_uid);
create index if not exists registration_number   on catalog.registration (reg_number);
create index if not exists registration_number_trgm on catalog.registration using gin (reg_number extensions.gin_trgm_ops);
-- Herd search by part of an owner's name (cattle-graph /graph). Hive migration 20261210030000.
create index if not exists registration_owner_trgm on catalog.registration using gin (owner extensions.gin_trgm_ops);
create index if not exists composition_breed on catalog.composition (breed, percent);
create index if not exists defect_test_defect on catalog.defect_test (defect, status);
create index if not exists dna_case_animal on catalog.dna_case (animal_uid);

alter table catalog.animal       enable row level security;
alter table catalog.registration enable row level security;
alter table catalog.composition  enable row level security;
alter table catalog.defect_test  enable row level security;
alter table catalog.dna_case     enable row level security;

-- Ancestors of one animal, nearest first, at most `generations` up (capped at
-- 20: a mistyped registration can make an animal its own grandsire, and the
-- cap is what stops that walk). `path` reads from the subject outwards:
-- '{sire,dam}' is the sire's dam. One row per (ancestor, path), so an animal
-- who appears twice in a pedigree (linebreeding) appears twice here.
create or replace function catalog.ancestors(subject text, generations int default 5)
returns table (uid text, generation int, path text[])
language sql stable
set search_path = catalog, pg_temp
as $$
  with recursive walk(uid, generation, path) as (
    select a.uid, 0, array[]::text[] from catalog.animal a where a.uid = subject
    union all
    select p.parent, w.generation + 1, w.path || p.role
    from walk w
    join catalog.animal c on c.uid = w.uid
    cross join lateral (values (c.sire_uid, 'sire'), (c.dam_uid, 'dam')) as p(parent, role)
    where p.parent is not null and w.generation < least(greatest(generations, 1), 20)
  )
  select uid, generation, path from walk where generation > 0;
$$;

-- Fold one animal into another: what the loader does when a stub turns out to
-- be an animal it already has (Neo4j used apoc.refactor.mergeNodes). keep's
-- own values win; drop's fill the gaps. Children of drop become keep's.
create or replace function catalog.merge_animals(keep text, drop text)
returns void
language plpgsql
set search_path = catalog, pg_temp
as $$
begin
  if keep = drop then return; end if;
  update catalog.animal k set
    intl_id = coalesce(k.intl_id, d.intl_id), name = coalesce(k.name, d.name),
    name_norm = coalesce(k.name_norm, d.name_norm), sex = coalesce(k.sex, d.sex),
    dob = coalesce(k.dob, d.dob), tattoo = coalesce(k.tattoo, d.tattoo),
    color = coalesce(k.color, d.color), horn_status = coalesce(k.horn_status, d.horn_status),
    sire_uid = coalesce(k.sire_uid, nullif(d.sire_uid, keep)),
    dam_uid = coalesce(k.dam_uid, nullif(d.dam_uid, keep)),
    updated_at = now()
  from catalog.animal d where k.uid = keep and d.uid = drop;
  update catalog.animal set sire_uid = keep where sire_uid = drop and uid <> keep;
  update catalog.animal set dam_uid  = keep where dam_uid  = drop and uid <> keep;
  update catalog.animal set sire_uid = null where uid = keep and sire_uid = drop;
  update catalog.animal set dam_uid  = null where uid = keep and dam_uid  = drop;
  update catalog.registration set animal_uid = keep where animal_uid = drop;
  update catalog.dna_case set animal_uid = keep where animal_uid = drop;
  insert into catalog.composition (animal_uid, breed, percent)
    select keep, breed, percent from catalog.composition where animal_uid = drop
    on conflict do nothing;
  insert into catalog.defect_test (animal_uid, defect, status)
    select keep, defect, status from catalog.defect_test where animal_uid = drop
    on conflict do nothing;
  delete from catalog.animal where uid = drop;
end $$;

do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'catalog_loader') then
    create role catalog_loader login noinherit nocreatedb nocreaterole nobypassrls connection limit 4;
  end if;
  if not exists (select 1 from pg_roles where rolname = 'catalog_reader') then
    create role catalog_reader login noinherit nocreatedb nocreaterole nobypassrls connection limit 10;
  end if;
end $$;

revoke all on schema catalog from public;
revoke all on all tables in schema catalog from public, anon, authenticated;
revoke all on all functions in schema catalog from public, anon, authenticated;

grant usage on schema catalog to catalog_loader, catalog_reader, service_role;
grant usage on schema extensions to catalog_loader, catalog_reader;
grant select, insert, update, delete on all tables in schema catalog to catalog_loader;
grant select on all tables in schema catalog to catalog_reader, service_role;
grant execute on function catalog.ancestors(text, int) to catalog_loader, catalog_reader, service_role;
grant execute on function catalog.merge_animals(text, text) to catalog_loader;

alter role catalog_reader set statement_timeout = '15s';
alter role catalog_reader set search_path = catalog, extensions;
alter role catalog_loader set statement_timeout = '5min';
alter role catalog_loader set search_path = catalog, extensions;

do $$
declare t text;
begin
  foreach t in array array['animal', 'registration', 'composition', 'defect_test', 'dna_case'] loop
    execute format('drop policy if exists "reader reads" on catalog.%I', t);
    execute format('create policy "reader reads" on catalog.%I for select to catalog_reader, service_role using (true)', t);
    execute format('drop policy if exists "loader writes" on catalog.%I', t);
    execute format('create policy "loader writes" on catalog.%I for all to catalog_loader using (true) with check (true)', t);
  end loop;
end $$;
