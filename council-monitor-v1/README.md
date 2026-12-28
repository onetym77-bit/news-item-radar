# 구의회 회의 모니터 (수집은 Actions, 판정은 예약 Claude 세션)

Connecticut Public의 Public Meeting Monitor 방식을 서울 25개 구의회에 적용했다. 모델 API 키는 쓰지 않는다.

1. 구의회 관측(`district-council-watch.yml`)이 main에서 성공하면 `council-monitor.yml`이 이어서 새 회의록 본문을 공식 홈페이지에서 모은다. robots.txt가 수집을 제한하는 용산·영등포는 지방의정포털 API로만 모은다(실행당 최대 40건, 모델 호출 없음).
2. 본문 묶음 `minutes_latest.jsonl.gz`는 7일짜리 Actions artifact `council-minutes-<run_id>`로만 올린다. 저장소에는 수집한 회의록 키(`history.json`)와 요약(`collect_latest.json`)만 커밋한다.
3. 매일 예약된 Claude 세션이 최신 artifact를 내려받아 `JUDGE.md`대로 회의당 최대 3건을 고르고, `verify_quotes.py`로 원문 인용을 확인한 뒤 결과를 프로젝트 파일에 남긴다.

결과는 취재 단서이며 기사 후보 판정이 아니다. 장부·브리핑으로 자동 연결하지 않는다. 서울시의회는 아직 포함하지 않았다.
