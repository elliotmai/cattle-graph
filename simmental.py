"""
American Simmental Association adapter (herdbook.org).

Simmental is not on DigitalBeef. ASA runs its own herdbook, a server-rendered
Java (Turbine/Velocity) site, and this adapter turns its animal pages into the
same record format the DigitalBeef and Angus adapters emit, so the frontier,
loader and dedup treat Simmental like any other breed.

How the site serves an animal (checked against the live site 2026-12-03):

    GET  /animal/<ASA#>                  -> sets JSESSIONID; shows only the search
                                            form, pre-filled ("click search")
    POST /simmapp/template/animalSearch%2CAnimalSearch.vm/action/
         animalSearch.AnimalSearchAction
         animalNumbers=<ASA#>&eventSubmit_performAnimalSearch=Search
         (with Origin + Referer from herdbook.org)
                                         -> 302 to IndividualAnimal.vm: the
                                            identity block, EPDs, a 3-generation
                                            pedigree and the transfer history
    GET  ...AnimalSearchAction?eventSubmit_switchTemplate=T&template=genetic
         &animalNumber=<ASA#>            -> TraitTrac: defect and trait results
                                            for the animal in the same session

Without the Origin/Referer the POST quietly returns the empty form, and the
display/genetic URLs only answer for an animal the session has just searched,
so every animal costs a search plus the genetic page: two requests, the same
as the DigitalBeef crawl with --no-epds --no-progeny.

The pedigree is a list of divs in in-order traversal of the tree:

    pedone  sire's sire        (margin-left 100px)
    pedtwo  SIRE               (50px)
    pedone  sire's dam
    pedzero the animal itself  (0px)
    pedone  dam's sire
    pedtwo  DAM
    pedone  dam's dam

so the sire is the first `pedtwo` and the dam the second. Every ancestor
carries its own ASA number (ASA numbers other breeds' animals too), plus an
`altNumber` such as "USAAR - 4271289" when it is registered elsewhere; that
becomes a cross_ref so a Red Angus bull here meets his own RED node.

There is no public progeny view, so the recursive crawl climbs to ancestors
only. ASA numbers are sequential integers, so `--enumerate` reaches the rest.

robots.txt on herdbook.org disallows /animal and the search action. Eli chose
on 2026-12-03 to crawl it anyway, slowly, like the Maine-Anjou crawl; keep the
delay at the crawler's default or longer.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from fractions import Fraction
from typing import Optional

import requests
from bs4 import BeautifulSoup

from digitalbeef import AnimalNotFound, Blocked, _retry_after_seconds

log = logging.getLogger("simmental")

ASSOC = "SIMM"
BASE = "https://herdbook.org"
SEARCH_URL = (f"{BASE}/simmapp/template/animalSearch%2CAnimalSearch.vm"
              f"/action/animalSearch.AnimalSearchAction")
SEARCH_REFERER = f"{BASE}/simmapp/template/animalSearch,AnimalSearch.vm"

# Herdbook's two-letter breed codes (as in "USAAR - 4271289" and "3/4 SM 1/4
# AN") -> association codes in the graph. Only US registries: a CANSM number
# is Canadian Simmental, which has no node of its own here.
BREED_TO_ASSOC = {
    "AN": "ANGUS",
    "AR": "RED",
    "MA": "MAINE",
    "CA": "CHIA",
    "SH": "SHORT",
    "HH": "HERF",
    "HP": "HERF",
    "LM": "LIMI",
    "GV": "GELB",
    "SM": "SIMM",
}

# TraitTrac status codes -> the F/C/S vocabulary the loader normalizes.
STATUS_MAP = {
    "TF": "F",   # tested free
    "PF": "F",   # parentage free
    "DF": "F",   # documented free (untested)
    "AF": "F",   # assumed free / no results
    "TC": "C",   # tested carrier
    "DC": "C",   # documented carrier
    "HC": "C",   # homozygous carrier
    "CL": "S",   # carrier in lineage
    "DL": "S",   # documented carrier in lineage
    "PR": "S",   # population risk
}


def representative_url(reg: str) -> str:
    return f"{BASE}/animal/{reg}"


def genetic_url(reg: str) -> str:
    return (f"{BASE}/simmapp/action/animalSearch.AnimalSearchAction"
            f"?eventSubmit_switchTemplate=T&template=genetic&animalNumber={reg}")


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

def _check(resp: requests.Response) -> requests.Response:
    if resp.status_code in (403, 429):
        raise Blocked(resp.status_code,
                      _retry_after_seconds(resp.headers.get("Retry-After")), resp.url)
    resp.raise_for_status()
    return resp


def fetch_animal(reg: str, session: requests.Session, timeout: int = 30) -> tuple[str, str, str]:
    """Return (url, individual_html, genetic_html) for one ASA number."""
    reg = str(reg).strip()
    if "JSESSIONID" not in session.cookies:
        # /animal/<n> only exists for ASA numbers; the search form sets the
        # same session cookie for anything else.
        first = representative_url(reg) if reg.isdigit() else SEARCH_REFERER
        _check(session.get(first, timeout=timeout))
    resp = _check(session.post(
        SEARCH_URL,
        data={"animalNumbers": reg, "animalTattoos": "", "animalNames": "",
              "eventSubmit_performAnimalSearch": "Search"},
        headers={"Origin": BASE, "Referer": SEARCH_REFERER},
        timeout=timeout))
    html = resp.text
    if "IndividualAnimal" not in resp.url and "ASA #" not in html:
        # A list (several matches) or nothing. Open the exact animal if listed.
        link = _display_link_for(html, reg)
        if not link:
            raise AnimalNotFound(f"{ASSOC}:{reg} — no animal in the search result")
        resp = _check(session.get(link, headers={"Referer": resp.url}, timeout=timeout))
        html = resp.text
    if "ASA #" not in html:
        raise AnimalNotFound(f"{ASSOC}:{reg} — no identity block on the page")
    # A foreign lookup ("USAAN13054003") lands on the animal's ASA number; the
    # genetic page is keyed by that, not by what was searched.
    m = re.search(r"ASA #</strong>:\s*<a[^>]*>\s*(\d+)", html)
    asa = m.group(1) if m else reg
    gen = _check(session.get(genetic_url(asa), headers={"Referer": resp.url},
                             timeout=timeout)).text
    return resp.url, html, gen


def foreign_key(assoc: str, reg: str) -> Optional[str]:
    """The herdbook lookup for another breed's number: ANGUS 13054003 ->
    'USAAN13054003'. Herdbook carries every outside animal that appears in a
    Simmental pedigree -- the Angus AI sires behind SimAngus above all -- with
    its own pedigree, so this is a permitted way to fill Angus in while
    angus.org itself stays closed to crawlers."""
    for code, a in BREED_TO_ASSOC.items():
        if a == assoc.upper() and a != ASSOC:
            return f"USA{code}{reg}"
    return None


def _display_link_for(html: str, reg: str) -> Optional[str]:
    soup = BeautifulSoup(html, "html.parser")
    links = []
    for a in soup.find_all("a", href=True):
        href = a["href"] if a["href"].startswith("http") else BASE + a["href"]
        if re.search(rf"animalNumbers?={re.escape(reg)}\b", href):
            return href
        if "eventSubmit_displayAnimal" in href or re.search(r"/animal/\d+", href):
            links.append(href)
    # A foreign-number search lists the one animal under its ASA number.
    if not reg.isdigit() and len(set(links)) == 1:
        return links[0]
    return None


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------

def _clean(s: Optional[str]) -> Optional[str]:
    if s is None:
        return None
    s = re.sub(r"\s+", " ", s).strip()
    return s or None


def _text(node) -> Optional[str]:
    return _clean(node.get_text(" ", strip=True)) if node is not None else None


def parse_sex(text: Optional[str]) -> Optional[str]:
    t = (text or "").upper()
    if "STEER" in t:
        return "S"
    if "BULL" in t:
        return "M"
    if "COW" in t or "HEIFER" in t or "FEMALE" in t:
        return "F"
    return None


def parse_breeds(text: Optional[str]) -> list[dict]:
    """'PB SM' -> SM 100; '3/4 SM 1/4 AN' -> SM 75, AN 25; '50 SM 50 AN' too."""
    t = (text or "").upper().split()
    out: list[dict] = []
    i = 0
    while i < len(t) - 1:
        amount, code = t[i], t[i + 1]
        pct: Optional[float] = None
        if amount in ("PB", "FB"):
            pct = 100.0
        elif re.fullmatch(r"\d+/\d+", amount):
            pct = float(Fraction(amount)) * 100
        elif re.fullmatch(r"\d+(\.\d+)?", amount):
            pct = float(amount)
        if pct is not None and re.fullmatch(r"[A-Z]{2}", code):
            out.append({"breed": code, "percent": round(pct, 3)})
            i += 2
        else:
            i += 1
    return out


def _alt_ref(text: Optional[str]) -> Optional[dict]:
    """'USAAR - 4271289' -> {association: RED, regNumber: 4271289}."""
    m = re.match(r"\s*([A-Z]{3})([A-Z]{2})\s*-\s*([A-Z0-9]+)", text or "")
    if not m or m.group(1) != "USA":
        return None
    assoc = BREED_TO_ASSOC.get(m.group(2))
    if not assoc or assoc == ASSOC:
        return None
    return {"association": assoc, "regNumber": m.group(3)}


def _ped_entry(div) -> Optional[dict]:
    num = div.find("a", class_="number")
    reg = _clean(num.get_text()) if num else None
    if not reg or not reg.isdigit():
        return None
    entry = {"association": ASSOC, "regNumber": reg,
             "name": _text(div.find("span", class_="pedAnmName"))}
    alt = _alt_ref(_text(div.find("em", class_="altNumber")))
    if alt:
        entry["cross_ref"] = alt
    return entry


def _label_value(soup: BeautifulSoup, label: str) -> Optional[str]:
    """Values in .accountDetail come as <div><strong>Label:</strong></div><div>value</div>."""
    for strong in soup.select(".accountDetail strong"):
        if _clean(strong.get_text()).rstrip(":").lower() == label.lower():
            holder = strong.find_parent("div")
            nxt = holder.find_next_sibling("div") if holder else None
            if nxt is None:
                # "<strong>Original Issue</strong>:" sits inside its own div too
                continue
            return _text(nxt)
    return None


def _parse_epds(soup: BeautifulSoup) -> tuple[dict, dict]:
    table = soup.select_one(".epdTable table")
    if table is None:
        return {}, {}
    heads = [_text(th) or "" for th in table.select("thead th")][1:]
    epds, acc = {}, {}
    for tr in table.select("tbody tr"):
        cells = [_text(td) for td in tr.find_all("td")]
        if not cells:
            continue
        kind, vals = (cells[0] or "").upper(), cells[1:]
        target = epds if kind == "EPD" else acc if kind == "ACC" else None
        if target is None:
            continue
        for h, v in zip(heads, vals):
            try:
                target[h] = float(v)
            except (TypeError, ValueError):
                pass
    return epds, acc


def parse_genetic(html: str) -> tuple[list[dict], dict]:
    """Return (defects, traits) for the animal at the root of each TraitTrac block."""
    soup = BeautifulSoup(html, "html.parser")
    defect_codes, trait_codes = set(), set()
    for table in soup.find_all("table"):
        head = _text(table.find("th"))
        if head not in ("Defects", "Traits"):
            continue
        codes = {(_text(tr.find("td")) or "").upper() for tr in table.select("tbody tr")}
        (defect_codes if head == "Defects" else trait_codes).update(c for c in codes if c)

    defects, traits = [], {}
    for block in soup.select("div.geneticPedigree"):
        code = (block.get("id") or "").removesuffix("Pedigree").upper()
        root = None
        for div in block.find_all("div", recursive=False):
            if re.search(r"margin-left:\s*0px", div.get("style") or ""):
                root = div
                break
        if root is None or not code:
            continue
        raw = (_text(root.find("span", class_="result")) or "").upper()
        if code in defect_codes or (code not in trait_codes and raw in STATUS_MAP):
            if code in trait_codes:
                continue
            defects.append({"code": code, "status": STATUS_MAP.get(raw, raw), "raw": raw})
        else:
            traits[code] = raw
    return defects, traits


def parse_animal(html: str, genetic_html: Optional[str], reg_seed: str,
                 url: str = "") -> tuple[dict, list[dict]]:
    soup = BeautifulSoup(html, "html.parser")
    detail = soup.select_one(".animalDetail")
    if detail is None:
        raise AnimalNotFound(f"{ASSOC}:{reg_seed} — no identity block on the page")

    asa = detail.select_one(".asaNumber a")
    reg = _clean(asa.get_text()) if asa else str(reg_seed)
    asa_block = _text(detail.select_one(".asaNumber")) or ""
    eid = None
    m = re.search(r"EID:\s*(\d{6,})", asa_block)
    if m:
        eid = m.group(1)

    ident = detail.select_one(".ca")
    name = _text(ident.find("big")) if ident else None
    spans = ident.select("i > span") if ident else []
    color = horn = None
    for sp in spans:
        main = _clean(sp.find(string=True, recursive=False) or "")
        if not main:
            continue
        if re.search(r"POLL|HORN|SCUR", main.upper()):
            horn = "Polled" if "POLL" in main.upper() else "Scurred" if "SCUR" in main.upper() else "Horned"
        elif color is None:
            color = main

    tattoo = None
    t = _text(detail.select_one(".ra"))
    m = re.search(r"Tattoo\s*:\s*(\S+)", t or "")
    if m:
        tattoo = m.group(1)

    sex_text = _text(detail.select_one(".sex"))
    breed_text = _text(detail.select_one(".breed"))
    status_el = detail.select_one(".asaNumber i")
    status_text = _clean(status_el.find(string=True, recursive=False)) if status_el else None

    epds, acc = _parse_epds(soup)

    # Pedigree: in-order list, see the module docstring.
    ped = soup.select_one("#basicPedigree")
    sire = dam = None
    neighbors: list[dict] = []
    cross_refs: list[dict] = []
    if ped is not None:
        parents = []
        for div in ped.find_all("div", recursive=False):
            cls = " ".join(div.get("class") or [])
            entry = _ped_entry(div)
            if entry is None:
                continue
            if "pedzero" in cls:
                if entry.get("cross_ref"):
                    cross_refs.append(entry["cross_ref"])
                continue
            neighbors.append({"association": ASSOC, "regNumber": entry["regNumber"]})
            if "pedtwo" in cls:
                parents.append(entry)
        if parents:
            sire = parents[0]
        if len(parents) > 1:
            dam = parents[1]

    def parent_ref(p):
        if not p:
            return None
        ref = {"association": ASSOC, "regNumber": p["regNumber"], "name": p.get("name")}
        if p.get("cross_ref"):
            ref["cross_refs"] = [p["cross_ref"]]
        return ref

    transfers = []
    for tr in soup.select("table.transferTable tbody tr"):
        cells = [_text(td) for td in tr.find_all("td")]
        if cells and cells[0]:
            transfers.append({"owner": cells[0], "date": cells[1] if len(cells) > 1 else None})

    defects, traits = parse_genetic(genetic_html) if genetic_html else ([], {})

    record = {
        "association": ASSOC,
        "regNumber": reg,
        "name": name,
        "sex": parse_sex(sex_text),
        "dob": _label_value(soup, "Birth Date"),
        "tattoo": tattoo,
        "color": color,
        "horn_status": horn,
        "owner": _label_value(soup, "Owner"),
        "breeder": _label_value(soup, "Breeder"),
        "breed_composition": parse_breeds(breed_text),
        "defects": [{"code": d["code"], "status": d["status"]} for d in defects],
        "cross_refs": cross_refs,
        "epds": epds,
        "attributes": {
            "eid": eid,
            "registration_status": status_text,
            "birth_type": sex_text,
            "breed_text": breed_text,
            "epd_accuracy": acc,
            "traits": traits,
            "defects_raw": {d["code"]: d["raw"] for d in defects},
            "ownership_history": transfers,
        },
        "sire": parent_ref(sire),
        "dam": parent_ref(dam),
        "source_url": url or representative_url(reg),
        "scraped_at": datetime.now(timezone.utc).date().isoformat(),
    }
    # Parents registered elsewhere are cited by their own number too, so the
    # other breeds' crawls and this one converge on the same node.
    for p in (sire, dam):
        if p and p.get("cross_ref"):
            neighbors.append(dict(p["cross_ref"]))
    return record, neighbors


def scrape_animal(reg: str, session: requests.Session, timeout: int = 30,
                  save_html_dir: Optional[str] = None,
                  html_store=None) -> tuple[dict, list[dict]]:
    url, html, gen = fetch_animal(reg, session, timeout)
    if html_store is not None:
        html_store.save(ASSOC, reg, "animal", html)
        html_store.save(ASSOC, reg, "genetic", gen)
    if save_html_dir:
        import os
        os.makedirs(save_html_dir, exist_ok=True)
        for kind, body in (("animal", html), ("genetic", gen)):
            with open(os.path.join(save_html_dir, f"{ASSOC}_{reg}_{kind}.html"),
                      "w", encoding="utf-8") as f:
                f.write(body)
    record, neighbors = parse_animal(html, gen, reg, url)
    # Looked up by another breed's number: the page does not always repeat it,
    # but the lookup itself proves the link.
    ref = _alt_ref(f"{reg[:5]} - {reg[5:]}") if not str(reg).isdigit() else None
    if ref and ref not in record["cross_refs"]:
        record["cross_refs"].append(ref)
    return record, neighbors
