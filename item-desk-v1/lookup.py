#!/usr/bin/env python3
"""Look one place up in Seoul's licence and food-sanction data. For a place already found, not for finding one.

Usage: python lookup.py <words that must all match name or address> [--more]
  python lookup.py 관악구 현대시장
  python lookup.py "양녕로 49" --more     (--more adds restaurants and cafes: several minutes)

Prints what the city has on record: licence state, date, last change. A place that is
closed by order yet recorded as 영업/정상 is a question for the district, not a finding.
"""
from __future__ import annotations

import csv
import io
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cross-check-v1"))
TRADES = {"OA-16096": "대규모점포·전통시장", "OA-16044": "숙박업", "OA-16045": "외국인관광도시민박업", "OA-16146": "목욕장업",
          "OA-16142": "체력단련장업", "OA-16137": "수영장업", "OA-16138": "종합체육시설업", "OA-16053": "영화상영관",
          "OA-16090": "유흥주점", "OA-16089": "단란주점", "OA-16084": "제과점", "OA-16149": "민방위대피시설",
          "OA-16147": "물류창고", "OA-16120": "건설폐기물처리업", "OA-16110": "석유판매업"}
MORE = {"OA-16094": "일반음식점", "OA-16095": "휴게음식점"}
SANCTIONS = "OA-23122"  # 매일 갱신이라고 적혀 있으나 2026-12-29에 본 가장 최근 처분은 2026-03


def flat(text):
    return re.sub(r"\s+", "", text or "")


def matches(row, words, fields):
    text = flat(" ".join(row.get(f) or "" for f in fields))
    return all(flat(w) in text for w in words)


def licence_lines(label, rows, words):
    return [f"[{label}] {r['사업장명']} · {r.get('영업상태명')}({r.get('상세영업상태명')}) · 인허가 {r.get('인허가일자')}"
            f"{' · 폐업 ' + r['폐업일자'].strip() if (r.get('폐업일자') or '').strip() else ''} · {r.get('도로명주소') or r.get('지번주소')} · 최종수정 {(r.get('최종수정일자') or '')[:10]}"
            for r in rows if matches(r, words, ("사업장명", "도로명주소", "지번주소"))]


def sanction_lines(rows, words):
    """대표자와 연락처 칸은 읽지 않는다."""
    return [f"[식품 행정처분] {r['업체명']} · {r['업종명']} · {r['처분유형']} · 확정 {r['처분확정일']} · {r['위반내용'][:160]} · {r['업체 주소']}"
            for r in rows if matches(r, words, ("업체명", "업체 주소"))]


def main(argv):  # pragma: no cover - network
    from crosscheck import CSV_URL, fetch_license, http
    words = [a for a in argv[1:] if a != "--more"]
    if not words:
        print(__doc__)
        return 2

    def one(pair):
        oa, label = pair
        try:
            if oa == SANCTIONS:
                raw = http(CSV_URL, {"srvType": "S", "infId": oa, "ssUserId": "SAMPLE_VIEW"}, timeout=60)
                return label, sanction_lines(csv.DictReader(io.StringIO(raw.decode("cp949", "replace"))), words), None
            return label, licence_lines(label, fetch_license(oa), words), None
        except Exception as exc:
            return label, [], type(exc).__name__

    jobs = {**TRADES, SANCTIONS: "식품 행정처분", **(MORE if "--more" in argv else {})}
    read, failed = [], []
    with ThreadPoolExecutor(6) as pool:
        for label, lines, error in pool.map(one, jobs.items()):
            (failed if error else read).append(label)
            print("\n".join(lines[:40]), end="\n" if lines else "")
    print(f"조회함: {', '.join(read)}" + (f" / 실패: {', '.join(failed)}" if failed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
