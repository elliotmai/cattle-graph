-- Synthetic pedigree for local graph testing (never loaded anywhere real).
-- 12 generations-ish of ~400 animals per generation with a few popular sires,
-- so linebreeding, siblings and half siblings all exist.
-- Prereq: psql -f deploy/catalog.sql on a throwaway database (see test/README in graph.md).
truncate catalog.animal cascade;
set session_replication_role = replica;
with params as (select 8 as gens, 300 as per),
names as (
  select unnest(array['Montego','Bandera','Thunder','Prairie','Copper','Maverick','Ruby','Juniper','Atlas','Cinder','Willow','Gunner','Saddle','Harvest','Lariat','Mesa']) n
),
gen as (select g, i from generate_series(0,7) g, generate_series(1,300) i),
rows as (
  select 'G'||g||'-'||i as uid,
    g, i,
    (select n from names offset ((g*7+i) % 16) limit 1) || ' ' || (array['Ranch','Farms','Acres','Creek'])[1+ (i%4)] || ' ' || (100*g+i) as nm,
    case when i % 2 = 0 then 'F' else 'M' end as sex
  from gen
)
insert into catalog.animal (uid, intl_id, name, name_norm, sex, dob, tattoo, color, horn_status, sire_uid, dam_uid)
select uid, 'USA'||replace(uid,'-',''), nm, upper(nm), sex,
  (2024 - g*3 - (i%3))::text || '-0' || (1 + i%9) || '-1' || (i%9),
  'T'||i, (array['Red','Black','White','Roan'])[1+i%4], (array['Polled','Horned','Scurred'])[1+i%3],
  -- parents come from the previous generation (g+1), with a few popular sires reused
  case when g = 7 then null else 'G'||(g+1)||'-'||(case when i % 5 = 0 then 2 * (1 + (i % 6)) - 1 else 2 * (1 + (i * 7 + g) % 150) - 1 end) end,
  case when g = 7 then null else 'G'||(g+1)||'-'||(2 * (1 + (i * 11 + g) % 150)) end
from rows;
set session_replication_role = origin;
insert into catalog.registration (association, reg_number, animal_uid, name_as_recorded, owner, stub)
select (array['SHORT','MAINE','CHIA','SIMM','RED'])[1+ (i%5)], 'R'||(g*1000+i), 'G'||g||'-'||i,
  name, (array['Prairie Hill Ranch','Eastview Farms','Eli Test Herd','Copper Creek'])[1+ (i%4)], false
from catalog.animal a, lateral (select split_part(uid,'-',1)::text, 1) x(gg, o),
  lateral (select substr(uid,2,1)::int g, split_part(uid,'-',2)::int i) y;
insert into catalog.defect_test select uid, (array['PHA','TH','CA'])[1+ (row_number() over ())::int % 3], (array['F','C','F','F'])[1+ (row_number() over ())::int % 4] from catalog.animal where uid like 'G0-%' or uid like 'G1-%';
