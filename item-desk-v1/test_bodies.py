import io
import sys
import unittest
import zipfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bodies
import collect_views as views
import disputes
import lookup
import sanctions

TODAY = date(2026, 12, 29)


class Robots(unittest.TestCase):
    def test_unreadable_robots_means_do_not_read(self):
        self.assertFalse(bodies.permitted(None, "https://a.kr/x"))
        self.assertTrue(bodies.permitted("", "https://a.kr/x"))

    def test_block_for_everyone_or_for_ai_readers_is_respected(self):
        self.assertFalse(bodies.permitted("User-agent: *\nDisallow: /news", "https://a.kr/news/1"))
        self.assertFalse(bodies.permitted("User-agent: ClaudeBot\nDisallow: /\n\nUser-agent: *\nAllow: /", "https://a.kr/news/1"))
        self.assertTrue(bodies.permitted("User-agent: *\nDisallow: /admin", "https://a.kr/news/1"))


    def test_blank_lines_and_order_do_not_change_the_answer(self):
        city = "User-agent: *\nDisallow: /\n\nAllow: /$\nAllow: /news\nDisallow: /news/private*x\n"
        self.assertTrue(bodies.permitted(city, "https://a.kr/news/news_notice.do?bbsNo=277"))
        self.assertTrue(bodies.permitted(city, "https://a.kr/"))
        self.assertFalse(bodies.permitted(city, "https://a.kr/etc"))
        self.assertFalse(bodies.permitted(city, "https://a.kr/news/private/1x"))
        self.assertTrue(bodies.permitted("User-agent: *\nDisallow:\n", "https://a.kr/etc"))


class Names(unittest.TestCase):
    def test_names_are_masked_and_places_are_kept(self):
        text = bodies.mask_names("상호 | 가나건설㈜ (홍길동) | 대표자 : 김철수 | 이 영 희 | 강남구 언주로 | 영업정지 | 위반내용 | 박민수 외 3명 | 최민지 | ")
        for name in ("홍길동", "김철수", "이 영 희", "박민수", "최민지"):
            self.assertNotIn(name, text)
        for kept in ("가나건설㈜", "위반내용", "영업정지", "강남구 언주로"):
            self.assertIn(kept, text)

    def test_contacts_are_masked(self):
        text = bodies.mask_names("전화 02-2133-4621 메일 someone12@example.kr")
        self.assertNotIn("2133", text)
        self.assertNotIn("example", text)


class Documents(unittest.TestCase):
    def test_article_body_is_told_from_the_menu(self):
        body = "주민들은 여전히 기다린다. " * 20
        page = f'<div>메뉴</div><article id="article-view-content-div" class="x"><div><p>{body}</p></div></article><div>많이 본 기사</div>'
        text = bodies.article_text(page)
        self.assertIn("여전히 기다린다", text)
        self.assertNotIn("메뉴", text)
        self.assertNotIn("많이 본", text)
        self.assertEqual(bodies.article_text("<div>목록</div>"), "")

    def test_hwpx_cells_stay_apart(self):
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as archive:
            archive.writestr("Contents/section0.xml", "<hp:tr><hp:tc><hp:t>위반내용</hp:t></hp:tc><hp:tc><hp:t>무단 증축</hp:t></hp:tc></hp:tr>")
        self.assertIn("위반내용 | 무단 증축", bodies.hwpx_text(raw.getvalue()))


class Press(unittest.TestCase):
    def test_copyright_line_and_politicians_do_not_count(self):
        story = "주민들은 사용금지 명령이 내려진 시장에서 상인들이 여전히 영업하고 있다고 말했다. 철거 약속은 3년째 지켜지지 않고 방치됐다. "
        self.assertTrue(bodies.press_passages(story * 2))
        self.assertNotIn("무단", bodies.press_passages(story * 2 + "저작권자 © 신문 무단전재 및 재배포 금지")[0][1])
        self.assertEqual(bodies.press_passages(story * 2 + "당협위원장은 공천 과정에서 혐의없음 처분을 받았다."), [])


class Audits(unittest.TestCase):
    def test_finding_with_people_beats_procedure(self):
        text = ("위원회는 규정 제3조에 따라 구성한다. " * 8
                + "점검 결과 병원 배연창 34개소 중 21개소가 작동하지 않고 화재 때 폐쇄되지 않는 상태로 확인되었다. 환자가 머무는 병동에서도 방화문이 고장나 있었다. "
                + "입찰은 예규 제5조에 따른다. " * 8)
        found = bodies.audit_passages(text)
        self.assertEqual(len(found), 1)
        self.assertIn("21개소", found[0])

    def test_unread_reports_come_first_and_read_ones_stop_after_a_few_days(self):
        recs = [{"source_record_id": str(i)} for i in range(4)]
        known = {"0": {"attempts": 1, "status": "READ", "findings": []},
                 "1": {"attempts": 1, "body_read": "2026-12-28"}, "2": {"attempts": 1, "body_read": "2026-12-20"},
                 "3": {"attempts": 3, "body_tries": 3}}
        self.assertEqual([r["source_record_id"] for r in views.audit_turns(recs, known, TODAY)], ["0", "1"])


class Sanctions(unittest.TestCase):
    def row(self, title, posted="2026-12-28"):
        return {"key": title, "source": "SEOUL_NOTICE", "title": title, "posted": posted, "url": "https://www.seoul.go.kr/x", "dept": "과"}

    def test_bulk_fines_and_old_notices_are_left_out(self):
        rows = [self.row("건설사업자 행정처분(영업정지) 공고"), self.row("전용차로 위반 과태료 공시송달 공고"),
                self.row("행정대집행 계고 공시송달", "2026-12-01"), self.row("공원 변경 결정")]
        got = sanctions.sanction_rows({"records": {r["key"]: r for r in rows}}, TODAY)
        self.assertEqual([r["title"] for r in got], ["건설사업자 행정처분(영업정지) 공고"])

    def test_recipient_lists_and_forms_are_never_opened(self):
        link = '<a href="https://seoulboard.seoul.go.kr/comm/getFile?fileNo={}&amp;b=1" title="x">{}</a>'
        page = link.format(1, "공시송달 대상자 명단.pdf") + link.format(2, "의견제출서 서식.hwpx") + link.format(3, "공고문.hwpx")
        self.assertEqual(sanctions.attachments(page), [("https://seoulboard.seoul.go.kr/comm/getFile?fileNo=3&b=1", "공고문.hwpx")])

    def test_essence_is_masked(self):
        text = sanctions.essence("근거 법령 | 업체명 | 위반내용 | ㈜가나 (홍길동) | 등록기준 미달 |", bodies.mask_names)
        self.assertIn("등록기준 미달", text)
        self.assertNotIn("홍길동", text)


class Disputes(unittest.TestCase):
    def test_needs_a_place_in_seoul_and_a_dispute(self):
        self.assertTrue(disputes.place_and_dispute("서울 영등포구 신길동 영진시장 상인 퇴거"))
        self.assertIsNone(disputes.place_and_dispute("서울 자취방 월세 브이로그"))
        self.assertIsNone(disputes.place_and_dispute("서울 전통시장과 정비구역 철거 절차"))
        self.assertTrue(disputes.place_and_dispute("서울 남대문시장 상인 퇴거"))
        self.assertIsNone(disputes.place_and_dispute("서울에서 세입자로 살아남기"))
        self.assertIsNone(disputes.place_and_dispute("부산 해운대 상가 철거"))

    def test_rulings_need_a_court_or_public_property_word(self):
        rows = [{"title": "마포구 상가 철거 이행강제금 소송 구청 패소", "description": "", "pubDate": "Mon, 28 Dec 2026 10:00:00 +0900", "originallink": "https://a.kr/1"},
                {"title": "마포구 재개발 이주 시작", "description": "", "pubDate": "Mon, 28 Dec 2026 10:00:00 +0900", "originallink": "https://a.kr/2"},
                {"title": "마포구 이행강제금 소송 판결", "description": "", "pubDate": "Mon, 2 Nov 2026 10:00:00 +0900", "originallink": "https://a.kr/3"}]
        self.assertEqual([i["url"] for i in disputes.ruling_items(rows, TODAY, views.clean, views.digest)], ["https://a.kr/1"])

    def test_ledger_vlogs_are_left_out(self):
        base = {"published_at": "2026-12-27T00:00:00Z", "seoul_place_terms": ["마포구"], "url": "u", "views": 1}
        rows = [{**base, "id": "a", "title": "마포구 자취 브이로그"}, {**base, "id": "b", "title": "마포구 시장 상인 퇴거"}]
        self.assertEqual([i["id"] for i in views.youtube_items(rows, TODAY)], ["YOUTUBE|b"])


class Lookup(unittest.TestCase):
    def test_all_words_must_match_and_spacing_is_ignored(self):
        rows = [{"사업장명": "봉천현대시장", "도로명주소": "서울특별시 관악구 양녕로 49", "영업상태명": "영업/정상", "인허가일자": "1972-01-29"},
                {"사업장명": "현대시장", "도로명주소": "서울특별시 금천구 1", "영업상태명": "폐업"}]
        got = lookup.licence_lines("시장", rows, ["관악구", "현대 시장"])
        self.assertEqual(len(got), 1)
        self.assertIn("영업/정상", got[0])

    def test_owner_name_is_not_printed(self):
        row = {"업체명": "가게", "업체 주소": "서울 중구 1", "대표자": "홍**", "업종명": "음식점", "처분유형": "영업정지", "처분확정일": "20260101", "위반내용": "x"}
        self.assertNotIn("홍", lookup.sanction_lines([row], ["중구"])[0])


if __name__ == "__main__":
    unittest.main()
