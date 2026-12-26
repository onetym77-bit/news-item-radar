"""Offline tests for the cross-check recipes (no network)."""
import sys
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import crosscheck  # noqa: E402


def row(licensed, addr="서울특별시 관악구 신사로20길 8-7, B01호 (신림동)", state="영업/정상", x="193000", y="442000",
        mgt="M1"):
    return {"인허가일자": licensed, "도로명주소": addr, "지번주소": "", "영업상태명": state,
            "좌표정보(X)": x, "좌표정보(Y)": y, "관리번호": mgt, "사업장명": "테스트"}


class RecipeTests(unittest.TestCase):
    def test_basement_detection(self):
        self.assertTrue(crosscheck.is_basement(row("2026-01-01")))
        self.assertTrue(crosscheck.is_basement(row("2026-01-01", addr="서울특별시 마포구 어울마당로 1, 지층 102호")))
        self.assertFalse(crosscheck.is_basement(row("2026-01-01", addr="서울특별시 마포구 어울마당로 1, 3층 302호")))
        self.assertFalse(crosscheck.is_basement(row("2026-01-01", addr="서울특별시 중구 세종대로 1, A동 301호")))

    def test_record_high_uses_same_calendar_window(self):
        rows = []
        for year in range(2014, 2026):
            rows += [row(f"{year}-03-01")] * 5 + [row(f"{year}-12-30")] * 50  # late-year rows excluded
        rows += [row("2026-03-01")] * 6
        result = crosscheck.record_openings({"X": ("업종", rows)}, date(2026, 12, 18))["X"]
        self.assertEqual(result["this_year"], 6)
        self.assertEqual(result["past_max"], 5)
        self.assertEqual(result["flag"], "RECORD_HIGH")

    def test_short_history_never_flags(self):
        rows = [row("2025-03-01")] * 2 + [row("2026-03-01")] * 9
        result = crosscheck.record_openings({"X": ("업종", rows)}, date(2026, 12, 18))["X"]
        self.assertIsNone(result["flag"])

    def test_district_jump(self):
        rows = [row("2025-02-01")] * 3 + [row("2026-02-01")] * 12
        jumps = crosscheck.record_openings({"X": ("업종", rows)}, date(2026, 12, 18))["X"]["district_jumps"]
        self.assertEqual(jumps, [{"district": "관악구", "last_year": 3, "this_year": 12}])

    def test_render_warns_about_flood_wording(self):
        flood = {"X": {"label": "민박", "open_basement": 2, "on_flood_trace": 1, "registered_after_flood": 1,
                       "repeat_flooded": 0, "places": [{"name": "a", "address": "b", "licensed": "2026-12-01",
                                                        "flood_years": [2022], "after_flood": True,
                                                        "new_since_last_run": True, "key": "X|1",
                                                        "district": "관악구"}]}}
        text = crosscheck.render(flood, {}, datetime(2026, 12, 18), False)
        self.assertIn("그 호실이 잠겼다", text)
        self.assertIn("지난 실행 뒤 새로 확인", text)


if __name__ == "__main__":
    unittest.main()
