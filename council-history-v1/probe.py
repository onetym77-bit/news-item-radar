#!/usr/bin/env python3
"""How far back can each Seoul council's minutes be read? (no bodies, no model)

Writes the portal index for the window plus each official site's robots.txt and
minutes entry pages, so list adapters can be written against real markup.
"""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "council-archive-v1"), str(ROOT / "district-council-pilot")]
from archive import list_page, load_sources, safe_error_reason  # noqa: E402
from collect_pilot import Client, SEOUL_CITY_SOURCE  # noqa: E402

OUT = Path(sys.argv[1])
SINCE = json.loads((Path(__file__).parent / "request.json").read_text())["since"]
WORDS = ("회의록", "검색", "회기", "연도", "위원회별", "행정사무감사")


def portal(source, key):
    rows, start, total = {}, 0, None
    try:
        while start < 3000:
            page, total = list_page(source, key, start, 100)
            for row in page:
                rows[row["docid"]] = row
            if not page or page[-1]["meeting_date"] < SINCE:
                break
            start += len(page)
            time.sleep(0.5)
        error = ""
    except Exception as exc:
        error = safe_error_reason(exc)
    return {"total": total, "error": error, "rows": [r for r in rows.values() if r["meeting_date"] >= SINCE]}


def official(source):
    folder = OUT / "html" / source["id"]
    folder.mkdir(parents=True, exist_ok=True)
    client = Client(source)
    root = "{0.scheme}://{0.netloc}/".format(urlparse(source["list_url"]))
    log = []

    def grab(name, url):
        page = client.get(url)
        log.append({"name": name, **(client.logs[-1] if client.logs else {})})
        if page:
            (folder / f"{name}.html").write_text(page.raw_html, encoding="utf-8")
        return page

    grab("robots", root + "robots.txt")
    page = grab("late", source["list_url"])
    seen = {source["list_url"]}
    for anchor in (page.anchors if page else []):
        label = " ".join(anchor["chunks"])
        href = dict(anchor["attrs"]).get("href") or ""
        url = urljoin(source["list_url"], href)
        if href.startswith(("#", "javascript")) or url in seen or not any(w in label for w in WORDS):
            continue
        if len(seen) > 7:
            break
        seen.add(url)
        grab(f"nav{len(seen)}", url)
    return log


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    sources = load_sources(ROOT / "district-council-pilot" / "sources_25.json")
    key = os.environ.get("CLIK_API_KEY", "")
    result = {}
    for source in sources:
        result[source["id"]] = {"name": source["name"], "portal": portal(source, key)}
        p = result[source["id"]]["portal"]
        print(source["name"], p["total"], len(p["rows"]), p["error"], flush=True)
    sites = [SEOUL_CITY_SOURCE, *sources[1:]]
    with ThreadPoolExecutor(8) as pool:
        for source, log in zip(sites, pool.map(official, sites)):
            result[source["id"]]["official"] = log
            print(source["name"], [(r["name"], r.get("status")) for r in log], flush=True)
    (OUT / "probe.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


main()
