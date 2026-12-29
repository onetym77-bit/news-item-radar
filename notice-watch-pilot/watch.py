#!/usr/bin/env python3
"""Read-only watch for quiet changes in Seoul official notices.

Two official lists are observed without any model call:

* SEOUL_NOTICE: www.seoul.go.kr 고시공고 board (list rows only).
* URBAN_READING: urban.seoul.go.kr 도시관리계획 열람공고 JSON list, which
  carries the notice text itself.

Each run compares the lists with the previous bounded state and records
events: a new notice, a title or text edit of a known notice, a notice that
vanished from inside the observed window, and re-notices (재열람·재공람)
that point back to an earlier notice number. Events are tips for a reporter,
never article candidates. A failed fetch keeps the previous state.
"""
import argparse
import hashlib
import html
import json
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
OUT = BASE / "output"
STATE = OUT / "state_latest.json"
DIGEST = OUT / "digest_latest.md"
FAILURE = OUT / "access_failure_latest.json"
SCHEMA = 1
KST = ZoneInfo("Asia/Seoul")
UA = "Mozilla/5.0 (compatible; news-item-radar notice watch)"

SEOUL_LIST = "https://www.seoul.go.kr/news/news_notice.do"
SEOUL_VIEW = "https://www.seoul.go.kr/news/news_notice.do?bbsNo=277&nttNo={}"
URBAN_LIST = "https://urban.seoul.go.kr/wrtanc/getWrtancList.json"
URBAN_VIEW = "https://urban.seoul.go.kr/view/html/PMNU4010200001?announceCode={}"

SEOUL_PAGES = 2
SEOUL_PER_PAGE = 50
URBAN_LOOKBACK_DAYS = 45
URBAN_PAGE_SIZE = 200
MAX_RECORDS = 1500
EVENT_DAYS = 60
DIGEST_DAYS = 7

ROW = re.compile(
    r"<tr>\s*<td[^>]*>(\d+)</td>\s*<td[^>]*><a href=\"javascript:fnTbbsView\('(\d+)'\);\"\s*>"
    r"([^<]+)</a>.*?<td[^>]*>([^<]*)</td>\s*<td[^>]*>(\d{4}-\d\d-\d\d)</td>",
    re.S,
)
PRIOR_NOTICE = re.compile(r"공고\s*제\s*(20\d{2})\s*[-–]\s*(\d{1,5})\s*호(?:\s*\((20\d{2}[.\-]\s?\d{1,2}[.\-]\s?\d{1,2})\.?\))?")
RENOTICE = re.compile(r"재\s*(?:열람|공람|공고)|\(\s*정정\s*\)|정정\s*공고")

# Routine administrative notices that rarely carry a citizen-facing change.
NOISE = re.compile(
    r"건설업\s*(?:등록|폐업)|폐업신고|입찰|채용|시험\s*(?:시행|합격)|"
    r"모집|선발|교육생|자격|합격자|등록\s*공고|세입세출외현금"
)
# Sanctions and served-by-publication notices. Not noise: item-desk-v1/sanctions.py reads their bodies.
# They stay out of the digest, because the title alone never says what was violated.
SANCTION = re.compile(r"공시송달|행정처분|과태료|시정\s*명령|영업\s*정지|말소|이행강제금|대집행|변상금|강제\s*철거")
SURNAME = "김이박최정강조윤장임한오서신권황안송류유전홍고문양손배백허남심노하곽성차주우구민진지엄채원천방공현함변염여추도소석선설마길"
PERSON = re.compile(rf"(?<![가-힣])[{SURNAME}][가-힣]{{1,2}}(?=\s*(?:씨|님|귀하|외\s*\d+\s*(?:명|인)))")
TOPICS = {
    "철회·취소·폐지": r"철회|취소|폐지|해제|중단|보류",
    "변경": r"변경|재정비|조정",
    "모아타운·소규모정비": r"모아타운|모아주택|소규모\s*주택|소규모\s*정비",
    "정비구역·재개발·재건축": r"정비구역|재개발|재건축|재정비촉진",
    "임대·공공주택": r"임대|장기전세|공공주택|청년주택|공공기여",
    "높이·용적률": r"높이|용적률|용도지역|종상향",
    "토지거래·행위제한": r"토지거래|행위\s*(?:허가\s*)?제한|건축허가\s*제한",
    "요금·사용료": r"요금|수수료|사용료|부담금|과징금",
    "교통·도로 제한": r"운행\s*제한|통제|도로\s*(?:확장|구조)",
    "공원·학교 시설": r"공원|학교|녹지|도서관",
}
TOPIC_RE = {name: re.compile(pattern) for name, pattern in TOPICS.items()}
# Tags that describe a notice but are too common to list it on their own.
WEAK_TOPICS = {"변경", "공원·학교 시설", "교통·도로 제한"}


def strong(item):
    return any(topic not in WEAK_TOPICS for topic in item.get("topics") or [])


def now_kst():
    return datetime.now(KST)


def clean(text, limit=300):
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def digest_of(text):
    return hashlib.sha256(clean(text, 20000).encode("utf-8")).hexdigest()[:16]


def topics_of(title, text=""):
    joined = f"{title} {text}"
    return [name for name, pattern in TOPIC_RE.items() if pattern.search(joined)]


def is_noise(title):
    return bool(NOISE.search(title or "") and not SANCTION.search(title or ""))


def is_sanction(title):
    return bool(SANCTION.search(title or ""))


def mask_person(title):
    """This state is committed to a public repository, so a named addressee is blanked."""
    return PERSON.sub("○○○", title)


def prior_refs(text, own_no=None):
    refs = []
    for year, number, when in PRIOR_NOTICE.findall(text or ""):
        ref = f"{year}-{int(number)}"
        if ref != own_no and ref not in [r["no"] for r in refs]:
            refs.append({"no": ref, "date": re.sub(r"\s", "", when) or None})
    return refs[:5]


def http(url, data=None, headers=None, timeout=40):
    request = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def parse_seoul_rows(page_html):
    records = []
    for number, ntt, title, dept, posted in ROW.findall(page_html):
        title = mask_person(clean(title, 200))
        records.append({
            "key": f"SEOUL_NOTICE|{ntt}",
            "source": "SEOUL_NOTICE",
            "id": ntt,
            "seq": int(number),
            "title": title,
            "dept": clean(dept, 60),
            "posted": posted,
            "url": SEOUL_VIEW.format(ntt),
            "text_hash": None,
            "noise": is_noise(title),
            "sanction": is_sanction(title),
            "topics": topics_of(title),
            "renotice": bool(RENOTICE.search(title)) and not is_noise(title),
            "prior_refs": [],
        })
    return records


def fetch_seoul():
    records = []
    for page in range(1, SEOUL_PAGES + 1):
        url = f"{SEOUL_LIST}?bbsNo=277&curPage={page}&cntPerPage={SEOUL_PER_PAGE}"
        rows = parse_seoul_rows(http(url))
        if not rows:
            raise RuntimeError(f"SEOUL_NOTICE page {page} returned no parsable rows")
        records.extend(rows)
    return records


def urban_record(item):
    code = str(item.get("announceCode") or "")
    if not re.fullmatch(r"[0-9A-Z]{10,40}", code):
        raise ValueError("unverified announceCode")
    title = clean(item.get("title"), 200)
    text = item.get("content") or item.get("contTxt") or ""
    own_no = None
    if item.get("announceNo"):
        match = re.match(r"(20\d{2})\s*-\s*(\d+)", str(item["announceNo"]))
        own_no = f"{match.group(1)}-{int(match.group(2))}" if match else None
    renotice = bool(RENOTICE.search(title))
    return {
        "key": f"URBAN_READING|{code}",
        "source": "URBAN_READING",
        "id": code,
        "seq": None,
        "title": title,
        "dept": clean((item.get("dept") or {}).get("insttName"), 60),
        "notice_no": own_no,
        "posted": (item.get("announceDate") or "")[:10],
        "reading": [(item.get("readingDateBgn") or "")[:10], (item.get("readingDateEnd") or "")[:10]],
        "updated": (item.get("updateDatetime") or "")[:19],
        "url": URBAN_VIEW.format(code),
        "text_hash": digest_of(text),
        "summary": clean(text, 200),
        "noise": False,
        "topics": topics_of(title, clean(text, 2000)),
        "renotice": renotice,
        "prior_refs": prior_refs(text, own_no) if renotice else [],
    }


def fetch_urban(today):
    begin = (today - timedelta(days=URBAN_LOOKBACK_DAYS)).isoformat()
    records, page, total = [], 1, None
    while True:
        body = json.dumps({
            "searchGubun": "all", "onOff": "ALL", "bgnDate": begin, "endDate": today.isoformat(),
            "pageNo": page, "pageSize": URBAN_PAGE_SIZE,
        }).encode("utf-8")
        payload = json.loads(http(URBAN_LIST, body, {"Content-Type": "application/json; charset=UTF-8"}))
        content = payload.get("content")
        if not isinstance(content, list):
            raise RuntimeError("URBAN_READING returned no content list")
        total = payload.get("totalElements", len(content))
        records.extend(urban_record(item) for item in content)
        if payload.get("last", True) or not content or len(records) >= total or page >= 5:
            break
        page += 1
    return records, begin


def window_of(records):
    seqs = [r["seq"] for r in records if r.get("seq") is not None]
    return {"min_seq": min(seqs), "max_seq": max(seqs)} if seqs else {}


def compare(previous, records, source, window, observed_at):
    """Return events for one source. `previous` maps key -> record."""
    events = []
    current = {r["key"]: r for r in records}
    stamp = observed_at.isoformat(timespec="seconds")
    for key, record in current.items():
        before = previous.get(key)
        if before is None:
            events.append(event("NEW", record, stamp))
            continue
        if before.get("title") != record["title"]:
            events.append(event("TITLE_CHANGED", record, stamp, old_title=before.get("title")))
        if before.get("text_hash") and record.get("text_hash") and before["text_hash"] != record["text_hash"]:
            events.append(event("TEXT_CHANGED", record, stamp, old_summary=before.get("summary")))
    for key, before in previous.items():
        if before.get("source") != source or key in current or before.get("gone"):
            continue
        if source == "SEOUL_NOTICE":
            seq = before.get("seq")
            inside = window and seq is not None and window["min_seq"] < seq < window["max_seq"]
        else:
            # The portal filters by reading period, so leave a week of margin
            # before treating a missing notice as removed.
            inside = bool(before.get("posted")) and before["posted"] >= window.get("safe_begin", "9999")
        if inside:
            events.append(event("DISAPPEARED", before, stamp))
    return events


def event(kind, record, stamp, **extra):
    item = {
        "kind": kind,
        "observed_at": stamp,
        "key": record["key"],
        "source": record["source"],
        "title": record["title"],
        "dept": record.get("dept"),
        "posted": record.get("posted"),
        "url": record["url"],
        "topics": record.get("topics", []),
        "renotice": record.get("renotice", False),
        "prior_refs": record.get("prior_refs", []),
        "noise": record.get("noise", False),
        "sanction": record.get("sanction", False),
    }
    if record.get("summary"):
        item["summary"] = record["summary"]
    item.update({k: v for k, v in extra.items() if v is not None})
    return item


def load_state(path=STATE):
    if not path.is_file():
        return {"schema": SCHEMA, "records": {}, "events": [], "runs": 0}
    state = json.loads(path.read_text(encoding="utf-8"))
    if state.get("schema") != SCHEMA:
        raise RuntimeError("unexpected state schema")
    return state


def merge(state, fetched, observed_at):
    """Fold fetched records into state and return (new_state, run_events)."""
    previous = state.get("records", {})
    first_run = not previous
    run_events = []
    for source, (records, window) in fetched.items():
        source_previous = {k: v for k, v in previous.items() if v.get("source") == source}
        found = compare(source_previous, records, source, window, observed_at)
        if not source_previous:
            for item in found:
                item["baseline"] = True
        run_events.extend(found)
    records = dict(previous)
    for item in run_events:
        if item["kind"] == "DISAPPEARED":
            records[item["key"]] = {**records[item["key"]], "gone": item["observed_at"]}
    for source, (fetched_records, _window) in fetched.items():
        for record in fetched_records:
            records[record["key"]] = record
    if len(records) > MAX_RECORDS:
        ordered = sorted(records.values(), key=lambda r: (r.get("posted") or "", r["key"]), reverse=True)
        records = {r["key"]: r for r in ordered[:MAX_RECORDS]}
    cutoff = (observed_at - timedelta(days=EVENT_DAYS)).isoformat(timespec="seconds")
    events = [e for e in state.get("events", []) if e["observed_at"] >= cutoff]
    events.extend(e for e in run_events if not e.get("baseline") or e["renotice"] or strong(e))
    new_state = {
        "schema": SCHEMA,
        "runs": state.get("runs", 0) + 1,
        "last_run": {
            "observed_at": observed_at.isoformat(timespec="seconds"),
            "first_run": first_run,
            "counts": {src: len(recs) for src, (recs, _w) in fetched.items()},
            "event_counts": count_kinds(run_events),
            "article_gate": "NOT_EVALUATED",
            "model_calls": 0,
        },
        "records": records,
        "events": events,
    }
    return new_state, run_events


def count_kinds(events):
    counts = {}
    for item in events:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    return counts


def line(item):
    tags = " · ".join(item.get("topics") or [])
    head = f"- [{item['title']}]({item['url']}) — {item.get('dept') or '부서 미상'}, {item.get('posted') or '날짜 미상'}"
    if tags:
        head += f" `{tags}`"
    extra = []
    if item.get("old_title"):
        extra.append(f"  - 이전 제목: {item['old_title']}")
    if item.get("prior_refs"):
        refs = ", ".join(f"제{r['no']}호" + (f"({r['date']})" if r.get("date") else "") for r in item["prior_refs"])
        extra.append(f"  - 본문이 가리키는 앞선 공고: {refs}")
    if item["kind"] == "TEXT_CHANGED" and item.get("old_summary"):
        extra.append(f"  - 이전 본문 앞부분: {item['old_summary'][:160]}")
        extra.append(f"  - 현재 본문 앞부분: {item.get('summary', '')[:160]}")
    elif item.get("summary") and item.get("renotice"):
        extra.append(f"  - 본문 앞부분: {item['summary'][:200]}")
    return "\n".join([head, *extra])


def render_digest(state, observed_at):
    since = (observed_at - timedelta(days=DIGEST_DAYS)).isoformat(timespec="seconds")
    recent = [e for e in state["events"] if e["observed_at"] >= since]
    last = state["last_run"]
    seen = set()
    unique = []
    for item in sorted(recent, key=lambda e: e["observed_at"], reverse=True):
        mark = (item["kind"], item["key"])
        if mark not in seen:
            seen.add(mark)
            unique.append(item)
    sections = [
        ("사라진 공고", lambda e: e["kind"] == "DISAPPEARED" and not e["noise"],
         "관측 범위 안에 있던 공고가 목록에서 빠졌습니다. 삭제·철회·오류 정정 여부를 담당 부서에 확인해야 합니다."),
        ("제목·본문이 바뀐 공고", lambda e: e["kind"] in ("TITLE_CHANGED", "TEXT_CHANGED") and not e["noise"],
         "이미 게시된 공고가 수정됐습니다. 무엇이 바뀌었는지 원문과 첨부를 대조해야 합니다."),
        ("재열람·재공람·정정 (계획이 한 번 바뀐 것)", lambda e: e["kind"] == "NEW" and e["renotice"],
         "심의·의견 반영으로 계획안이 고쳐져 다시 공고된 것입니다. 앞선 공고와 무엇이 달라졌는지가 질문입니다."),
        ("주제어에 걸린 새 공고", lambda e: e["kind"] == "NEW" and not e["renotice"] and strong(e) and not e["noise"] and not e.get("sanction"),
         "제목·본문에 감시 주제어(철회·모아타운·정비·임대·용적률·토지거래·요금 등)가 있는 새 공고입니다."),
    ]
    out = [
        "# 서울 고시·공고 변경 감시 (최근 7일)",
        "",
        f"- 마지막 관측: {last['observed_at']} · 누적 실행 {state['runs']}회",
        f"- 관측 범위: 서울시 고시공고 최근 {SEOUL_PAGES * SEOUL_PER_PAGE}건, 도시관리계획 열람공고 최근 {URBAN_LOOKBACK_DAYS}일",
        f"- 이번 실행 수집: {json.dumps(last['counts'], ensure_ascii=False)} · 이번 실행 변화: {json.dumps(last['event_counts'], ensure_ascii=False)}",
        "- 이 목록은 취재 단서이며 기사 후보 판정이 아닙니다. 모델 호출 없이 규칙으로만 만듭니다.",
    ]
    for source, error in (last.get("failures") or {}).items():
        out.append(f"- 접속 실패: {source} ({error[:80]}). 이 출처는 직전 상태를 유지했고 변화 감지를 건너뛰었습니다.")
    if last.get("first_run"):
        out.append("- 첫 실행이라 기준선만 잡았습니다. 사라진 공고·수정 감지는 다음 실행부터 나옵니다.")
    for title, predicate, note in sections:
        items = [e for e in unique if predicate(e)]
        out += ["", f"## {title} ({len(items)}건)", "", f"_{note}_", ""]
        out += [line(e) for e in items[:40]] or ["- 없음"]
        if len(items) > 40:
            out.append(f"- 외 {len(items) - 40}건은 state_latest.json에 있습니다.")
    routine = sum(1 for e in unique if e["kind"] == "NEW" and (e["noise"] or not strong(e)) and not e["renotice"])
    out += ["", f"_주제어가 없거나 일상 행정 공고로 분류한 새 공고 {routine}건은 목록에서 생략했습니다._", ""]
    return "\n".join(out)


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=0, sort_keys=True) + "\n",
                    encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=STATE)
    args = parser.parse_args(argv)
    observed_at = now_kst().replace(microsecond=0)
    fetched, failures = {}, {}
    try:
        seoul = fetch_seoul()
        fetched["SEOUL_NOTICE"] = (seoul, window_of(seoul))
    except Exception as exc:  # this source keeps its previous records
        failures["SEOUL_NOTICE"] = f"{type(exc).__name__}: {exc}"[:300]
    try:
        urban, begin = fetch_urban(observed_at.date())
        safe = (date.fromisoformat(begin) + timedelta(days=7)).isoformat()
        fetched["URBAN_READING"] = (urban, {"safe_begin": safe})
    except Exception as exc:
        failures["URBAN_READING"] = f"{type(exc).__name__}: {exc}"[:300]
    if failures:
        write_json(FAILURE, {"observed_at": observed_at.isoformat(), "errors": failures})
        print(f"source access failed, previous records kept: {failures}", file=sys.stderr)
    if not fetched:
        return 1
    state = load_state(args.state)
    new_state, run_events = merge(state, fetched, observed_at)
    new_state["last_run"]["failures"] = failures
    write_json(args.state, new_state)
    DIGEST.write_text(render_digest(new_state, observed_at), encoding="utf-8")
    print(json.dumps(new_state["last_run"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
