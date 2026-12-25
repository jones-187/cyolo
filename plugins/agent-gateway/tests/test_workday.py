import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gateway.workday import classify  # noqa: E402

SCRIPT = ROOT / "bin" / "cyolo-workday-check"


class WorkdayClassifyTest(unittest.TestCase):
    def test_weekday_holiday_is_not_workday(self):
        # 2026 年国庆节，周四。
        workday, reason = classify(date(2026, 10, 1))
        self.assertFalse(workday)
        self.assertIn("国庆节", reason)

    def test_spring_festival_weekday_is_not_workday(self):
        # 2027 年春节，周五。
        workday, reason = classify(date(2027, 2, 5))
        self.assertFalse(workday)
        self.assertIn("春节", reason)

    def test_makeup_saturday_is_workday(self):
        # 2026-10-10 周六调休补班。
        workday, _ = classify(date(2026, 10, 10))
        self.assertTrue(workday)

    def test_normal_weekend_is_not_workday(self):
        # 2026-10-11 周日。
        workday, reason = classify(date(2026, 10, 11))
        self.assertFalse(workday)
        self.assertIn("周末", reason)

    def test_normal_weekday_is_workday(self):
        # 2026-12-25 周五。
        workday, _ = classify(date(2026, 12, 25))
        self.assertTrue(workday)

    def test_unknown_year_falls_back_to_weekend_rule_with_warning(self):
        # 2030-01-02 是周三；节假日表里没有 2030 年。
        workday, reason = classify(date(2030, 1, 2))
        self.assertTrue(workday)
        self.assertIn("2030", reason)
        workday, _ = classify(date(2030, 1, 5))
        self.assertFalse(workday)

    def test_holiday_data_invariants(self):
        from gateway.workday import HOLIDAY_DIR, load_year

        files = sorted(HOLIDAY_DIR.glob("*.json"))
        self.assertTrue(files)
        for path in files:
            year = int(path.stem)
            data = load_year(year)
            self.assertEqual(data["year"], year)
            for text, name in data["holidays"].items():
                day = date.fromisoformat(text)
                self.assertEqual(day.year, year)
                self.assertLess(day.weekday(), 5)
                self.assertTrue(name)
            for text in data["makeup_workdays"]:
                day = date.fromisoformat(text)
                self.assertEqual(day.year, year)
                self.assertGreaterEqual(day.weekday(), 5)


class WorkdayCliTest(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run(
            [str(SCRIPT), *args],
            text=True,
            capture_output=True,
        )

    def test_cli_prints_run_verdict_for_workday(self):
        result = self._run("--date", "2026-12-25")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("run 2026-12-25"), result.stdout)

    def test_cli_prints_skip_verdict_for_holiday(self):
        result = self._run("--date", "2026-10-01")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("skip 2026-10-01"), result.stdout)
        self.assertIn("国庆节", result.stdout)

    def test_cli_warns_on_stderr_for_unknown_year(self):
        result = self._run("--date", "2030-01-02")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("run 2030-01-02"), result.stdout)
        self.assertIn("2030", result.stderr)

    def test_cli_rejects_bad_date(self):
        result = self._run("--date", "2026-13-01")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
