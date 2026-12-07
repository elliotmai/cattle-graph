"""
Offline parser tests for digitalbeef.py, run against saved fixtures.

Fixtures in fixtures/ are real pages for CHIA MA430053 (ZNT MOVES LIKE JAGGER)
plus a page for a registration that does not exist. No network required:

    python test_parsers.py
"""

from __future__ import annotations

import pathlib
import sys

import digitalbeef as db

FIX = pathlib.Path(__file__).parent / "fixtures"
failures: list[str] = []


def read(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def check(label, got, want):
    if got == want:
        print(f"  ok    {label}")
    else:
        print(f"  FAIL  {label}\n          got  {got!r}\n          want {want!r}")
        failures.append(label)


def main() -> int:
    print("container / identity block")
    rec = db.parse_container(read("CHIA_MA430053_container.html"),
                             "CHIA", "MA430053", "http://example/test")
    check("name", rec["name"], "ZNT MOVES LIKE JAGGER")
    check("intl_id", rec["intl_id"], "RDPUSAM000000430053")
    check("sex", rec["sex"], "M")
    check("regNumber", rec["regNumber"], "MA430053")
    check("dob (from cross-registration block)", rec["dob"], "2011-09-10")
    check("owner", rec["owner"], "(N) NATALIE MAI ( 65020 )")
    check("cross_refs", rec["cross_refs"], [{"association": "MAINE", "regNumber": "430053"}])
    check("registry_status", rec["attributes"].get("registry_status"), "Active")
    # decimals must survive: the old parser turned 19.733% into 733%
    check("breed_composition", rec["breed_composition"], [
        {"breed": "MA", "percent": 73.049},
        {"breed": "AN", "percent": 19.733},
        {"breed": "CA", "percent": 2.881},
        {"breed": "XX", "percent": 4.338},
    ])
    check("composition sums to ~100", round(sum(c["percent"] for c in rec["breed_composition"])), 100)

    print("\nmissing animal")
    try:
        db.parse_container(read("CHIA_ZZ999999_missing.html"),
                           "CHIA", "ZZ999999", "http://example/test")
        print("  FAIL  a nonexistent registration should raise AnimalNotFound")
        failures.append("AnimalNotFound")
    except db.AnimalNotFound:
        print("  ok    nonexistent registration raises AnimalNotFound")

    print("\npedigree")
    sire, dam, ancestors = db.parse_pedigree(read("CHIA_MA430053_pedigree.html"), "CHIA")
    check("sire", sire, {"association": "CHIA", "regNumber": "MA402617", "name": "GVC SUH 01W"})
    check("dam", dam, {"association": "CHIA", "regNumber": "337003", "name": "ZNT JENNA 707T"})
    check("ancestors found", len(ancestors), 27)
    # the sire is NOT the first cell in document order — position is unusable
    check("sire is not the first ancestor cell", ancestors[0]["regNumber"], "MA242107")

    print("\ndefect code grammar")
    check("AMFT CAFT DDS NHFT PHAFT THFT",
          db.parse_defect_codes("AMFT CAFT DDS NHFT PHAFT THFT"),
          [{"code": "AM", "status": "F"}, {"code": "CA", "status": "F"},
           {"code": "DD", "status": "S"}, {"code": "NH", "status": "F"},
           {"code": "PHA", "status": "F"}, {"code": "TH", "status": "F"}])
    check("PHAS -> PHA suspect", db.parse_defect_codes("PHAS"), [{"code": "PHA", "status": "S"}])
    check("DDS is DD+Suspect, not the DS locus",
          db.parse_defect_codes("DDS"), [{"code": "DD", "status": "S"}])

    print("\ngenotype")
    defects, cases = db.parse_genotype(read("CHIA_MA430053_genotype.html"))
    check("defects", defects, [
        {"code": "AM", "status": "S"}, {"code": "DD", "status": "S"},
        {"code": "NH", "status": "S"}, {"code": "PHA", "status": "F"},
        {"code": "TH", "status": "F"},
    ])
    check("untested conditions are omitted, not recorded free",
          [d["code"] for d in defects].count("CA"), 0)
    check("dna cases", cases, [])

    print("\nepds")
    epds = db.parse_epds(read("CHIA_MA430053_epds.html"))
    check("CED", epds.get("CED"), 10.0)
    check("BW", epds.get("BW"), 1.9)
    check("WW", epds.get("WW"), 41.0)
    check("YW", epds.get("YW"), 55.0)
    check("MILK", epds.get("MILK"), 13.0)

    print("\nprogeny")
    prog = db.parse_progeny(read("CHIA_MA430053_progeny.html"), "CHIA")
    regs = {p["regNumber"] for p in prog}
    check("offspring 372766 found", "372766" in regs, True)

    print("\nred angus (RedsPro)")
    import redangus
    rrec, rn = redangus.parse_animal(read("RED_1002732_animal.html"), "1002732")
    check("red name", rrec["name"], "RAKESTRAW'S RED NEMISIS")
    check("red sex", rrec["sex"], "M")
    check("red dob", rrec["dob"], "2004-04-12")
    check("red sire", rrec["sire"]["regNumber"], "655621")
    check("red dam", rrec["dam"]["regNumber"], "814046")
    check("red ancestors", sorted(n["regNumber"] for n in rn),
          ["348319", "407094", "532901", "571848", "655621", "814046"])
    check("red CED epd", rrec["epds"].get("CED"), 10.0)
    try:
        redangus.parse_animal(read("RED_99999999_missing.html"), "99999999")
        check("red missing raises", False, True)
    except db.AnimalNotFound:
        check("red missing raises", True, True)

    print("\ngelbvieh prefixed numbers")
    cell = db.parse_ancestor_cell("AMAN10988296 [ 71-B87 ] G D A R TRAVELER 71 -- AMF CAF")
    check("prefixed ancestor reg", cell["regNumber"], "AMAN10988296")
    check("tag-first name", cell["name"], "G D A R TRAVELER 71")
    check("tag-first tattoo", cell["tattoo"], "71-B87")
    check("angus split", db.split_prefix("AMAN10988296", "GELB"), ("ANGUS", "10988296"))
    check("gelbvieh split", db.split_prefix("AMGV1500000", "GELB"), ("GELB", "1500000"))
    check("bare number kept", db.split_prefix("402303", "MAINE"), ("MAINE", "402303"))
    check("gelbvieh url prefix", "animal_registration=AMGV1500000" in db.animal_url("GELB", "1500000"), True)
    check("other url untouched", "animal_registration=402303" in db.animal_url("MAINE", "402303"), True)

    print("\ncharolais (AICA search)")
    import charolais
    crec, cn = charolais.parse_animal(read("CHAR_EM908904_animal.html"), "EM908904")
    check("char name", crec["name"], "BOY OUTLIER 812 ET PLD")
    check("char sex", crec["sex"], "M")
    check("char dob", crec["dob"], "2018-03-01")
    check("char sire", crec["sire"]["regNumber"], "M846631")
    check("char dam", crec["dam"]["regNumber"], "EF1186561")
    check("char epd count", len(crec["epds"]), 11)
    check("char progeny relation", any(n["relation"] == "progeny" for n in cn), True)
    check("char key", charolais.find_key(read("CHAR_search_results.html"), "EM908904") is not None, True)

    print("\ntarentaise (CGEN, label-based identity block)")
    import tarentaise
    trec, tn = tarentaise.parse_animal(read("TAUS_230820_animal.html"), "230820")
    check("taus assoc", trec["association"], "TAUS")
    check("taus name", trec["name"], "DW'S EYES TO PEARLS")
    check("taus sex", trec["sex"], "F")
    check("taus dob", trec["dob"], "2022-09-23")
    check("taus horn", trec["horn_status"], "Polled")
    check("taus percent", trec["breed_composition"][0]["percent"], 70.32)
    check("taus empty RFID stays empty", trec["attributes"]["microchip"], None)
    check("taus sire", trec["sire"]["regNumber"], "222555")
    check("taus dam", trec["dam"]["regNumber"], "230288")
    check("taus pedigree neighbors", len(tn), 8)
    check("taus url", trec["source_url"].startswith("https://ncbe.cgenregistry.ca/tausa/"), True)
    check("char unchanged by base param", crec["association"], "CHAR")

    print("\nhereford (MyHerd guest search)")
    import hereford, json as _json
    hrec, hn = hereford.parse_animal(_json.loads(read("HERF_43916595_pieces.json")), "43916595")
    check("herf name", hrec["name"], "H FHF RITA 8444 ET")
    check("herf sex", hrec["sex"], "F")
    check("herf dob", hrec["dob"], "2018-02-19")
    check("herf sire", hrec["sire"]["regNumber"], "43385145")
    check("herf dam name", hrec["dam"]["name"], "FHF 3027 RITA 5Y")
    check("herf WW epd", hrec["epds"].get("WW"), 56.0)
    check("herf WW acc", hrec["attributes"]["epd_accuracy"].get("WW"), 0.49)
    check("herf neighbors", sorted({n["relation"] for n in hn}), ["dam", "progeny", "sire"])

    print("\nbelted galloway pedigree (tr-S / tr-D rows, suffixed numbers)")
    bsire, bdam, banc = db.parse_pedigree(read("BELT_50000_pedigree.html"), "BELT")
    check("belt sire", bsire["regNumber"], "40623-B")
    check("belt dam", bdam["regNumber"], "43711-B")
    check("belt ancestors", len(banc), 59)
    check("belt url drops registry letter", "animal_registration=40623&" in db.animal_url("BELT", "40623-B") + "&", True)
    check("belt tab url drops registry letter", "a=15448&" in db.tab_url("BELT", "15448-D", "_pedigree"), True)
    check("belt keeps 1091B", "animal_registration=1091B" in db.animal_url("BELT", "1091B"), True)

    print()
    if failures:
        print(f"{len(failures)} FAILED: {', '.join(failures)}")
        return 1
    print("all parser checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
