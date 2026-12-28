#!/usr/bin/env python3
"""Which trades crowded into or left a Seoul neighbourhood in a year (no model call).

소상공인시장진흥공단 상가(상권)정보 lists every shop with trade and address once
a quarter, and the portal keeps the past quarters. When a new quarter appears
this compares it with the quarter one year earlier and the one just before.

A higher count can also come from relabelled shops, so each row says how many
shops are new to the list and how many only changed trade. Only the picked
rows are kept. If the portal asks for its captcha the run stops there.
"""
from __future__ import annotations

import csv
import io
import json
import re
import sys
import tempfile
import time
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
STATE = BASE / "output" / "store_state.json"
KST = ZoneInfo("Asia/Seoul")
SITE = "https://www.data.go.kr"
PK = "15083033"
PAGE = f"{SITE}/data/{PK}/fileData.do"
TOP_PLACES, TOP_LOST, TOP_TRADES = 18, 8, 8
PER_TRADE = 4  # 한 업종이 목록을 다 차지하지 않게
# 사무실로 등록하는 업종은 거리의 변화가 아니어서 동네 비교에서 뺀다.
OFFICE = re.compile(r"컨설팅|광고|대행|디자인|번역|통역|변호사|법무|세무|회계|변리|노무|감정|소프트웨어|경영|연구|엔지니어링|기술 서비스|"
                    r"부동산|청소업|임대|건축|측량|사무|고용|경비|여행사|손해사정|교육지원|그 외 기타|사진 촬영")
# 자료의 '펜션'에는 서울의 민박·게스트하우스가 들어 있다.
RENAME = {"펜션": "펜션·민박(소규모 숙소)"}


def http(url, form=None, timeout=60):  # pragma: no cover - network
    data = urlencode(form).encode() if form else None
    return urlopen(Request(url, data=data, headers={"User-Agent": "NewsItemRadarReadOnlyPilot/1.0", "Referer": PAGE}), timeout=timeout)


def fetch(url, form=None, tries=5):  # pragma: no cover - network
    for attempt in range(tries):  # 포털이 연결을 자주 끊는다
        try:
            with http(url, form) as resp:
                body = resp.read()
            if body:
                return body.decode("utf-8", errors="replace")
        except OSError:
            if attempt == tries - 1:
                raise
        time.sleep(3 * (attempt + 1))
    raise RuntimeError("empty answer from the data portal")


def file_day(name):
    match = re.search(r"_(20\d{6})", name or "")
    return datetime.strptime(match.group(1), "%Y%m%d").date() if match else None


def parse_history(page):
    rows = []
    for uddi, name in re.findall(r'data-public-pk="(uddi:[^"]+)"[^>]*>\s*([^<]*?)\s*<', page):
        if file_day(name):
            rows.append((file_day(name), uddi))
    return sorted(rows, reverse=True)


def choose(latest, history):
    """(previous quarter, one year earlier). The year match may be off by 45 days."""
    past = [row for row in history if row[0] < latest]
    if not past:
        raise RuntimeError("no past quarter listed")
    goal = date(latest.year - 1, latest.month, min(latest.day, 28))
    year = min(past, key=lambda row: abs((row[0] - goal).days))
    if abs((year[0] - goal).days) > 45:
        raise RuntimeError("no quarter from one year earlier")
    return past[0], year


def detail(uddi):  # pragma: no cover - network
    info = json.loads(fetch(f"{SITE}/tcs/dss/selectFileDataDownload.do", {
        "publicDataPk": PK, "publicDataDetailPk": uddi, "atchFileId": "", "fileDetailSn": "1", "publicDataTyCode": "PR0051"}))
    if not info.get("status") or not info.get("atchFileId"):
        raise RuntimeError("the portal gave no file")
    return file_day(info["dataSetFileDetailInfo"]["dataNm"]), info["atchFileId"]


def seoul_member(archive):
    for info in archive.infolist():
        names = [info.filename]
        try:
            names.append(info.filename.encode("cp437").decode("cp949"))
        except UnicodeError:
            pass
        if any("_서울_" in name and name.endswith(".csv") for name in names):
            return info
    raise RuntimeError("no Seoul file in the archive")


def brand(name):
    name = re.sub(r"[\s()㈜]", "", name).upper()
    for korean, latin in (("지에스25", "GS25"), ("씨유", "CU")):
        name = name.replace(korean, latin)
    return name[:4]


def read_shops(path):
    """{shop id: (dong, trade, name, address, road)}

    The list repeats some shops at one address under slightly different names
    ("GS25…점" and "지에스25…점"). They count once, or a clean-up of the list
    would look like closures.
    """
    shops, seen = {}, set()
    with zipfile.ZipFile(path) as archive, archive.open(seoul_member(archive)) as raw:
        for row in csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace")):
            same = (row["상권업종소분류명"], row["도로명주소"], brand(row["상호명"]))
            if row["도로명주소"] and same in seen:
                continue
            seen.add(same)
            shops[row["상가업소번호"]] = (f"{row['시군구명']} {row['행정동명']}", row["상권업종소분류명"], row["상호명"],
                                     row["도로명주소"], row["도로명"].split(" ")[-1])
    if len(shops) < 1000:
        raise RuntimeError(f"only {len(shops)} shops read")
    return shops


def download(file_id, folder):  # pragma: no cover - network
    limit = json.loads(fetch(f"{SITE}/cmm/cmm/check-limit.json", {"atchFileId": file_id, "fileDetailSn": "1"}))
    if limit.get("needCaptcha"):
        raise RuntimeError("the portal asks for a captcha, so the file was not taken")
    path = Path(folder) / f"{file_id}.zip"
    for attempt in range(4):
        try:
            with http(f"{SITE}/cmm/cmm/fileDownload.do?atchFileId={file_id}&fileDetailSn=1", timeout=120) as resp, path.open("wb") as out:
                while chunk := resp.read(1 << 20):
                    out.write(chunk)
            with zipfile.ZipFile(path) as archive:
                seoul_member(archive)
            return path
        except (OSError, zipfile.BadZipFile):
            if attempt == 3:
                raise
            time.sleep(10 * (attempt + 1))


def compare(then, before, now):
    count = {n: Counter(s[1] for s in shops.values()) for n, shops in (("then", then), ("before", before), ("now", now))}
    trades = []
    for trade, after in count["now"].items():
        base = count["then"][trade]
        if base >= 300 and not OFFICE.search(trade) and abs(after - base) >= 100 and abs(after / base - 1) >= 0.08:
            trades.append({"trade": trade, "then": base, "before": count["before"][trade], "now": after})
    trades.sort(key=lambda r: -abs(r["now"] - r["then"]) / r["then"] ** 0.5)
    spot = {n: Counter(s[:2] for s in shops.values()) for n, shops in (("then", then), ("before", before), ("now", now))}
    up, down = [], []
    for place in spot["then"].keys() | spot["now"].keys():
        a, b = spot["then"][place], spot["now"][place]
        if OFFICE.search(place[1]) or max(a, b) < 15:
            continue
        expected = a * (count["now"][place[1]] / count["then"][place[1]] if count["then"][place[1]] else 1)
        score = (b - expected) / max(expected, 5) ** 0.5
        row = {"dong": place[0], "trade": place[1], "then": a, "before": spot["before"][place], "now": b, "score": round(score, 1)}
        if b - a >= 9 and b >= a * 1.25 and score >= 2.5:
            up.append(row)
        elif a - b >= 9 and b <= a * 0.75 and score <= -2:
            down.append(row)
    up.sort(key=lambda r: -r["score"])
    down.sort(key=lambda r: r["score"])

    def spread(rows, limit):
        kept, seen = [], Counter()
        for row in rows:
            seen[row["trade"]] += 1
            if seen[row["trade"]] <= PER_TRADE:
                kept.append(row)
        return kept[:limit]
    picked = spread(up, TOP_PLACES) + spread(down, TOP_LOST)
    known = {(s[2], s[3]) for s in then.values()}
    wanted, new = {(r["dong"], r["trade"]): r for r in picked}, defaultdict(Counter)
    roads = defaultdict(Counter)
    for key, shop in now.items():
        place = shop[:2]
        if place not in wanted or (key in then and then[key][:2] == place):
            continue
        same_shop = key in then or (shop[2], shop[3]) in known
        new[place]["relabelled" if same_shop else "new"] += 1
        if not same_shop:
            roads[place][shop[4]] += 1
    for place, row in wanted.items():
        row.update(new=new[place]["new"], relabelled=new[place]["relabelled"],
                   gone=sum(1 for key, s in then.items() if s[:2] == place and now.get(key, ("", ""))[:2] != place),
                   roads=[[r, n] for r, n in roads[place].most_common(2) if r and n >= 5])
    return trades[:TOP_TRADES], picked


def store_items(state):
    quarter, items = state.get("quarter", ""), []
    note = f"{state.get('then')}→{quarter} 비교"
    for r in state.get("trades", []):
        trade = RENAME.get(r["trade"], r["trade"])
        items.append({"id": f"STORE|서울|{r['trade']}|{quarter}", "source": "STORE", "date": quarter, "url": PAGE,
                      "title": f"서울 {trade} 점포 {r['now'] / r['then'] - 1:+.0%} ({r['then']:,}→{r['now']:,}곳)",
                      "text": f"{note} · 직전 분기 {r['before']:,}곳 · 업종 분류가 바뀐 영향이 섞일 수 있음"})
    for r in state.get("places", []):
        trade = RENAME.get(r["trade"], r["trade"])
        roads = ", ".join(f"{name} {n}곳" for name, n in r["roads"])
        items.append({"id": f"STORE|{r['dong']}|{r['trade']}|{quarter}", "source": "STORE", "date": quarter, "url": PAGE,
                      "title": f"{r['dong']} {trade} {'몰림' if r['now'] > r['then'] else '빠짐'} {r['then']:,}→{r['now']:,}곳",
                      "text": f"{note} · 직전 분기 {r['before']:,}곳 · 새로 등장 {r['new']:,}, 기존 가게가 업종·동만 바뀜 {r['relabelled']:,}, 목록에서 빠짐 {r['gone']:,}"
                              + (f" · 새 가게가 많은 길: {roads}" if roads else "")})
    return items


def update(state, today):  # pragma: no cover - network
    page = fetch(PAGE)
    uddi = re.search(r"fn_fileDataDown\('" + PK + r"', '(uddi:[^']+)'", page)
    if not uddi:
        raise RuntimeError("the download button was not found")
    latest, file_id = detail(uddi.group(1))
    if state.get("quarter") == latest.isoformat():
        return state
    history = parse_history(fetch(f"{SITE}/tcs/dss/selectHistAndCsvData.do", {"publicDataPk": PK, "publicDataDetailPk": uddi.group(1)}))
    previous, year = choose(latest, history)
    shops = []
    for file in (detail(year[1])[1], detail(previous[1])[1], file_id):
        with tempfile.TemporaryDirectory() as folder:  # 파일이 300MB를 넘어 하나씩 지운다
            shops.append(read_shops(download(file, folder)))
        print(f"read {len(shops[-1])} shops", file=sys.stderr)
    trades, places = compare(*shops)
    return {"schema": 1, "quarter": latest.isoformat(), "before": previous[0].isoformat(), "then": year[0].isoformat(),
            "observed_at": today.isoformat(), "shops": [len(s) for s in shops], "trades": trades, "places": places}


def main():  # pragma: no cover - network
    state = json.loads(STATE.read_text("utf-8")) if STATE.is_file() else {}
    new = update(state, datetime.now(KST).date())
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(new, ensure_ascii=False, indent=1) + "\n", "utf-8")
    print(json.dumps({"quarter": new["quarter"], "trades": len(new["trades"]), "places": len(new["places"]), "updated": new != state}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
