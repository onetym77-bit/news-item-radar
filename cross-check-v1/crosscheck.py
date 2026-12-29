#!/usr/bin/env python3
"""Weekly cross-check of Seoul open data (no model call).

Two recipes, both built from the official Seoul open-data file server:

1. FLOOD_BASEMENT: businesses that operate in a basement unit (address says
   지하/지층/B1) and sit on a building or parcel recorded in the Seoul flood
   trace map (침수흔적도). Reports how many there are per business type and
   which ones registered since the previous run or after the flood year that
   marked their building. This generalises the 반지하 민박 × 침수흔적도 item.
2. RECORD_OPENINGS: year-to-date new registrations per business type compared
   with the same calendar window of earlier years. Flags a record high or low
   for the city and the districts with the largest jump.

3. SHIFT (shift_rules.py): where the leading neighbourhood changed, where the make-up
   of new openings changed, and where basements sit on flood traces far more often
   than ground-floor units of the same trade. Two items the reporter picked came
   from such shifts; plain rises and falls never did, so the desk shows these.

Results are verification questions for a reporter, never article candidates.
Wording rule from earlier work: a flood trace marks a building or parcel that
reported damage, so never write that a specific unit was flooded.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import urllib.parse
import urllib.request
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import shift_rules

BASE = Path(__file__).resolve().parent
OUT = BASE / "output"
STATE = OUT / "state_latest.json"
DIGEST = OUT / "digest_latest.md"
KST = ZoneInfo("Asia/Seoul")
UA = "Mozilla/5.0 (compatible; news-item-radar cross-check)"

CSV_URL = "https://datafile.seoul.go.kr/bigfile/iot/sheet/csv/download.do"
SHP_URL = "https://datafile.seoul.go.kr/bigfile/iot/inf/nio_download.do"
FLOOD_ID = "OA-15636"
# File sequence numbers on the flood-trace dataset page (2010~2020, 2022~2025).
FLOOD_SEQS = [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 30, 31, 32, 103]

LICENSES = {
    "OA-16045": "외국인관광도시민박업",
    "OA-16044": "숙박업",
    "OA-16146": "목욕장업",
    "OA-16142": "체력단련장업",
    "OA-16084": "제과점영업",
}
# Read only for the shift rules. One of these failing is recorded and does not stop the run.
SHIFT_ONLY = {
    "OA-16095": "휴게음식점",
    "OA-16090": "유흥주점",
    "OA-16089": "단란주점",
    "OA-16137": "수영장업",
}
BASEMENT = re.compile(r"지하|지층|반지하|(?<![A-Za-z0-9])B\s?\d")
OPEN_STATES = ("영업", "정상")
NEAR_METERS = 5.0
RECORD_MIN_YEARS = 8


def http(url, form, timeout=180):
    data = urllib.parse.urlencode(form).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers={"User-Agent": UA})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def fetch_license(inf_id):
    raw = http(CSV_URL, {"srvType": "S", "infId": inf_id, "ssUserId": "SAMPLE_VIEW"})
    text = raw.decode("cp949", errors="replace")
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or "인허가일자" not in rows[0]:
        raise RuntimeError(f"{inf_id} returned no license rows")
    return rows


def fetch_flood_polygons():
    import shapefile
    from shapely.geometry import shape
    polygons = []
    for seq in FLOOD_SEQS:
        raw = http(SHP_URL, {"infId": FLOOD_ID, "infSeq": "1", "seq": str(seq)})
        archive = zipfile.ZipFile(io.BytesIO(raw))
        names = {n.rsplit(".", 1)[-1].lower(): n for n in archive.namelist()}
        encoding = "cp949"
        if "cpg" in names:
            declared = archive.read(names["cpg"]).decode("ascii", "ignore").strip().lower()
            encoding = "utf-8" if "utf" in declared else encoding
        reader = shapefile.Reader(shp=io.BytesIO(archive.read(names["shp"])),
                                  dbf=io.BytesIO(archive.read(names["dbf"])),
                                  encoding=encoding, encodingErrors="replace")
        fields = [f[0] for f in reader.fields[1:]]
        for shp, rec in zip(reader.iterShapes(), reader.iterRecords()):
            info = dict(zip(fields, rec))
            year = str(info.get("F_YR") or info.get("INV_YR") or "")[:4]
            if not year.isdigit():
                continue
            polygons.append((shape(shp.__geo_interface__), int(year)))
    if not polygons:
        raise RuntimeError("flood trace returned no polygons")
    return polygons


def to_5179():
    from pyproj import Transformer
    return Transformer.from_crs("EPSG:5174", "EPSG:5179", always_xy=True)


def is_open(row):
    return any(s in (row.get("영업상태명") or "") for s in OPEN_STATES)


def address(row):
    return (row.get("도로명주소") or row.get("지번주소") or "").strip()


def is_basement(row):
    return bool(BASEMENT.search(f"{row.get('도로명주소', '')} {row.get('지번주소', '')}"))


def parse_day(value):
    value = re.sub(r"\D", "", value or "")[:8]
    try:
        return date(int(value[:4]), int(value[4:6]), int(value[6:8]))
    except ValueError:
        return None


def district(row):
    match = re.search(r"서울특별시\s+(\S+구)", address(row))
    return match.group(1) if match else "미상"


def flood_years_for(points, polygons):
    """Map index -> sorted flood years whose polygon is within NEAR_METERS."""
    from shapely import STRtree
    from shapely.geometry import Point
    tree = STRtree([p for p, _ in polygons])
    found = {}
    for index, (x, y) in points.items():
        hits = tree.query(Point(x, y).buffer(NEAR_METERS), predicate="intersects")
        years = sorted({polygons[i][1] for i in hits})
        if years:
            found[index] = years
    return found


def flood_basement(license_rows, polygons, previous_keys, today):
    transform = to_5179()
    result = {}
    for inf_id, (label, rows) in license_rows.items():
        points = {}
        for index, row in enumerate(rows):
            if not is_open(row) or not is_basement(row):
                continue
            try:
                x, y = float(row["좌표정보(X)"]), float(row["좌표정보(Y)"])
            except (KeyError, ValueError):
                continue
            points[index] = transform.transform(x, y)
        hits = flood_years_for(points, polygons)
        places = []
        for index, years in hits.items():
            row = rows[index]
            licensed = parse_day(row.get("인허가일자"))
            key = f"{inf_id}|{row.get('관리번호', '').strip()}"
            places.append({
                "key": key,
                "name": (row.get("사업장명") or "").strip()[:60],
                "address": address(row)[:120],
                "district": district(row),
                "licensed": licensed.isoformat() if licensed else None,
                "flood_years": years,
                "after_flood": bool(licensed and licensed.year > max(years)),
                "new_since_last_run": key not in previous_keys if previous_keys else False,
            })
        places.sort(key=lambda p: (p["licensed"] or ""), reverse=True)
        result[inf_id] = {
            "label": label,
            "open_basement": len(points),
            "on_flood_trace": len(places),
            "registered_after_flood": sum(p["after_flood"] for p in places),
            "repeat_flooded": sum(len(p["flood_years"]) >= 2 for p in places),
            "places": places,
        }
    return result


def floor_counts(rows, polygons):
    """(open, on a flood trace, licensed after that flood) for basement and for other units."""
    transform, points = to_5179(), {}
    for index, row in enumerate(rows):
        if is_open(row):
            try:
                points[index] = transform.transform(float(row["좌표정보(X)"]), float(row["좌표정보(Y)"]))
            except (KeyError, ValueError):
                continue
    hits, counts = flood_years_for(points, polygons), {True: [0, 0, 0], False: [0, 0, 0]}
    for index in points:
        count, licensed = counts[is_basement(rows[index])], parse_day(rows[index].get("인허가일자"))
        count[0] += 1
        if index in hits:
            count[1] += 1
            count[2] += bool(licensed and licensed.year > max(hits[index]))
    return counts[True], counts[False]


def shifts(license_rows, polygons, previous, today):
    found = []
    for oa, (label, rows) in license_rows.items():
        by_year = shift_rules.windows(shift_rules.facts(rows, parse_day, is_basement), today)
        signals = shift_rules.rank_flip(by_year) + shift_rules.mix_shift(by_year)
        signals += shift_rules.overlap(*floor_counts(rows, polygons))
        found += [{"oa": oa, "label": label, **s} for s in signals]
    return shift_rules.with_first_seen(found, previous, today)


def record_openings(license_rows, today):
    result = {}
    cutoff = (today.month, today.day)
    for inf_id, (label, rows) in license_rows.items():
        per_year = Counter()
        per_district = defaultdict(Counter)
        for row in rows:
            day = parse_day(row.get("인허가일자"))
            if not day or (day.month, day.day) > cutoff or day.year > today.year:
                continue
            per_year[day.year] += 1
            per_district[district(row)][day.year] += 1
        years = sorted(y for y in per_year if y >= today.year - 20)
        past = [per_year[y] for y in years if y < today.year]
        current = per_year[today.year]
        flag = None
        if len(past) >= RECORD_MIN_YEARS:
            if current > max(past):
                flag = "RECORD_HIGH"
            elif current < min(past):
                flag = "RECORD_LOW"
        jumps = []
        for name, counts in per_district.items():
            before, now = counts[today.year - 1], counts[today.year]
            if now >= 10 and now >= 2 * max(before, 1):
                jumps.append({"district": name, "last_year": before, "this_year": now})
        jumps.sort(key=lambda j: j["this_year"] - j["last_year"], reverse=True)
        result[inf_id] = {
            "label": label,
            "window": f"1월 1일~{today.month}월 {today.day}일",
            "by_year": {str(y): per_year[y] for y in years},
            "this_year": current,
            "past_max": max(past) if past else None,
            "past_min": min(past) if past else None,
            "flag": flag,
            "district_jumps": jumps[:5],
        }
    return result


def render(flood, records, observed_at, first_run, signals=(), missing=()):
    out = [
        "# 서울 원자료 교차 대조 (주간)",
        "",
        f"- 실행: {observed_at.isoformat()} · 모델 호출 없음 · 취재 단서이며 기사 후보 판정이 아닙니다.",
        "- 침수흔적도는 피해를 신고한 건물·필지 단위 기록입니다. '그 호실이 잠겼다'고 쓰면 안 됩니다.",
        f"- 영업장 좌표와 흔적 경계가 {NEAR_METERS:.0f}m 안에 있으면 '흔적 위'로 셉니다. 현장·건축물대장 확인 전 수치입니다.",
    ]
    if first_run:
        out.append("- 첫 실행이라 '지난 실행 뒤 새로 생긴 곳'은 다음 주부터 나옵니다.")
    out += ["", "## 1. 침수 기록 건물 위 지하 영업장", "",
            "| 업종 | 영업 중 지하 | 흔적 위 | 흔적 뒤 등록 | 2회 이상 기록 | 지난주 뒤 신규 |",
            "|---|---:|---:|---:|---:|---:|"]
    for item in flood.values():
        new = sum(p["new_since_last_run"] for p in item["places"])
        out.append(f"| {item['label']} | {item['open_basement']} | {item['on_flood_trace']} | "
                   f"{item['registered_after_flood']} | {item['repeat_flooded']} | {new} |")
    for item in flood.values():
        fresh = [p for p in item["places"] if p["new_since_last_run"]]
        recent = fresh or [p for p in item["places"] if p["after_flood"]][:5]
        if not recent:
            continue
        title = "지난 실행 뒤 새로 확인" if fresh else "흔적 뒤 등록 최근 5곳"
        out += ["", f"**{item['label']} · {title}**", ""]
        for p in recent[:15]:
            years = ", ".join(str(y) for y in p["flood_years"])
            out.append(f"- {p['name']} · {p['address']} · 인허가 {p['licensed']} · 흔적 연도 {years}")
    out += ["", "## 2. 올해 신규 인허가 기록", ""]
    for item in records.values():
        series = " · ".join(f"{y} {n}" for y, n in list(item["by_year"].items())[-6:])
        flag = {"RECORD_HIGH": "**같은 기간 최다**", "RECORD_LOW": "**같은 기간 최저**"}.get(item["flag"], "기록 아님")
        out.append(f"- {item['label']} ({item['window']}): 올해 {item['this_year']}건, {flag} · 최근 {series}")
        for jump in item["district_jumps"][:3]:
            out.append(f"  - {jump['district']}: 작년 같은 기간 {jump['last_year']} → 올해 {jump['this_year']}")
    out += ["", "## 3. 순위 뒤집힘·구성 변화·위험 겹침", "", "- 올해 1월 1일부터 오늘까지를 앞선 해의 같은 기간과 비교합니다(1~2월에는 지난해 전체). 왜 바뀌었는지는 확인하지 않았습니다."]
    out += [f"- {s['label']} · {s['text']} · 처음 잡힌 날 {s['first_seen']}" for s in signals] or ["- 없음"]
    if missing:
        out.append(f"- 이번에 못 받은 업종: {', '.join(missing)}")
    return "\n".join(out) + "\n"


def compact_state(flood, records, observed_at, signals=(), missing=()):
    return {
        "schema": 1,
        "observed_at": observed_at.isoformat(),
        "article_gate": "NOT_EVALUATED",
        "model_calls": 0,
        "flood_keys": sorted(p["key"] for item in flood.values() for p in item["places"]),
        "flood_summary": {k: {kk: v[kk] for kk in ("label", "open_basement", "on_flood_trace",
                                                    "registered_after_flood", "repeat_flooded")}
                          for k, v in flood.items()},
        "records": records,
        "shifts": list(signals),
        "shifts_missing": list(missing),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    observed_at = datetime.now(KST).replace(microsecond=0)
    previous = json.loads(STATE.read_text(encoding="utf-8")) if STATE.is_file() else {}
    previous_keys = set(previous.get("flood_keys", []))
    try:
        license_rows = {inf: (label, fetch_license(inf)) for inf, label in LICENSES.items()}
        polygons = fetch_flood_polygons()
    except Exception as exc:  # keep the previous state on any source failure
        print(f"source access failed; previous state kept: {exc}", file=sys.stderr)
        return 1
    today = observed_at.date()
    extra, missing = {}, []
    for inf, label in SHIFT_ONLY.items():
        try:
            extra[inf] = (label, fetch_license(inf))
        except Exception as exc:
            missing.append(label)
            print(f"{label} not read: {exc}", file=sys.stderr)
    signals = shifts({**license_rows, **extra}, polygons, previous.get("shifts", []), today)
    flood = flood_basement(license_rows, polygons, previous_keys, today)
    records = record_openings(license_rows, today)
    OUT.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(compact_state(flood, records, observed_at, signals, missing), ensure_ascii=False, indent=0,
                                sort_keys=True) + "\n", encoding="utf-8")
    DIGEST.write_text(render(flood, records, observed_at, not previous_keys, signals, missing), encoding="utf-8")
    print(json.dumps({k: v["on_flood_trace"] for k, v in flood.items()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
