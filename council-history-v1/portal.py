#!/usr/bin/env python3
"""Same archive through the National Assembly Library open API (1,000 calls a day).

Used where the council's robots.txt restricts crawling. Usage: portal.py <out dir>
"""
import gzip
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "council-archive-v1"), str(ROOT / "district-council-pilot")]
from archive import detail_record, load_sources, parse_meeting_date, safe_error_reason  # noqa: E402
import clik_api  # noqa: E402
from clik_api import fetch_payload  # noqa: E402
import archive  # noqa: E402

# Document ids are only passed back to the portal; newer ones no longer match CLIKC+digits.
clik_api.DOCID = archive.DOCID = re.compile(r"[A-Za-z0-9_\-]{6,80}")
public_document_url = clik_api.public_document_url

REQ = json.loads((Path(__file__).parent / "request.json").read_text())
SINCE, OUT, KEY = REQ["since"], Path(sys.argv[1]), os.environ["CLIK_API_KEY"]
OUT.mkdir(parents=True, exist_ok=True)


def index(source):
    rows, odd, total, start, error = {}, [], None, 0, ""
    while start < 6000:
        try:
            payload = fetch_payload(KEY, displayType="list", startCount=start, listCount=100, searchType="ALL",
                                    rasmblyId=source["clik_assembly_id"], sort="MTG_DE/DESC")
        except Exception as exc:
            error = safe_error_reason(exc)
            break
        entries = [e.get("ROW") or {} for e in payload.get("LIST") or []]
        total = payload.get("TOTAL_COUNT")
        dates = []
        for row in entries:
            when = parse_meeting_date(row.get("MTG_DE"))
            if row.get("RASMBLY_ID") != source["clik_assembly_id"] or not when or not clik_api.DOCID.fullmatch(str(row.get("DOCID") or "")):
                odd.append(row)
                continue
            dates.append(when)
            if when >= SINCE:
                rows[row["DOCID"]] = {
                    "docid": row["DOCID"], "meeting_date": when, "url": public_document_url(row["DOCID"]),
                    "label": f"제{row.get('RASMBLY_NUMPR')}대 제{row.get('RASMBLY_SESN')}회 {row.get('MTGNM')} 제{row.get('MINTS_ODR')}차"}
        start += len(entries)
        if not entries or (dates and max(dates) < SINCE):
            break
        time.sleep(0.4)
    return list(rows.values()), odd, total, error


def main():
    summary = []
    sources = load_sources(ROOT / "district-council-pilot" / "sources_25.json")
    found = {}
    for source in sources:
        if REQ.get("portal") and source["id"] not in REQ["portal"]:
            continue
        rows, odd, total, error = index(source)
        found[source["id"]] = rows
        years = {}
        for row in rows:
            years[row["meeting_date"][:4]] = years.get(row["meeting_date"][:4], 0) + 1
        summary.append({"id": source["id"], "name": source["name"], "total": total, "index": len(rows), "years": years,
                        "latest": max((r["meeting_date"] for r in rows), default=""), "odd": odd[:3], "odd_count": len(odd), "error": error})
        print(json.dumps({k: v for k, v in summary[-1].items() if k != "odd"}, ensure_ascii=False), flush=True)
        (OUT / f"portal-{source['id']}.index.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    done = set(REQ.get("portal_done", []))
    for source in sources:
        limit = REQ.get("portal_bodies", {}).get(source["id"], 0)
        if not limit:
            continue
        kept, errors = 0, []
        with gzip.open(OUT / f"portal-{source['id']}.jsonl.gz", "wt", encoding="utf-8") as handle:
            rows = found.get(source["id"], [])
            # The portal lists one meeting under several document ids: fetch each (date, label) once.
            # Committee entries numbered 제0차 can be different meetings, so those stay apart.
            seen = {(r["meeting_date"], r["label"]) for r in rows if r["docid"] in done}
            waiting = []
            for row in rows:
                pair = (row["meeting_date"], row["label"])
                if row["label"].endswith("제0차") and "본회의" not in row["label"]:
                    pair += (row["docid"],)
                if row["docid"] not in done and pair not in seen:
                    seen.add(pair)
                    waiting.append(row)
            print(source["name"], "waiting", len(waiting), flush=True)
            # Audits first, then floor questions and budgets: a day's quota does not cover everything.
            rank = {r["docid"]: next((i for i, w in enumerate(("감사", "본회의", "예산결산")) if w in r["label"]), 3) for r in waiting}
            waiting.sort(key=lambda r: r["meeting_date"], reverse=True)
            waiting.sort(key=lambda r: rank[r["docid"]])
            for item in waiting[:limit]:
                try:
                    record = detail_record(source, item, KEY)
                except Exception as exc:
                    errors.append([item["docid"], safe_error_reason(exc)])
                    if "ERROR09" in str(exc):
                        break
                    continue
                kept += 1
                handle.write(json.dumps({"key": item["docid"], "source_id": source["id"], "source_name": source["name"],
                                         "url": item["url"], "meeting_date": item["meeting_date"], "label": item["label"],
                                         "provisional": False, "chars": len(record["body"]), "body": record["body"]}, ensure_ascii=False) + "\n")
                time.sleep(0.4)
        print(source["name"], "bodies", kept, "errors", errors[:3], len(errors), flush=True)
        summary.append({"id": source["id"], "bodies": kept, "errors": errors})
    (OUT / "portal.summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")


main()
