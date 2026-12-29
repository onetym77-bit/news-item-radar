"""Search video and news for disputes at named places in Seoul (no model call).

Living-cost queries bring back vlogs. These queries start from the dispute itself and
keep a result only when it names a place in Seoul and says what is contested.
Results are leads: titles and links, plus the words that matched.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from local_press import DISTRICTS

VIDEO_QUERIES = ("서울 시장 상인 퇴거", "서울 상가 명도 강제집행", "서울 재개발 철거 세입자", "서울 공사 중단 방치 건물",
                 "서울 노점 철거 구청", "서울 주민 반대 구청", "서울 불법 건축물 이행강제금", "서울 상인회 갈등")
VIDEO_DAYS = 14
RULING_QUERIES = ("서울행정법원 구청 판결", "서울 구청 패소 판결", "서울 이행강제금 취소 소송", "서울 변상금 소송 구청",
                  "서울 공유재산 무단점유", "서울 사용허가 만료 상인 퇴거", "서울 기부채납 무상사용 만료", "서울 명도소송 구청 상인")
RULING_DAYS = 10
DISPUTE = re.compile(r"퇴거|철거|명도|강제\s?집행|이행강제금|변상금|무단\s?점유|공사\s?중단|방치|무허가|불법\s?(?:건축|증축|점용)|상인회|세입자|이주|"
                     r"반대|갈등|소송|판결|패소|승소|폐쇄|사용\s?금지|쫓겨|내쫓|기부채납|무상\s?사용|사용\s?허가|공유재산|유치권")
# 경매·투자 강의와 법률 상담 홍보
PROMO = re.compile(r"경매|투자|매물|낙찰|총정리|양성화|꿀팁|상담|변호사|법무|하나요|되나요|시세|부동산사전|실전|수강|언제까지")
COURT = re.compile(r"판결|패소|승소|법원|항소|대법|소송|선고|변상금|공유재산|무단\s?점유|기부채납|무상\s?사용|사용\s?허가|명도")
STEM = "|".join(d[:-1] if len(d) > 2 else d for d in DISTRICTS)
PLACE = re.compile(rf"(?<![가-힣])(?:{'|'.join(DISTRICTS)})|서울\s?[가-힣]{{2,6}}(?:동|역|시장)(?![가-힣])|"
                   rf"(?<![가-힣])(?:{STEM})(?:역|시장|구청)|(?<![가-힣])(?!전통시장|재래시장|수산시장|부동산시장|주택시장|지하상가|정비구역|정비예정구역|[가-힣]*(?:거래|허가|개발|건축|예정|투자|노동|금융)[가-힣]*(?:시장|구역|상가))[가-힣]{{2,6}}(?:시장|상가|구역)(?=[\s,.에의은는이가을를·]|$)")
SEOUL = re.compile(r"서울|" + "|".join(d for d in DISTRICTS if d not in ("중구", "강서구")))


def place_and_dispute(text):
    """(places, dispute words) or None. Needs Seoul, a place smaller than the city, and a dispute."""
    places = sorted(set(m.strip() for m in PLACE.findall(text)))
    words = sorted(set(re.sub(r"\s", "", m) for m in DISPUTE.findall(text)))
    return (places[:4], words[:5]) if SEOUL.search(text) and places and words else None


def video_items(rows, clean, limit=12):
    """rows: YouTube videos.list items with the full description."""
    items = {}
    for row in rows:
        info = row["snippet"]
        title, body = clean(info["title"]), clean(info.get("description"), 3000)
        hit = place_and_dispute(f"{title} {body}")
        if not hit or PROMO.search(title) or not DISPUTE.search(title + body[:300]) or not (PLACE.search(title) or PLACE.search(body[:300])):
            continue
        items[row["id"]] = {"id": f"YOUTUBE|{row['id']}", "source": "YOUTUBE", "title": title, "date": info["publishedAt"][:10],
                            "url": f"https://www.youtube.com/watch?v={row['id']}", "channel": clean(info.get("channelTitle"), 60),
                            "text": f"{', '.join(hit[0])} · {', '.join(hit[1])}", "views": int(row.get("statistics", {}).get("viewCount", 0))}
    return sorted(items.values(), key=lambda i: -i["views"])[:limit]


def get_json(url, headers=None):  # pragma: no cover - network
    with urlopen(Request(url, headers=headers or {}), timeout=20) as resp:
        return json.loads(resp.read())


def collect_videos(clean):  # pragma: no cover - network
    key = os.getenv("YOUTUBE_API_KEY", "")
    if not key:
        raise RuntimeError("YouTube key missing")
    since = (datetime.now(timezone.utc) - timedelta(days=VIDEO_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ids, errors = [], 0
    for query in VIDEO_QUERIES:
        try:
            found = get_json("https://www.googleapis.com/youtube/v3/search?" + urlencode(
                {"key": key, "part": "id", "q": query, "type": "video", "regionCode": "KR", "relevanceLanguage": "ko",
                 "publishedAfter": since, "maxResults": 50}))
            ids += [i["id"]["videoId"] for i in found.get("items", []) if i["id"].get("videoId")]
        except Exception:  # 주소에 키가 들어 있어 오류 문구를 남기지 않는다
            errors += 1
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise RuntimeError(f"YouTube dispute search returned nothing ({errors} errors)")
    rows = []
    for at in range(0, len(ids), 50):
        try:
            rows += get_json("https://www.googleapis.com/youtube/v3/videos?" + urlencode(
                {"key": key, "part": "snippet,statistics", "id": ",".join(ids[at:at + 50])}))["items"]
        except Exception:
            errors += 1
    items = video_items(rows, clean)
    return items, f"분쟁 검색 영상 {len(rows)}개 중 서울의 장소와 다툼이 함께 나온 {len(items)}개" + (f" · 실패 {errors}회" if errors else "")


def ruling_items(rows, today, clean, digest, limit=30):
    """rows: Naver news API items. Reports about rulings and public property, as leads to the ruling itself."""
    items, titles = {}, set()
    for row in rows:
        try:
            when = parsedate_to_datetime(row["pubDate"]).date()
        except (KeyError, TypeError, ValueError):
            continue
        title, text = clean(row.get("title"), 140), clean(row.get("description"), 220)
        hit = place_and_dispute(f"{title} {text}")
        mark = re.sub(r"\W", "", title)[:18]
        if when < today - timedelta(days=RULING_DAYS) or not hit or not COURT.search(f"{title} {text}") or mark in titles:
            continue
        titles.add(mark)
        url = row.get("originallink") or row.get("link", "")
        items[url] = {"id": f"RULING|{digest(url)}", "source": "RULING", "title": title, "date": when.isoformat(), "url": url, "text": text}
    return sorted(items.values(), key=lambda i: i["date"], reverse=True)[:limit]


def collect_rulings(today, clean, digest):  # pragma: no cover - network
    cid, secret = os.getenv("NAVER_CLIENT_ID", ""), os.getenv("NAVER_CLIENT_SECRET", "")
    if not cid or not secret:
        raise RuntimeError("NAVER search credentials missing")
    rows, errors = [], 0
    for query, sort in [(q, s) for q in RULING_QUERIES for s in ("date", "sim")]:
        try:
            rows += get_json("https://openapi.naver.com/v1/search/news.json?" + urlencode({"query": query, "display": 60, "sort": sort}),
                             {"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": secret})["items"]
        except Exception:
            errors += 1
    if not rows:
        raise RuntimeError(f"ruling search returned nothing ({errors} errors)")
    return ruling_items(rows, today, clean, digest), f"최근 {RULING_DAYS}일 기사 {len(rows)}건에서 고름, 판결문이 아니라 보도" + (f" · 실패 {errors}회" if errors else "")
