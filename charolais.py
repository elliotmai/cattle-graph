"""
American-International Charolais Association adapter (search.charolaisusa.com).

AICA runs a public ASP.NET WebForms database search -- no login, no robots.txt,
the whole site is "AICA Database Search" with Animal Search, Member Search and
a Sire/Dam Selector in its menu. An animal costs two requests (checked live
2026-12-07):

    POST /Animal_Search.aspx   (the form's __VIEWSTATE fields + the search box
                                ctl00$MainContent$anischtext = <registration #>)
         -> result cards: "NAME - REG", with a link to Anilk.aspx?Anikey=<key>
    GET  /Anilk.aspx?Anikey=<key>
         -> identity, a 3-generation pedigree, EPDs, lab results and the
            animal's whole progeny list, on one page

The Anikey is an opaque per-animal key that only the search results hand out,
so every animal starts with the search. The form's hidden fields are fetched
once per session and reused for every search.

Registration numbers carry a letter prefix: F (female), M (male), EM / EF
(embryo transfer). The numbers a pedigree shows are the same strings.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from fractions import Fraction
from typing import Optional
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

from digitalbeef import AnimalNotFound, Blocked, _retry_after_seconds

log = logging.getLogger("charolais")

ASSOC = "CHAR"
BASE = "https://search.charolaisusa.com"
SEARCH_URL = f"{BASE}/Animal_Search.aspx"
FIELD = "ctl00$MainContent$anischtext"

HPS = {"POLLED": "Polled", "HORNED": "Horned", "SCURRED": "Scurred"}
EPD_TRAITS = ["CE", "BW", "WW", "YW", "Milk", "MCE", "MTL", "SC", "DOC", "UDDER", "TEAT"]
PED_SLOTS = {
    "s": "sire", "d": "dam",
    "ss": "sire's sire", "sd": "sire's dam", "ds": "dam's sire", "dd": "dam's dam",
}


def representative_url(reg: str) -> str:
    return SEARCH_URL


def _check(resp: requests.Response) -> requests.Response:
    if resp.status_code in (403, 429):
        raise Blocked(resp.status_code,
                      _retry_after_seconds(resp.headers.get("Retry-After")), resp.url)
    resp.raise_for_status()
    return resp


def _hidden(session: requests.Session, timeout: int, refresh: bool = False,
            base: str = BASE) -> dict:
    cache = session.__dict__.setdefault("_cgen_hidden", {})
    if base in cache and not refresh:
        return cache[base]
    soup = BeautifulSoup(
        _check(session.get(f"{base}/Animal_Search.aspx", timeout=timeout)).text, "html.parser")
    fields = {i["name"]: i.get("value", "")
              for i in soup.find_all("input", {"type": "hidden"}) if i.get("name")}
    cache[base] = fields
    return fields


def _clean(s: Optional[str]) -> Optional[str]:
    if s is None:
        return None
    s = re.sub(r"[\s\xa0]+", " ", s).strip()
    return s or None


def find_key(html: str, reg: str) -> Optional[str]:
    """The Anikey of the result card whose registration number is `reg`."""
    soup = BeautifulSoup(html, "html.parser")
    want = reg.strip().upper()
    for a in soup.find_all("a", class_="aniresheader"):
        text = _clean(a.get_text()) or ""
        if text.upper().endswith(f"- {want}"):
            m = re.search(r"Anikey=([^'&\"]+)", a.get("href", ""))
            if m:
                return m.group(1)
    return None


def fetch_animal(reg: str, session: requests.Session, timeout: int = 30,
                 base: str = BASE, assoc: str = ASSOC) -> tuple[str, str]:
    reg = str(reg).strip().upper()
    search_url = f"{base}/Animal_Search.aspx"
    html = None
    for attempt in (0, 1):
        data = dict(_hidden(session, timeout, refresh=bool(attempt), base=base))
        data[FIELD] = reg
        data["ctl00$MainContent$anischbut.x"] = "5"
        data["ctl00$MainContent$anischbut.y"] = "5"
        resp = session.post(search_url, data=data, timeout=timeout)
        if resp.status_code in (403, 429):
            _check(resp)
        if resp.status_code == 200 and "Your Search Returned" in resp.text:
            html = resp.text
            break
    if html is None:
        raise AnimalNotFound(f"{assoc}:{reg} — search did not answer")
    key = find_key(html, reg)
    if not key:
        raise AnimalNotFound(f"{assoc}:{reg} — no result card for that number")
    url = f"{base}/Anilk.aspx?Anikey={quote(key, safe='')}"
    return url, _check(session.get(url, timeout=timeout)).text


# Some CGEN sites (Tarentaise) render the identity block without the element
# ids AICA's has, so each field falls back to the text that follows its label.
LABELS = {
    "regnum": "Registration#:", "name": "Name:", "birthdate": "Birth Date:",
    "sex": "Sex:", "hpsfmt": "HPS:", "bcolorfmt": "Color:", "book": "Book:",
    "fractionfmt": "Fraction:", "status": "Status:", "tattoo": "ID:",
    "chip": "RFID:", "forreg": "Foreign #:",
}


def _span(soup: BeautifulSoup, sid: str) -> Optional[str]:
    el = soup.find(id=f"MainContent_{sid}")
    if el is not None:
        return _clean(el.get_text(" "))
    label = LABELS.get(sid)
    if not label:
        return None
    node = soup.find(string=lambda t: t and _clean(t) == label)
    if node is None:
        return None
    nxt = node.find_next(string=lambda t: t and _clean(t))
    text = _clean(nxt) if nxt else None
    # An empty field (RFID:) is followed by the next label, not a value.
    return None if text in LABELS.values() else text


def _iso(text: Optional[str]) -> Optional[str]:
    for fmt in ("%B %d, %Y", "%B %d %Y", "%m/%d/%Y"):
        try:
            return datetime.strptime((text or "").strip(), fmt).date().isoformat()
        except ValueError:
            pass
    return None


def _member(grid) -> Optional[str]:
    if grid is None:
        return None
    return _clean(grid.get_text(" "))


def parse_animal(html: str, reg_seed: str, url: str = "", assoc: str = ASSOC,
                 breed: str = "CH", base: str = BASE) -> tuple[dict, list[dict]]:
    soup = BeautifulSoup(html, "html.parser")
    reg = _span(soup, "regnum")
    if not reg:
        raise AnimalNotFound(f"{assoc}:{reg_seed} — no identity block on the page")

    sex_text = (_span(soup, "sex") or "").upper()
    sex = "M" if sex_text.startswith("MALE") else "F" if sex_text.startswith("FEMALE") \
        else "S" if "STEER" in sex_text else None
    frac = _span(soup, "fractionfmt")
    comp = []
    if frac and re.fullmatch(r"\d+/\d+", frac):
        comp = [{"breed": breed, "percent": round(float(Fraction(frac)) * 100, 3)}]
    elif frac and re.fullmatch(r"\d+(\.\d+)?", frac):
        comp = [{"breed": breed, "percent": float(frac)}]

    tattoo = _span(soup, "tattoo")
    if tattoo:
        tattoo = re.sub(r"\s*-\s*(Left|Right) Ear\s*$", "", tattoo)

    def slot(prefix: str) -> Optional[dict]:
        r = soup.find(id=f"MainContent_AnimalTabContainer1_AniIdTab_{prefix}reg")
        n = soup.find(id=f"MainContent_AnimalTabContainer1_AniIdTab_{prefix}name")
        rr = _clean(r.get_text()) if r else None
        if not rr:
            return None
        return {"association": assoc, "regNumber": rr, "name": _clean(n.get_text()) if n else None}

    sire, dam = slot("s"), slot("d")
    neighbors: list[dict] = []
    seen = {reg}

    def add(r: Optional[str], relation: str) -> None:
        if r and r not in seen:
            seen.add(r)
            neighbors.append({"association": assoc, "regNumber": r, "relation": relation})

    for s in ("s", "d"):
        p = slot(s)
        add(p["regNumber"] if p else None, "sire" if s == "s" else "dam")
    for s in ("ss", "sd", "ds", "dd", "sss", "ssd", "sds", "sdd", "dss", "dsd", "dds", "ddd"):
        p = slot(s)
        add(p["regNumber"] if p else None, "pedigree")

    for a in soup.select("#MainContent_AnimalTabContainer1_Tabpanel3_ProgenyGrid a.aniresheader"):
        m = re.search(r"-\s*([A-Z]{0,3}\d+)\s*$", _clean(a.get_text()) or "")
        add(m.group(1) if m else None, "progeny")

    # EPDs: eleven (EPD, accuracy, percentile-rank) triples after the Growth header.
    epds, acc = {}, {}
    flat = _clean(soup.get_text(" ")) or ""
    m = re.search(r"EPD Acc %RK\s+((?:-?\d+(?:\.\d+)?\s+){33})", flat)
    if m:
        nums = [float(x) for x in m.group(1).split()]
        for i, t in enumerate(EPD_TRAITS):
            epds[t], acc[t] = nums[3 * i], nums[3 * i + 1]

    labs = []
    for tr in soup.select("#MainContent_AnimalTabContainer1_Tabpanel2_LabtestAllGrid tr")[1:]:
        cells = [_clean(td.get_text(" ")) for td in tr.find_all("td")]
        if len(cells) >= 5:
            labs.append({"test": cells[0], "case": cells[1], "result": cells[2],
                         "lab": cells[3], "date": cells[4]})

    record = {
        "association": assoc,
        "regNumber": reg,
        "name": _span(soup, "name"),
        "sex": sex,
        "dob": _iso(_span(soup, "birthdate")),
        "tattoo": tattoo,
        "color": _span(soup, "bcolorfmt"),
        "horn_status": HPS.get((_span(soup, "hpsfmt") or "").upper(), _span(soup, "hpsfmt")),
        "owner": _member(soup.find(id="MainContent_ownergrid")),
        "breeder": _member(soup.find(id="MainContent_breedgrid")),
        "breed_composition": comp,
        "defects": [],
        "cross_refs": [],
        "epds": epds,
        "attributes": {
            "book": _span(soup, "book"),
            "status": _span(soup, "status"),
            "icar": _span(soup, "icar"),
            "microchip": _span(soup, "chip"),
            "foreign_number": _span(soup, "forreg"),
            "epd_accuracy": acc,
            "lab_tests": labs,
        },
        "sire": sire,
        "dam": dam,
        "source_url": url or f"{base}/Animal_Search.aspx",
        "scraped_at": datetime.now(timezone.utc).date().isoformat(),
    }
    return record, neighbors


def scrape_animal(reg: str, session: requests.Session, timeout: int = 30,
                  save_html_dir: Optional[str] = None, html_store=None,
                  fetch_progeny: bool = True, base: str = BASE, assoc: str = ASSOC,
                  breed: str = "CH") -> tuple[dict, list[dict]]:
    url, html = fetch_animal(reg, session, timeout, base=base, assoc=assoc)
    if html_store is not None:
        html_store.save(assoc, reg, "animal", html)
    if save_html_dir:
        import os
        os.makedirs(save_html_dir, exist_ok=True)
        with open(os.path.join(save_html_dir, f"{assoc}_{reg}_animal.html"),
                  "w", encoding="utf-8") as f:
            f.write(html)
    record, neighbors = parse_animal(html, reg, url, assoc=assoc, breed=breed, base=base)
    if not fetch_progeny:
        neighbors = [n for n in neighbors if n["relation"] != "progeny"]
    return record, neighbors
