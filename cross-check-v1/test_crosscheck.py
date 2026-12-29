"""Offline tests for the cross-check recipes (no network)."""
import sys
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import crosscheck  # noqa: E402
import shift_rules  # noqa: E402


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


class ShiftTests(unittest.TestCase):
    TODAY = date(2026, 11, 25)

    def facts(self, *groups):
        """(year, dong, floor, count) -> facts"""
        return [(date(y, 3, 1), g, {"층": f}) for y, g, f, n in groups for _ in range(n)]

    def by_year(self, *groups, today=TODAY):
        return shift_rules.windows(self.facts(*groups), today)

    def test_new_leader_is_flagged_only_from_outside_the_old_top_three(self):
        old = [(2025, g, "지상", n) for g, n in (("가", 40), ("나", 30), ("다", 20), ("라", 10))]
        self.assertEqual(shift_rules.rank_flip(self.by_year(*old, (2026, "라", "지상", 35)))[0]["what"], "라")
        self.assertEqual(shift_rules.rank_flip(self.by_year(*old, (2026, "다", "지상", 35))), [])
        self.assertEqual(shift_rules.rank_flip(self.by_year(*old, (2026, "라", "지상", 9))), [])

    def test_make_up_shift_ignores_plain_growth(self):
        old = [(2025, "가", "지상", 90), (2025, "가", "지하", 10)]
        self.assertEqual(shift_rules.mix_shift(self.by_year(*old, (2026, "가", "지상", 900), (2026, "가", "지하", 100))), [])
        found = shift_rules.mix_shift(self.by_year(*old, (2026, "가", "지상", 70), (2026, "가", "지하", 30)))
        self.assertEqual([s["what"] for s in found], ["층 지하"])

    def test_january_looks_at_last_year(self):
        by_year = self.by_year((2025, "가", "지상", 3), (2026, "가", "지상", 1), today=date(2026, 1, 9))
        self.assertEqual(len(by_year[0]), 3)

    def test_overlap_needs_a_gap_and_later_licences(self):
        self.assertEqual(len(shift_rules.overlap((1182, 193, 188), (8000, 568, 0))), 1)
        self.assertEqual(shift_rules.overlap((1610, 79, 45), (5000, 280, 0)), [])
        self.assertEqual(shift_rules.overlap((800, 200, 9), (5000, 280, 0)), [])

    def test_signal_keeps_its_first_day(self):
        signal = {"oa": "X", "rule": "MIX", "what": "층 지하", "text": "t"}
        first = shift_rules.with_first_seen([signal], [], date(2026, 12, 1))
        self.assertEqual(shift_rules.with_first_seen([signal], first, date(2026, 12, 8))[0]["first_seen"], "2026-12-01")

    def test_dong_from_either_address(self):
        self.assertEqual(shift_rules.dong(row("2026-01-01")), "관악구 신림동")
        self.assertEqual(shift_rules.dong({"지번주소": "서울특별시 종로구 종로5가 12"}), "종로구 종로5가")


if __name__ == "__main__":
    unittest.main()
