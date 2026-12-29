"""Offline tests for the notice change watch (no network)."""
import sys
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import watch  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
ROWS = """
<tbody>
<tr>
  <td class="x">12093</td>
  <td class="s"><a href="javascript:fnTbbsView('472432');" >도봉역사거리~노원교간 도로확장 열람공고</a> <span>파일</span></td>
  <td class="x">토목부</td>
  <td class="">2026-12-18</td>
  <td class="x"></td>
</tr>
<tr>
  <td class="x">12092</td>
  <td class="s"><a href="javascript:fnTbbsView('472386');" >감사결과 처분요구사항 통보 공시송달(제2026-3406호)</a></td>
  <td class="x">감사담당관</td>
  <td class="">2026-12-17</td>
  <td class="x"></td>
</tr>
<tr>
  <td class="x">12090</td>
  <td class="s"><a href="javascript:fnTbbsView('472300');" >필름식 자동차등록번호판 발급 수수료 조정 공고</a></td>
  <td class="x">택시정책과</td>
  <td class="">2026-12-16</td>
  <td class="x"></td>
</tr>
</tbody>
"""


def urban(code="11350ANN202612160001", title="상계한신1차아파트 재건축사업 정비구역 지정 및 정비계획 결정(안) 재공람 공고",
          content="1. 서울특별시 노원구 공고 제2026-932호(2026.05.28.)로 공람 공고한 정비계획(안)에 대하여 심의 결과(수정가결)를 반영하여 재공람 공고 합니다.",
          posted="2026-12-17T00:00:00.000"):
    return {"announceCode": code, "title": title, "content": content, "announceNo": "2026-2095",
            "announceDate": posted, "dept": {"insttName": "노원구"},
            "readingDateBgn": "2026-12-17T00:00:00.000", "readingDateEnd": "2027-01-18T00:00:00.000",
            "updateDatetime": "2026-12-16T17:53:53.000"}


class ParseTests(unittest.TestCase):
    def test_seoul_rows_parse_and_tag_noise(self):
        rows = watch.parse_seoul_rows(ROWS)
        self.assertEqual([r["id"] for r in rows], ["472432", "472386", "472300"])
        self.assertFalse(rows[0]["noise"])
        self.assertFalse(rows[1]["noise"])
        self.assertTrue(rows[1]["sanction"])
        self.assertIn("요금·사용료", rows[2]["topics"])
        self.assertTrue(watch.is_noise("2027년 공공근로 참여자 모집 공고"))

    def test_named_addressee_is_blanked_before_the_state_is_committed(self):
        self.assertEqual(watch.mask_person("이행강제금 부과 홍길동 외 3명 공시송달"), "이행강제금 부과 ○○○ 외 3명 공시송달")
        self.assertEqual(watch.mask_person("종합건설사업자 행정처분(영업정지) 공고"), "종합건설사업자 행정처분(영업정지) 공고")

    def test_urban_renotice_points_to_prior_notice(self):
        record = watch.urban_record(urban())
        self.assertTrue(record["renotice"])
        self.assertEqual(record["prior_refs"], [{"no": "2026-932", "date": "2026.05.28"}])
        self.assertIn("정비구역·재개발·재건축", record["topics"])

    def test_city_plan_word_is_not_tagged_as_moatown(self):
        record = watch.urban_record(urban(title="도시관리계획(서울발산지구 지구단위계획) 결정(변경)(안) 열람공고",
                                          content="도시관리계획 결정"))
        self.assertNotIn("모아타운·소규모정비", record["topics"])

    def test_bad_code_is_rejected(self):
        with self.assertRaises(ValueError):
            watch.urban_record(urban(code="../x"))


class CompareTests(unittest.TestCase):
    def run_twice(self, first, second):
        t1 = datetime(2026, 12, 18, 7, tzinfo=KST)
        t2 = datetime(2026, 12, 19, 7, tzinfo=KST)
        state, _ = watch.merge(watch.load_state(Path("/nonexistent")), first, t1)
        return watch.merge(state, second, t2)

    def test_first_run_is_baseline_and_second_finds_changes(self):
        rows = watch.parse_seoul_rows(ROWS)
        u1 = watch.urban_record(urban())
        u2 = watch.urban_record(urban(content="내용이 고쳐진 공고문"))
        first = {"SEOUL_NOTICE": (rows, watch.window_of(rows)),
                 "URBAN_READING": ([u1], {"safe_begin": "2026-11-10"})}
        kept = [rows[0], rows[2]]  # middle row vanished inside the observed window
        second = {"SEOUL_NOTICE": (kept, watch.window_of(kept)),
                  "URBAN_READING": ([u2], {"safe_begin": "2026-11-10"})}
        state, events = self.run_twice(first, second)
        kinds = sorted((e["kind"], e["key"]) for e in events)
        self.assertEqual(kinds, [("DISAPPEARED", "SEOUL_NOTICE|472386"),
                                 ("TEXT_CHANGED", "URBAN_READING|11350ANN202612160001")])
        self.assertTrue(state["records"]["SEOUL_NOTICE|472386"]["gone"])
        self.assertEqual(state["last_run"]["model_calls"], 0)
        self.assertEqual(state["last_run"]["article_gate"], "NOT_EVALUATED")

    def test_row_leaving_window_edge_is_not_disappeared(self):
        rows = watch.parse_seoul_rows(ROWS)
        first = {"SEOUL_NOTICE": (rows, watch.window_of(rows)), "URBAN_READING": ([], {"safe_begin": "2026-11-10"})}
        newer = rows[:2]  # oldest row fell off the end of the window
        second = {"SEOUL_NOTICE": (newer, watch.window_of(newer)), "URBAN_READING": ([], {"safe_begin": "2026-11-10"})}
        _state, events = self.run_twice(first, second)
        self.assertEqual(events, [])

    def test_failed_source_keeps_previous_records(self):
        rows = watch.parse_seoul_rows(ROWS)
        u1 = watch.urban_record(urban())
        first = {"SEOUL_NOTICE": (rows, watch.window_of(rows)),
                 "URBAN_READING": ([u1], {"safe_begin": "2026-11-10"})}
        second = {"SEOUL_NOTICE": (rows, watch.window_of(rows))}  # urban portal failed
        state, events = self.run_twice(first, second)
        self.assertEqual(events, [])
        self.assertIn("URBAN_READING|11350ANN202612160001", state["records"])

    def test_digest_lists_renotice_and_hides_routine(self):
        rows = watch.parse_seoul_rows(ROWS)
        u1 = watch.urban_record(urban())
        first = {"SEOUL_NOTICE": (rows, watch.window_of(rows)),
                 "URBAN_READING": ([u1], {"safe_begin": "2026-11-10"})}
        t1 = datetime(2026, 12, 18, 7, tzinfo=KST)
        state, _ = watch.merge(watch.load_state(Path("/nonexistent")), first, t1)
        text = watch.render_digest(state, t1)
        self.assertIn("제2026-932호", text)
        self.assertIn("수수료 조정", text)
        self.assertNotIn("공시송달", text)
        self.assertIn("기준선", text)


if __name__ == "__main__":
    unittest.main()
