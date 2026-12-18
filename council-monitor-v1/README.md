# 구의회 회의 모니터 (2단계, 비용 상한)

Connecticut Public의 Public Meeting Monitor 방식을 서울 25개 구의회에 적용했다.

1. 구의회 관측(`district-council-watch.yml`)이 main에서 성공하면 바로 이어서 돈다.
2. 새로 관측된 회의록 본문을 공식 홈페이지에서 읽는다(실행당 최대 40건).
3. 1차: `claude-haiku-5-5`가 회의록 전문(6만 자 단위, 최대 4구간)을 읽고 회의당 최대 3건을 고른다. 각 단서는 원문 인용을 붙여야 하며, 인용이 회의록에 없으면 버린다.
4. 2차: `claude-sonnet-5-5`가 상위 30건을 기자 기준으로 1~5점, PURSUE / VERIFY_FIRST / DROP으로 판정한다. 여러 구에서 겹치는 사안은 묶는다.
5. `output/digest_latest.md`에 PURSUE·VERIFY_FIRST만 남긴다.

## 비용
- 월 상한 기본 $15(`COUNCIL_MONITOR_MONTHLY_CAP_USD`). `output/spend.json`에 응답의 실제 토큰 사용량으로 누계를 쌓고, 상한에 닿으면 다음 호출을 하지 않는다.
- 저장소 Secrets에 `ANTHROPIC_API_KEY`가 없으면 모델을 전혀 호출하지 않고 그 사유만 기록한다.

결과는 취재 단서이며 기사 후보 판정이 아니다. 장부·브리핑으로 자동 연결하지 않는다. 서울시의회는 아직 포함하지 않았다(관측 대상이 25개 구의회).
