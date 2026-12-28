#!/usr/bin/env python3
"""Neighbourhoods whose living population moved against the city (no model call).

Seoul publishes the living population (Seoul/KT telecom estimate) by dong as a
monthly file, about six days after the month ends. When a new month appears
this compares it with the same month a year earlier and reads the months in
between to see whether the change came at once or little by little.

Only the picked neighbourhoods and their monthly averages are kept. The raw
files may not be redistributed. Attribution: 서울특별시·KT, 서울시 통신데이터.
"""
from __future__ import annotations

import io
import json
import re
import statistics
import sys
import time
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
STATE = BASE / "output" / "population_state.json"
KST = ZoneInfo("Asia/Seoul")
FILE_URL = "https://datafile.seoul.go.kr/bigfile/iot/inf/nio_download.do"
PAGE = "https://data.seoul.go.kr/dataList/{}/S/1/datasetView.do"
SETS = {"resident": "OA-23016", "visitor": "OA-23018"}
# 이름: (자료, 요일, 시작 시, 끝 시, 최소 인원, 최소 변화율, 최소 변화 인원)
METRICS = {
    "평일 낮": ("resident", "wd", 11, 17, 3000, 0.20, 3000),
    "평일 새벽(사는 사람)": ("resident", "wd", 0, 6, 3000, 0.15, 2000),
    "주말 낮": ("resident", "we", 11, 17, 3000, 0.20, 3000),
    "새벽 단기체류 외국인(묵는 사람)": ("visitor", "all", 0, 6, 100, 0.40, 150),
}
PER_METRIC = 8
STEP_SHARE = 0.6
# 자료가 쓰는 옛 동 코드. 행정동 코드표에는 이미 없다.
OLD_CODES = {"11230515": "동대문구 옛 신설동(현 용신동)", "11230533": "동대문구 옛 용두동(현 용신동)"}


def month_back(month, count):
    index = int(month[:4]) * 12 + int(month[4:]) - 1 - count
    return f"{index // 12}{index % 12 + 1:02d}"


def request(dataset, month, first_byte=False):  # pragma: no cover - network
    headers = {"User-Agent": "NewsItemRadarReadOnlyPilot/1.0", **({"Range": "bytes=0-0"} if first_byte else {})}
    data = urlencode({"infId": dataset, "infSeq": "1", "seq": month}).encode()
    return urlopen(Request(FILE_URL, data=data, headers=headers), timeout=60)


def available(dataset, month):  # pragma: no cover - network
    with request(dataset, month, True) as resp:
        return month in (resp.headers.get("Content-Disposition") or "")


def download(dataset, month, tries=3):  # pragma: no cover - network
    for attempt in range(tries):
        try:
            with request(dataset, month) as resp:
                raw = resp.read()
            zipfile.ZipFile(io.BytesIO(raw))
            return raw
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(5 * (attempt + 1))


def read_cells(raw):
    """One value per day, hour and dong. Separators differ between files, and a
    month may carry a corrected single day that replaces the first one."""
    archive, cells = zipfile.ZipFile(io.BytesIO(raw)), {}
    for info in sorted(archive.infolist(), key=lambda i: i.date_time):
        for line in io.TextIOWrapper(archive.open(info), encoding="cp949", errors="replace"):
            parts = [p.strip('" \r\n') for p in line.replace(";", ",").split(",", 4)[:4]]
            if len(parts) < 4 or not re.fullmatch(r"20\d{6}", parts[0]) or parts[3] in ("", "*"):
                continue
            cells[(parts[0], int(parts[1]), parts[2])] = float(parts[3])
    return cells


def averages(cells, kind):
    sums = defaultdict(lambda: [0.0, 0])
    weekend = {d: date(int(d[:4]), int(d[4:6]), int(d[6:])).weekday() > 4 for d in {k[0] for k in cells}}
    for (day, hour, dong), value in cells.items():
        for name, (source, when, start, end, *_rest) in METRICS.items():
            if source == kind and start <= hour < end and (when == "all" or (when == "we") == weekend[day]):
                box = sums[(name, dong)]
                box[0] += value
                box[1] += 1
    out = defaultdict(dict)
    for (name, dong), (total, count) in sums.items():
        out[name][dong] = total / count
    return dict(out)


def shape(series):
    """series: {month: value}. Did most of the year's change arrive in one month?"""
    months = sorted(series)
    total = series[months[-1]] - series[months[0]]
    jumps = [(series[b] - series[a], b) for a, b in zip(months, months[1:]) if a == month_back(b, 1)]  # 빠진 달은 건너뜀
    if not jumps or not total:
        return None
    size, month = max(jumps, key=lambda j: j[0] * (1 if total > 0 else -1))
    if size / total >= STEP_SHARE:
        return {"kind": "STEP", "month": month}
    return {"kind": "GRADUAL"}


def pick(by_month, latest, names):
    """by_month: {month: {metric: {dong: average}}}"""
    before = month_back(latest, 12)
    rows = []
    for metric, (_, _, _, _, floor, min_rate, min_diff) in METRICS.items():
        now, then = by_month[latest].get(metric, {}), by_month[before].get(metric, {})
        shared = [d for d in now if then.get(d, 0) >= floor]
        if not shared:
            continue
        city = statistics.median(now[d] / then[d] for d in shared)
        found = []
        for dong in shared:
            rate, diff = now[dong] / then[dong] / city - 1, now[dong] - then[dong]
            if abs(rate) < min_rate or abs(diff) < min_diff or (rate > 0) != (diff > 0):
                continue
            series = {m: round(v[metric][dong]) for m, v in sorted(by_month.items()) if dong in v.get(metric, {})}
            mirror = [(d, now[d] - then[d]) for d in shared if d != dong and d[:5] == dong[:5]
                      and (now[d] - then[d]) * diff < 0 and abs(now[d] - then[d]) >= 0.5 * abs(diff)]
            found.append({"dong": dong, "name": names.get(dong, dong), "metric": metric, "before": round(then[dong]),
                          "after": round(now[dong]), "change": round(now[dong] / then[dong] - 1, 3), "city": round(city - 1, 3),
                          "series": series, "shape": shape(series),
                          "mirror": [names.get(d, d) for d, _ in sorted(mirror, key=lambda m: -abs(m[1]))[:2]]})
        found.sort(key=lambda r: -abs((1 + r["change"]) / (1 + r["city"]) - 1))
        rows += found[:PER_METRIC]
    return rows


def population_items(state):
    """One desk item per neighbourhood."""
    groups = defaultdict(list)
    for row in state.get("rows", []):
        groups[row["dong"]].append(row)
    items, month = [], state.get("month", "")
    for dong, rows in groups.items():
        parts, mirror = [], []
        for r in rows:
            form = r["shape"] or {}
            how = f", 대부분 {form['month'][:4]}년 {int(form['month'][4:])}월 한 번에 변함" if form.get("kind") == "STEP" else ""
            parts.append(f"{r['metric']} {r['before']:,}→{r['after']:,}명({r['change']:+.0%}, 서울 중간값 {r['city']:+.0%}{how})")
            mirror += [n.split(" ", 1)[-1] for n in r["mirror"]]
        if mirror:
            parts.append(f"같은 구의 {', '.join(dict.fromkeys(mirror))} 수치는 반대로 움직임(측정 구역이 바뀐 것인지 확인 필요)")
        up = rows[0]["after"] > rows[0]["before"]
        dataset = SETS[METRICS[rows[0]["metric"]][0]]
        items.append({"id": f"POPULATION|{dong}|{month}", "source": "POPULATION", "date": f"{month[:4]}-{month[4:]}-01",
                      "title": f"{rows[0]['name']} 생활인구 {'늘어남' if up else '줄어듦'} ({month[:4]}년 {int(month[4:])}월, 1년 전 대비)",
                      "url": PAGE.format(dataset), "text": " · ".join(parts)})
    return items


def load_names():
    return {**json.loads((BASE / "dong_names.json").read_text("utf-8"))["names"], **OLD_CODES}


def update(state, today):  # pragma: no cover - network
    this_month = today.strftime("%Y%m")
    for back in (1, 2, 3):
        latest = month_back(this_month, back)
        if latest == state.get("month"):
            return state
        if all(available(d, latest) for d in SETS.values()):
            break
    else:
        raise RuntimeError("no monthly population file in the last 3 months")
    months = [month_back(latest, n) for n in range(12, -1, -1)]
    by_month = {m: {} for m in months}

    def one(job):
        kind, month = job
        return kind, month, averages(read_cells(download(SETS[kind], month)), kind)
    # 파일이 크므로 몇 개씩만 메모리에 둔다.
    with ThreadPoolExecutor(3) as pool:
        for kind, month, result in pool.map(one, [(k, m) for m in months for k in SETS]):
            by_month[month].update(result)
            print(f"read {kind} {month}", file=sys.stderr)
    return {"schema": 1, "month": latest, "compared_with": months[0], "observed_at": today.isoformat(),
            "attribution": "서울특별시·KT, 서울시 통신데이터", "rows": pick(by_month, latest, load_names())}


def main():  # pragma: no cover - network
    state = json.loads(STATE.read_text("utf-8")) if STATE.is_file() else {}
    new = update(state, datetime.now(KST).date())
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(new, ensure_ascii=False, indent=1) + "\n", "utf-8")
    print(json.dumps({"month": new["month"], "rows": len(new["rows"]), "updated": new != state}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
