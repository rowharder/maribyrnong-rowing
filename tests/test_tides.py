"""Tide requests are split at New Year, because BOM's page stops at 31 December."""
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import sources


class SplitByYear(unittest.TestCase):
    def test_within_one_year_is_one_request(self):
        self.assertEqual(sources._split_by_year(date(2026, 6, 1), 6), [(date(2026, 6, 1), 6)])

    def test_ending_on_31_december_is_one_request(self):
        self.assertEqual(sources._split_by_year(date(2026, 12, 26), 6), [(date(2026, 12, 26), 6)])

    def test_crossing_new_year_is_two_requests(self):
        self.assertEqual(sources._split_by_year(date(2026, 12, 30), 6),
                         [(date(2026, 12, 30), 2), (date(2027, 1, 1), 4)])


if __name__ == "__main__":
    unittest.main()
