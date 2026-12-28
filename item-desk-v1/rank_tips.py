#!/usr/bin/env python3
"""Check evidence and rank tips: a tip confirmed by a second source goes up.

Usage: python rank_tips.py <desk folder> tips.json

tips.json: [{"title": str, "score": 1-5, "evidence": [
  {"source": "MINUTES", "key": ..., "quote": ..., "relation": "SAME_FACT"},
  {"source": "DATA|POPULATION|STORE|NOTICE|AUDIT|PRESS|...", "id": <desk item id>, "relation": ...},
  {"source": "OFFICIAL|NEWS", "url": "https://...", "note": what it says, "relation": ...}]}]

"score" is the desk score for the story itself, before confirmation counts.
relation: SAME_FACT (same place, project or figure) or SAME_THEME.
Prints the ranked list as JSON. Exits 1 if any evidence fails its check.
"""
from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "council-monitor-v1"))
from verify_quotes import quote_found  # noqa: E402

HARD = {"NOTICE", "LANDUSE", "DATA", "POPULATION", "STORE", "AUDIT", "COMPLAINT_STAT", "OFFICIAL"}
SOFT = {"MINUTES", "COMPLAINT_CASE", "NEWS", "PRESS"}
LEAD_ONLY = {"COMMUNITY", "YOUTUBE"}  # 반응은 사실 확인으로 세지 않는다
MAX_TIPS = 10
MAX_REMARK_ONLY = 4
GRADES = {"CROSS": "교차 확인", "THEME": "방향만 일치", "SINGLE_DATA": "데이터·공고 단독", "REMARK": "발언·반응만"}


def load_jsonl(path):
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle]


def problems(tip, bodies, ids):
    found = []
    if tip.get("score") not in (1, 2, 3, 4, 5):
        found.append("score는 1~5 정수")
    if not tip.get("evidence"):
        found.append("근거 없음")
    for ev in tip.get("evidence", []):
        source = ev.get("source")
        if ev.get("relation") not in ("SAME_FACT", "SAME_THEME"):
            found.append(f"{source}: relation 값 오류")
        if source == "MINUTES":
            if not quote_found(ev.get("quote", ""), bodies.get(ev.get("key"), "")):
                found.append(f"인용이 원문에 없음: {ev.get('quote', '')[:40]}")
        elif source in ("OFFICIAL", "NEWS"):
            if urlparse(ev.get("url", "")).scheme != "https" and urlparse(ev.get("url", "")).scheme != "http":
                found.append(f"{source}: 링크 없음")
            if not ev.get("note"):
                found.append(f"{source}: 무엇이 확인됐는지(note) 없음")
        elif source in HARD | SOFT | LEAD_ONLY:
            if ids.get(ev.get("id")) != source:
                found.append(f"자료 목록에 없는 id: {ev.get('id')}")
        else:
            found.append(f"모르는 출처: {source}")
    return found


def grade(tip):
    same = [e for e in tip["evidence"] if e["relation"] == "SAME_FACT" and e["source"] not in LEAD_ONLY]
    # 상가정보는 인허가 자료를 바탕으로도 만들어져 인허가 집계와 서로를 확인해 주지 못한다
    kinds = {"DATA" if e["source"] == "STORE" else e["source"] for e in same}
    two_datasets = any(str(e.get("id", "")).startswith("DATA|FLOOD|") for e in same)
    if (len(kinds) >= 2 and kinds & HARD) or two_datasets:
        return "CROSS"
    if kinds & HARD:
        return "SINGLE_DATA"
    # 같은 사실을 보도한 기사나, 주제만 겹치는 자료는 방향까지만 인정
    if any(e["source"] in HARD for e in tip["evidence"]) or kinds & {"NEWS", "PRESS"} and len(kinds - {"NEWS", "PRESS"}) >= 1:
        return "THEME"
    return "REMARK"


def rank(tips):
    rows = []
    for tip in tips:
        level = grade(tip)
        final = {"CROSS": min(5, tip["score"] + 1), "THEME": min(4, tip["score"]),
                 "SINGLE_DATA": min(4, tip["score"]), "REMARK": min(3, tip["score"])}[level]
        ready = level == "CROSS" and final >= 4
        rows.append({**tip, "grade": GRADES[level], "level": level, "final_score": final,
                     "verdict": "취재 착수 검토" if ready else "자료 확인 먼저"})
    order = {"CROSS": 0, "SINGLE_DATA": 1, "THEME": 2, "REMARK": 3}
    rows.sort(key=lambda r: (-r["final_score"], order[r["level"]], -r["score"]))
    kept, remarks = [], 0
    for row in rows:
        if row["level"] == "REMARK":
            remarks += 1
            if remarks > MAX_REMARK_ONLY:
                continue
        kept.append(row)
    return kept[:MAX_TIPS]


def main(argv):
    if len(argv) != 3:
        print(__doc__)
        return 2
    folder = Path(argv[1])
    bodies = {m["key"]: m["body"] for m in load_jsonl(folder / "minutes.jsonl.gz")}
    ids = {i["id"]: i["source"] for i in load_jsonl(folder / "items.jsonl.gz")}
    tips, bad = json.loads(Path(argv[2]).read_text(encoding="utf-8")), 0
    good = []
    for tip in tips:
        found = problems(tip, bodies, ids)
        if found:
            bad += 1
            print(f"MISS {tip.get('title')}: " + "; ".join(found), file=sys.stderr)
        else:
            good.append(tip)
    print(json.dumps(rank(good), ensure_ascii=False, indent=1))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
