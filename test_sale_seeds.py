import importlib.util
import os
import sqlite3
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location(
    "sale_seeds", os.path.join(os.path.dirname(__file__), "deploy", "sale_seeds.py"))
sale_seeds = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sale_seeds)


def frontier(path: str) -> None:
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE queue (association TEXT NOT NULL, reg_number TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending', depth INTEGER NOT NULL DEFAULT 0,
        priority INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
        discovered_from TEXT, updated_at TEXT, PRIMARY KEY (association, reg_number))""")
    con.commit()
    con.close()


class SaleSeeds(unittest.TestCase):
    def test_queues_into_the_right_lane_once(self):
        with tempfile.TemporaryDirectory() as d:
            frontier(os.path.join(d, "frontier_SIMM.db"))
            frontier(os.path.join(d, "frontier_ANGUSHB.db"))
            reqs = [
                {"lane": "SIMM", "seed": "SIMM:4773122"},
                {"lane": "ANGUSHB", "seed": "SIMM:USAAN19770249"},
                {"lane": "HERF", "seed": "HERF:44817063"},  # no frontier on this box
            ]
            self.assertEqual(sale_seeds.queue(reqs, d), {"SIMM": 1, "ANGUSHB": 1})
            self.assertEqual(sale_seeds.queue(reqs, d), {"SIMM": 0, "ANGUSHB": 0})
            con = sqlite3.connect(os.path.join(d, "frontier_SIMM.db"))
            row = con.execute("select association, reg_number, priority from queue").fetchone()
            self.assertEqual(row, ("SIMM", "4773122", 5))

    def test_ignores_malformed_items(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(sale_seeds.queue([{"lane": "../x", "seed": "A:1"}, {"seed": ""}], d), {})


if __name__ == "__main__":
    unittest.main()
