import gzip
import io
import json
import sys
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_desk as desk  # noqa: E402
import collect_views as views  # noqa: E402
import local_press  # noqa: E402
import look  # noqa: E402
import population_change  # noqa: E402
import plan_watch  # noqa: E402
import rank_tips as rank  # noqa: E402
import store_change  # noqa: E402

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
        rows = [{"title": "<b>월세</b> 너무 올랐어요 010-1234-5678", "link": "https://a", "description": "서울 관악구 사적인 본문"},
                {"title": "서울 원룸 분양 상담", "link": "https://b"},
                {"title": "월세 너무 올랐어요 010-1234-5678", "link": "https://c"}]
        items, keys = views.community_items([({"q": "월세", "theme": "rent"}, "cafearticle", rows)], [])
        self.assertEqual(len(items), 1)
        self.assertNotIn("010-1234-5678", json.dumps(items))
        self.assertNotIn("사적인 본문", json.dumps(items, ensure_ascii=False))
        self.assertEqual(views.community_items([({"q": "월세"}, "cafearticle", rows)], keys)[0], [])

    def test_community_title_must_carry_the_topic_and_not_another_region(self):
        rows = [{"title": "이혼하려고 하는데 도와주세요", "link": "https://a"}, {"title": "부산 월세 어떤가요", "link": "https://b"},
                {"title": "신림 월세가 또 올랐어요", "description": "서울 관악구", "link": "https://c"}]
        items, _ = views.community_items([({"q": "월세", "must": ["월세"]}, "cafearticle", rows)], [])
        self.assertEqual([i["url"] for i in items], ["https://c"])

    def test_question_board_needs_a_named_place(self):
        rows = [{"title": "명도소송 절차 알려주세요", "description": "상가 임차인입니다", "link": "https://a"},
                {"title": "명도 통보를 받았어요", "description": "서울 광진구 화양동 가게입니다", "link": "https://b"}]
        items, _ = views.community_items([({"q": "명도", "must": ["명도"]}, "kin", rows)], [])
        self.assertEqual([(i["url"], i["text"]) for i in items], [("https://b", "")])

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
        row = {"id": "1", "title": "시장 상인 퇴거", "url": "u", "published_at": "2026-12-27T00:00:00Z", "views": 3,
               "seoul_place_terms": ["서울"]}
        ledger = [row, {**row, "id": "2", "seoul_place_terms": []}, {**row, "id": "3", "published_at": "2026-11-01T0"}]
        self.assertEqual([i["id"] for i in views.youtube_items(ledger, date(2026, 12, 28))], ["YOUTUBE|1"])


def tip(title, *evidence, **kw):
    return {"title": title, "place": "현대시장", "people": "상인", "conflict": "사용금지 등급인데 영업", "ongoing": False,
            "public": False, "covered": "NONE", "scale": "", "belief": "위험 등급이면 문을 닫는다", "actual": "영업 중이다", "evidence": list(evidence), **kw}


class StoryTests(unittest.TestCase):
    LINE = "E등급 판정을 받은 지 1년 넘었는데 영업은 계속되고 있고 위험 표지판은 주민들 눈에 띄지 않는 시장에 있습니다."

    def test_finds_a_story_without_figures_that_the_excerpt_cut(self):
        filler = "예산 3억 원과 5억 원, 7억 원을 편성하였습니다. " * 400
        rows = desk.story_passages([minute(body=filler + self.LINE + " " + filler)])
        self.assertEqual(len(rows), 1)
        self.assertIn("E등급", rows[0]["text"])

    def test_needs_ruling_reality_and_people(self):
        self.assertGreater(desk.story_score(self.LINE), 0)
        for text in ("상인들이 계속 영업하고 있습니다.", "불법 시설은 철거했습니다.", "주민들께 사용금지를 알렸습니다."):
            self.assertEqual(desk.story_score(text), 0)
        self.assertLess(desk.story_score("의사일정 상정합니다. 가결되었습니다. 주민 불편이 계속되어 금지하는 조례입니다."), desk.STORY_MIN)

    def test_same_meeting_twice_is_listed_once(self):
        self.assertEqual(len(desk.story_passages([minute("a", self.LINE), minute("b", self.LINE)])), 1)

    def test_desk_shows_the_passages_first(self):
        text, coverage = desk.build([minute(body=self.LINE)], [], {}, THEMES, date(2026, 12, 28))
        self.assertLess(text.index("계속되는 곳"), text.index("두 출처 이상"))
        self.assertEqual(coverage["story_passages"], 1)


class ShiftItemTest(unittest.TestCase):
    def test_desk_lists_shifts_and_not_plain_growth(self):
        state = {"observed_at": "2026-12-28", "records": {"OA-1": {"label": "빵집"}},
                 "shifts": [{"oa": "OA-1", "label": "민박", "rule": "MIX", "what": "층 지하", "text": "t", "first_seen": "2026-12-28"}]}
        self.assertEqual([i["id"] for i in desk.data_items(state)], ["DATA|SHIFT|OA-1|MIX|층지하"])


class RankTests(unittest.TestCase):
    def test_story_decides_the_score_and_confirmation_only_labels_it(self):
        remark = tip("시장", ev("MINUTES"), ongoing=True, public=True)
        cross = tip("병원", ev("MINUTES"), ev("OFFICIAL"))
        rows, _ = rank.rank([cross, remark])
        self.assertEqual([(r["title"], r["final_score"], r["verdict"], r["grade"]) for r in rows],
                         [("시장", 5, "취재 착수 검토", "발언·반응만"), ("병원", 3, "현장 확인 먼저", "교차 확인")])

    def test_incomplete_stories_and_bare_counts_become_materials(self):
        rows, materials = rank.rank([tip("장소 없음", ev("MINUTES"), place=" "), tip("숫자뿐", ev("DATA"), ev("STORE")),
                                     tip("이야기와 숫자", ev("MINUTES"), ev("DATA"))])
        self.assertEqual([r["title"] for r in rows], ["이야기와 숫자"])
        self.assertEqual({m["title"]: m["missing"] for m in materials}, {"장소 없음": ["장소"], "숫자뿐": ["숫자 밖의 근거"]})

    def test_no_belief_to_overturn_keeps_the_tip_as_the_first_material(self):
        weak = [tip(f"장소 없음 {i}", ev("MINUTES"), place="") for i in range(9)]
        flat = [tip(f"한 문장 없음 {i}", ev("MINUTES"), actual=" ", no_turn="늦어졌다는 말뿐", ongoing=True, public=True) for i in range(9)]
        rows, materials = rank.rank(weak + flat)
        self.assertEqual(rows, [])
        self.assertTrue(all(m["missing"] == [rank.TURN] and m["no_turn"] for m in materials[:9]))
        self.assertEqual(len(materials), 9 + rank.MAX_MATERIALS)

    def test_missing_sentence_needs_a_reason(self):
        bare = tip("이유 없음", ev("OFFICIAL", url="https://a.kr", note="n"), belief="")
        self.assertEqual(rank.problems(bare, {}, {}), ["한 문장을 못 적은 이유(no_turn) 없음"])
        self.assertEqual(rank.problems({**bare, "no_turn": "통념을 못 찾음"}, {}, {}), [])

    def test_same_story_already_reported_goes_below_an_equal_one(self):
        rows, _ = rank.rank([tip("보도됨", ev("MINUTES"), ev("OFFICIAL"), covered="SAME_ANGLE"), tip("새것", ev("MINUTES"))])
        self.assertEqual([r["title"] for r in rows], ["새것", "보도됨"])

    def test_grades(self):
        def level(*evidence):
            return rank.grade({"evidence": list(evidence)})
        self.assertEqual(level(ev("MINUTES"), ev("COMMUNITY"), ev("YOUTUBE")), "REMARK")
        self.assertEqual(level(ev("MINUTES"), ev("COMPLAINT_CASE")), "REMARK")
        self.assertEqual(level(ev("MINUTES"), ev("DATA", "SAME_THEME")), "THEME")
        self.assertEqual(level(ev("MINUTES"), ev("NEWS")), "THEME")
        self.assertEqual(level(ev("AUDIT"), ev("COMMUNITY")), "SINGLE_DATA")
        self.assertEqual(level(ev("DATA", id="DATA|FLOOD|OA-16045")), "CROSS")

    def test_list_is_short(self):
        rows, _ = rank.rank([tip(str(i), ev("MINUTES")) for i in range(9)])
        self.assertEqual(len(rows), rank.MAX_TIPS)

    def test_command_rejects_wrong_quote_and_unknown_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, row in (("minutes", minute()), ("items", {"id": "DATA|1", "source": "DATA"})):
                with gzip.open(folder / f"{name}.jsonl.gz", "wt", encoding="utf-8") as handle:
                    handle.write(json.dumps(row) + "\n")
            good = tip("a", ev("MINUTES", key="m1", quote="작년 86건에서 올해 278건으로"), ev("DATA", id="DATA|1"))
            bad = tip("b", ev("MINUTES", key="m1", quote="회의에 없는 문장입니다 정말로"), ev("AUDIT", id="AUDIT|9"))
            path = folder / "tips.json"
            path.write_text(json.dumps([good]), encoding="utf-8")
            self.assertEqual(rank.main(["", tmp, str(path)]), 0)
            path.write_text(json.dumps([good, bad]), encoding="utf-8")
            self.assertEqual(rank.main(["", tmp, str(path)]), 1)
            path.write_text(json.dumps([{**good, "ongoing": "yes"}]), encoding="utf-8")
            self.assertEqual(rank.main(["", tmp, str(path)]), 1)

    def test_look_finds_context(self):
        self.assertEqual(len(list(look.find([minute()], "민박"))), 1)


class PlanWatchTest(unittest.TestCase):
    TODAY = date(2026, 3, 15)

    @staticmethod
    def notice(code, reason, title="관리계획 변경"):
        return {"프로젝트코드": code, "지자체코드": code[:5], "안건명": title, "안건사유": reason, "업무절차": "열람공고", "담당자": "홍길동"}

    def test_new_word_in_three_offices(self):
        rows = [self.notice(f"{office}PPL{day}0001", "보정계수를 적용한 변경")
                for office, day in (("11305", "20260224"), ("11350", "20260306"), ("11530", "20260309"))]
        rows.append(self.notice("11305PPL202401010001", "관리계획 적용한 변경"))
        items, newest, recent = plan_watch.plan_items(rows, self.TODAY)
        self.assertEqual([i["id"] for i in items], ["PLAN|WORD|보정계수"])
        self.assertEqual((newest, recent), (date(2026, 3, 9), 2))
        self.assertNotIn("홍길동", json.dumps(items, ensure_ascii=False))
        self.assertEqual(plan_watch.plan_items(rows[1:], self.TODAY)[0], [])
        self.assertEqual(plan_watch.plan_items(rows, date(2026, 4, 1))[0], [])

    def test_figures_before_and_after(self):
        rows = [self.notice("11470PPL202603100001", "임대주택 세대 수 감소(28세대 → 20세대)"), self.notice("11000PPL999901010001", "가"),
                self.notice("11470PPL202603100002", "면적 정정(8,404.60㎡ → 8,405㎡)")]
        items, newest, _ = plan_watch.plan_items(rows, self.TODAY)
        self.assertEqual(len(items), 1)
        self.assertIn("28세대 → 20세대", items[0]["text"])
        self.assertEqual(newest, date(2026, 3, 10))


class LocalPressTest(unittest.TestCase):
    PAPERS = [{"name": "가신문", "host": "ga.kr", "area": "구로구"}]

    def run_items(self, rows, seen=()):
        found = [(self.PAPERS[0], {"title": t, "link": f"http://www.ga.kr/news/articleView.html?idxno={n}", "date": d})
                 for n, (t, d) in enumerate(rows)]
        return local_press.press_items(found, list(seen), date(2026, 12, 28), views.clean, views.digest)

    def test_keeps_street_changes_first_and_drops_handouts(self):
        today = date(2026, 12, 28)
        items, keys = self.run_items([
            ("구로구, 우수기관 표창 수상", today), ("신도림역 앞 상가 일정 안내", today),
            ("마포구 골목 상가 공실 급증에 상인 불편", date(2026, 12, 26)), ("오래된 재개발 갈등 기사", date(2026, 12, 1))])
        self.assertEqual([i["title"] for i in items], ["마포구 골목 상가 공실 급증에 상인 불편", "신도림역 앞 상가 일정 안내"])
        self.assertEqual([i["text"] for i in items], ["마포구", "구로구"])
        self.assertEqual(len(keys), 2)
        self.assertEqual(self.run_items([("구로구, 우수기관 표창 수상", today), ("신도림역 앞 상가 일정 안내", today)], keys)[0], [])

    def test_feed(self):
        raw = ("<rss><channel><item><title><![CDATA[제목 &amp; 부제]]></title><link>http://www.ga.kr/a</link>"
               "<pubDate>2026-12-28 11:18:55</pubDate></item></channel></rss>").encode()
        self.assertEqual(local_press.parse_feed(raw)[0]["date"], date(2026, 12, 28))


class PopulationTest(unittest.TestCase):
    def archive(self, *files):
        box = io.BytesIO()
        with zipfile.ZipFile(box, "w") as z:
            for year, name, text in files:
                z.writestr(zipfile.ZipInfo(name, (year, 1, 1, 0, 0, 0)), text.encode("cp949"))
        return box.getvalue()

    def test_reads_both_separators_and_lets_the_corrected_day_win(self):
        raw = self.archive((2025, "a.csv", '"일자","시간","행정동코드","합계"\n"20251128","12","11110515     ","10.5","1"\n'),
                           (2026, "b.csv", '"20251128";"12";"11110515     ";"20.5";"1"\n"20251128";"13";"11110515";"*";"1"\n'))
        self.assertEqual(population_change.read_cells(raw), {("20251128", 12, "11110515"): 20.5})

    def test_picks_moves_against_the_city_and_says_how_they_came(self):
        months = [population_change.month_back("202611", n) for n in range(12, -1, -1)]
        by_month = {}
        for n, month in enumerate(months):
            step = 9000 if n >= 5 else 0
            by_month[month] = {"평일 낮": {"11110001": 10000 + step, "11110002": 20000 - step, "11110003": 10000,
                                         "11680001": 10000 + 500 * n, "11680002": 9000, "11680003": 9000, "11680004": 9000}}
        rows = {r["dong"]: r for r in population_change.pick(by_month, "202611", {"11110001": "종로구 가동", "11110002": "종로구 나동"})}
        self.assertEqual(set(rows), {"11110001", "11110002", "11680001"})
        self.assertEqual(rows["11110001"]["shape"], {"kind": "STEP", "month": months[5]})
        self.assertEqual(rows["11110001"]["mirror"], ["종로구 나동"])
        self.assertEqual(rows["11680001"]["shape"], {"kind": "GRADUAL"})
        items = population_change.population_items({"month": "202611", "rows": list(rows.values())})
        self.assertIn("반대로 움직임", next(i for i in items if "가동" in i["title"])["text"])

    def test_names_cover_the_neighbourhoods(self):
        self.assertEqual(len(population_change.load_names()), 427)


class StoreTest(unittest.TestCase):
    def test_reads_only_the_seoul_file(self):
        head = "상가업소번호,상호명,상권업종소분류명,시군구명,행정동명,도로명,도로명주소\n"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.zip"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("정보_부산_202609.csv", head + "B1,가,카페,중구,가동,부산 중구 길,주소\n")
                z.writestr("정보_서울_202609.csv", head + "".join(f"S{n},가{n},카페,중구,명동,서울특별시 중구 명동길,주소{n}\n" for n in range(1000))
                           + "C1,GS25명동점,편의점,중구,명동,서울특별시 중구 명동길,주소1\nC2,지에스25 명동,편의점,중구,명동,서울특별시 중구 명동길,주소1\n")
            shops = store_change.read_shops(path)
        self.assertEqual((len(shops), shops["S1"]), (1001, ("중구 명동", "카페", "가1", "주소1", "명동길")))

    def test_new_shops_are_told_from_relabelled_ones(self):
        def shops(dong, trade, ids, tag=""):
            return {f"{tag}{i}": (dong, trade, f"{tag}가게{i}", f"{tag}주소{i}", "명동길") for i in ids}
        rest = shops("중구 신당동", "약국", range(400), "r")
        then = {**rest, **shops("중구 명동", "약국", range(20)), **shops("중구 명동", "카페", range(5), "c"),
                **shops("중구 명동", "경영 컨설팅업", range(20), "o")}
        now = {**rest, **shops("중구 명동", "약국", range(50)), **{f"c{i}": ("중구 명동", "약국", f"c가게{i}", f"c주소{i}", "명동길") for i in range(5)},
               **shops("중구 명동", "경영 컨설팅업", range(90), "o")}
        _, places = store_change.compare(then, then, now)
        self.assertEqual([(p["dong"], p["trade"], p["then"], p["now"], p["new"], p["relabelled"]) for p in places],
                         [("중구 명동", "약국", 20, 55, 30, 5)])

    def test_quarters_and_history(self):
        page = '<a data-public-pk="uddi:a" data-public-detail-sn="2"> 정보_20260630 </a><a data-public-pk="uddi:b"\n x="3">정보_20251030</a>'
        past = store_change.parse_history(page)
        self.assertEqual([uddi for _, uddi in store_change.choose(date(2026, 9, 30), past)], ["uddi:a", "uddi:b"])
        with self.assertRaises(RuntimeError):
            store_change.choose(date(2026, 9, 30), past[:1])

    def test_store_and_licence_counts_do_not_confirm_each_other(self):
        pair = {"title": "t", "evidence": [ev("STORE", id="STORE|1"), ev("DATA", id="DATA|LICENSE|1")]}
        self.assertEqual(rank.grade(pair), "SINGLE_DATA")
        pair["evidence"].append(ev("POPULATION", id="POPULATION|1"))
        self.assertEqual(rank.grade(pair), "CROSS")


if __name__ == "__main__":
    unittest.main()
