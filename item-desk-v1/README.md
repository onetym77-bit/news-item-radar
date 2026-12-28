# 통합 아이템 데스크

회의록에 치우친 발굴을 보완하려고 모든 출처를 한 번에 놓고 고른다. (2026-12-28 기자 결정)

1. `.github/workflows/item-desk.yml`이 회의록 수집 직후 자료를 모은다. 모델 호출은 없다.
2. `collect_views.py`: 토지이음 서울 결정 고시, 감사 결과, 응답소 민원 통계·공개 민원사례, 네이버 카페글·지식iN 제목(공식 검색 API), 유튜브 장부. 출처마다 따로 실패한다.
   - `population_change.py`: 새 달 파일이 나오면 행정동별 생활인구(내국인, 단기체류 외국인)를 1년 전과 비교하고 13개월 흐름으로 한 번에 변했는지 본다.
   - `store_change.py`: 새 분기 상가(상권)정보가 나오면 1년 전·직전 분기와 비교해 업종이 몰리거나 빠진 동을 고른다. 포털이 보안문자를 요구하면 받지 않고 멈춘다.
   - `local_press.py`: 지역신문 12곳의 공개 RSS에서 최근 7일 제목을 모은다. 수상·기부·동정 기사는 뺀다.
3. `build_desk.py`: `desk.md` 한 권으로 묶는다. 회의록은 합계 22만 자까지 발췌하고 비율을 적는다.
4. `deliver.sh`: 게시하지 않는 초안 릴리스 `item-desk-inbox`에 최근 7개만 둔다.
5. 예약 Claude 세션이 `DESK.md`에 따라 판정하고 `rank_tips.py`로 근거 확인과 순위를 매긴다.

## 저장하는 것과 하지 않는 것
- 커밋: 읽은 범위(`coverage_latest.json`), 감사 지적 제목과 본 글의 해시(`views_state.json`), 민원 통계 집계, 크게 변한 동의 월평균 생활인구(`population_state.json`), 업종이 크게 변한 동의 점포 수(`store_state.json`).
- 커밋하지 않음: 회의록 원문, 커뮤니티 글·지역신문 제목, 생활인구 원자료(재배포 금지). 커뮤니티 본문과 글쓴이는 처음부터 저장하지 않는다.

## 기자가 고칠 수 있는 것
- `themes.json`: 출처를 가로질러 대조할 주제와 낱말
- `community_queries.json`: 커뮤니티 검색어
- `press_sources.json`: 지역신문 목록

확인: `python -X utf8 -m unittest discover -s item-desk-v1 -p 'test_*.py' -v`
