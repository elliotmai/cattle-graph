"""Offline checks for the herdbook.org (Simmental) adapter against saved pages.

    python test_simmental.py
"""
import os
import sys

import simmental as s
from digitalbeef import AnimalNotFound

HERE = os.path.dirname(os.path.abspath(__file__))


def read(name):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
        return f.read()


def check(cond, msg):
    print(("  ok    " if cond else "  FAIL  ") + msg)
    if not cond:
        check.failed = True


check.failed = False

rec, nbrs = s.parse_animal(read("SIMM_3253795_animal.html"),
                           read("SIMM_3253795_genetic.html"), "3253795")
check(rec["association"] == "SIMM" and rec["regNumber"] == "3253795", "identity")
check(rec["name"] == "HOOK`S ENCORE 65E", "name")
check(rec["sex"] == "M", "sex from 'Single Birth Bull'")
check(rec["dob"] == "2017-02-15", "birth date")
check(rec["tattoo"] == "65E", "tattoo")
check(rec["color"] == "Black" and rec["horn_status"] == "Polled", "color and horn")
check(rec["breed_composition"] == [{"breed": "SM", "percent": 100.0}], "PB SM is 100% SM")
check(rec["sire"]["regNumber"] == "2854180", "sire is the first pedtwo")
check(rec["dam"]["regNumber"] == "3013463", "dam is the second pedtwo")
check(rec["sire"].get("cross_refs") == [{"association": "RED", "regNumber": "4271289"}],
      "sire's USAAR number becomes a RED cross-ref")
check(rec["epds"].get("WW") == 74.5 and rec["epds"].get("$TI") == 174.5, "EPDs")
check(rec["attributes"]["eid"] == "840003144985015", "EID")
check(rec["attributes"]["registration_status"] == "Registered", "registration status")
check(rec["attributes"]["traits"] == {"CC": "DF", "CCA": "AF", "DL": "TF", "HPS": "DF"},
      "traits read from the root of each TraitTrac block, not the parents")
check(rec["defects"] == [], "no defects listed")
regs = {n["regNumber"] for n in nbrs if n["association"] == "SIMM"}
check(regs == {"2081939", "2854180", "2802160", "2656649", "3013463", "2612559"},
      "every ancestor is a neighbor, the animal itself is not")

check(s.parse_breeds("3/4 SM 1/4 AN") == [{"breed": "SM", "percent": 75.0},
                                          {"breed": "AN", "percent": 25.0}], "fraction breeds")
check(s.parse_sex("Fresh Embryo Bull") == "M" and s.parse_sex("Twin Cow") == "F"
      and s.parse_sex("Steer") == "S", "sex words")

try:
    s.parse_animal(read("SIMM_search_form.html"), None, "999")
    check(False, "empty search form raises AnimalNotFound")
except AnimalNotFound:
    check(True, "empty search form raises AnimalNotFound")

if check.failed:
    sys.exit(1)
print("\nall Simmental checks passed")
