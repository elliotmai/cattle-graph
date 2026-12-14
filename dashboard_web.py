"""
Cattle pipeline dashboard — a clean, modern browser UI (stdlib only).

    python dashboard_web.py

Opens http://localhost:8787 : one live card per association showing the animal
currently being read (reg, name, color, DOB), a completion bar and stats, plus
a Neo4j panel with graph totals, the Free/Carrier/Suspect/Unknown distribution,
and a sequential "Load to Neo4j" view. It launches/stops the crawlers and the
loader for you. Set NEO4J_URI / NEO4J_USERNAME / NEO4J_PASSWORD before launching
to enable the graph panel and loading.
"""

from __future__ import annotations

import os
import re
import sys
import glob
import json
import time
import socket
import threading
import subprocess
import webbrowser
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("DASH_PORT", "8787"))
HOST = os.environ.get("DASH_HOST", "0.0.0.0")   # 0.0.0.0 = reachable from other devices on your WiFi


def lan_ip():
    """Best-effort LAN IP of this machine (for the phone URL)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def load_neo4j_creds_file():
    """Load Neo4j credentials from the NEWEST credentials file in this folder
    (Aura download 'Neo4j-xxxx-Created-....txt', neo4j.env, or
    neo4j-credentials.txt) and OVERRIDE any environment vars. This means the file
    you dropped in wins over stale NEO4J_* left over in the terminal from an old
    instance — the #1 cause of 'it connects standalone but the dashboard can't'.
    Delete old creds files so only the current one remains."""
    files = glob.glob(os.path.join(HERE, "[Nn]eo4j*.txt"))
    for extra in ("neo4j.env", "neo4j-credentials.txt"):
        p = os.path.join(HERE, extra)
        if os.path.exists(p):
            files.append(p)
    if not files:
        return
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)   # newest first
    path = files[0]
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                m = re.match(r"\s*(NEO4J_[A-Z_]+|AURA_[A-Z_]+)\s*=\s*(.+?)\s*$", line)
                if m:
                    os.environ[m.group(1)] = m.group(2)      # override, not setdefault
        if os.environ.get("NEO4J_URI"):
            print(f"Using Neo4j credentials from {os.path.basename(path)}")
    except Exception:
        pass

ASSOCIATIONS = [
    ("CHIA",  "Chianina",    "MA430053"),
    ("MAINE", "Maine-Anjou", "402303"),
    ("SHORT", "Shorthorn",   "3790685"),
    ("ANGUS", "Angus",       "13054003"),
    # Added 2026-12-03. Seeds are public trait-leader / sire-directory bulls;
    # both parse with the DigitalBeef adapter unchanged.
    ("LIMI",  "Limousin",    "NPM2158196"),
    ("BRAUN", "Braunvieh",   "OB99386"),
    # Added 2026-12-06: Brahman is in GalaxyFarm's semen tanks (Mr. Chaparral,
    # Shun's Affirmed). Same DigitalBeef adapter; the seed is a mid-range
    # animal whose pedigree parses (sire 161108, dam C240987).
    ("BRAH",  "Brahman",     "300000"),
    # Wave 2 (2026-12-06): Santa Gertrudis, seed parses with sire and dam.
    ("SGBI",  "Santa Gertrudis", "400000"),
    # Gelbvieh (tank breed): numbers are AMGV-prefixed on the site, bare here.
    ("GELB",  "Gelbvieh",    "1500000"),
    # Red Angus via RedsPro (redangus.py): one request per animal, ancestors only.
    ("RED",   "Red Angus",   "1002732"),
    # Beefmaster needs no login on DigitalBeef; seed from its public sire PDF.
    ("BBU",   "Beefmaster",  "C1147100"),
    # Belted Galloway (BGS) on DigitalBeef, public search; seed parses.
    ("BELT",  "Belted Galloway", "50000"),
    # Charolais via AICA's public search (charolais.py): two requests per animal.
    ("CHAR",  "Charolais",   "M982387"),
    # Tarentaise on the same CGEN software as AICA (tarentaise.py).
    ("TAUS",  "Tarentaise",  "230820"),
    # Hereford via MyHerd's guest animal search (hereford.py): four requests per animal.
    ("HERF",  "Hereford",    "43916595"),
    # herdbook.org, not DigitalBeef (simmental.py). Ancestors only from a seed;
    # ASA numbers are sequential, so --enumerate fills in the rest.
    ("SIMM",  "Simmental",   "3561070"),
]
CONTACT = os.environ.get("CRAWL_CONTACT", "eli.mai12932@gmail.com")
DELAY = os.environ.get("CRAWL_DELAY", "1.5")

procs: dict[str, subprocess.Popen] = {}
stopped: set = set()   # codes the user explicitly stopped this session
auto_load = {"on": True}                 # incremental auto-load every 60s
load_offsets: dict = {}                  # per-file byte offset already loaded
load_counts: dict = {}                   # per-file records already written to Neo4j
OFFSETS_FILE = None                      # set in main()
NEO_SNAPSHOT = None                      # set in main()
_line_cache: dict = {}                   # path -> ((mtime,size), line_count)
load_state = {"running": False, "current": "", "index": 0, "total": 0, "done_msg": ""}
ops_state = {"running": False, "label": "", "result": ""}
neo_stats = {"ok": False, "note": "connect NEO4J_* env vars", "animals": 0,
             "registrations": 0, "multi_assoc": 0, "dup_groups": 0, "defects": {},
             "by_assoc": {}}   # live count of real registrations per association


def frontier_path(c): return os.path.join(HERE, f"frontier_{c}.db")
def data_path(c):     return os.path.join(HERE, f"data_{c}.jsonl")
def status_path(c):   return os.path.join(HERE, f"status_{c}.json")
def log_path(n):      return os.path.join(HERE, f"crawl_{n}.log")


_BREED_NAMES = {"GELB": "Gelbvieh", "RED": "Red Angus", "HERF": "Hereford",
                "BRAH": "Brahman", "SGBI": "Santa Gertrudis", "BBU": "Beefmaster", "CHAR": "Charolais",
                "TAUS": "Tarentaise", "BELT": "Belted Galloway",
                "ANGUSHB": "Angus", "AKAU": "Akaushi"}


def discover_breeds():
    """Add any breed that has a frontier or data file on disk to ASSOCIATIONS.

    A breed started straight from the command line or a systemd unit gets its
    card, its auto-load and its seed option without anyone editing the list
    above; the list only supplies names and default seeds. Called on every
    card refresh and load pass, so a new crawler shows up within a cycle.
    """
    known = {c for c, _, _ in ASSOCIATIONS}
    for path in glob.glob(os.path.join(HERE, "frontier_*.db")) + \
            glob.glob(os.path.join(HERE, "data_*.jsonl")):
        m = re.match(r"(?:frontier|data)_([A-Z]+)\.(?:db|jsonl)$", os.path.basename(path))
        if m and m.group(1) not in known:
            code = m.group(1)
            ASSOCIATIONS.append((code, _BREED_NAMES.get(code, code), ""))
            known.add(code)
    return ASSOCIATIONS


def hidden():
    return {"creationflags": 0x08000000} if os.name == "nt" else {}


def neo4j_env():
    uri = os.environ.get("NEO4J_URI")
    if uri:
        uri = uri.replace("neo4j+s://", "neo4j+ssc://").replace("bolt+s://", "bolt+ssc://")
    return uri, os.environ.get("NEO4J_USERNAME", "neo4j"), os.environ.get("NEO4J_PASSWORD", "")


_driver = {"d": None, "key": None}


def get_driver():
    """One long-lived driver for the dashboard's own reads (stats + pedigree).
    Recreated only if the credentials change or it errored last time."""
    uri, user, pw = neo4j_env()
    if not uri:
        return None
    key = (uri, user, pw)
    if _driver["d"] is None or _driver["key"] != key:
        from neo4j import GraphDatabase
        try:
            if _driver["d"]:
                _driver["d"].close()
        except Exception:
            pass
        _driver["d"] = GraphDatabase.driver(uri, auth=(user, pw))
        _driver["key"] = key
    return _driver["d"]


def reset_driver():
    try:
        if _driver["d"]:
            _driver["d"].close()
    except Exception:
        pass
    _driver["d"] = None


# ---- Postgres catalog ----
# When CATALOG_DATABASE_URL is set the dashboard reads and loads the Postgres
# catalog instead of Neo4j. The URL comes from the environment only and is
# never logged.

def catalog_url():
    return os.environ.get("CATALOG_DATABASE_URL")


_pg = {"c": None}
_pg_lock = threading.Lock()


def pg_conn():
    """One long-lived autocommit connection for the dashboard's own reads."""
    c = _pg["c"]
    if c is None or c.closed:
        import psycopg
        c = psycopg.connect(catalog_url(), autocommit=True,
                            options="-c statement_timeout=120000")
        c.execute("set search_path = catalog, extensions")
        _pg["c"] = c
    return c


def reset_pg():
    try:
        if _pg["c"]:
            _pg["c"].close()
    except Exception:
        pass
    _pg["c"] = None


def pg_query(sql, params=None):
    with _pg_lock:
        return pg_conn().execute(sql, params).fetchall()


def pg_delete_batches(where, batch=5000):
    """Delete matching animals a batch at a time, each batch its own commit,
    so a crash or timeout keeps what was already done. Returns rows deleted."""
    total = 0
    while True:
        n = len(pg_query(f"delete from catalog.animal where uid in "
                         f"(select uid from catalog.animal where {where} limit {batch}) "
                         f"returning 1"))
        total += n
        if n < batch:
            return total


def count_lines(path):
    try:
        st = os.stat(path)
    except OSError:
        return 0
    key = (st.st_mtime, st.st_size)
    cached = _line_cache.get(path)
    if cached and cached[0] == key:
        return cached[1]
    try:
        with open(path, "rb") as f:
            n = sum(1 for _ in f)
    except OSError:
        return cached[1] if cached else 0
    _line_cache[path] = (key, n)
    return n


def _count_lines_upto(path, off):
    try:
        with open(path, "rb") as f:
            return f.read(off).count(b"\n")
    except OSError:
        return 0


# --- distinct (association, regNumber) actually in the local files, per assoc,
#     excluding steers. Built incrementally so it stays cheap. This is the honest
#     denominator for "how many local records should be in Neo4j" (each unique
#     registration = one node), regardless of which crawler file it came from.
_distinct: dict = {}          # association -> set(regNumbers)
_distinct_off: dict = {}      # path -> bytes scanned
_REC_RE = re.compile(rb'"association"\s*:\s*"([^"]+)"[\s\S]*?"regNumber"\s*:\s*"([^"]*)"')


def update_distinct():
    for code, _, _ in ASSOCIATIONS:
        path = data_path(code)
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        off = _distinct_off.get(path, 0)
        if size < off:
            off = 0
        if size <= off:
            continue
        with open(path, "rb") as f:
            f.seek(off)
            chunk = f.read()
        nl = chunk.rfind(b"\n")
        if nl == -1:
            continue
        consumed = chunk[:nl + 1]
        for line in consumed.split(b"\n"):
            if not line.strip():
                continue
            if b'"sex": "S"' in line or b'"sex":"S"' in line:
                continue                       # steers don't count
            m = _REC_RE.search(line)
            if m:
                a = m.group(1).decode("ascii", "replace")
                r = m.group(2).decode("ascii", "replace")
                _distinct.setdefault(a, set()).add(r)
        _distinct_off[path] = off + len(consumed)


def remove_steers():
    if ops_state["running"]:
        ops_state.update(result="busy — another operation is running")
        return
    ops_state.update(running=True, label="Remove steers", result="deleting steers…")
    if catalog_url():
        try:
            n = pg_delete_batches("sex = 'S'")
            ops_state.update(running=False, result=f"Removed {n} steer(s) ✓")
        except Exception as e:
            reset_pg()
            ops_state.update(running=False, result="Remove steers failed: " + str(e).splitlines()[0][:120])
        return
    try:
        drv = get_driver()
        with drv.session() as s:
            n = s.run("MATCH (a:Animal {sex:'S'}) RETURN count(a) AS n").single()["n"]
            try:
                s.run("MATCH (a:Animal {sex:'S'}) CALL { WITH a DETACH DELETE a } "
                      "IN TRANSACTIONS OF 1000 ROWS").consume()
            except Exception:
                s.run("MATCH (a:Animal {sex:'S'}) DETACH DELETE a").consume()
        ops_state.update(running=False, result=f"Removed {n} steer(s) ✓")
    except Exception as e:
        ops_state.update(running=False, result="Remove steers failed: " + str(e).splitlines()[0][:120])


def read_status(code):
    try:
        with open(status_path(code), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def heartbeat_fresh(st, secs=20):
    """True if a crawler is actively writing this status file right now."""
    try:
        t = datetime.fromisoformat(st["updated_at"])
        return (datetime.now(timezone.utc) - t).total_seconds() < secs
    except Exception:
        return False


def kill_pid(pid):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, **hidden())
        else:
            os.kill(int(pid), 15)
    except Exception:
        pass


# ---------------- incremental load bookkeeping ----------------

def _save_offsets():
    try:
        with open(OFFSETS_FILE, "w", encoding="utf-8") as f:
            json.dump({"offsets": load_offsets, "counts": load_counts}, f)
    except Exception:
        pass


def _load_offsets():
    global load_offsets, load_counts
    try:
        with open(OFFSETS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and "offsets" in data:
            load_offsets = data.get("offsets", {})
            load_counts = data.get("counts", {})
        else:                       # legacy format: just offsets
            load_offsets = data or {}
            load_counts = {}
    except Exception:
        load_offsets, load_counts = {}, {}
    # reconcile any missing record counts from the stored byte offset (one-time)
    for code, off in load_offsets.items():
        if code not in load_counts and off:
            load_counts[code] = _count_lines_upto(data_path(code), int(off))


MAX_DELTA_LINES = 1500    # cap per file per pass: small chunks commit and save the offset often,
                          # so a failure re-does at most one small chunk, never a big backlog


def _is_steer_line(raw: bytes) -> bool:
    """True for a crawled record whose sex is S (steer). The crawler no longer
    writes these, but older files may hold some; the loader would skip them
    anyway, so drop them here and let the offset move past them."""
    if b'"S"' not in raw:
        return False
    try:
        return str(json.loads(raw).get("sex") or "").upper() == "S"
    except ValueError:
        return False


def incremental_delta(code):
    """Return (new_offset, [new lines]) for records appended since the last load,
    capped at MAX_DELTA_LINES so a large backlog is loaded in resumable chunks.
    Only whole lines are consumed, so a record the crawler is mid-writing is left
    for next time. Returns None when there's nothing new."""
    path = data_path(code)
    off = int(load_offsets.get(code, 0))
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    if size < off:            # file was rebuilt/truncated -> start over
        off = 0
    if size == off:
        return None
    with open(path, "rb") as f:
        f.seek(off)
        chunk = f.read()
    parts = chunk.split(b"\n")
    complete = parts[:-1]     # the final part is incomplete (no trailing \n yet)
    if not complete:
        return None
    taken = complete[:MAX_DELTA_LINES]
    consumed_bytes = sum(len(p) + 1 for p in taken)   # +1 for each newline
    lines = [p.decode("utf-8", "replace") for p in taken
             if p.strip() and not _is_steer_line(p)]
    return off + consumed_bytes, lines


# ---------------- crawler control ----------------

def crawl_cmd(code, seed):
    cmd = [sys.executable, os.path.join(HERE, "crawl.py"),
           "--association", code, *(["--seed", seed] if seed else []),
           "--out", data_path(code), "--db", frontier_path(code),
           "--status-file", status_path(code),
           "--reset-skipped", "--ignore-robots", "--skip-steers", "--delay", DELAY,
           "--user-agent", f"cattle-graph-crawler/1.0 (authorized; contact: {CONTACT})", "-v"]
    return cmd


def start(code, seed=None):
    stopped.discard(code)
    if procs.get(code) and procs[code].poll() is None:
        return
    seed = seed or dict((c, s) for c, _, s in ASSOCIATIONS)[code]
    logf = open(log_path(code), "a", encoding="utf-8")
    procs[code] = subprocess.Popen(crawl_cmd(code, seed), cwd=HERE, stdout=logf,
                                   stderr=subprocess.STDOUT, **hidden())


def stop(code):
    stopped.add(code)
    p = procs.get(code)
    if p and p.poll() is None:
        p.terminate()
        return
    # No handle (e.g. dashboard was restarted). If a crawler is still actively
    # writing this status file, it's an orphan — kill it by its PID.
    st = read_status(code) or {}
    if st.get("pid") and heartbeat_fresh(st):
        kill_pid(st["pid"])


def running(code):
    p = procs.get(code)
    return bool(p and p.poll() is None)


def add_seed(assoc, reg):
    """Inject a seed into a breed's frontier as PENDING, without disturbing its
    done/pending/failed state (INSERT OR IGNORE via crawl.py --add-seeds-only).
    Works whether or not that crawler is running; if it's running it'll pick the
    new item up, otherwise it waits there until Start."""
    try:
        subprocess.run([sys.executable, os.path.join(HERE, "crawl.py"),
                        "--association", assoc, "--seed", reg,
                        "--db", frontier_path(assoc), "--add-seeds-only", "--front"],
                       cwd=HERE, capture_output=True, text=True, **hidden())
    except Exception:
        pass


# ---------------- Neo4j ----------------

NEO_QUERIES = {
    "animals": "MATCH (a:Animal) RETURN count(a) AS n",
    "registrations": "MATCH (:Registration) RETURN count(*) AS n",
    "multi_assoc": ("MATCH (a:Animal)-[:HAS_REGISTRATION]->(r) "
                    "WITH a, count(DISTINCT r.association) AS c WHERE c>1 RETURN count(a) AS n"),
    "dup_groups": ("MATCH (a:Animal) WHERE a.name_norm CONTAINS ' ' AND NOT a.name_norm CONTAINS ' X ' "
                   "AND a.dob IS NOT NULL AND NOT a.dob ENDS WITH '-01-01' "
                   "WITH a.name_norm AS nn, a.dob AS d, count(*) AS c WHERE c>1 RETURN count(*) AS n"),
}


# Exact counts scan 1.5M-row tables (about 50 MB of disk reads each). Every
# 8s that exhausted Supabase's Disk IO budget (2026-12-06), so the 8s loop reads
# the planner's row estimate (free) and the exact counts ride the slow pass.
PG_FAST = {
    "animals": ("select reltuples::bigint from pg_class "
                "where oid = 'catalog.animal'::regclass"),
    "registrations": ("select reltuples::bigint from pg_class "
                      "where oid = 'catalog.registration'::regclass"),
}

PG_QUERIES = {
    "animals": "select count(*) from catalog.animal",
    "registrations": "select count(*) from catalog.registration",
    "multi_assoc": ("select count(*) from (select animal_uid from catalog.registration "
                    "group by animal_uid having count(distinct association) > 1) x"),
    "dup_groups": ("select count(*) from (select name_norm, dob from catalog.animal "
                   "where position(' ' in name_norm) > 0 and position(' X ' in name_norm) = 0 "
                   "and dob is not null and right(dob, 6) <> '-01-01' "
                   "group by 1, 2 having count(*) > 1) x"),
}


def _pg_heavy():
    """Postgres twin of _neo_heavy: same figures, same keep-last-on-failure."""
    failures = []

    def attempt(name, fn):
        try:
            fn()
        except Exception as e:
            failures.append(f"{name}: {str(e).splitlines()[0][:80]}")

    for k, q in PG_QUERIES.items():
        attempt(k, lambda k=k, q=q: neo_stats.__setitem__(k, pg_query(q)[0][0]))
    attempt("defects", lambda: neo_stats.__setitem__("defects", {
        (st or "Unknown"): n for st, n in pg_query(
            "select status, count(*) from catalog.defect_test group by status")}))
    attempt("by_assoc", lambda: neo_stats.__setitem__("by_assoc", {
        a: n for a, n in pg_query(
            "select r.association, count(*) from catalog.registration r "
            "join catalog.animal an on an.uid = r.animal_uid "
            "where not r.stub and coalesce(an.sex, '') <> 'S' group by 1") if a}))
    return failures


def write_neo_snapshot():
    """Publish neo_stats to disk so another process can read it.

    publish_status.py runs from a timer, not inside this process, and the
    Netlify board has no route to Aura -- so the graph figures have to reach
    it through a file. Written atomically because that reader polls every 30s
    and a half-written file would show up there as a missing graph.

    The file's own age is the useful part: this loop is in the same process as
    auto_load_loop, so a snapshot that has stopped advancing means loading has
    stopped too, which is the one failure the crawl counts cannot show.
    """
    if not NEO_SNAPSHOT:
        return
    payload = dict(neo_stats)
    payload["read_at"] = datetime.now(timezone.utc).isoformat()
    tmp = NEO_SNAPSHOT + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, NEO_SNAPSHOT)
    except OSError:
        pass


# The cheap counts run every cycle; the whole-graph scans (multi-registry
# animals, duplicate-name groups, defect tallies, per-association totals) run
# every NEO_HEAVY_EVERY seconds. Those scans take 5-15s each on the 1.4M-animal
# graph, and running them back to back every 8s kept Aura busy around the clock
# for figures that move a few times a day.
NEO_CHEAP = ("animals", "registrations")
NEO_HEAVY_EVERY = int(os.environ.get("NEO_HEAVY_EVERY", "600"))
# Postgres scans cost disk reads (Supabase Disk IO budget), so they run rarely.
PG_HEAVY_EVERY = int(os.environ.get("PG_HEAVY_EVERY", "10800"))
# A query that runs past this is cancelled on the server rather than left to
# pile up behind the next cycle's copy of itself.
NEO_QUERY_TIMEOUT = float(os.environ.get("NEO_QUERY_TIMEOUT", "120"))


def _neo_run(s, q):
    from neo4j import Query
    return s.run(Query(q, timeout=NEO_QUERY_TIMEOUT))


def _neo_heavy(s):
    """Run the whole-graph scans one at a time and return what failed.

    One failing scan keeps its last value and is named in the note. It used to
    abort the whole refresh and mark the graph unreachable, which raised the
    board's 'Neo4j is not answering' banner while Neo4j answered everything
    else fine.
    """
    failures = []

    def attempt(name, fn):
        try:
            fn()
        except Exception as e:
            failures.append(f"{name}: {str(e).splitlines()[0][:80]}")

    for k, q in NEO_QUERIES.items():
        if k not in NEO_CHEAP:
            attempt(k, lambda k=k, q=q: neo_stats.__setitem__(k, _neo_run(s, q).single()["n"]))

    def defects():
        dist = {}
        for row in _neo_run(s, "MATCH (:Animal)-[t:TESTED]->(:Defect) "
                               "RETURN t.status AS st, count(*) AS n"):
            dist[row["st"] or "Unknown"] = row["n"]
        neo_stats["defects"] = dist

    def by_assoc():
        # real (non-stub) registrations per association = local records
        # actually present in the graph. This is the ground truth for
        # "how much of my crawled data is written".
        by = {}
        for row in _neo_run(s,
                "MATCH (an:Animal)-[:HAS_REGISTRATION]->(r:Registration) "
                "WHERE coalesce(r.stub,false)=false AND coalesce(an.sex,'') <> 'S' "
                "RETURN r.association AS assoc, count(r) AS n"):
            if row["assoc"]:
                by[row["assoc"]] = row["n"]
        neo_stats["by_assoc"] = by

    attempt("defects", defects)
    attempt("by_assoc", by_assoc)
    return failures


def neo_refresh_loop():
    last_heavy = 0.0
    heavy_note = ""
    while True:
        uri, user, pw = neo4j_env()
        if catalog_url():
            try:
                for k in NEO_CHEAP:
                    neo_stats[k] = max(0, pg_query(PG_FAST[k])[0][0])
                if time.time() - last_heavy >= PG_HEAVY_EVERY:
                    heavy_note = "; ".join(_pg_heavy())
                    last_heavy = time.time()
                neo_stats["ok"] = True
                neo_stats["note"] = heavy_note[:140]
            except Exception as e:
                neo_stats["ok"] = False
                neo_stats["note"] = str(e).splitlines()[0][:140]
                reset_pg()
        elif uri:
            try:
                drv = get_driver()
                with drv.session() as s:
                    for k in NEO_CHEAP:
                        neo_stats[k] = _neo_run(s, NEO_QUERIES[k]).single()["n"]
                    if time.time() - last_heavy >= NEO_HEAVY_EVERY:
                        heavy_note = "; ".join(_neo_heavy(s))
                        last_heavy = time.time()
                neo_stats["ok"] = True
                neo_stats["note"] = heavy_note[:140]
            except Exception as e:
                neo_stats["ok"] = False
                neo_stats["note"] = str(e).splitlines()[0][:140]
                reset_driver()   # force a fresh connection next cycle
        else:
            neo_stats["ok"] = False
            neo_stats["note"] = "set CATALOG_DATABASE_URL (or NEO4J_*) before launching"
        # Both paths: a snapshot saying the graph is unreachable is worth
        # publishing, and is not the same thing as no snapshot at all.
        write_neo_snapshot()
        time.sleep(8)


GRAPH_CYPHER = """
MATCH (a:Animal)
WHERE a.uid = $q OR toLower(coalesce(a.name,'')) CONTAINS $ql
   OR EXISTS { MATCH (a)-[:HAS_REGISTRATION]->(rr) WHERE toUpper(rr.regNumber) = $qu }
WITH a LIMIT 1
CALL apoc.path.subgraphAll(a, {relationshipFilter:'<SIRE_OF|<DAM_OF', maxLevel:4})
     YIELD nodes AS an, relationships AS ar
OPTIONAL MATCH (a)-[ke:SIRE_OF|DAM_OF]->(kid:Animal)
WITH a, an, ar,
     collect(DISTINCT kid)[0..60] AS kids,
     collect(DISTINCT {from:a.uid, to:kid.uid, type:type(ke)})[0..60] AS krels
RETURN a.uid AS root,
  [n IN an + kids WHERE n IS NOT NULL |
     {uid:n.uid, name:n.name, sex:n.sex, color:n.color}] AS nodes,
  [r IN ar | {from:startNode(r).uid, to:endNode(r).uid, type:type(r)}] + krels AS rels
"""


def pg_graph(q):
    """Up to 4 generations of ancestors plus up to 60 calves, shaped the way
    the vis.js view wants. Edges point parent -> child like SIRE_OF/DAM_OF."""
    try:
        qq = q.strip()
        rows = pg_query(
            "select uid from catalog.animal where uid = %(q)s "
            "union all select animal_uid from catalog.registration where reg_number = %(qu)s "
            "union all (select uid from catalog.animal where name_norm like %(ql)s limit 1) "
            "limit 1", {"q": qq, "qu": qq.upper(), "ql": "%" + qq.upper() + "%"})
        if not rows:
            return {"root": None, "nodes": [], "edges": []}
        root = rows[0][0]
        uids = [root] + [r[0] for r in pg_query(
            "select uid from catalog.ancestors(%s, 4)", (root,))]
        cols = "uid, name, sex, color, sire_uid, dam_uid"
        animals = pg_query(f"select {cols} from catalog.animal where uid = any(%s)", (uids,))
        kids = pg_query(f"select {cols} from catalog.animal "
                        "where sire_uid = %(r)s or dam_uid = %(r)s limit 60", {"r": root})
        nodes, edges = {}, {}
        for uid, name, sex, color, _, _ in animals + kids:
            nodes[uid] = {"uid": uid, "name": name, "sex": sex, "color": color}
        for uid, _, _, _, sire, dam in animals + kids:
            for parent, typ in ((sire, "SIRE_OF"), (dam, "DAM_OF")):
                if parent and parent in nodes:
                    edges[(parent, uid, typ)] = {"from": parent, "to": uid, "type": typ}
        return {"root": root, "nodes": list(nodes.values())[:200],
                "edges": list(edges.values())}
    except Exception as e:
        reset_pg()
        return {"error": str(e).splitlines()[0][:160]}


def neo_graph(q):
    if catalog_url():
        return pg_graph(q)
    uri, user, pw = neo4j_env()
    if not uri:
        return {"error": "connect NEO4J_* env vars"}
    try:
        drv = get_driver()
        with drv.session() as s:
            rec = s.run(GRAPH_CYPHER, q=q, ql=q.lower(), qu=q.upper()).single()
        if not rec:
            return {"root": None, "nodes": [], "edges": []}
        nodes, edges = {}, {}
        for n in rec["nodes"]:
            if n and n.get("uid"):
                nodes[n["uid"]] = n
        for r in rec["rels"]:
            if r and r.get("from") and r.get("to"):
                edges[(r["from"], r["to"], r["type"])] = r
        return {"root": rec["root"], "nodes": list(nodes.values())[:200],
                "edges": list(edges.values())}
    except Exception as e:
        reset_driver()
        return {"error": str(e).splitlines()[0][:160]}


def _run_loader(fp, uri, user, pw):
    if catalog_url():
        # loader.py reads CATALOG_DATABASE_URL from the inherited environment,
        # so the URL never appears on a command line.
        args = ["--postgres", "--skip-steers"]
    else:
        args = ["--neo4j", "--uri", uri, "--user", user, "--password", pw,
                "--insecure", "--skip-steers"]
    p = subprocess.run([sys.executable, os.path.join(HERE, "loader.py"), fp] + args,
                       cwd=HERE, capture_output=True, text=True, **hidden())
    out = (p.stdout or "") + (p.stderr or "")
    with open(log_path("_load"), "a", encoding="utf-8") as logf:
        logf.write(out)
    lines = [ln for ln in out.strip().splitlines() if ln.strip()]
    tail = lines[-1][:180] if lines else ""
    return p.returncode, tail


def load_deltas():
    """Load ONLY records appended since the last load (never re-reads whole
    files). Writes each file's new lines to a temp delta and loads that."""
    uri, user, pw = neo4j_env()
    if not uri and not catalog_url():
        load_state.update(running=False, done_msg="No CATALOG_DATABASE_URL or NEO4J_* set.")
        return
    if load_state["running"]:
        return
    discover_breeds()
    load_state.update(running=True, index=0, total=len(ASSOCIATIONS), done_msg="")
    total_new = 0
    had_error = False
    last_error = ""
    try:
        for i, (code, _, _) in enumerate(ASSOCIATIONS, 1):
            load_state.update(index=i, current=code)
            d = incremental_delta(code)
            if not d:
                continue
            new_off, lines = d
            if not lines:
                load_offsets[code] = new_off
                _save_offsets()
                continue
            tmp = os.path.join(HERE, f"data_{code}.__delta.jsonl")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            load_state.update(current=f"{code} (+{len(lines)})")
            rc, tail = _run_loader(tmp, uri, user, pw)
            if rc == 0:
                load_offsets[code] = new_off   # advance only on success
                load_counts[code] = load_counts.get(code, 0) + len(lines)
                _save_offsets()
                total_new += len(lines)
            else:
                had_error = True
                last_error = tail or f"{code} loader exited {rc}"
                load_state.update(current=f"{code} load failed — will retry")
    finally:
        if total_new:
            msg = f"Loaded {total_new} new record(s)."
        elif had_error:
            msg = "Load failed — " + (last_error or "check crawl__load.log")
        else:
            msg = "Up to date — no new records."
        load_state.update(running=False, current="", done_msg=msg)
    return total_new


def auto_load_loop():
    """Every 60s, if enabled and nothing else is loading, load just the new
    records. Runs once right away to start catching up the overnight backlog."""
    while True:
        n = 0
        if auto_load["on"] and not load_state["running"] and not ops_state["running"]:
            try:
                n = load_deltas() or 0
            except Exception:
                n = 0
        # keep draining fast while catching up; relax once up to date
        time.sleep(3 if n > 0 else 60)


def wipe_graph():
    if catalog_url():
        pg_delete_batches("true")      # cascades to registrations, breeds, defects
        return
    uri, user, pw = neo4j_env()
    from neo4j import GraphDatabase
    drv = GraphDatabase.driver(uri, auth=(user, pw))
    try:
        with drv.session() as s:
            try:
                s.run("MATCH (n) CALL { WITH n DETACH DELETE n } IN TRANSACTIONS OF 1000 ROWS").consume()
            except Exception:
                s.run("MATCH (n) DETACH DELETE n").consume()
    finally:
        drv.close()


def rebuild_worker():
    uri, user, pw = neo4j_env()
    pg = bool(catalog_url())
    if not uri and not pg:
        ops_state.update(running=False, label="Rebuild", result="no NEO4J_* env vars set")
        return
    if ops_state["running"]:
        ops_state.update(result="busy — another operation is already running")
        return
    # Claim the op first so auto-load won't kick off a new load, then wait for any
    # load already in flight to finish (up to ~3 min) before we wipe.
    ops_state.update(running=True, label="Rebuild", result="waiting for in-flight load to finish…")
    waited = 0
    while load_state["running"] and waited < 180:
        time.sleep(1)
        waited += 1
    ops_state.update(result="wiping graph…")
    try:
        wipe_graph()
        if not pg:   # the Postgres schema is a migration, not a script run here
            ops_state.update(result="applying schema…")
            with open(log_path("_ops"), "a", encoding="utf-8") as logf:
                logf.write("\n=== Rebuild: schema ===\n")
                subprocess.run([sys.executable, os.path.join(HERE, "init_schema.py"),
                                "--uri", uri, "--user", user, "--password", pw, "--insecure"],
                               cwd=HERE, stdout=logf, stderr=subprocess.STDOUT, **hidden())
        ops_state.update(result="loading data…")
        load_offsets.clear()             # graph was wiped -> load everything again
        load_counts.clear()
        _save_offsets()
        load_deltas()                    # incremental from offset 0 = full load
        ops_state.update(running=False, result="Rebuild complete ✓")
    except Exception as e:
        load_state.update(running=False)
        ops_state.update(running=False, result="Rebuild failed: " + str(e).splitlines()[0][:120])


def run_script(script, label):
    if catalog_url():
        ops_state.update(running=False, label=label,
                         result=f"{label} is Neo4j-only; the Postgres catalog doesn't need it")
        return
    uri, user, pw = neo4j_env()
    if not uri:
        ops_state.update(running=False, label=label, result="no NEO4J_* env vars set")
        return
    if ops_state["running"]:
        return
    ops_state.update(running=True, label=label, result="")
    proc = subprocess.run([sys.executable, os.path.join(HERE, script),
                           "--uri", uri, "--user", user, "--password", pw, "--insecure"],
                          cwd=HERE, capture_output=True, text=True, **hidden())
    out = (proc.stdout or "") + (proc.stderr or "")
    with open(log_path("_ops"), "a", encoding="utf-8") as logf:
        logf.write(f"\n=== {label} ===\n{out}\n")
    lines = [ln for ln in (proc.stdout or "").strip().splitlines() if ln.strip()]
    result = lines[-1] if lines else ("done" if proc.returncode == 0 else "failed")
    ops_state.update(running=False, result=result[:160])


# ---------------- HTTP ----------------

# Breeds we know about but deliberately do not crawl. Shown as "held" cards.
HELD = [("JERS", "Jersey",
         "Held on purpose: the registry only answers browser-looking clients, "
         "and we do not get around that.")]

_err_cache: dict = {}   # code -> (time, summary)


def breed_errors(code, ttl=60):
    """Top failure reasons from a breed's local frontier file (SQLite, no Postgres).

    Cached for a minute and read-only, so the 3-second page refresh never
    touches the crawler's database more than once a minute per breed.
    """
    hit = _err_cache.get(code)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    out = []
    path = frontier_path(code)
    if os.path.exists(path):
        try:
            import sqlite3
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)
            try:
                rows = con.execute(
                    "SELECT substr(COALESCE(last_error,'unknown'),1,90), COUNT(*) FROM queue "
                    "WHERE status='failed' GROUP BY 1 ORDER BY 2 DESC LIMIT 3").fetchall()
                out = [{"msg": m, "n": n} for m, n in rows]
            finally:
                con.close()
        except Exception:
            out = []
    _err_cache[code] = (time.time(), out)
    return out


def breed_phase(state, st, cnt, records):
    """One word for the whole breed: running, blocked, done, stopped or queued."""
    if state == "running":
        return "running"
    if (st or {}).get("state") == "blocked":
        return "blocked"
    done, pending = cnt.get("done", 0), cnt.get("pending", 0)
    if done and not pending:
        return "done"
    if not st and not records:
        return "queued"
    if not done and not records:
        return "queued"
    return "stopped"


def build_status():
    discover_breeds()
    update_distinct()
    cards = []
    for code, name, seed in ASSOCIATIONS:
        st = read_status(code) or {}
        # Judge "running" by a live handle OR a fresh heartbeat (an orphan crawler
        # from a previous dashboard session). Never trust the file's saved state,
        # which is stale after a kill. An explicit Stop wins immediately.
        handle = procs.get(code)
        alive = bool(handle and handle.poll() is None)
        if alive:
            stopped.discard(code)
            state = "running"
        elif code in stopped:
            state = "idle"
        elif handle:
            state = "stopped"
        elif heartbeat_fresh(st):
            state = "running"
        else:
            state = "idle"
        records = count_lines(data_path(code))                      # raw crawl lines
        loadable = len(_distinct.get(code, set()))                  # unique, non-steer regs
        written_real = int((neo_stats.get("by_assoc") or {}).get(code, 0))  # non-steer regs in Neo4j
        written = min(written_real, loadable)                       # never render backwards
        remaining = max(loadable - written_real, 0)
        cards.append({
            "code": code, "name": name,
            "state": state,
            "current": st.get("current"),
            "counts": st.get("counts", {}),
            "pct": st.get("pct", 0),
            "rate": st.get("rate_per_min", 0),
            "records": records,
            "written": written,
            "loadable": loadable,
            "remaining": remaining,
            "phase": breed_phase(state, st, st.get("counts", {}), records),
            "updated_at": st.get("updated_at"),
            "errors": breed_errors(code),
            "note": "",
        })
    for code, name, note in HELD:
        cards.append({"code": code, "name": name, "state": "held", "phase": "held",
                      "current": None, "counts": {}, "pct": 0, "rate": 0, "records": 0,
                      "written": int((neo_stats.get("by_assoc") or {}).get(code, 0)),
                      "loadable": 0, "remaining": 0, "updated_at": None,
                      "errors": [], "note": note})
    tot = sum(c["loadable"] for c in cards)
    wrt = sum(c["written"] for c in cards)
    load_progress = {"written": wrt, "total": tot, "remaining": max(tot - wrt, 0),
                     "pct": round(min(wrt / tot * 100, 100), 1) if tot else 0}
    return {"cards": cards, "neo": neo_stats, "load": load_state, "ops": ops_state,
            "auto_load": auto_load["on"], "load_progress": load_progress}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            options = "\n".join(f'      <option value="{c}">{n}</option>'
                                for c, n, _ in discover_breeds())
            body = PAGE.replace("<!--BREED_OPTIONS-->", options).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/api/status":
            self._json(build_status())
        elif path == "/api/graph":
            q = parse_qs(urlparse(self.path).query).get("q", [""])[0].strip()
            self._json(neo_graph(q) if q else {"root": None, "nodes": [], "edges": []})
        else:
            self.send_response(404); self.end_headers()

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        assoc = (q.get("assoc", [""])[0]).upper()
        if u.path == "/api/start":
            start(assoc)
        elif u.path == "/api/stop":
            stop(assoc)
        elif u.path == "/api/startall":
            for c, _, _ in ASSOCIATIONS:
                start(c)
        elif u.path == "/api/stopall":
            for c, _, _ in ASSOCIATIONS:
                stop(c)
        elif u.path == "/api/load":
            if not load_state["running"]:
                threading.Thread(target=load_deltas, daemon=True).start()
        elif u.path == "/api/autoload":
            auto_load["on"] = not auto_load["on"]
        elif u.path == "/api/schema":
            threading.Thread(target=lambda: run_script("init_schema.py", "Apply schema"), daemon=True).start()
        elif u.path == "/api/reconcile":
            threading.Thread(target=lambda: run_script("reconcile.py", "Reconcile"), daemon=True).start()
        elif u.path == "/api/rebuild":
            threading.Thread(target=rebuild_worker, daemon=True).start()
        elif u.path == "/api/remove-steers":
            threading.Thread(target=remove_steers, daemon=True).start()
        elif u.path == "/api/seed":
            reg = q.get("reg", [""])[0].strip()
            if assoc and reg:
                threading.Thread(target=lambda: add_seed(assoc, reg), daemon=True).start()
        else:
            self.send_response(404); self.end_headers(); return
        self._json({"ok": True})


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Cattle Pipeline</title>
<style>
  :root{
    --bg:#0f1420; --panel:#161d2e; --panel2:#1d2639; --line:#2b3550;
    --txt:#eaf0ff; --dim:#93a0bf; --accent:#6d8cff;
    --free:#22c55e; --carrier:#ef4444; --suspect:#f59e0b; --unknown:#6b7280;
    --running:#2ee6a6; --queued:#a78bfa; --stopped:#8795b3; --blocked:#ff6b57;
    --done:#4db8ff; --held:#64748b;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--txt);
    font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;font-size:14px}
  [data-lucide],svg.lucide{width:16px;height:16px;stroke-width:2;vertical-align:-3px;flex:none}
  header{position:sticky;top:0;background:rgba(15,20,32,.92);backdrop-filter:blur(6px);
    border-bottom:1px solid var(--line);padding:12px 20px;display:flex;align-items:center;gap:10px;flex-wrap:wrap;z-index:5}
  header h1{font-size:16px;margin:0;font-weight:700;letter-spacing:.2px;display:flex;align-items:center;gap:8px}
  .spacer{flex:1}
  button{background:var(--panel2);color:var(--txt);border:1px solid var(--line);
    padding:0 12px;min-height:44px;border-radius:10px;cursor:pointer;font-size:13px;
    display:inline-flex;align-items:center;gap:6px}
  button:hover{border-color:var(--accent)}
  button:focus-visible,input:focus-visible,select:focus-visible,summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
  button.primary{background:var(--accent);border-color:var(--accent);color:#0b1020;font-weight:600}
  button.ghost{background:transparent}
  main{padding:20px;max-width:1100px;margin:0 auto}
  /* ---- summary ---- */
  .sum{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:18px;margin-bottom:16px}
  .sum .big{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
  .sum .big b{font-size:40px;line-height:1;font-weight:800;font-variant-numeric:tabular-nums}
  .sum .big span{color:var(--dim)}
  .strip{display:flex;gap:3px;margin:14px 0 12px;height:12px}
  .strip i{flex:1;border-radius:4px;background:var(--held);cursor:pointer;min-width:6px}
  .fchips{display:flex;gap:8px;flex-wrap:wrap}
  .fchip{border-radius:999px;padding:0 14px;gap:8px;background:transparent}
  .fchip .d{width:10px;height:10px;border-radius:50%;background:var(--c)}
  .fchip b{font-variant-numeric:tabular-nums}
  .fchip.on{background:var(--panel2);border-color:var(--c)}
  .fchip.zero{opacity:.45}
  .tot{display:flex;gap:22px;flex-wrap:wrap;margin-top:14px;color:var(--dim);font-size:13px}
  .tot b{color:var(--txt);font-size:16px;font-variant-numeric:tabular-nums}
  /* ---- toolbar ---- */
  .bar2{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px;align-items:center}
  .bar2 input,.bar2 select{background:var(--panel2);border:1px solid var(--line);color:var(--txt);
    border-radius:10px;padding:0 12px;min-height:44px;font-size:14px}
  .bar2 input{flex:1;min-width:160px}
  /* ---- breed rows ---- */
  .breed{background:var(--panel);border:1px solid var(--line);border-left:5px solid var(--c);
    border-radius:12px;margin-bottom:8px;--c:var(--held)}
  .breed.running{--c:var(--running)} .breed.queued{--c:var(--queued)} .breed.stopped{--c:var(--stopped)}
  .breed.blocked{--c:var(--blocked)} .breed.done{--c:var(--done)} .breed.held{--c:var(--held);border-left-style:dashed}
  .brow{display:grid;grid-template-columns:20px minmax(120px,1.1fr) 92px minmax(100px,2fr) 110px 80px;
    gap:12px;align-items:center;padding:0 14px;min-height:56px;cursor:pointer;width:100%;
    background:none;border:0;border-radius:12px;color:inherit;text-align:left;font-size:14px}
  .brow:hover{background:#ffffff08}
  .brow .nm{font-weight:700;font-size:15px}
  .brow .num{font-variant-numeric:tabular-nums;color:var(--dim);font-size:13px;text-align:right}
  .brow .num b{color:var(--txt)}
  .chev{transition:transform .15s;color:var(--dim)}
  .breed.open .chev{transform:rotate(90deg)}
  .pill{font-size:12px;font-weight:600;padding:3px 10px;border-radius:999px;color:var(--c);
    border:1px solid var(--c);text-align:center;display:inline-flex;gap:5px;align-items:center;justify-content:center}
  .pill.running::before{content:"";width:7px;height:7px;border-radius:50%;background:var(--c);animation:pulse 1.6s infinite}
  @keyframes pulse{50%{opacity:.25}}
  @media(prefers-reduced-motion:reduce){.pill.running::before{animation:none}.chev{transition:none}}
  .bar{height:8px;background:var(--panel2);border-radius:999px;overflow:hidden}
  .bar > i{display:block;height:100%;background:var(--c);width:0%}
  .bbody{display:none;padding:2px 16px 16px 16px;border-top:1px solid var(--line)}
  .breed.open .bbody{display:block}
  .bgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(110px,1fr));gap:10px;margin:14px 0}
  .bgrid div{background:var(--panel2);border-radius:10px;padding:10px 12px}
  .bgrid .k{color:var(--dim);font-size:12px}
  .bgrid .v{font-size:20px;font-weight:700;margin-top:2px;font-variant-numeric:tabular-nums}
  .errs{margin:0 0 12px;padding:10px 12px;border-radius:10px;background:#ff6b5714;border:1px solid #ff6b5744;
    color:#ffc9c0;font-size:12.5px}
  .errs div{margin-top:3px;word-break:break-word}
  .heldnote{color:var(--dim);margin:14px 0 4px;font-size:13px}
  .animal{background:var(--panel2);border-radius:10px;padding:12px;min-height:64px}
  .animal .reg{color:var(--accent);font-variant-numeric:tabular-nums;font-weight:600}
  .animal .nm2{font-weight:600;margin-left:6px}
  .animal .row{color:var(--dim);font-size:12.5px;margin-top:4px}
  .chips{display:flex;flex-wrap:wrap;gap:5px;margin-top:8px}
  .chip{font-size:10.5px;padding:2px 7px;border-radius:999px;border:1px solid var(--line)}
  .Free{color:var(--free);border-color:#22c55e55}
  .Carrier{color:var(--carrier);border-color:#ef444455}
  .Suspect{color:var(--suspect);border-color:#f59e0b55}
  .Unknown{color:var(--unknown)}
  .card .controls,.controls{display:flex;gap:8px;margin-top:12px}
  .empty{padding:28px;text-align:center;color:var(--dim);border:1px dashed var(--line);border-radius:12px}
  details.tools{background:var(--panel);border:1px solid var(--line);border-radius:14px;margin-top:16px}
  details.tools > summary{cursor:pointer;padding:0 16px;min-height:52px;display:flex;align-items:center;
    gap:8px;font-weight:700;list-style:none}
  details.tools > summary::-webkit-details-marker{display:none}
  details.tools[open] > summary{border-bottom:1px solid var(--line)}
  details.tools .in{padding:16px}
  .toolbtns{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px}
  @media(max-width:760px){
    main{padding:12px}
    header{padding:10px 12px;position:static}
    #conn-label,.hl{display:none}
    header button{min-width:44px;justify-content:center}
    .sum .big b{font-size:34px}
    .brow{grid-template-columns:20px 1fr auto;grid-template-areas:"c n p" ". b b" ". t t";
      gap:6px 10px;padding:10px 12px}
    .brow .c{grid-area:c}.brow .nm{grid-area:n}.brow .pill{grid-area:p}
    .brow .barw{grid-area:b}.brow .tot2{grid-area:t;text-align:left}.brow .when,.brow .rate{display:none}
  }
  .neo{margin-top:22px;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:18px}
  .neo h3{margin:0 0 12px;font-size:14px;font-weight:600}
  .tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
  @media(max-width:760px){.tiles{grid-template-columns:repeat(2,1fr)}}
  .tile{background:var(--panel2);border:1px solid var(--line);border-radius:10px;padding:12px}
  .tile .k{color:var(--dim);font-size:12px}
  .tile .v{font-size:22px;font-weight:700;margin-top:2px;font-variant-numeric:tabular-nums}
  .dist{display:flex;height:14px;border-radius:999px;overflow:hidden;margin:14px 0 6px;border:1px solid var(--line)}
  .dist > span{display:block;height:100%}
  .legend{display:flex;gap:16px;color:var(--dim);font-size:12px;flex-wrap:wrap}
  .dot{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:5px;vertical-align:middle}
  .loadbar{margin-top:14px;color:var(--dim);font-size:13px}
  .note{color:var(--dim);font-size:12px;margin-top:8px}
  .warn{color:var(--suspect)}
  .ok{color:var(--free)}
  #conn{width:11px;height:11px;border-radius:50%;background:#6b7280;display:inline-block;
    margin-left:4px;transition:background .3s}
  #conn.up{background:var(--free);box-shadow:0 0 8px #22c55eaa}
  #conn.down{background:var(--carrier);box-shadow:0 0 8px #ef4444aa}
  #conn-label{color:var(--dim);font-size:12px;margin-right:6px}
  .ge{display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap;align-items:center}
  .ge input{flex:1;min-width:200px;background:var(--panel2);border:1px solid var(--line);
    color:var(--txt);border-radius:8px;padding:8px 10px;font-size:13px}
  #graph{height:480px;background:var(--panel2);border:1px solid var(--line);border-radius:10px}
  .seedbar{display:flex;gap:8px;align-items:center;margin-bottom:16px;flex-wrap:wrap;
    background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 14px}
  .seedbar select,.seedbar input{background:var(--panel2);border:1px solid var(--line);
    color:var(--txt);border-radius:8px;padding:7px 10px;font-size:13px}
  .seedbar input{min-width:200px}
  .seedbar .lbl{color:var(--dim);font-size:13px}
</style>
<script src="https://unpkg.com/vis-network/standalone/umd/vis-network.min.js"></script>
<script src="https://unpkg.com/lucide@0.469.0/dist/umd/lucide.min.js"></script>
</head>
<body>
<header>
  <h1><i data-lucide="beef"></i> Cattle Pipeline</h1>
  <span id="conn" title="Database"></span>
  <span id="conn-label">Database</span>
  <div class="spacer"></div>
  <button class="primary" aria-label="Start all" onclick="post('/api/startall')"><i data-lucide="play"></i> <span class="hl">Start all</span></button>
  <button aria-label="Stop all" onclick="if(confirm('Stop every crawler?'))post('/api/stopall')"><i data-lucide="square"></i> <span class="hl">Stop all</span></button>
</header>
<main>
  <section class="sum" id="sum" aria-live="polite"></section>
  <div class="bar2">
    <input id="q" type="search" placeholder="Find a breed" aria-label="Find a breed" oninput="render()">
    <select id="sort" aria-label="Sort breeds" onchange="render()">
      <option value="status">Sort: status</option>
      <option value="progress">Sort: progress</option>
      <option value="activity">Sort: last activity</option>
      <option value="name">Sort: name</option>
    </select>
    <button onclick="openAll(true)"><i data-lucide="chevrons-down"></i> Expand all</button>
    <button onclick="openAll(false)"><i data-lucide="chevrons-up"></i> Collapse all</button>
  </div>
  <div id="grid"></div>
  <div class="neo" id="neo"></div>
  <details class="tools">
    <summary><i data-lucide="wrench"></i> Tools</summary>
    <div class="in">
      <div class="toolbtns">
        <button onclick="post('/api/schema')">Apply schema</button>
        <button onclick="post('/api/load')">Load new now</button>
        <button id="autobtn" onclick="post('/api/autoload')">Auto-load: on</button>
        <button onclick="post('/api/reconcile')">Reconcile</button>
        <button onclick="if(confirm('Delete all steers (castrated males) from the graph? New crawls/loads already skip them.'))post('/api/remove-steers')">Remove steers</button>
        <button onclick="if(confirm('Wipe the graph, re-apply the schema, and reload every data_*.jsonl? This deletes the current graph and rebuilds it clean.'))post('/api/rebuild')">Rebuild graph</button>
      </div>
      <div class="seedbar">
        <span class="lbl">Add seed to queue:</span>
        <select id="seed-assoc">
<!--BREED_OPTIONS-->
        </select>
        <input id="seed-reg" placeholder="registration # (e.g. MA430053)"
               onkeydown="if(event.key==='Enter')addSeed()">
        <button class="primary" onclick="addSeed()">Add to queue</button>
        <span id="seed-note" class="note"></span>
      </div>
      <h3 style="margin:18px 0 10px;font-size:14px">Pedigree explorer</h3>
      <div class="ge">
        <input id="gq" placeholder="animal name, uid (CHIA:337003), or registration number"
               onkeydown="if(event.key==='Enter')loadGraph()">
        <button class="primary" onclick="loadGraph()">Show pedigree</button>
        <span id="gnote" class="note"></span>
      </div>
      <div id="graph"></div>
    </div>
  </details>
</main>
<script>
async function post(url){ await fetch(url,{method:'POST'}); tick(); }
async function addSeed(){
  const a=document.getElementById('seed-assoc').value;
  const r=document.getElementById('seed-reg').value.trim();
  const note=document.getElementById('seed-note');
  if(!r){ note.textContent='enter a registration number'; return; }
  note.textContent='queuing…';
  await fetch('/api/seed?assoc='+encodeURIComponent(a)+'&reg='+encodeURIComponent(r),{method:'POST'});
  note.textContent='queued '+r+' → '+a+' (added to pending)';
  document.getElementById('seed-reg').value='';
}
async function ctl(url,code){ await fetch(url+'?assoc='+code,{method:'POST'}); tick(); }
function esc(s){ return (s==null?'':(''+s)).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])); }

const PHASES=['running','blocked','stopped','queued','done','held'];
const PHASE_LABEL={running:'Crawling',blocked:'Blocked',stopped:'Stopped',queued:'Queued',done:'Finished',held:'Held'};
let DATA=[], FILTER=null, OPEN=new Set(JSON.parse(localStorage.getItem('openBreeds')||'[]'));
const fmt=n=>(n||0).toLocaleString();
function ago(iso){
  if(!iso) return '';
  const s=Math.max(0,(Date.now()-new Date(iso).getTime())/1000);
  if(s<90) return Math.round(s)+'s ago';
  if(s<5400) return Math.round(s/60)+'m ago';
  if(s<172800) return Math.round(s/3600)+'h ago';
  return Math.round(s/86400)+'d ago';
}
function toggle(code){
  OPEN.has(code)?OPEN.delete(code):OPEN.add(code);
  localStorage.setItem('openBreeds',JSON.stringify([...OPEN])); render();
}
function openAll(on){
  OPEN=on?new Set(DATA.map(c=>c.code)):new Set();
  localStorage.setItem('openBreeds',JSON.stringify([...OPEN])); render();
}
function setFilter(p){ FILTER=(FILTER===p?null:p); render(); }
function jump(code){ FILTER=null; OPEN.add(code); render();
  const el=document.getElementById('b-'+code); if(el) el.scrollIntoView({behavior:'smooth',block:'center'}); }

function summary(){
  const n={}; PHASES.forEach(p=>n[p]=0); DATA.forEach(c=>n[c.phase]=(n[c.phase]||0)+1);
  const crawled=n.running+n.done+n.blocked+DATA.filter(c=>c.phase==='stopped').length;
  const animals=DATA.reduce((a,c)=>a+(c.written||0),0);
  const queue=DATA.reduce((a,c)=>a+((c.counts||{}).pending||0),0);
  const strip=sortRows(DATA,'status').map(c=>`<i title="${esc(c.name)}: ${PHASE_LABEL[c.phase]}" style="background:var(--${c.phase})" onclick="jump('${c.code}')"></i>`).join('');
  const chips=PHASES.filter(p=>p!=='held'||n.held).map(p=>`<button class="fchip ${FILTER===p?'on':''} ${n[p]?'':'zero'}" style="--c:var(--${p})" onclick="setFilter('${p}')" aria-pressed="${FILTER===p}"><span class="d"></span>${PHASE_LABEL[p]} <b>${n[p]}</b></button>`).join('');
  return `<div class="big"><b>${DATA.length}</b><span>breeds. ${crawled} crawled so far, ${n.queued} waiting to start${n.blocked?`, <span style="color:var(--blocked)">${n.blocked} blocked</span>`:''}.</span></div>
    <div class="strip">${strip}</div>
    <div class="fchips">${chips}</div>
    <div class="tot"><span><b>${fmt(animals)}</b> animals in the catalog</span><span><b>${fmt(queue)}</b> numbers found so far, not yet crawled (not a head count)</span></div>`;
}
const RANK={running:0,blocked:1,stopped:2,queued:3,done:4,held:5};
function sortRows(rows,by){
  const r=[...rows];
  if(by==='name') r.sort((a,b)=>a.name.localeCompare(b.name));
  else if(by==='progress') r.sort((a,b)=>(b.pct||0)-(a.pct||0));
  else if(by==='activity') r.sort((a,b)=>(b.updated_at||'').localeCompare(a.updated_at||''));
  else r.sort((a,b)=>RANK[a.phase]-RANK[b.phase]||a.name.localeCompare(b.name));
  return r;
}

function card(c){
  const cur=c.current, cnt=c.counts||{}, open=OPEN.has(c.code);
  const isRun=c.phase==='running';
  let animal='<div class="row">Nothing in progress.</div>';
  if(cur){
    const chips=(cur.defects||[]).filter(d=>d.status&&d.status!=='Unknown')
      .map(d=>`<span class="chip ${esc(d.status)}">${esc(d.code)} ${esc(d.status)}</span>`).join('');
    animal=`<div><span class="reg">${esc(cur.reg)}</span><span class="nm2">${esc(cur.name)||''}</span></div>
      <div class="row">color: ${esc(cur.color)||'—'} &nbsp;·&nbsp; dob: ${esc(cur.dob)||'—'} &nbsp;·&nbsp; sex: ${esc(cur.sex)||'—'}</div>
      <div class="chips">${chips}</div>`;
  }
  const errs=(c.errors||[]).length?`<div class="errs"><b>Why numbers failed</b>${c.errors.map(e=>`<div>${e.n}× ${esc(e.msg)}</div>`).join('')}</div>`:'';
  const blocked=c.phase==='blocked'?`<div class="errs"><b>Blocked.</b> The site refused several requests in a row, so this crawler stays down until access is sorted out.</div>`:'';
  const ctl_=c.phase==='held'?`<div class="heldnote">${esc(c.note)}</div>`
    :`<div class="controls">${isRun?`<button onclick="ctl('/api/stop','${c.code}')"><i data-lucide="square"></i> Stop</button>`
      :`<button class="primary" onclick="ctl('/api/start','${c.code}')"><i data-lucide="play"></i> ${c.phase==='queued'?'Start now':'Start'}</button>`}</div>`;
  const total=(cnt.done||0)+(cnt.pending||0);
  const right=c.phase==='held'?'—':`<b>${fmt(cnt.done)}</b> / ${fmt(total)}`;
  return `<div class="breed ${c.phase} ${open?'open':''}" id="b-${c.code}">
    <button class="brow" onclick="toggle('${c.code}')" aria-expanded="${open}">
      <i data-lucide="chevron-right" class="chev c"></i>
      <span class="nm">${esc(c.name)}</span>
      <span class="pill ${c.phase}">${PHASE_LABEL[c.phase]}</span>
      <span class="barw"><div class="bar"><i style="width:${Math.min(c.pct||0,100)}%"></i></div></span>
      <span class="num tot2">${right}</span>
      <span class="num when">${isRun&&c.rate?c.rate+'/min':ago(c.updated_at)}</span>
    </button>
    <div class="bbody">
      <div class="bgrid">
        <div><div class="k">Numbers done</div><div class="v">${fmt(cnt.done)}</div></div>
        <div><div class="k" title="Numbers found by tracing pedigrees so far, not the breed's real head count">Found, not yet crawled</div><div class="v">${fmt(cnt.pending)}</div></div>
        <div><div class="k">Failed</div><div class="v" style="${cnt.failed?'color:var(--blocked)':''}">${fmt(cnt.failed)}</div></div>
        <div><div class="k">Records read</div><div class="v">${fmt(c.records)}</div></div>
        <div><div class="k">In catalog</div><div class="v">${fmt(c.written)}</div></div>
        <div><div class="k">Left to write</div><div class="v">${fmt(c.remaining)}</div></div>
        <div><div class="k">Pace</div><div class="v">${isRun?(c.rate||0)+'/min':'—'}</div></div>
        <div><div class="k">Last activity</div><div class="v" style="font-size:16px">${ago(c.updated_at)||'never'}</div></div>
      </div>
      ${blocked}${errs}
      <div class="animal">${animal}</div>
      ${ctl_}
    </div>
  </div>`;
}

function render(){
  const q=(document.getElementById('q').value||'').trim().toLowerCase();
  let rows=DATA.filter(c=>(!FILTER||c.phase===FILTER)&&(!q||c.name.toLowerCase().includes(q)||c.code.toLowerCase().includes(q)));
  rows=sortRows(rows,document.getElementById('sort').value);
  const fid=document.activeElement&&document.activeElement.closest&&document.activeElement.closest('.breed');
  const focusId=fid?fid.id:null;
  document.getElementById('sum').innerHTML=summary();
  document.getElementById('grid').innerHTML=rows.length?rows.map(card).join('')
    :'<div class="empty">No breeds match. Clear the search or pick another status.</div>';
  if(window.lucide) lucide.createIcons();
  if(focusId){ const b=document.querySelector('#'+focusId+' .brow'); if(b) b.focus(); }
}
let LASTSIG='';

function neoPanel(n,load,ops,lp){
  const d=n.defects||{};
  const order=['Free','Carrier','Suspect','Unknown'];
  const tot=order.reduce((a,k)=>a+(d[k]||0),0)||1;
  const seg=order.map(k=>`<span class="${k}" style="width:${(d[k]||0)/tot*100}%;background:var(--${k.toLowerCase()})"></span>`).join('');
  const leg=order.map(k=>`<span><span class="dot" style="background:var(--${k.toLowerCase()})"></span>${k}: <b>${d[k]||0}</b></span>`).join('');
  let loadline='';
  if(load.running) loadline=`<div class="loadbar">Loading ${esc(load.current)} (${load.index}/${load.total})…</div>`;
  else if(load.done_msg) loadline=`<div class="loadbar ok">${esc(load.done_msg)}</div>`;
  let opsline='';
  if(ops && ops.running) opsline=`<div class="loadbar">⏳ ${esc(ops.label)} running…</div>`;
  else if(ops && ops.result) opsline=`<div class="loadbar ok">${esc(ops.label)}: ${esc(ops.result)}</div>`;
  const dupClass=(n.dup_groups>0)?'warn':'ok';
  const dupMsg=n.ok?(n.dup_groups>0?`⚠ ${n.dup_groups} duplicate group(s)`:'✓ no duplicate groups'):'';
  lp = lp || {written:0,total:0,remaining:0,pct:0};
  const prog = `<div class="loadbar">Written to the catalog: <b>${lp.written.toLocaleString()}</b> / ${lp.total.toLocaleString()} records
      &nbsp;·&nbsp; <b>${lp.remaining.toLocaleString()}</b> remaining (${lp.pct}%)</div>
    <div class="bar" style="margin-top:6px"><i style="width:${Math.min(lp.pct,100)}%"></i></div>`;
  return `<h3>Catalog totals ${n.ok?'':'<span class="note">— '+esc(n.note)+'</span>'}</h3>
    ${prog}
    <div class="tiles" style="margin-top:14px">
      <div class="tile"><div class="k">Animals</div><div class="v">${n.animals||0}</div></div>
      <div class="tile"><div class="k">Registrations</div><div class="v">${n.registrations||0}</div></div>
      <div class="tile"><div class="k">In &gt;1 association</div><div class="v">${n.multi_assoc||0}</div></div>
      <div class="tile"><div class="k ${dupClass}">Duplicate groups</div><div class="v ${dupClass}">${n.dup_groups||0}</div></div>
    </div>
    <div class="dist">${seg}</div>
    <div class="legend">${leg}</div>
    <div class="note ${dupClass}">${dupMsg}</div>
    ${loadline}${opsline}`;
}

async function tick(){
  try{
    const r=await fetch('/api/status'); const s=await r.json();
    const sig=Math.floor(Date.now()/60000)+JSON.stringify(s.cards);
    if(sig!==LASTSIG){ LASTSIG=sig; DATA=s.cards; render(); }
    document.getElementById('neo').innerHTML=neoPanel(s.neo,s.load,s.ops,s.load_progress);
    const ab=document.getElementById('autobtn');
    if(ab){ ab.textContent='Auto-load: '+(s.auto_load?'on':'off'); ab.classList.toggle('primary',!!s.auto_load); }
    const conn=document.getElementById('conn'), cl=document.getElementById('conn-label');
    const up=!!(s.neo&&s.neo.ok);
    if(conn){ conn.className=up?'up':'down'; conn.title='Catalog: '+(up?'connected':((s.neo&&s.neo.note)||'disconnected')); }
    if(cl){ cl.textContent=up?'Catalog connected':'Catalog disconnected'; }
  }catch(e){}
}
let gnet=null;
async function loadGraph(){
  const q=document.getElementById('gq').value.trim();
  const note=document.getElementById('gnote');
  if(!q){ note.textContent='enter an animal'; return; }
  note.textContent='loading…';
  try{
    const r=await fetch('/api/graph?q='+encodeURIComponent(q));
    const g=await r.json();
    if(g.error){ note.textContent=g.error; return; }
    if(!g.nodes || !g.nodes.length){ note.textContent='no match'; return; }
    note.textContent=g.nodes.length+' animals · '+g.edges.length+' links (double-click a node to recenter)';
    const col=s=>({M:'#3b82f6',F:'#ef4444'}[(s||'').toUpperCase()]||'#6b7280');
    const nodes=g.nodes.map(n=>({
      id:n.uid, label:(n.name||n.uid),
      shape:'dot', size:(n.uid===g.root?20:12),
      color:{background:col(n.sex), border:(n.uid===g.root?'#e6edf3':col(n.sex))},
      font:{color:'#e6edf3',size:12}}));
    const edges=g.edges.map(e=>({from:e.from,to:e.to,arrows:'to',
      color:{color:(e.type==='SIRE_OF'?'#3b82f6':'#ef4444')}, width:1.3}));
    const data={nodes:new vis.DataSet(nodes),edges:new vis.DataSet(edges)};
    const opts={physics:{stabilization:true,barnesHut:{springLength:130,gravitationalConstant:-4000}},
      interaction:{hover:true},nodes:{borderWidth:2},edges:{smooth:{type:'cubicBezier'}}};
    gnet=new vis.Network(document.getElementById('graph'),data,opts);
    gnet.on('doubleClick',p=>{ if(p.nodes.length){ document.getElementById('gq').value=p.nodes[0]; loadGraph(); }});
  }catch(e){ note.textContent='error: '+e; }
}
tick(); setInterval(()=>{ if(!document.hidden) tick(); },3000);
</script>
</body></html>"""


def main():
    global OFFSETS_FILE, NEO_SNAPSHOT
    OFFSETS_FILE = os.path.join(HERE, "load_offsets.json")
    NEO_SNAPSHOT = os.path.join(HERE, "neo_stats.json")
    _load_offsets()
    load_neo4j_creds_file()
    if catalog_url():
        print("Catalog target: Postgres (CATALOG_DATABASE_URL)")
    else:
        print(f"Neo4j target: {os.environ.get('NEO4J_URI', '<none — set NEO4J_* or drop a creds file>')}")
    threading.Thread(target=neo_refresh_loop, daemon=True).start()
    threading.Thread(target=auto_load_loop, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    ip = lan_ip()
    print("=" * 56)
    print(f"  Dashboard (this computer): http://localhost:{PORT}")
    print(f"  On your phone (same WiFi): http://{ip}:{PORT}")
    print("=" * 56)
    print("Ctrl+C to stop.  (If the phone can't connect, allow Python")
    print("through Windows Firewall on Private networks — see notes.)")
    # Only open a tab when a person started this from a terminal. A service,
    # scheduled task or restart loop has no terminal, and opening a page on
    # every start popped the localhost dashboard up again and again.
    if sys.stdout.isatty() and os.environ.get("DASH_NO_BROWSER", "") not in ("1", "true", "yes"):
        try:
            webbrowser.open(f"http://localhost:{PORT}")
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nshutting down…")
        for c in list(procs):
            stop(c)


if __name__ == "__main__":
    main()
