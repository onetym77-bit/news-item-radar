#!/usr/bin/env python3
"""Read one council's minutes back to a start date from its official site.

No keywords, no model, nothing committed. robots.txt is honoured: Seoul City,
Yongsan and Yeongdeungpo restrict crawling, so those use the National Assembly
Library open API (portal.py). Usage: history.py <source id> <out dir>
"""
import gzip
import hashlib
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlencode, urljoin

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "district-council-pilot")]
from collect_pilot import Client, canonical, detail_from, norm, select_rows, transcript  # noqa: E402

REQ = json.loads((Path(__file__).parent / "request.json").read_text())
SINCE = REQ["since"]
PAUSE = 0.8
# {n} is the page number. Every list is the site's own newest-first list.
PAGED = {
    "gangnam": "/kr/minutes/late.do?flag=all&page={n}", "gwanak": "/kr/minutes/late.do?flag=all&page={n}",
    "eunpyeong": "/kr/minutes/late.do?flag=all&page={n}", "dongdaemun": "/kr/minutes/late.do?flag=all&page={n}",
    "jungnang": "/kr/minutes/late.do?flag=all&page={n}", "dongjak": "/kr/minutes/late.do?flag=all&page={n}",
    "geumcheon": "/council/kr/minutes/late.do?flag=all&page={n}",
    "nowon": "/kr/assembly/late.do?pageNum={n}", "mapo": "/kr/assembly/late.do?pageNum={n}",
    "seongbuk": "/kr/assembly/late.do?pageNum={n}", "songpa": "/kr/assembly/late.do?pageNum={n}",
    "jongno": "/kr/assembly/late.do?pageNum={n}",
    "seongdong": "/kr/assembly/late?reform=list&page={n}&search_code=council&filter=latest",
    "gwangjin": "/kr/assembly/late?reform=list&page={n}&search_code=council&filter=latest",
    "yangcheon": "/kr/assembly/late?reform=list&page={n}&search_code=council&filter=latest",
    "junggu": "/kr/minutes/late?reform=list&page={n}",
    "seocho": "/kr/minutes/pages/late.do?pageIndex={n}",
}
TERMS = {"gangbuk": "/kr/minutes/search.do?flag=all&mem_sch=all&cmt_sch=all&th_sch={t}&page={n}"}
SESSIONS = {"dobong", "gangseo", "guro", "gangdong"}
SCRIPTS = {
    "junggu": ["/files/kr/minutes/table/index.js"],
    "seodaemun": ["/module/assem/js/search/simple/session.js", "/module/assem/js/search/simple/year.js"],
    "seocho": ["/kr/minutes/pages/period_Ajax.do?type=th"],
}


class Reader:
    def __init__(self, source, out):
        self.source, self.out, self.log = source, out, []

    def get(self, path, form=None, keep=""):
        url = urljoin(self.source["list_url"], path)
        page = None
        for wait in (0, 5, 20):
            time.sleep(PAUSE + wait)
            client = Client(self.source)
            page = client.get(url, form=form)
            entry = client.logs[-1] if client.logs else {"url": url, "error": "host not allowed"}
            if page is not None or entry.get("status") in {403, 404, 429}:
                break
        if page is None:
            self.log.append({k: entry.get(k) for k in ("url", "status", "error")})
        elif keep:
            (self.out / "raw").mkdir(exist_ok=True)
            (self.out / "raw" / f"{self.source['id']}-{keep}.html").write_text(page.raw_html, encoding="utf-8")
        return page


def paged(reader, template, rows, **extra):
    old_pages = 0
    for n in range(1, 500):
        page = reader.get(template.format(n=n, **extra), keep="list" if n == 1 else "")
        if page is None:
            return "LIST_STOPPED"
        found, _ = select_rows(page, reader.source["list_url"], reader.source, 200)
        fresh = [r for r in found if (r["url"] or r["label"]) not in rows]
        if not fresh:
            return "END"
        for row in fresh:
            rows[row["url"] or row["label"]] = row
        dates = [r["meeting_date"] for r in found if r["meeting_date"]]
        old_pages = old_pages + 1 if dates and max(dates) < SINCE else 0
        if old_pages >= 2:  # lists are not strictly date ordered
            return "REACHED_SINCE"
    return "PAGE_LIMIT"


def sessions(reader, rows):
    """도봉·강서·구로·강동: one list per session."""
    note = []
    for term in (10, 9, 8):
        page = reader.get(f"/meeting/confer/desc.do?series={term}", keep=f"desc{term}")
        if page is None:
            note.append(f"{term}:FAILED")
            continue
        options = re.findall(r'<option value="(\d{2,4})"[^>]*>\s*([^<]*)', page.raw_html)
        used = 0
        for ntime, label in options:
            years = [y if len(y) == 4 else "20" + y for y in re.findall(r"(\d{4}|\d{2})[.\-]\d{1,2}[.\-]\d{1,2}", label)]
            if years and max(years) < SINCE[:4]:
                continue
            used += 1
            for n in range(1, 30):
                listing = reader.get("/meeting/confer/desc.do?" + urlencode(
                    {"series": term, "ntime": ntime, "pageIndex": n}), keep=f"desc{term}s" if used == 1 and n == 1 else "")
                if listing is None:
                    break
                found, _ = select_rows(listing, reader.source["list_url"], reader.source, 300)
                fresh = [r for r in found if r["url"] not in rows]
                if not fresh:
                    break
                rows.update({r["url"]: r for r in fresh})
        note.append(f"{term}:{used}/{len(options)}")
    return " ".join(note)


def body_of(reader, row):
    page = reader.get(row["url"])
    if page is None:
        return "", 0, None
    body, parts = transcript(page)
    if not body:
        inner = detail_from([("src", u) for u in page.frames], row["url"], reader.source)
        if inner and inner != row["url"]:
            framed = reader.get(inner)
            if framed:
                body, parts = transcript(framed)
                page = framed
    return body, len(parts), page


def main():
    name, out = sys.argv[1], Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    sources = {s["id"]: s for s in json.loads((ROOT / "district-council-pilot" / "sources_25.json").read_text(encoding="utf-8"))}
    source = sources[name]
    reader, rows = Reader(source, out), {}
    for i, path in enumerate(SCRIPTS.get(name, [])):
        reader.get(path, keep=f"script{i}")
    if name in PAGED:
        end = paged(reader, PAGED[name], rows)
    elif name in TERMS:
        end = " ".join(paged(reader, TERMS[name], rows, t=t) for t in (10, 9, 8))
    elif name in SESSIONS:
        end = sessions(reader, rows)
    else:
        end = "NO_ADAPTER"
    index = [r for r in rows.values() if not r["meeting_date"] or r["meeting_date"] >= SINCE]
    index.sort(key=lambda r: r["meeting_date"] or "", reverse=True)
    limit = REQ.get("bodies", 0)
    started, missing, chars, done = time.monotonic(), [], 0, 0
    with gzip.open(out / f"{name}.jsonl.gz", "wt", encoding="utf-8") as handle:
        for row in index[:limit]:
            if time.monotonic() - started > 60 * 320:
                break
            done += 1
            if not row["url"]:
                missing.append(row["label"])
                continue
            body, turns, page = body_of(reader, row)
            if not body:
                missing.append(row["url"])
                if page is not None and len(missing) <= 2:
                    (out / f"{name}-missing{len(missing)}.html").write_text(page.raw_html, encoding="utf-8")
                continue
            chars += len(body)
            handle.write(json.dumps({
                "key": hashlib.sha256(canonical(row["url"], source).encode()).hexdigest()[:24],
                "source_id": name, "source_name": source["name"], "url": row["url"],
                "meeting_date": row["meeting_date"], "label": norm(row["label"]),
                "provisional": row["provisional"], "turns": turns, "chars": len(body), "body": body,
            }, ensure_ascii=False) + "\n")
    years = {}
    for row in index:
        years[row["meeting_date"][:4] or "?"] = years.get(row["meeting_date"][:4] or "?", 0) + 1
    summary = {"id": name, "name": source["name"], "list_end": end, "index": len(index), "years": years,
               "tried": done, "bodies": done - len(missing), "chars": chars,
               "missing": missing, "errors": reader.log[:60]}
    (out / f"{name}.summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / f"{name}.index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k not in {"missing", "errors"}}, ensure_ascii=False), flush=True)
    print("missing", len(missing), "errors", reader.log[:3], flush=True)


main()
