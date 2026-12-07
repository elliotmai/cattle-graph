"""
American Hereford Association adapter (MyHerd guest animal search).

MyHerd (myherd.org/web/USHF) lets a guest search animals with no login, and
robots.txt only turns away one named crawler ("barkrowler"). An animal costs
four plain HTTP requests (checked live 2026-12-07):

    POST /web/USHF/AnimalSearch/List/FilterSearch   (JSON filter body, the
         registration number in animal_multiple_ident_filter)
         -> one row: sex, birth date, 20 EPDs, genetic conditions, sire and dam
            numbers, and the opaque an_animals_key
    GET  /web/USHF/Animal/Enquiry?key=<key>
         -> names, tattoo, EPD accuracies
    GET  /web/USHF/AnimalSearch/AnimalDetailView/_AnimalDetail?key=<key>
         -> horn status, breeder
    GET  /web/USHF/Animal/Progeny/GetGridData?animalKey=<key>&quantity=500
         -> the offspring list (numbers, names, sex)

Registration numbers are bare digits in every JSON field; the page shows a "P"
in front of polled animals, which is dropped.
"""

from __future__ import annotations

import json
import logging
import pathlib
import re
from datetime import datetime, timezone
from typing import Optional

import requests
from bs4 import BeautifulSoup

from digitalbeef import AnimalNotFound, Blocked, _retry_after_seconds

log = logging.getLogger("hereford")

ASSOC = "HERF"
BASE = "https://myherd.org/web/USHF"
SEARCH_PAGE = f"{BASE}/AnimalSearch/List"
SEARCH_URL = f"{BASE}/AnimalSearch/List/FilterSearch"
TEMPLATE = pathlib.Path(__file__).with_name("hereford_search.json")

# Column ids -> EPD names (the grid's own headers).
EBV = {"ebv_7": "CE", "ebv_1": "BW", "ebv_2": "WW", "ebv_3": "YW", "ebv_22": "DMI",
       "ebv_6": "SC", "ebv_21": "SCF", "ebv_4": "MM", "ebv_5": "MG", "ebv_12": "MCE",
       "ebv_20": "MCW", "ebv_18": "UDDR", "ebv_19": "TEAT", "ebv_17": "CW",
       "ebv_10": "FAT", "ebv_8": "REA", "ebv_9": "MARB", "ebv_13": "BMI",
       "ebv_15": "BII", "ebv_16": "CHB"}
DEFECTS = {"animal_defects_filter_1": "DL", "animal_defects_filter_3": "HY",
           "animal_defects_filter_2": "IE", "animal_defects_filter_22": "MD",
           "animal_defects_filter_21": "MSUD", "animal_defects_filter_23": "DB"}
SEX = {"Bull": "M", "Cow": "F", "Steer": "S", "B": "M", "C": "F", "S": "S"}


def representative_url(reg: str) -> str:
    return SEARCH_PAGE


def _check(resp: requests.Response) -> requests.Response:
    if resp.status_code in (403, 429):
        raise Blocked(resp.status_code,
                      _retry_after_seconds(resp.headers.get("Retry-After")), resp.url)
    resp.raise_for_status()
    return resp


def _clean(s: Optional[str]) -> Optional[str]:
    if s is None:
        return None
    s = re.sub(r"[\s\xa0]+", " ", s).strip()
    return s or None


def _bare(reg) -> Optional[str]:
    reg = str(reg or "").strip().upper()
    return re.sub(r"^P(?=\d)", "", reg) or None


def search_body(reg: str) -> dict:
    body = json.loads(TEMPLATE.read_text())
    for cat in body["CategoryFilters"]:
        for f in cat["FilterList"]:
            if f["FilterName"] == "animal_multiple_ident_filter":
                f["FilterValue"] = reg
    return body


def find_row(rows: list[dict], reg: str) -> Optional[dict]:
    for r in rows:
        if _bare(r.get("an_anim_ident")) == reg:
            return r
    return None


def fetch_animal(reg: str, session: requests.Session, timeout: int = 30) -> dict:
    """Everything the four requests return, as raw pieces."""
    reg = _bare(reg) or ""
    if not getattr(session, "_herf_ready", False):
        _check(session.get(SEARCH_PAGE, timeout=timeout))
        session._herf_ready = True
    resp = _check(session.post(SEARCH_URL, json=search_body(reg), timeout=timeout,
                               headers={"X-Requested-With": "XMLHttpRequest"}))
    row = find_row(resp.json().get("rows", []), reg)
    if not row:
        raise AnimalNotFound(f"{ASSOC}:{reg} — no result row for that number")
    key = row["an_animals_key"]
    enquiry = _check(session.get(f"{BASE}/Animal/Enquiry", params={"key": key},
                                 timeout=timeout)).text
    detail = _check(session.get(f"{BASE}/AnimalSearch/AnimalDetailView/_AnimalDetail",
                                params={"key": key, "rowId": 0}, timeout=timeout)).text
    prog = _check(session.get(f"{BASE}/Animal/Progeny/GetGridData",
                              params={"animalKey": key, "quantity": 500},
                              timeout=timeout)).json().get("rows", [])
    return {"row": row, "enquiry": enquiry, "detail": detail, "progeny": prog,
            "url": f"{BASE}/Animal/Enquiry?key={key}"}


def _num(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _labels(html: str) -> dict:
    """grid-header / grid-value pairs of the detail partial."""
    soup = BeautifulSoup(html, "html.parser")
    out = {}
    for h in soup.select("td.grid-header"):
        v = h.find_next_sibling("td", class_="grid-value")
        if v is not None and _clean(h.get_text()):
            out[_clean(h.get_text())] = _clean(v.get_text(" "))
    return out


def _page_fields(html: str) -> dict:
    """Label/value pairs of the Enquiry page's identity block and the EPD table."""
    soup = BeautifulSoup(html, "html.parser")
    lines = [_clean(x) for x in soup.get_text("\n").split("\n")]
    lines = [x for x in lines if x]
    fields, accs = {}, {}
    for lab in ("Animal", "Tattoo", "Sire", "Dam"):
        if lab in lines:
            i = lines.index(lab)
            if i + 1 < len(lines):
                fields[lab] = lines[i + 1]
    # first EPD table: header names, then an EPD row and an ACC row
    if "ACC" in lines and "#" in lines:
        h0 = lines.index("#")
        names = []
        for x in lines[h0 + 1:]:
            if x == "EPD":
                break
            names.append(x)
        a0 = lines.index("ACC")
        vals = lines[a0 + 1:a0 + 1 + len(names)]
        for n, v in zip(names, vals):
            acc = _num(v)
            if acc is not None:
                accs[re.sub(r"\s*\(.*\)$", "", n)] = acc
    return {"fields": fields, "acc": accs}


def _name_reg(text: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """'NJW 135U 10Y HOMETOWN 27A (135U27A) P43385145' -> (name, number)."""
    if not text:
        return None, None
    m = re.match(r"^(.*?)\s+\(([^)]*)\)\s+([A-Z]?\d+)\s*$", text) \
        or re.match(r"^(.*?)\s+([A-Z]?\d+)\s*$", text)
    if not m:
        return None, None
    return _clean(m.group(1)), _bare(m.group(m.lastindex))


def parse_animal(pieces: dict, reg_seed: str) -> tuple[dict, list[dict]]:
    row = pieces["row"]
    reg = _bare(row.get("an_anim_ident")) or reg_seed
    page = _page_fields(pieces["enquiry"])
    det = _labels(pieces["detail"])
    f = page["fields"]

    sire_n, sire_r = _name_reg(f.get("Sire"))
    dam_n, dam_r = _name_reg(f.get("Dam"))
    sire_r = _bare(row.get("an_sire_ident")) or sire_r
    dam_r = _bare(row.get("an_dam_ident")) or dam_r
    own_name = _clean(re.sub(r"\s*\([^)]*\)\s*\S*$", "", f.get("Animal", ""))) \
        or _clean(row.get("an_anim_name"))

    dob = (row.get("an_date_of_birth") or "")[:10] or None
    epds = {EBV[k]: _num(row[k]) for k in EBV if _num(row.get(k)) is not None}
    defects = []
    for k, code in DEFECTS.items():
        v = (row.get(k) or "").strip().lower()
        if v in ("carrier", "affected", "suspect"):
            defects.append({"code": code, "status": v[0].upper() if v != "suspect" else "S"})

    neighbors: list[dict] = []
    seen = {reg}

    def add(r, relation):
        r = _bare(r)
        if r and r not in seen:
            seen.add(r)
            neighbors.append({"association": ASSOC, "regNumber": r, "relation": relation})

    add(sire_r, "sire")
    add(dam_r, "dam")
    for p in pieces["progeny"]:
        add(p.get("an_anim_ident"), "progeny")

    record = {
        "association": ASSOC,
        "regNumber": reg,
        "name": own_name,
        "sex": SEX.get(row.get("an_sex")),
        "dob": dob,
        "tattoo": f.get("Tattoo") if f.get("Tattoo") not in (None, "Sire", "Dam") else None,
        "color": None,
        "horn_status": det.get("Horn Status"),
        "owner": None,
        "breeder": det.get("Breeder"),
        "breed_composition": [{"breed": "HH", "percent": 100.0}],
        "defects": defects,
        "cross_refs": [],
        "epds": epds,
        "attributes": {
            "registration_status": row.get("an_rego_status"),
            "epd_accuracy": page["acc"],
            "by_ai": det.get("By AI"),
            "by_et": det.get("By ET"),
        },
        "sire": {"association": ASSOC, "regNumber": sire_r, "name": sire_n} if sire_r else None,
        "dam": {"association": ASSOC, "regNumber": dam_r, "name": dam_n} if dam_r else None,
        "source_url": pieces["url"],
        "scraped_at": datetime.now(timezone.utc).date().isoformat(),
    }
    return record, neighbors


def scrape_animal(reg: str, session: requests.Session, timeout: int = 30,
                  save_html_dir: Optional[str] = None, html_store=None,
                  fetch_progeny: bool = True) -> tuple[dict, list[dict]]:
    pieces = fetch_animal(reg, session, timeout)
    if html_store is not None:
        html_store.save(ASSOC, reg, "animal", pieces["enquiry"])
    if save_html_dir:
        import os
        os.makedirs(save_html_dir, exist_ok=True)
        with open(os.path.join(save_html_dir, f"{ASSOC}_{reg}_animal.html"),
                  "w", encoding="utf-8") as fh:
            fh.write(pieces["enquiry"])
    record, neighbors = parse_animal(pieces, reg)
    if not fetch_progeny:
        neighbors = [n for n in neighbors if n["relation"] != "progeny"]
    return record, neighbors
