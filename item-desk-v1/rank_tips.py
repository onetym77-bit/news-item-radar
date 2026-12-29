#!/usr/bin/env python3
"""Check evidence and rank tips by the story, not by how easy they are to confirm.

Usage: python rank_tips.py <desk folder> tips.json

tips.json: [{"title": str,
  "place": a named place a camera can go to, or "",
  "people": who gains or loses there, or "",
  "belief": what ordinary citizens take for granted ("다들 A라고 안다"), or "",
  "actual": what the evidence says instead ("실제는 B"), or "",
  "no_turn": why no such sentence could be written; needed when belief or actual is "",
  "conflict": what was ruled, promised or expected, and what goes on instead, or "",
  "ongoing": true if that conflict is still there today,
  "public": true if ordinary citizens use or meet it without knowing,
  "covered": "NONE" | "OTHER_ANGLE" | "SAME_ANGLE",
  "scale": how many more such places Seoul has, or what would tell,
  "evidence": [
  {"source": "MINUTES", "key": ..., "quote": ..., "relation": "SAME_FACT"},
  {"source": "DATA|POPULATION|STORE|NOTICE|AUDIT|PRESS|...", "id": <desk item id>, "relation": ...},
  {"source": "OFFICIAL|NEWS", "url": "https://...", "note": what it says, "relation": ...}]}]

Score: place, people and conflict together give 3; ongoing and public add 1 each.
A tip that lacks one of the three, rests on counts alone, or has no belief -> actual
sentence is material, not a tip. Materials that lack only the sentence are listed first
and never cut, so a good one is not buried by a rule drawn from six earlier picks.
How far it is confirmed is shown next to the score and never changes it.
relation: SAME_FACT (same place, project or figure) or SAME_THEME.
Prints {"tips": [...], "materials": [...]}. Exits 1 if any evidence fails its check.
"""
from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "council-monitor-v1"))
from verify_quotes import quote_found  # noqa: E402

HARD = {"NOTICE", "SANCTION", "LANDUSE", "PLAN", "DATA", "POPULATION", "STORE", "AUDIT", "COMPLAINT_STAT", "OFFICIAL"}
SOFT = {"MINUTES", "COMPLAINT_CASE", "NEWS", "PRESS", "RULING"}
REPORTS = {"NEWS", "PRESS", "RULING"}  # 기사끼리는 서로를 확인해 주지 못한다
LEAD_ONLY = {"COMMUNITY", "YOUTUBE"}  # 반응은 사실 확인으로 세지 않는다
COUNTS = {"DATA", "POPULATION", "STORE", "COMPLAINT_STAT"}  # 숫자에는 사람도 갈등도 들어 있지 않다
STORY = {"place": "장소", "people": "사람", "conflict": "모순"}
TURN = "통념 → 실제 한 문장"
COVERED = {"NONE": "못 찾음", "OTHER_ANGLE": "다른 각도로 있음", "SAME_ANGLE": "같은 각도로 있음"}
MAX_TIPS = 6
MAX_MATERIALS = 8
GRADES = {"CROSS": "교차 확인", "THEME": "방향만 일치", "SINGLE_DATA": "데이터·공고 단독", "REMARK": "발언·반응만"}


def load_jsonl(path):
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle]


def has_turn(tip):
    return all(str(tip.get(name) or "").strip() for name in ("belief", "actual"))


def problems(tip, bodies, ids):
    found = []
    found += [f"{name} 값 없음(비면 빈 문자열)" for name in (*STORY, "belief", "actual") if not isinstance(tip.get(name), str)]
    found += [f"{name}는 true/false" for name in ("ongoing", "public") if not isinstance(tip.get(name), bool)]
    if not has_turn(tip) and not str(tip.get("no_turn") or "").strip():
        found.append("한 문장을 못 적은 이유(no_turn) 없음")
    if tip.get("covered") not in COVERED:
        found.append("covered 값 오류")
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
    if any(e["source"] in HARD for e in tip["evidence"]) or kinds & REPORTS and len(kinds - REPORTS) >= 1:
        return "THEME"
    return "REMARK"


def missing(tip):
    lacks = [label for name, label in STORY.items() if not tip[name].strip()]
    if all(e["source"] in COUNTS for e in tip["evidence"]):
        lacks.append("숫자 밖의 근거")
    if not has_turn(tip):
        lacks.append(TURN)
    return lacks


def rank(tips):
    """(tips, materials). Materials say what they lack, so they can come back once it is found."""
    rows, materials = [], []
    for tip in tips:
        level, lacks = grade(tip), missing(tip)
        row = {**tip, "level": level, "grade": GRADES[level], "covered_label": COVERED[tip["covered"]]}
        if lacks:
            materials.append({**row, "missing": lacks})
            continue
        score = 3 + tip["ongoing"] + tip["public"]
        rows.append({**row, "final_score": score, "verdict": "취재 착수 검토" if score == 5 else "현장 확인 먼저"})
    order = {"CROSS": 0, "SINGLE_DATA": 1, "THEME": 2, "REMARK": 3}
    rows.sort(key=lambda r: (-r["final_score"], list(COVERED).index(r["covered"]), order[r["level"]]))
    only_turn = [m for m in materials if m["missing"] == [TURN]]
    others = sorted((m for m in materials if m["missing"] != [TURN]), key=lambda r: len(r["missing"]))
    return rows[:MAX_TIPS], only_turn + others[:MAX_MATERIALS]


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
    chosen, materials = rank(good)
    print(json.dumps({"tips": chosen, "materials": materials}, ensure_ascii=False, indent=1))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
