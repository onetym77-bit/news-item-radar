#!/usr/bin/env python3
"""Collect bodies of newly observed district-council minutes (no model call).

Runs right after the 25-council list watch. Reads the minutes the watch marked
new, fetches each body from the official council site (or from the National
Assembly Library portal for portal_only councils), and writes one gzip
JSONL bundle for the judging step. The bundle is a 7-day Actions artifact and
is never committed; only the list of collected keys is committed so a minute is
not collected twice.

Judging happens outside Actions, in a scheduled Claude session that follows
JUDGE.md and checks every quote with verify_quotes.py.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "council-archive-v1"), str(ROOT / "district-council-pilot")]

BASE = Path(__file__).resolve().parent
OUT = BASE / "output"
WATCH = ROOT / "district-council-pilot" / "output" / "watch" / "state_latest.json"
SOURCES = ROOT / "district-council-pilot" / "sources_25.json"
HISTORY = OUT / "history.json"
BUNDLE = OUT / "minutes_latest.jsonl.gz"
SUMMARY = OUT / "collect_latest.json"
SITE_COLLECTED = BASE / "portal_site_collected.json"
KST = ZoneInfo("Asia/Seoul")
MAX_DOCS = 40
WINDOW_DAYS = 45
HISTORY_LIMIT = 3000


def read_json(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def pending_documents(watch_state, history, limit=MAX_DOCS, portal_only=()):
    done = set(history.get("keys", []))
    rows = []
    for source in watch_state.get("last_run", {}).get("results", []):
        # Portal documents come from portal_window(), which has one key per meeting.
        if source["id"] in portal_only or source.get("transport") == "CLIK_OPEN_API":
            continue
        for cand in source.get("candidates", []):
            if cand.get("key") in done or not cand.get("url"):
                continue
            rows.append({"key": cand["key"], "url": cand["url"], "meeting_date": cand.get("meeting_date"),
                         "source_id": source["id"], "source_name": source["name"]})
    rows.sort(key=lambda r: (r.get("meeting_date") or ""), reverse=True)
    return rows[:limit]


def window_documents(sources, history, today, observe, days=WINDOW_DAYS):
    """Recent documents visible on each council's own list, not yet collected.

    This does not depend on the watch's last run, so minutes are not lost
    when the watch finds them before this step exists or runs late.
    """
    done = set(history.get("keys", []))
    rows = []
    for source in sources.values():
        observed = observe(source)
        for record in observed.get("records", []):
            when = record.get("meeting_date") or ""
            try:
                age = (today - date.fromisoformat(when)).days
            except ValueError:
                continue
            if record["key"] in done or not 0 <= age <= days:
                continue
            rows.append({"key": record["key"], "url": record["url"], "meeting_date": when,
                         "source_id": source["id"], "source_name": source["name"],
                         **{k: record[k] for k in ("docid", "label") if k in record}})
    return rows


def merge_rows(*groups, limit=MAX_DOCS):
    seen, rows = set(), []
    for group in groups:
        for row in group:
            if row["key"] not in seen:
                seen.add(row["key"])
                rows.append(row)
    rows.sort(key=lambda r: (r.get("meeting_date") or ""), reverse=True)
    return rows[:limit]


def portal_window(source, api_key, failed):
    """Recent portal documents, one per meeting; CLIKC wins when both ids exist."""
    from clik_api import list_minutes
    try:
        rows, _total = list_minutes(source, api_key, 100)
    except (OSError, ValueError, KeyError, TypeError):
        failed.append(source["id"])
        return {"records": []}
    chosen = {}
    for row in rows:
        kept = chosen.get(row["meeting_key"])
        if kept is None or (row["docid"].startswith("CLIKC") and not kept["docid"].startswith("CLIKC")):
            chosen[row["meeting_key"]] = {**row, "key": row["meeting_key"]}
    return {"records": list(chosen.values())}


def portal_body(row, source, api_key):
    from archive import detail_record
    try:
        return detail_record(source, row, api_key)["body"]
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def observe_window(source):  # pragma: no cover - network
    from watch_new_minutes import observe_website
    try:
        return observe_website(source, limit=10)
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"records": []}


def fetch_body(row, sources):  # pragma: no cover - network
    from collect_pilot import Client, detail_from, transcript
    source = sources[row["source_id"]]
    if source.get("portal_only"):
        return portal_body(row, source, os.getenv("CLIK_API_KEY", ""))
    client = Client(source)
    page = client.get(row["url"])
    if page is None:
        return ""
    body, _parts = transcript(page)
    if not body:
        inner = detail_from([("src", url) for url in page.frames], row["url"], source)
        if inner and inner != row["url"]:
            framed = client.get(inner)
            if framed:
                body, _parts = transcript(framed)
    return body


def collect(rows, history, fetch):
    bundle, missing = [], []
    for row in rows:
        body = fetch(row)
        if not body:
            missing.append(row["key"])  # retried next run, not marked done
            continue
        history["keys"].append(row["key"])
        bundle.append({**row, "chars": len(body), "body": body})
    history["keys"] = history["keys"][-HISTORY_LIMIT:]
    return bundle, missing


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-docs", type=int, default=MAX_DOCS)
    args = parser.parse_args(argv)
    observed_at = datetime.now(KST).replace(microsecond=0)
    history = read_json(HISTORY, {"schema": 1, "keys": []})
    sources = {s["id"]: s for s in json.loads(SOURCES.read_text(encoding="utf-8"))}
    limit = min(args.max_docs, MAX_DOCS)
    portal_only = {i for i, s in sources.items() if s.get("portal_only")}
    # Meetings already read from the council site before the switch to the portal.
    history["keys"] = list(dict.fromkeys(read_json(SITE_COLLECTED, []) + history["keys"]))
    failed = []

    def observe(source):
        if source["id"] in portal_only:
            return portal_window(source, os.getenv("CLIK_API_KEY", ""), failed)
        return observe_window(source)

    rows = merge_rows(pending_documents(read_json(WATCH, {}), history, limit, portal_only),
                      window_documents(sources, history, observed_at.date(), observe), limit=limit)
    bundle, missing = collect(rows, history, lambda row: fetch_body(row, sources))
    OUT.mkdir(parents=True, exist_ok=True)
    with gzip.open(BUNDLE, "wt", encoding="utf-8") as handle:
        for item in bundle:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
    summary = {"schema": 1, "observed_at": observed_at.isoformat(), "pending": len(rows),
               "collected": len(bundle), "body_missing": missing, "model_calls": 0,
               "portal_failed": failed,
               "article_gate": "NOT_EVALUATED",
               "documents": [{k: v for k, v in item.items() if k != "body"} for item in bundle]}
    write_json(HISTORY, history)
    write_json(SUMMARY, summary)
    print(json.dumps({k: summary[k] for k in ("pending", "collected", "portal_failed")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
