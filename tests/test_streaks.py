import unittest
from datetime import date, timedelta
from xml.etree import ElementTree

from render_datastory import compute_streaks, streak_svg, update_streaks


def grid(levels, start=date(2024, 12, 30)):
    return {(start + timedelta(days=i)).isoformat(): int(level)
            for i, level in enumerate(levels)}


class StreakTests(unittest.TestCase):
    def test_today_can_still_receive_contributions(self):
        streak = compute_streaks(grid("120"))
        self.assertEqual(streak["current"], 2)
        self.assertEqual(streak["current_end"], "2024-12-31")
        self.assertEqual(compute_streaks(grid("123"))["current"], 3)

    def test_missed_day_resets_only_current(self):
        streak = compute_streaks(grid("4200"))
        self.assertEqual((streak["current"], streak["longest"]), (0, 2))
        self.assertIsNone(streak["current_start"])

    def test_new_record_and_year_boundary(self):
        streak = compute_streaks(grid("101241"))
        self.assertEqual(streak["longest"], 4)
        self.assertEqual(streak["longest_start"], "2025-01-01")
        self.assertEqual(streak["longest_end"], "2025-01-04")
        self.assertIn("30 Dec 2024 – 1 Jan 2025", streak_svg(compute_streaks(grid("111"))))

    def test_missing_date_breaks_a_run(self):
        days = grid("411")
        del days["2024-12-31"]
        self.assertEqual(compute_streaks(days)["longest"], 1)

    def test_earlier_dates_survive_rolling_window(self):
        old = {"contrib_days": grid("1221")}
        for offset in (2, 4):
            first = date(2024, 12, 30) + timedelta(days=offset)
            snapshot = {"contrib_days": grid("1100" if offset == 2 else "0011", first),
                        "provenance": {"contrib_grid": "live"}}
            update_streaks(snapshot, old, first + timedelta(days=3))
            self.assertEqual(snapshot["streaks"]["longest"], 4)
            old = snapshot
        self.assertEqual(snapshot["streaks"]["current"], 2)

    def test_cached_snapshot_keeps_last_known_dates(self):
        old = {"contrib_days": grid("12"), "streaks": compute_streaks(grid("12"))}
        stale = {"contrib_days": old["contrib_days"], "provenance": {"contrib_grid": "cached"}}
        update_streaks(stale, old, date(2025, 1, 3))
        self.assertEqual(stale["streaks"], old["streaks"])

    def test_empty_and_single_day_labels(self):
        for levels, label in [("", "0 days"), ("000", "0 days"), ("3", "1 day")]:
            svg = streak_svg(compute_streaks(grid(levels)))
            ElementTree.fromstring(svg)
            self.assertIn(f">{label}</text>", svg)
