"""
Red Angus Association of America adapter (RedsPro animal search).

Red Angus is not on DigitalBeef. RAAA runs its own search, RedsPro, and its
public Animal Search page needs no login ("You are not logged in" is the
normal state of this page). One GET returns the identity block, the EPD table
and a three-generation pedigree, so an animal costs a single request -- half of
what the DigitalBeef crawl spends per animal (checked live 2026-12-07):

    GET https://vm-zebu.redangus.org/redspro/redspro/action/
        animalSearch.AnimalSearchAction?eventSubmit_displayAnimal=T&animalNumber=<RAAA#>

That is the exact URL the site itself prints in the QR code on each animal, so
it is a link RAAA publishes for sharing an animal. A number with no animal still
answers 200, with a page that carries no "RAAA #:" block.

The pedigree is the same list of divs herdbook.org uses, in in-order traversal
of the tree; the margin-left on each div (0, 50, 100, ... px) is its generation:

    margin 100  sire's sire
    margin  50  SIRE
    margin 100  sire's dam
    margin   0  the animal itself
    margin 100  dam's sire
    margin  50  DAM
    margin 100  dam's dam

robots.txt on redangus.org allows everything; the host that serves RedsPro has
none. There is no progeny view, so the recursive crawl climbs to ancestors only
and `--enumerate` reaches the rest, as with Simmental.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Optional

import requests
from bs4 import BeautifulSoup

from digitalbeef import AnimalNotFound, Blocked, _retry_after_seconds

log = logging.getLogger("redangus")

ASSOC = "RED"
BASE = "https://vm-zebu.redangus.org"
ANIMAL_URL = (f"{BASE}/redspro/redspro/action/animalSearch.AnimalSearchAction"
              f"?eventSubmit_displayAnimal=T&animalNumber=")

HORN = {"P": "Polled", "H": "Horned", "S": "Scurred"}
# The page's own Color Codes legend.
COLOR = {"1": "Solid red", "3": "Black skin pigment", "4": "Ineligible white",
         "5": "Any other", "8": "Black hair coat"}


def representative_url(reg: str) -> str:
    return f"{ANIMAL_URL}{reg}"


def fetch_animal(reg: str, session: requests.Session, timeout: int = 30) -> tuple[str, str]:
    url = representative_url(str(reg).strip())
    resp = session.get(url, timeout=timeout)
    if resp.status_code in (403, 429):
        raise Blocked(resp.status_code,
                      _retry_after_seconds(resp.headers.get("Retry-After")), resp.url)
    resp.raise_for_status()
    if "RAAA #:" not in resp.text:
        raise AnimalNotFound(f"{ASSOC}:{reg} — no identity block on the page")
    return url, resp.text


def _clean(s: Optional[str]) -> Optional[str]:
    if s is None:
        return None
    s = re.sub(r"[\s\xa0]+", " ", s).strip()
    return s or None


def _iso(mdy: Optional[str]) -> Optional[str]:
    m = re.fullmatch(r"(\d{2})-(\d{2})-(\d{4})", (mdy or "").strip())
    return f"{m.group(3)}-{m.group(1)}-{m.group(2)}" if m else None


def _ped_entries(soup: BeautifulSoup) -> list[dict]:
    ped = soup.select_one("#basicPedigree")
    out: list[dict] = []
    if ped is None:
        return out
    for div in ped.find_all("div", recursive=False):
        m = re.search(r"margin-left:\s*(\d+)px", div.get("style") or "")
        link = div.find("a", class_="number")
        if not m or link is None:
            continue
        reg = _clean(link.get_text())
        name = _clean("".join(
            t for t in div.find_all(string=True, recursive=False)))
        color = _clean(div.find("span", class_="color").get_text()) if div.find("span", class_="color") else None
        hps = _clean(div.find("span", class_="hps").get_text()) if div.find("span", class_="hps") else None
        out.append({"depth": int(m.group(1)) // 50, "regNumber": reg, "name": name,
                    "color": color, "hps": hps})
    return out


def _tree(entries: list[dict]) -> Optional[dict]:
    """Rebuild {entry, sire, dam} from the in-order list (root has depth 0)."""
    def build(lo: int, hi: int, depth: int) -> Optional[dict]:
        idx = [i for i in range(lo, hi) if entries[i]["depth"] == depth]
        if len(idx) != 1:
            return None
        r = idx[0]
        return {"entry": entries[r],
                "sire": build(lo, r, depth + 1),
                "dam": build(r + 1, hi, depth + 1)}
    return build(0, len(entries), 0)


def parse_animal(html: str, reg_seed: str, url: str = "") -> tuple[dict, list[dict]]:
    soup = BeautifulSoup(html, "html.parser")
    m = re.search(r"RAAA #:\s*([A-Za-z0-9]+)", soup.get_text(" "))
    if not m:
        raise AnimalNotFound(f"{ASSOC}:{reg_seed} — no identity block on the page")
    reg = m.group(1)

    title = soup.select_one("td.ca strong span")
    name = _clean(title.get_text()) if title else None
    # Older records print "LARKSPUR RAAA #: 1 CA AR - RA1": keep the name only.
    if name:
        name = re.sub(r"\s*RAAA #:.*$", "", name)

    def labelled(label: str) -> Optional[str]:
        for strong in soup.find_all("strong"):
            if _clean(strong.get_text() or "").rstrip(":").strip().lower() == label.lower():
                holder = strong.find_parent("td")
                nxt = holder.find_next_sibling("td") if holder else None
                if nxt is not None:
                    return _clean(nxt.get_text(" "))
        return None

    def inline(label: str) -> Optional[str]:
        for strong in soup.find_all("strong"):
            if _clean(strong.get_text() or "").rstrip(":").strip().lower() == label.lower():
                holder = strong.find_parent("td")
                txt = _clean(holder.get_text(" ")) if holder else None
                if txt and ":" in txt:
                    return _clean(txt.split(":", 1)[1])
        return None

    sex_text = labelled("Sex")
    sex = None
    if sex_text:
        s = sex_text.upper()
        sex = "M" if "BULL" in s else "F" if ("COW" in s or "HEIFER" in s) else "S" if "STEER" in s else None

    left = {}
    for tr in soup.select("table.left_desc tr"):
        tds = [_clean(td.get_text()) for td in tr.find_all("td")]
        if len(tds) >= 3 and tds[1]:
            left[tds[1].rstrip(":")] = tds[2]
    comp = []
    try:
        if left.get("Breed") and left.get("%"):
            comp = [{"breed": left["Breed"], "percent": float(left["%"])}]
    except ValueError:
        pass

    prefix, ident = inline("Prefix"), inline("ID")
    tattoo = " ".join(p for p in (prefix, ident) if p) or None

    owner = labelled("Owner")
    breeder = labelled("Breeder")
    dob = _iso(labelled("Birth Date"))
    orig = _iso(labelled("Original Registration"))
    reg_type = None
    rt = soup.select_one("#regTypeRegion strong:last-of-type")
    if rt:
        reg_type = _clean(rt.get_text())

    epds, acc = {}, {}
    for table in soup.find_all("table"):
        heads = [_clean(th.get_text()) or "" for th in table.select("thead th")]
        if "CED" not in heads:
            continue
        heads = heads[1:]
        for tr in table.select("tbody tr"):
            tds = tr.find_all("td")
            if not tds:
                continue
            label = tds[0].find_all("strong")
            kind = (_clean(label[-1].get_text()) or "").upper() if label else ""
            vals = [_clean(td.get_text()) for td in tds[1:]]
            target = epds if kind == "EPD" else acc if kind == "ACC" else None
            if target is None:
                continue
            for h, v in zip(heads, vals):
                try:
                    target[h] = float(v)
                except (TypeError, ValueError):
                    pass
        break

    entries = _ped_entries(soup)
    tree = _tree(entries)
    sire = dam = None
    neighbors: list[dict] = []
    color = horn = None
    if tree:
        root = tree["entry"]
        color = COLOR.get((root.get("color") or "").strip(), root.get("color"))
        horn = HORN.get((root.get("hps") or "").strip().upper())
        sire = tree["sire"]["entry"] if tree["sire"] else None
        dam = tree["dam"]["entry"] if tree["dam"] else None
    seen = set()
    for e in entries:
        if e["depth"] == 0 or not e["regNumber"] or e["regNumber"] in seen:
            continue
        seen.add(e["regNumber"])
        neighbors.append({"association": ASSOC, "regNumber": e["regNumber"]})

    def parent_ref(p):
        return ({"association": ASSOC, "regNumber": p["regNumber"], "name": p.get("name")}
                if p else None)

    record = {
        "association": ASSOC,
        "regNumber": reg,
        "name": name,
        "sex": sex,
        "dob": dob,
        "tattoo": tattoo,
        "color": color,
        "horn_status": horn,
        "owner": owner,
        "breeder": breeder,
        "breed_composition": comp,
        "defects": [],
        "cross_refs": [],
        "epds": epds,
        "attributes": {
            "registration_type": reg_type,
            "original_registration": orig,
            "category": _clean((soup.find("span", string=re.compile(r"^\s*Category")) or soup.new_tag("x")).get_text()),
            "epd_accuracy": acc,
        },
        "sire": parent_ref(sire),
        "dam": parent_ref(dam),
        "source_url": url or representative_url(reg),
        "scraped_at": datetime.now(timezone.utc).date().isoformat(),
    }
    return record, neighbors


def scrape_animal(reg: str, session: requests.Session, timeout: int = 30,
                  save_html_dir: Optional[str] = None,
                  html_store=None) -> tuple[dict, list[dict]]:
    url, html = fetch_animal(reg, session, timeout)
    if html_store is not None:
        html_store.save(ASSOC, reg, "animal", html)
    if save_html_dir:
        import os
        os.makedirs(save_html_dir, exist_ok=True)
        with open(os.path.join(save_html_dir, f"{ASSOC}_{reg}_animal.html"),
                  "w", encoding="utf-8") as f:
            f.write(html)
    return parse_animal(html, reg, url)
