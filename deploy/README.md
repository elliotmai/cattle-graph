# Deploying to Lightsail

Ubuntu 24.04 LTS, 4 GB / 2 vCPU / 80 GB. The Python needs no changes for
Linux -- every Windows-specific call in the tree is already behind an
`os.name == "nt"` guard. What changes is the process supervisor: systemd
replaces the four console windows `scale.ps1` used to open.

## 1. Create the instance

Paste `lightsail-launch.sh` into the **Launch script** box. It installs
Python, Node 22 (muster needs >= 20.6; Ubuntu ships 18), swap, a journal
cap and unattended security upgrades, then stops. It fetches nothing and
contains no secrets -- the launch script stays visible in the Lightsail
console forever.

Then, before anything else:

- **Firewall**: restrict SSH (22) to your own IP. Leave 8787 closed.
- **Static IP**: attach one, or the address changes on every stop/start.
- **Automatic snapshots**: turn them on. Seven rolling dailies is the only
  thing standing between you and re-crawling three months of pedigrees.

## 2. Upload code and crawl state

The crawlers must be **stopped** while you copy. `frontier_*.db` is live
SQLite; a hot copy is a torn database. The JSONL files are safe either way
(`JsonlWriter.write` flushes per record), and the frontier is transactional,
so stopping is cheap -- you lose at most the animal in flight.

```bash
# from the Windows box, crawlers stopped
tar -czf cattle-state.tgz -C /c/cattle-graph \
    data_CHIA.jsonl data_MAINE.jsonl data_SHORT.jsonl \
    frontier_CHIA.db frontier_MAINE.db frontier_SHORT.db \
    status_*.json load_offsets.json

scp -i key.pem cattle-state.tgz ubuntu@<static-ip>:/opt/cattle-graph/
git clone <this repo> /tmp/cg && cp -r /tmp/cg/. /opt/cattle-graph/
tar -xzf /opt/cattle-graph/cattle-state.tgz -C /opt/cattle-graph/
```

Verify the frontiers arrived intact before deleting anything locally:

```bash
for db in /opt/cattle-graph/frontier_*.db; do
  sqlite3 "$db" "PRAGMA integrity_check; SELECT status, COUNT(*) FROM queue GROUP BY status;"
done
```

The `done` counts must match what the Windows box last reported:
**CHIA 103,876 · MAINE 101,778 · SHORT 94,849**.

## 3. Bootstrap and start

```bash
sudo cattle-bootstrap                 # venv + systemd units
sudo nano /etc/cattle-graph.env       # rotate the Aura password first
bash /opt/cattle-graph/deploy/scale.sh
```

## Running it

```bash
./deploy/state.py                     # crawl, loader lag and graph counts
bash deploy/status.sh                 # the old four-windows view
journalctl -u crawl@CHIA -f           # one crawler's output
sudo systemctl restart crawl@MAINE    # safe any time
bash deploy/load_all.sh               # push into Neo4j, idempotent
```

### Adding a breed

A new association needs one seed in its own frontier, then its unit. The
code must be in `SUBDOMAIN_BY_CODE` (`digitalbeef.py`) and in `ASSOCIATIONS`
(`dashboard_web.py`, so the auto-loader tails its JSONL). Limousin and
Braunvieh were added this way on 2026-12-03:

```bash
cd /opt/cattle-graph && git pull
for pair in LIMI:NPM2158196 BRAUN:OB99386; do
  code=${pair%%:*}; reg=${pair#*:}
  sudo -u ubuntu .venv/bin/python crawl.py --association $code --seed $reg \
      --db frontier_$code.db --add-seeds-only
done
sudo systemctl enable --now crawl@LIMI crawl@BRAUN
sudo systemctl restart cattle-dashboard     # picks up the new ASSOCIATIONS
```

Simmental (`SIMM`) works the same way with seed `3561070`, but it is read
from herdbook.org by `simmental.py`, not DigitalBeef. Herdbook has no public
progeny view, so from a seed the crawl only climbs to ancestors. ASA numbers
are sequential, so queue the rest with an enumeration (it only adds rows; the
unit drains them at the usual delay, two requests per animal):

```bash
sudo -u ubuntu .venv/bin/python crawl.py --association SIMM \
    --db frontier_SIMM.db --enumerate 3000000 4100000 --add-seeds-only
```

Tank breeds: `sudo bash deploy/add_breeds.sh` queues Brahman (`BRAH`,
seed 300000) and starts its crawler, adds it to `REFRESH_BREEDS`, and
restarts the dashboard. Widen one breed at a time afterwards (Gelbvieh
`GELB`, Santa Gertrudis `SGBI`, Beefmaster `BBU` are also on DigitalBeef) and
recheck Supabase Disk IO after the first big load of each.

### Catching new registrations in finished breeds

`deploy/refresh.py` re-opens a finished breed: it re-queues the parents of
every animal born in the last `--years` (and those young animals), whose
progeny tabs list any new calf, and for numeric registries the next 3,000
numbers past the highest seen. `cattle-refresh.timer` runs it daily, with
`REFRESH_YEARS` (default 1), for the breeds in `REFRESH_BREEDS` (in
`/etc/cattle-graph.env`). The crawlers run with `--idle-wait 900`, so a
finished one stays up, checks its frontier every 15 minutes and picks up
whatever the refresh re-opened; it never exits into a systemd restart loop.
Every breed in `REFRESH_BREEDS` needs its `crawl@` unit enabled. Steers stay
out: the crawler and the loader both skip them. On the board and in Brain a
breed that finished once and is re-checking shows as a refresh, and the phone
only hears about a breed's first finish.

A blocked crawler (any breed, or the Angus lane) gets one gentle probe a day
from the refresh, `deploy/retry_blocked.sh`: at most two animals at a
10-second pace, giving up on the first refusal. If the site answers, the
crawler starts again; if not, it stays stopped and the phone hears "still
blocked" once for that refusal.

```bash
echo 'REFRESH_BREEDS="MAINE SHORT CHIA"' | sudo tee -a /etc/cattle-graph.env
sudo install -m 0644 deploy/cattle-refresh.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now cattle-refresh.timer
./deploy/refresh.py MAINE SHORT --dry-run     # what a run would queue
```

### Angus, through herdbook

angus.org blocks crawlers (an Imperva check), and we do not get around that.
Herdbook.org carries every Angus animal that appears in a Simmental pedigree,
under its own ASA number and with its pedigree, and finds it by its Angus
number (`USAAN13054003`). `deploy/angus_seeds.py` lists every Angus number the
crawled breeds cite, for the SIMM crawler to look up:

```bash
./deploy/angus_seeds.py > /tmp/angus_seeds.txt
sudo -u ubuntu .venv/bin/python crawl.py --association SIMM \
    --db frontier_SIMM.db --seeds-file /tmp/angus_seeds.txt --add-seeds-only
```

Each one found lands as a SIMM registration with an ANGUS cross-ref, so it
merges onto the Angus node. Full Angus coverage still needs the American Angus
Association's permission or a data export.

### Clearing the old cross-registry failures

Before `--stay-in-association`, the crawlers queued the Angus and Simmental
numbers their pedigrees cite. Angus is behind a JS challenge and Simmental is
not on DigitalBeef, so those rows (105 in CHIA, 1 in MAINE) sit as failures
forever. Park them, once, with the crawler stopped:

```bash
for c in CHIA MAINE SHORT; do
  sudo systemctl stop crawl@$c
  sudo -u ubuntu .venv/bin/python crawl.py --association $c \
      --db frontier_$c.db --skip-foreign --add-seeds-only
  sudo systemctl start crawl@$c
done
```

They become `skipped`, and `--reset-skipped` puts them back if that ever
changes. The animals themselves are still in the graph as stub registrations.

### Is it in Neo4j yet?

Crawling and loading are two different processes, and only the first one is
visible on the published board:

| | who does it | what it writes |
|---|---|---|
| crawl | `crawl@<ASSOC>` | `data_<ASSOC>.jsonl` — **no `--neo4j` in the unit** |
| load | a thread in `cattle-dashboard` | tails each JSONL every 60s into Neo4j |

So a stopped `cattle-dashboard` — or Auto-load toggled off in the local
dashboard — leaves the crawlers filling JSONL with nobody reading it, and the
board keeps showing healthy green cards, because its counts come from the
crawl frontier rather than from the graph.

`./deploy/state.py` is the command that answers both halves. It exits non-zero
when anything is wrong, so it also works from a cron or a check:

```
CRAWL   (frontier -> data_*.jsonl)
  CHIA   running  done= 103876 pending=  41000 ... read 27s ago  [active]
LOAD    (data_*.jsonl -> Neo4j, inside cattle-dashboard) [active]
  MAINE  loaded=   1200 behind=494.9K (~2,800 records)
GRAPH   (what is actually in Neo4j)
  CHIA   registrations= 101940  crawled= 103876
```

`behind` is the honest lag signal: JSONL bytes the loader has not read yet.
Compare `registrations` to `crawled` for the standing total, but expect it to
run lower — the loader passes `--skip-steers`, so some crawled records are
deliberately never loaded.

### Adaptive pace and the Angus lane

`--delay` is now only the starting wait. The crawler doubles it on each
refusal (429/403) and eases it back 15% after every 20 clean animals, never
below `--min-delay` (default: `--delay`) or above `--max-delay` (60s). So a
busy registry gets left alone and a quiet one gets crawled at full speed,
without anyone retuning `CRAWL_DELAY`.

The Angus lookups on herdbook run as their own lane, `crawl-angus.service`
(status card ANGUSHB), beside `crawl@SIMM`, instead of queuing behind 150,000
Simmental numbers. Setup steps are in the unit file. Both lanes pace
themselves off their own 429s, which keeps the combined rate polite.

## Coverage checks and number sweeps

Following sire, dam and calves reaches every animal with a registered
relative in the web, not animals in herds with no recorded ties to it.
`deploy/coverage.py` measures that gap instead of guessing: it looks up a
random sample of registration numbers in the breed's range that we do not
have, and the share that turn out to be real animals estimates how many are
missing. Animals it finds are saved and their families queued.

    ./deploy/coverage.py MAINE --sample 300   # estimate; prints coverage % and sweep days
    ./deploy/coverage.py MAINE --sweep        # queue every unknown number in the range

`--sweep` queues the numbers in the breed's own frontier at priority -1, so
the running crawler always does pedigree work first and sweeps in its spare
time, on one lane at the adaptive pace. A number that does not exist costs one
request; a real animal costs four. `--low`/`--high` widen the range past the
1st-99th percentile it uses by default.

## Deliberate choices

- **No `-v`** in the unit. That flag produced ~16 MB of log per crawler per
  day (284 MB over 18 days). journald keeps the rest.
- **No `--reset-skipped`** in the unit. It was a one-off to re-queue entries
  an earlier robots-respecting run had passed over; under `Restart=always`
  it would fire on every restart. Run it by hand if you need it.
- **No `--seed`.** The frontier holds the queue and `crawl.py` drains it.
  Seeds only matter when starting an association from nothing.
- **ANGUS is not enabled.** angus.org serves a JS challenge a plain HTTP
  client cannot clear, so its frontier is empty and the service would
  restart-loop. See the note in `angus.py`.
- **Dashboard on loopback.** It exposes unauthenticated POST endpoints that
  trigger loads and schema changes. Reach it with
  `ssh -L 8787:localhost:8787` rather than opening the port.
- **Credentials via `EnvironmentFile`**, never as command-line arguments --
  arguments are visible in `ps` to every user on the box.

## The published status board

`dashboard_web.py` cannot go on Netlify: it globs local status files and
shells out to `crawl.py` and `loader.py`. Functions are serverless JS with no
access to this box's disk and no way to start a subprocess. So the board is
split in two, which is the arrangement muster already uses:

| | where | what |
|---|---|---|
| read-only board | Netlify function | crawl counts, rates, ETA, staleness, **and the graph's own figures** |
| controls | crawl box, SSH tunnel | `/api/load`, `/api/schema`, `/api/reconcile` |

The box pushes; nothing polls it. `publish_status.py` runs every 60s from
`cattle-publish.timer` and POSTs to `/api/publish`.

More than one box may publish — `--source` names each one, and they write
separate blobs. Where two report the same breed (the laptop's old frontier and
Lightsail's, say) the newer `updated_at` wins, on the cards and in the trend
charts alike. Both used to resolve it differently, and a breed on both boxes
drew a sawtooth between their two counts on a number that only ever climbs. If
a box has finished with a breed, stop its publisher rather than leaving it to
report a frozen count for ever.

### Both halves on one page

The board shows two sets of numbers, labeled **The crawl** and **The graph**,
because they come from different places and are easy to confuse:

| section | source | says |
|---|---|---|
| The crawl | `status_*.json` (frontier) | records read, rate, ETA, what is being read now |
| The graph | `neo_stats.json` (Neo4j) | animals, registrations, cross-registry animals, defect tallies |

`dashboard_web.py`'s Neo4j refresh loop writes `neo_stats.json` every 8s;
`publish_status.py` reads that file rather than opening its own Aura
connection, so the board and the local dashboard show the same figures and
Aura is queried once for both.

That file's *age* is the useful part. The refresh loop shares a process with
the auto-loader, so a snapshot that has stopped advancing means loading has
stopped — and the board says so in a banner, instead of showing healthy green
cards while nothing reaches the graph:

> The graph was last read 60m ago, so the loader has stopped. The crawlers
> keep filling their files either way, so the counts below still rise — but
> nothing is reaching Neo4j.

Each card also carries **In graph** (registrations Neo4j actually holds for
that association) and **Crawled, not yet in graph** (records crawled but not yet written,
estimated from the loader's byte offset). `Crawled, not yet in graph` is the honest lag signal;
`In graph` runs legitimately below `Recorded` because the loader passes
`--skip-steers`.

### Status only

`publish_status.py` projects each status file down to an allowlist —
`association, state, done, pending, failed, skipped, rate_per_min, pct,
updated_at`. The `current` block (an animal's name, registration, DOB, sex and
genetic defects) and `pid` never leave the box.

`publish.mjs` independently rejects any board carrying a field outside that
list. The projection is the mechanism; the rejection is there so the guarantee
does not depend on the client behaving.

The graph block is checked the same way, and every leaf in it must be a
finite number — so a name, a registration, or the driver's error text (which
names the Aura host) cannot ride along inside it. `neo_stats.json` holds a
`note` field carrying exactly that error text; the projection drops it, and
the function would reject it anyway.

```bash
./deploy/publish_status.py --dry-run   # see exactly what would be sent
```

### One secret, set in Netlify

| variable | who uses it | what it protects |
|---|---|---|
| `CATTLE_INGEST_TOKEN` | the box, `Bearer` | writing to the board |

Set it in **Site configuration → Environment variables** so it is read at
request time inside the function. A secret in a *build* variable that the
bundler inlines into client JS is public. `CATTLE_INGEST_TOKEN` also goes in
`/etc/cattle-graph.env` on the box, along with `CATTLE_ENDPOINT`.

`/api/publish` returns **503 when the token is unset** rather than falling
open. A typo'd variable name breaks writing loudly instead of quietly turning
it into a public write endpoint.

Reading needs no credential. The board carries no controls and no animal
records — counts, rates, and the registration being read — so the thing worth
guarding is what gets published, not who may look at it, and that guard is the
projection in `publish_status.py` plus the allowlist in `publish.mjs`. If
`CATTLE_VIEW_PASSWORD` is still set on the site from before, delete it; the
function no longer reads it.

`test/auth.test.mjs` asserts all of it — the 503, the constant-time compare,
the field allowlist, and that the board serves an anonymous reader:

```bash
npm test
```
