"""Where a trade moved or changed its make-up, not whether it grew. Pure functions, no network.

Backtest and limits: README.md. Thresholds were fixed before looking at the results on 2026-12-29.
Every result is a question to look into; it needs a place, people and a belief it overturns to become a tip.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import date

RANK_YEARS, MIX_YEARS = 3, 5
MIN_OPENINGS, MIN_TOP = 30, 10
MIX_KEYS = ("층", "업태", "면적")
OVERLAP_MIN, OVERLAP_RATIO = 20, 1.5


def dong(row):
    parcel = re.search(r"서울특별시\s+(\S+구)\s+(\S+?(?:동\d?가?|가))(?=\s|$)", row.get("지번주소") or "")
    if parcel:
        return f"{parcel[1]} {parcel[2]}"
    road = row.get("도로명주소") or ""
    gu, name = re.search(r"서울특별시\s+(\S+구)", road), re.search(r"\(([^,)]*?(?:동|가))[,)]", road)
    return f"{gu[1]} {name[1]}" if gu and name else None


def facts(rows, parse_day, is_basement):
    """(licence day, dong, make-up) per row."""
    out = []
    for row in rows:
        day = parse_day(row.get("인허가일자"))
        if not day:
            continue
        mix = {"층": "지하" if is_basement(row) else "지상"}
        kind = (row.get("위생업태명") or row.get("업태구분명") or "").strip()
        if kind:
            mix["업태"] = kind
        try:
            area = float(row.get("소재지면적") or row.get("시설총규모") or 0)
        except ValueError:
            area = 0
        if area > 0:
            mix["면적"] = "33㎡ 미만" if area < 33 else "33~100㎡" if area < 100 else "100~300㎡" if area < 300 else "300㎡ 이상"
        out.append((day, dong(row), mix))
    return out


def as_of(today):
    """January and February hold too few openings, so they still look at the whole year before."""
    return today if today.month >= 3 else date(today.year - 1, 12, 31)


def windows(found, today):
    """Openings from 1 January to the same day of each year. 0 is this year.

    This is the window the backtest used. A rolling 365 days misses both 민박 signals.
    """
    end, out = as_of(today), {back: [] for back in range(MIX_YEARS + 1)}
    for day, place, mix in found:
        back = end.year - day.year
        if 0 <= back <= MIX_YEARS and (day.month, day.day) <= (end.month, end.day):
            out[back].append((place, mix))
    return out


def rank_flip(by_year):
    now = Counter(place for place, _ in by_year[0] if place)
    if len(by_year[0]) < MIN_OPENINGS or not now:
        return []
    top, count = now.most_common(1)[0]
    before = Counter(place for back in range(1, RANK_YEARS + 1) for place, _ in by_year[back] if place)
    rank = 1 + sum(n > before[top] for n in before.values())
    if count < MIN_TOP or rank <= RANK_YEARS or not before:
        return []
    old, old_count = before.most_common(1)[0]
    return [{"rule": "RANK", "what": top, "text": f"올해 신규 1위는 {top} {count:,}건. 직전 3년 같은 기간 합계로는 {rank}위({before[top]:,}건)였고, "
                                                  f"그때 1위는 {old}({old_count:,}건)"}]


def mix_shift(by_year):
    out = []
    for key in MIX_KEYS:
        now = Counter(mix[key] for _, mix in by_year[0] if key in mix)
        before = Counter(mix[key] for back in range(1, MIX_YEARS + 1) for _, mix in by_year[back] if key in mix)
        total, old_total = sum(now.values()), sum(before.values())
        if min(total, old_total) < MIN_OPENINGS:
            continue
        for value, count in now.items():
            share, old = count / total, before[value] / old_total
            if (count >= 10 and share - old >= .15) or (count >= 20 and share >= .05 and 0 < old and share >= 2 * old):
                out.append({"rule": "MIX", "what": f"{key} {value}",
                            "text": f"올해 신규 가운데 {key} '{value}' 비중 {share:.0%}({count:,}/{total:,}건), 직전 5년 같은 기간은 {old:.0%}"})
    return out


def overlap(below, above):
    """below/above: (open places, on a flood trace, licensed after that flood)."""
    if not below[0] or not above[0] or not above[1] or below[1] < OVERLAP_MIN:
        return []
    share, base = below[1] / below[0], above[1] / above[0]
    if share < OVERLAP_RATIO * base or below[2] * 2 < below[1]:
        return []
    return [{"rule": "OVERLAP", "what": "지하 × 침수흔적", "text": f"영업 중 지하 {below[0]:,}곳의 {share:.0%}({below[1]:,}곳)가 침수흔적 위, "
             f"지상은 {base:.0%}. 지하 {below[2]:,}곳은 그 침수 뒤에 등록"}]


def with_first_seen(found, previous, today):
    """Keep the day a signal first showed up, so an old one is not taken for news."""
    seen = {(s["oa"], s["rule"], s["what"]): s["first_seen"] for s in previous}
    return [{**s, "first_seen": seen.get((s["oa"], s["rule"], s["what"]), today.isoformat())} for s in found]
