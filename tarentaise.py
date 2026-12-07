"""
Tarentaise (TAUSA) adapter: ncbe.cgenregistry.ca/tausa.

Same Brooks MMI / CGEN ASP.NET WebForms registry software as AICA's Charolais
database, so this reuses charolais.py with a different base URL. Public animal
search, no login, no robots.txt (checked live 2026-12-07); two requests per
animal: the search POST, then the Anilk page the result card links to.

Registration numbers are plain digits (230820), some pedigree ancestors carry a
letter prefix (COM230578). Fraction is a percentage here ("70.32").
"""

from __future__ import annotations

from typing import Optional

import requests

import charolais

ASSOC = "TAUS"
BASE = "https://ncbe.cgenregistry.ca/tausa"
SEARCH_URL = f"{BASE}/Animal_Search.aspx"
BREED = "TA"


def representative_url(reg: str) -> str:
    return SEARCH_URL


def parse_animal(html: str, reg_seed: str, url: str = ""):
    return charolais.parse_animal(html, reg_seed, url, assoc=ASSOC, breed=BREED, base=BASE)


def scrape_animal(reg: str, session: requests.Session, timeout: int = 30,
                  save_html_dir: Optional[str] = None, html_store=None,
                  fetch_progeny: bool = True):
    return charolais.scrape_animal(
        reg, session, timeout=timeout, save_html_dir=save_html_dir,
        html_store=html_store, fetch_progeny=fetch_progeny,
        base=BASE, assoc=ASSOC, breed=BREED)
