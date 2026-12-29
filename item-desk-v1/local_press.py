"""Seoul local newspapers: headline, link and, where robots.txt allows, one telling passage (no model call).

Public RSS feeds only. The Naver news search returned none of the papers without
a feed (2026-12-28), so those are listed as not read. Hand-out headlines (awards,
donations, visits, bills passed) are dropped, because they rarely carry a change
on the street.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
KST = ZoneInfo("Asia/Seoul")
DAYS = 7
LIMIT = 60
SEEN_LIMIT = 4000
DISTRICTS = ("종로구 중구 용산구 성동구 광진구 동대문구 중랑구 성북구 강북구 도봉구 노원구 은평구 서대문구 마포구 양천구 강서구 "
             "구로구 금천구 영등포구 동작구 관악구 서초구 강남구 송파구 강동구").split()
# 동정·홍보 기사 제목에 흔한 말
HANDOUT = ("수상", "표창", "감사패", "업무협약", "MOU", "기탁", "후원금", "성금", "전달식", "나눔", "위촉", "취임", "이임", "참석", "방문해",
           "선포", "송년", "신년사", "신년회", "축사", "격려", "봉사", "우수기관", "최우수", "대상 받", "대상 수", "공모 선정", "간담회",
           "위문", "동정", "인사발령", "칼럼", "기고", "사설", "인터뷰", "부고", "포토", "팬카페", "평가대회", "평가보고", "성과공유", "발의", "재인증", "특강", "카운트다운",
           "특교", "개인전", "전시", "공연", "논평", "성명", "우수의원", "우수등급", "의정활동", "성황리", "컨퍼런스", "설명회", "아카데미")
# 거리의 변화를 말하는 낱말. 앞에 놓기 위한 것이지 거르는 조건은 아니다.
CHANGE = ("주민 반발", "반대", "갈등", "논란", "늘어", "급증", "급감", "줄어", "사라", "폐업", "공실", "빈집", "문 닫", "폐교", "이전", "철거",
          "입주", "재개발", "재건축", "민원", "몰려", "몰린", "우려", "불편", "떠나", "바뀌", "변신", "개통", "중단", "지연", "위험", "의혹", "특혜", "급등", "빠져나", "비어")


def text_of(value):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", value or "")).strip()


def when(value):
    value = text_of(value)
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            moment = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=KST)).astimezone(KST).date()


def parse_feed(raw):
    rows = []
    for item in ET.fromstring(raw.strip()).iter("item"):
        get = {child.tag.rsplit("}", 1)[-1]: child.text for child in item}
        rows.append({"title": text_of(get.get("title")), "link": text_of(get.get("link")),
                     "date": when(get.get("pubDate") or get.get("date"))})
    return rows


def host_of(link):
    return (urlparse(link).hostname or "").lower()


def press_items(found, seen, today, clean, digest, days=DAYS):
    """found: [(paper, row)]. Returns items and the new keys to remember."""
    items, keys, known, titles = [], [], set(seen), set()
    floor = today - timedelta(days=days)
    for paper, row in found:
        title = clean(row["title"], 120)
        key = digest(re.sub(r"^www\.", "", host_of(row["link"])) + urlparse(row["link"]).path + (urlparse(row["link"]).query or ""))
        if len(title) < 8 or not row["date"] or not floor <= row["date"] <= today:
            continue
        if key in known or title in titles or any(word in title for word in HANDOUT):
            continue
        known.add(key)
        titles.add(title)
        keys.append(key)
        area = next((d for d in DISTRICTS if re.search(rf"(?<![가-힣]){d}", title)), None) or paper.get("area")
        items.append({"id": f"PRESS|{key}", "source": "PRESS", "title": title, "date": row["date"].isoformat(),
                      "url": row["link"], "text": area or "", "channel": paper["name"],
                      "change_words": sum(word in title for word in CHANGE)})
    items.sort(key=lambda i: (min(i["change_words"], 2), i["date"]), reverse=True)
    return items, keys


def collect_press(state, clean, digest):  # pragma: no cover - network
    papers = json.loads((BASE / "press_sources.json").read_text("utf-8"))["papers"]
    found, failed, read = [], [], 0
    for paper in papers:
        if not paper.get("feed"):
            continue
        try:
            with urlopen(Request(paper["feed"], headers={"User-Agent": "NewsItemRadarReadOnlyPilot/1.0"}), timeout=15) as resp:
                rows = parse_feed(resp.read(2_000_000))
            found += [(paper, row) for row in rows]
            read += bool(rows)
        except Exception as exc:  # one paper must not drop the others
            failed.append(f"{paper['name']}({getattr(exc, 'code', type(exc).__name__)})")
    if not found:
        raise RuntimeError("no local paper could be read: " + ", ".join(failed[:5]))
    items, keys = press_items(found, state.get("press_seen", []), datetime.now(KST).date(), clean, digest)
    state["press_seen"] = (state.get("press_seen", []) + keys)[-SEEN_LIMIT:]
    from bodies import read_articles
    report = read_articles(items)
    # 본문에서 '안 된다고 했는데 계속되는 곳'이 나온 기사를 앞에 둔다
    items.sort(key=lambda i: i.get("story_score", 0), reverse=True)
    found_in = sum(bool(i.get("passages")) for i in items)
    items = items[:LIMIT]
    note = f"RSS {read}개 신문, RSS가 없어 못 읽는 신문 {sum(not p.get('feed') for p in papers)}개 · 본문 {report['read']}건 읽어 {found_in}건에서 대목 찾음"
    for label, names in (("robots로 본문 못 읽음", report["blocked"]), ("본문 접속 실패", report["failed"]), ("본문 위치 못 찾음", report["unparsed"])):
        if names:
            note += f" · {label}: {', '.join(sorted(names))}"
    return items, note + (f" · 실패: {', '.join(failed[:6])}" if failed else "")
