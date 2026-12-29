#!/usr/bin/env python3
"""Collect the viewpoints that council minutes lack (no model call).

Citizens: Eungdapso complaint statistics and published complaint cases, plus
community post titles from the official Naver search API and the YouTube ledger
another workflow already keeps. Watchdog: Seoul audit result reports. Also the
decided urban-planning notices of Seoul on the national land-use portal.

Each source is fetched on its own. A failure is recorded in the result and
never hides the other sources. Community posts are leads only: titles are
kept, authors and body snippets are not, and contact details are removed.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(__file__).resolve().parent
OUT = BASE / "output"
STATE = OUT / "views_state.json"
KST = ZoneInfo("Asia/Seoul")
AUDIT_LIMIT = 20
AUDIT_PDF_PER_RUN = 6
AUDIT_ATTEMPTS = 3
COMMUNITY_PER_QUERY = 8
AUDIT_BODY_DAYS = 3  # 전문에서 찾은 대목을 며칠 동안 보여 줄지
COMMUNITY_KINDS = {"cafearticle": "네이버 카페", "kin": "네이버 지식iN"}
SEEN_LIMIT = 6000
AD_TERMS = ("분양", "상담", "할인", "이벤트", "모집", "추천업체", "견적", "최저가", "무료체험", "매물", "협찬",
            "대출", "렌탈", "공동구매", "홍보", "양도", "매매", "뉴스레터", "입주 예정", "특가", "경매",
            "풀옵션", "역세권", "변호사", "공인중개", "가이드", "총정리", "요양병원 -", "시험 일정", "당첨자", "갭투자", "[보증금", ">>")
OTHER_REGIONS = ("부산", "대구", "인천", "광주", "대전", "울산", "세종", "제주", "경기", "강원", "충북", "충남", "충청", "전북",
                 "전남", "전라", "경북", "경남", "경상", "수원", "용인", "고양", "성남", "부천", "안산", "안양", "남양주", "화성",
                 "평택", "의정부", "김포", "파주", "광명", "하남", "오산", "천안", "청주", "전주", "포항", "창원", "영종도")
LANDUSE_URL = "https://www.eum.go.kr/web/gs/gv/gvGosiList.jsp"
LANDUSE_DAYS = 30
CONTACT = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?<!\d)0\d{1,2}[-. )]?\d{3,4}[-. ]?\d{4}(?!\d)")


def clean(text, limit=160):
    text = html.unescape(re.sub(r"<[^>]+>", "", text or ""))
    return CONTACT.sub("[삭제]", re.sub(r"\s+", " ", text)).strip()[:limit]


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def empty_state():
    return {"schema": 1, "audits": {}, "community_seen": [], "community_runs": 0, "press_seen": []}


# --- 감사 결과 -----------------------------------------------------------

def audit_turns(records, known, today):
    """Reports to open now: unread bodies first, then those read within the last days."""
    fresh, again = [], []
    for rec in records:
        saved = known.get(rec["source_record_id"], {})
        if not saved.get("body_read"):
            if saved.get("body_tries", 0) < AUDIT_ATTEMPTS:
                fresh.append(rec)
        elif (today - date.fromisoformat(saved["body_read"])).days < AUDIT_BODY_DAYS:
            again.append(rec)
    return (fresh + again)[:AUDIT_PDF_PER_RUN]


def audit_items(records, known, passages=None):
    items = []
    for rec in records:
        saved = known.get(rec["source_record_id"], {})
        findings = saved.get("findings", [])
        items.append({"id": f"AUDIT|{rec['source_record_id']}", "source": "AUDIT", "title": rec["title"],
                      "date": rec["published_at"], "url": rec["detail_url"].split("?")[0],
                      "text": " / ".join(findings), "detail_status": saved.get("status", "NOT_READ"),
                      "passages": (passages or {}).get(rec["source_record_id"], [])})
    return items


def collect_audits(state):  # pragma: no cover - network
    sys.path.insert(0, str(ROOT / "source-onboarding-v1"))
    from collect_l1_batch import fetch_html, parse_audit
    from interpret_audit_l3 import (extract_pdf_text, fetch_pdf, find_pdf_attachment, issue_evidence_text,
                                    ranked_finding_titles, summary_window)
    registry = json.loads((ROOT / "source-onboarding-v1" / "source_maturity_registry.json").read_text("utf-8"))
    url = next(s["official_url"] for s in registry["sources"] if s["source_id"] == "seoul_audit_results")
    status, page, diag = fetch_html(url)
    if not page:
        raise RuntimeError(f"audit list {status} {diag.get('error_code')}")
    records, _ = parse_audit(page, url, datetime.now(KST).isoformat(timespec="seconds"))
    if not records:
        raise RuntimeError("audit list parsed 0 rows")
    from bodies import audit_passages, pdf_text
    known, passages, unread = state["audits"], {}, 0
    today = datetime.now(KST).date()
    for rec in audit_turns(records[:AUDIT_LIMIT], known, today):
        saved = known.get(rec["source_record_id"], {"attempts": 0})
        findings, outcome = [], "DETAIL_FAILED"
        _, detail, _ = fetch_html(rec["detail_url"])
        pdf_url = find_pdf_attachment(detail, rec["detail_url"]) if detail else None
        if detail and not pdf_url:
            outcome = "NO_PDF"
        elif pdf_url:
            _, raw, _ = fetch_pdf(pdf_url)
            if raw:
                try:
                    passages[rec["source_record_id"]] = [clean(p, 440) for p in audit_passages(pdf_text(raw))]
                except Exception:  # 표지만 읽히는 보고서도 있다
                    unread += 1
            text = extract_pdf_text(raw)[1] if raw else None
            window = summary_window(text)[0] if text else ""
            findings = [clean(f, 120) for f in ranked_finding_titles(issue_evidence_text(window), limit=12)]
            outcome = "READ" if findings else "NO_FINDING_TABLE"
        if saved.get("status") == "READ" and not findings:
            outcome, findings = "READ", saved["findings"]
        got = rec["source_record_id"] in passages
        known[rec["source_record_id"]] = {
            "status": outcome, "attempts": saved["attempts"] + 1, "findings": findings,
            "body_tries": saved.get("body_tries", 0) + (not got),
            "body_read": saved.get("body_read") or (today.isoformat() if got else None)}
    listed = {rec["source_record_id"] for rec in records}
    state["audits"] = {k: v for k, v in known.items() if k in listed}
    waiting = sum(not v.get("body_read") for v in state["audits"].values()) + sum(
        r["source_record_id"] not in state["audits"] for r in records[:AUDIT_LIMIT])
    note = f"이번에 전문 {len(passages)}건 검색, 아직 전문을 못 본 보고서 {waiting}건" + (f" · 실패 {unread}건" if unread else "")
    return audit_items(records[:AUDIT_LIMIT], state["audits"], passages), note


# --- 도시계획 결정 고시 (토지이음) -----------------------------------------

LANDUSE_ROW = re.compile(
    r'<td class="mb">\s*(20\d{2}-\d{2}-\d{2})\s*</td>\s*<td class="left mb" title="([^"]*)">.*?'
    r"gvGosiDet\.jsp\?seq=(\d+)[^>]*>\s*(\[[^\]]+\])?\s*(.*?)<.*?<td class=\"left mb\" title=\"([^\"]*)\"", re.S)


def landuse_items(page, today, days=LANDUSE_DAYS):
    floor, items = (today - timedelta(days=days)).isoformat(), {}
    for when, number, seq, kind, title, agency in LANDUSE_ROW.findall(page):
        if not agency.startswith("서울특별시") or when < floor:
            continue
        items[seq] = {"id": f"LANDUSE|{seq}", "source": "LANDUSE", "title": clean(title, 220), "date": when,
                      "url": f"https://www.eum.go.kr/web/gs/gv/gvGosiDet.jsp?seq={seq}",
                      "text": " · ".join(filter(None, [kind.strip("[]"), clean(number), clean(agency)]))}
    return list(items.values())


def collect_landuse(_state):  # pragma: no cover - network
    today = datetime.now(KST).date()
    # 서울 목록을 최신순으로 받아 날짜는 여기서 거른다.
    form = urlencode({"select2": "1100000000", "listSize": 50, "pageNo": 1})
    req = Request(LANDUSE_URL, data=form.encode(), headers={"User-Agent": "NewsItemRadarReadOnlyPilot/1.0"})
    with urlopen(req, timeout=25) as resp:
        page = resp.read(2_000_000).decode("cp949", errors="replace")
    if not LANDUSE_ROW.search(page):
        raise RuntimeError("land-use notice list parsed 0 rows")
    return landuse_items(page, today)


# --- 민원 ----------------------------------------------------------------

def complaint_stat_items(stats_state):
    """Compare the newest 30-day window with one that does not overlap it."""
    snaps = stats_state.get("snapshots", [])
    if not snaps:
        return []
    now = snaps[-1]
    cutoff = (date.fromisoformat(now["reference_date"]) - timedelta(days=30)).isoformat()
    earlier = [s for s in snaps[:-1] if s["reference_date"] <= cutoff]
    base = earlier[-1] if earlier else None
    period = f"{now['period_start']}~{now['period_end']}"
    text = [f"30일 접수 {now['rolling_total']:,}건"]
    for field, label in (("topics", "분야"), ("districts", "처리 자치구")):
        top = sorted(now[field].items(), key=lambda kv: -kv[1])[:6]
        text.append(f"{label}: " + ", ".join(f"{k} {v:,}" for k, v in top))
    if base:
        text.append(f"비교 기간 {base['period_start']}~{base['period_end']} 접수 {base['rolling_total']:,}건")
        moves = sorted(((now["districts"][d] - base["districts"].get(d, 0), d) for d in now["districts"]),
                       key=lambda m: -abs(m[0]))[:5]
        text.append("자치구 변화: " + ", ".join(f"{d} {delta:+,}" for delta, d in moves))
        text.append("분야 변화: " + ", ".join(
            f"{t} {now['topics'][t] - base['topics'].get(t, 0):+,}" for t in now["topics"]))
        text.append("계절 차이일 수 있어 전년 같은 기간 확인 필요")
    return [{"id": f"COMPLAINT_STAT|{now['reference_date']}", "source": "COMPLAINT_STAT",
             "title": f"응답소 민원 접수 통계 {period}", "date": now["reference_date"], "url": now["source_url"],
             "text": " · ".join(text)}]


def collect_complaint_stats(_state):  # pragma: no cover - reads the file its own watch just wrote
    path = ROOT / "eungdapso-stats-pilot" / "output"
    data = json.loads((path / "state_latest.json").read_text("utf-8"))
    age = datetime.now(KST).date() - date.fromisoformat(data["snapshots"][-1]["reference_date"])
    if age.days > 2:
        raise RuntimeError(f"complaint statistics are {age.days} days old")
    return complaint_stat_items(data)


def collect_complaint_cases(_state):  # pragma: no cover - network
    sys.path.insert(0, str(ROOT / "community-signal-pilot"))
    import collect_public_complaints as cases
    listed = cases.parse_list(cases.fetch(cases.LIST_URL)[0], cases.SCAN_LIMIT)
    return [{"id": f"COMPLAINT_CASE|{row['case_id']}", "source": "COMPLAINT_CASE", "title": clean(row["title"]),
             "date": row.get("published_date") or row.get("applied_date"), "url": row["source_url"], "text": ""}
            for row in listed]


# --- SNS·커뮤니티 --------------------------------------------------------

def community_items(responses, seen, first_run=False):
    """responses: [(query row, kind, [api rows])]. Keeps titles only."""
    from disputes import PLACE, SEOUL
    seen_set, items, new_keys, titles = set(seen), [], [], Counter()
    per_query = Counter()
    for query, kind, rows in responses:
        for row in rows:
            title = clean(row.get("title"))
            key = digest(row.get("link", "") or title)
            if len(title) < 6 or key in seen_set or any(t in title for t in AD_TERMS + OTHER_REGIONS):
                continue
            if query.get("must") and not any(t in title for t in query["must"]):
                continue  # 검색 API가 본문만 스친 글까지 돌려준다
            if not (SEOUL.search(near := f"{title} {clean(row.get('description'), 400)}") and PLACE.search(near)):
                continue  # 장소 없는 글은 법률 상담과 홍보가 대부분이다. 본문은 여기서 보기만 하고 남기지 않는다
            if per_query[query["q"]] >= COMMUNITY_PER_QUERY:
                continue
            per_query[query["q"]] += 1
            seen_set.add(key)
            new_keys.append(key)
            titles[title] += 1
            if titles[title] > 1:  # 같은 제목을 여러 카페에 뿌린 글
                continue
            items.append({"id": f"COMMUNITY|{key}", "source": "COMMUNITY", "title": title, "date": None,
                          "url": row.get("link", ""), "text": "", "channel": COMMUNITY_KINDS[kind],
                          "query": query["q"], "query_theme": query.get("theme"), "baseline": first_run})
    return items, new_keys


def collect_community(state):  # pragma: no cover - network
    cid, secret = os.getenv("NAVER_CLIENT_ID", ""), os.getenv("NAVER_CLIENT_SECRET", "")
    if not cid or not secret:
        raise RuntimeError("NAVER search credentials missing")
    queries = json.loads((BASE / "community_queries.json").read_text("utf-8"))["queries"]
    responses, errors = [], []
    for query in queries:
        for kind in COMMUNITY_KINDS:
            url = f"https://openapi.naver.com/v1/search/{kind}.json?" + urlencode(
                {"query": query["q"], "display": 50, "sort": "date"})
            req = Request(url, headers={"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": secret})
            try:
                with urlopen(req, timeout=15) as resp:
                    responses.append((query, kind, json.loads(resp.read())["items"]))
            except Exception as exc:  # one failed query must not drop the others
                errors.append(f"{kind}:{getattr(exc, 'code', type(exc).__name__)}")
    if not responses:
        raise RuntimeError("community search failed " + ",".join(sorted(set(errors))))
    items, keys = community_items(responses, state["community_seen"], state["community_runs"] == 0)
    state["community_seen"] = (state["community_seen"] + keys)[-SEEN_LIMIT:]
    state["community_runs"] += 1
    return items


def youtube_items(ledger, today, days=14, limit=5):
    """Ledger videos that name a place in Seoul and a dispute; daily-life vlogs are left out."""
    from disputes import DISPUTE
    rows = []
    for row in ledger:
        published = (row.get("published_at") or "")[:10]
        if not row.get("seoul_place_terms") or not DISPUTE.search(row.get("title") or "") or published < (today - timedelta(days=days)).isoformat():
            continue
        rows.append(row)
    rows.sort(key=lambda r: -(r.get("views") or 0))
    return [{"id": f"YOUTUBE|{r['id']}", "source": "YOUTUBE", "title": clean(r["title"]),
             "date": r["published_at"][:10], "url": r["url"], "text": "", "channel": clean(r.get("channel"), 60),
             "views": r.get("views")} for r in rows[:limit]]


def collect_youtube(_state):  # pragma: no cover - file read
    ledger = json.loads((ROOT / "interest-radar-v2" / "output" / "youtube_signal_ledger_v2_1.json").read_text("utf-8"))
    today = datetime.now(KST).date()
    if max(r["observed_last"][:10] for r in ledger) < (today - timedelta(days=3)).isoformat():
        raise RuntimeError("YouTube ledger has not been updated for 3 days")
    kept = youtube_items(ledger, today)
    from disputes import collect_videos
    try:
        found, note = collect_videos(clean)
    except RuntimeError as exc:
        found, note = [], clean(str(exc), 120)
    ids = {i["id"] for i in found}
    return found + [i for i in kept if i["id"] not in ids], note


def collect_sanction_notices(_state):  # pragma: no cover - network
    from sanctions import collect_sanctions
    notice = json.loads((ROOT / "notice-watch-pilot" / "output" / "state_latest.json").read_text("utf-8"))
    return collect_sanctions(notice, datetime.now(KST).date())


def collect_ruling_reports(_state):  # pragma: no cover - network
    from disputes import collect_rulings
    return collect_rulings(datetime.now(KST).date(), clean, digest)


def collect_local_press(state):  # pragma: no cover - network
    from local_press import collect_press
    return collect_press(state, clean, digest)


def collect_population(_state):  # pragma: no cover - reads the file its own step just wrote
    from population_change import STATE as path, population_items
    state = json.loads(path.read_text("utf-8"))
    note = f"{state['month'][:4]}년 {int(state['month'][4:])}월 자료, 매달 6일쯤 갱신"
    return population_items(state), note


def collect_stores(_state):  # pragma: no cover - reads the file its own step just wrote
    from store_change import STATE as path, store_items
    state = json.loads(path.read_text("utf-8"))
    return store_items(state), f"{state['quarter'][:4]}년 {int(state['quarter'][5:7])}월 기준, 분기마다 갱신"


def collect_plans(_state):  # pragma: no cover - network
    from plan_watch import SHOW, collect
    items, newest, recent = collect(datetime.now(KST).date())
    return items, f"최근 {SHOW}일 등록 {recent}건 확인, 가장 최근 등록 {newest.isoformat()}, 고시에서 등록까지 보통 19일"


COLLECTORS = {"POPULATION": collect_population, "STORE": collect_stores, "AUDIT": collect_audits, "SANCTION": collect_sanction_notices, "RULING": collect_ruling_reports, "LANDUSE": collect_landuse, "PLAN": collect_plans,
              "COMPLAINT_STAT": collect_complaint_stats, "COMPLAINT_CASE": collect_complaint_cases,
              "PRESS": collect_local_press, "COMMUNITY": collect_community, "YOUTUBE": collect_youtube}


def run(state, collectors):
    items, report = [], {}
    for name, collector in collectors.items():
        try:
            rows = collector(state)
            rows, note = rows if isinstance(rows, tuple) else (rows, None)
            items += rows
            report[name] = {"status": "OK", "count": len(rows), **({"note": note} if note else {})}
        except Exception as exc:
            report[name] = {"status": "FAILED", "count": 0, "error": clean(f"{type(exc).__name__}: {exc}", 200)}
    return items, report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUT / "views_latest.json")
    args = parser.parse_args(argv)
    state = json.loads(STATE.read_text("utf-8")) if STATE.is_file() else empty_state()
    items, report = run(state, COLLECTORS)
    OUT.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"schema": 1, "observed_at": datetime.now(KST).isoformat(timespec="seconds"),
                                       "sources": report, "items": items}, ensure_ascii=False, indent=1), "utf-8")
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True) + "\n", "utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if any(r["status"] == "OK" for r in report.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
