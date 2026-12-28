import gzip
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_desk as desk  # noqa: E402
import collect_views as views  # noqa: E402
import look  # noqa: E402
import rank_tips as rank  # noqa: E402

THEMES = [{"id": "lodging", "name": "민박", "terms": ["민박"]}, {"id": "smoking", "name": "흡연", "terms": ["흡연"]}]


def minute(key="m1", body="우리 구 민박 등록이 작년 86건에서 올해 278건으로 급증했습니다.", name="관악구"):
    return {"key": key, "body": body, "source_name": name, "meeting_date": "2026-12-20", "url": "https://c.kr/1"}


def ev(source, relation="SAME_FACT", **kw):
    return {"source": source, "relation": relation, **kw}


class DeskTests(unittest.TestCase):
    def test_long_minute_is_cut_to_budget_and_keeps_the_strong_sentence(self):
        filler = "다음은 일반적인 설명을 드리는 문장입니다. " * 2000
        body = filler + "흡연 민원이 799건에서 1,600건으로 급증했습니다. " + filler
        text, used = desk.excerpt(body, 1000, ["흡연"])
        self.assertIn("1,600건", text)
        self.assertLessEqual(used, 1000)

    def test_short_minute_is_kept_whole_and_budget_is_shared(self):
        self.assertEqual(desk.excerpt("짧은 회의입니다.", 100, [])[0], "짧은 회의입니다.")
        shares = desk.budgets([500, 100_000, 400_000], total=20_000, cap=14_000)
        self.assertLessEqual(sum(shares), 20_000)
        self.assertLessEqual(shares[0], 500)

    def test_budget_readout_scores_below_a_concrete_remark(self):
        readout = "주요 증액 경비는 운영비 2억 8,031만 원, 강화비 1억 6,569만 원, 조성 5억 9,695만 원입니다."
        remark = "흡연 민원이 799건에서 1,600건으로 늘었는데 단속원은 2명뿐입니다."
        self.assertLess(desk.sentence_score(readout, []), desk.sentence_score(remark, []))

    def test_theme_needs_two_sources(self):
        items = [{"id": "DATA|LICENSE|1", "source": "DATA", "title": "외국인관광도시민박업 신규", "text": ""}]
        rows = desk.theme_overlaps(THEMES, [minute(), minute("m2", "흡연 이야기입니다.")], items)
        self.assertEqual([r["theme"] for r in rows], ["민박"])

    def test_failed_source_and_excerpt_ratio_are_stated(self):
        text, coverage = desk.build([minute()], [], {"AUDIT": {"status": "FAILED", "count": 0, "note": "timeout"}},
                                    THEMES, date(2026, 12, 28))
        self.assertIn("서울시 감사 결과: FAILED 0건 · timeout", text)
        self.assertIn("민원 통계: MISSING", text)
        self.assertEqual(coverage["sources"]["MINUTES"]["count"], 1)

    def test_no_minutes_still_builds(self):
        _text, coverage = desk.build([], [], {}, THEMES, date(2026, 12, 28))
        self.assertEqual(coverage["sources"]["MINUTES"]["status"], "NONE")

    def test_notice_noise_and_old_rows_are_dropped(self):
        def event(key, **kw):
            return {"key": key, "kind": "NEW", "title": key, "posted": "2026-12-27",
                    "observed_at": "2026-12-28T07:10:00+09:00", "noise": False, **kw}
        state = {"events": [event("a"), event("b", noise=True), event("c", posted="2026-10-01"),
                            event("d", kind="DISAPPEARED", posted="2026-10-01")]}
        self.assertEqual({i["title"] for i in desk.notice_items(state, date(2026, 12, 28))}, {"a", "d"})


class ViewTests(unittest.TestCase):
    def test_one_failed_source_does_not_hide_others(self):
        def broken(_state):
            raise RuntimeError("HTTP 403")
        items, report = views.run({}, {"A": broken, "B": lambda s: [{"id": 1}]})
        self.assertEqual(len(items), 1)
        self.assertEqual((report["A"]["status"], report["B"]["status"]), ("FAILED", "OK"))

    def test_community_keeps_titles_only_and_drops_ads_repeats_and_contacts(self):
        rows = [{"title": "<b>월세</b> 너무 올랐어요 010-1234-5678", "link": "https://a", "description": "사적인 본문"},
                {"title": "서울 원룸 분양 상담", "link": "https://b"},
                {"title": "월세 너무 올랐어요 010-1234-5678", "link": "https://c"}]
        items, keys = views.community_items([({"q": "월세", "theme": "rent"}, "cafearticle", rows)], [])
        self.assertEqual(len(items), 1)
        self.assertNotIn("010-1234-5678", json.dumps(items))
        self.assertNotIn("사적인 본문", json.dumps(items, ensure_ascii=False))
        self.assertEqual(views.community_items([({"q": "월세"}, "cafearticle", rows)], keys)[0], [])

    def test_community_title_must_carry_the_topic_and_not_another_region(self):
        rows = [{"title": "이혼하려고 하는데 도와주세요", "link": "https://a"}, {"title": "부산 월세 어떤가요", "link": "https://b"},
                {"title": "신림 월세가 또 올랐어요", "link": "https://c"}]
        items, _ = views.community_items([({"q": "월세", "must": ["월세"]}, "kin", rows)], [])
        self.assertEqual([i["url"] for i in items], ["https://c"])

    def test_landuse_keeps_recent_seoul_rows(self):
        def row(seq, when, agency):
            return (f'<tr><td class="mb">{when}</td><td class="left mb" title="{agency} 고시 제1호"> x </td><td class="left">'
                    f"<a href='gvGosiDet.jsp?seq={seq}&pageNo=' title='t' > [변경] 정비구역 변경 고시<!-- --> </a></td>"
                    f'<td class="left mb" title="{agency}">{agency}</td></tr>')
        page = row(1, "2026-12-28", "서울특별시 관악구") + row(2, "2026-12-28", "경기도") + row(3, "2026-10-01", "서울특별시")
        items = views.landuse_items(page, date(2026, 12, 28))
        self.assertEqual([(i["id"], i["title"]) for i in items], [("LANDUSE|1", "정비구역 변경 고시")])

    def test_complaint_windows_must_not_overlap(self):
        def snap(ref, n):
            return {"reference_date": ref, "period_start": "s", "period_end": "e", "rolling_total": n,
                    "topics": {"교통": n}, "districts": {"중구": n}, "source_url": "u"}
        near = views.complaint_stat_items({"snapshots": [snap("2026-12-20", 1), snap("2026-12-28", 5)]})
        far = views.complaint_stat_items({"snapshots": [snap("2026-11-20", 1), snap("2026-12-28", 5)]})
        self.assertNotIn("비교 기간", near[0]["text"])
        self.assertIn("중구 +4", far[0]["text"])

    def test_youtube_needs_seoul_and_recent(self):
        row = {"id": "1", "title": "t", "url": "u", "published_at": "2026-12-27T00:00:00Z", "views": 3,
               "seoul_place_terms": ["서울"]}
        ledger = [row, {**row, "id": "2", "seoul_place_terms": []}, {**row, "id": "3", "published_at": "2026-11-01T0"}]
        self.assertEqual([i["id"] for i in views.youtube_items(ledger, date(2026, 12, 28))], ["YOUTUBE|1"])


class RankTests(unittest.TestCase):
    def test_confirmed_tip_overtakes_a_stronger_remark(self):
        remark = {"title": "발언", "score": 5, "evidence": [ev("MINUTES")]}
        cross = {"title": "교차", "score": 3, "evidence": [ev("MINUTES"), ev("OFFICIAL")]}
        rows = rank.rank([remark, cross])
        self.assertEqual([(r["title"], r["final_score"], r["verdict"]) for r in rows],
                         [("교차", 4, "취재 착수 검토"), ("발언", 3, "자료 확인 먼저")])

    def test_grades(self):
        def level(*evidence):
            return rank.grade({"evidence": list(evidence)})
        self.assertEqual(level(ev("MINUTES"), ev("COMMUNITY"), ev("YOUTUBE")), "REMARK")
        self.assertEqual(level(ev("MINUTES"), ev("COMPLAINT_CASE")), "REMARK")
        self.assertEqual(level(ev("MINUTES"), ev("DATA", "SAME_THEME")), "THEME")
        self.assertEqual(level(ev("MINUTES"), ev("NEWS")), "THEME")
        self.assertEqual(level(ev("AUDIT"), ev("COMMUNITY")), "SINGLE_DATA")
        self.assertEqual(level(ev("DATA", id="DATA|FLOOD|OA-16045")), "CROSS")

    def test_remark_only_tips_are_limited(self):
        tips = [{"title": str(i), "score": 3, "evidence": [ev("MINUTES")]} for i in range(9)]
        self.assertEqual(len(rank.rank(tips)), rank.MAX_REMARK_ONLY)

    def test_command_rejects_wrong_quote_and_unknown_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, row in (("minutes", minute()), ("items", {"id": "DATA|1", "source": "DATA"})):
                with gzip.open(folder / f"{name}.jsonl.gz", "wt", encoding="utf-8") as handle:
                    handle.write(json.dumps(row) + "\n")
            good = {"title": "a", "score": 3, "evidence": [
                ev("MINUTES", key="m1", quote="작년 86건에서 올해 278건으로"), ev("DATA", id="DATA|1")]}
            bad = {"title": "b", "score": 3, "evidence": [ev("MINUTES", key="m1", quote="회의에 없는 문장입니다 정말로"),
                                                          ev("AUDIT", id="AUDIT|9")]}
            path = folder / "tips.json"
            path.write_text(json.dumps([good]), encoding="utf-8")
            self.assertEqual(rank.main(["", tmp, str(path)]), 0)
            path.write_text(json.dumps([good, bad]), encoding="utf-8")
            self.assertEqual(rank.main(["", tmp, str(path)]), 1)

    def test_look_finds_context(self):
        self.assertEqual(len(list(look.find([minute()], "민박"))), 1)


if __name__ == "__main__":
    unittest.main()
