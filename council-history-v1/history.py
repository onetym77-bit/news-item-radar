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
from urllib.request import HTTPCookieProcessor, build_opener, install_opener

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "district-council-pilot")]
from collect_pilot import Client, canonical, day, detail_from, norm, select_rows, transcript  # noqa: E402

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
}
TERMS = {"gangbuk": "/kr/minutes/search.do?flag=all&mem_sch=all&cmt_sch=all&th_sch={t}&page={n}"}
SESSIONS = {"dobong", "gangseo", "guro", "gangdong"}
TREES = {"junggu", "seocho", "seodaemun"}


class Reader:
    def __init__(self, source, out):
        self.source, self.out, self.log = source, out, []
        install_opener(build_opener(HTTPCookieProcessor()))  # some lists tie a form token to a session cookie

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


def as_json(page):
    try:
        return json.loads(page.raw_html) if page else None
    except ValueError:
        return None


def add(reader, rows, url, label, when):
    url = canonical(urljoin(reader.source["list_url"], url), reader.source)
    rows.setdefault(url, {"url": url, "label": norm(re.sub(r"<[^>]+>", " ", label)), "meeting_date": when,
                          "provisional": "임시회의록" in label or "[임시]" in label})


def recent(title):
    """False only when a node's own date range ended before the start date."""
    dates = re.findall(r"(\d{4})[.\-](\d{1,2})[.\-](\d{1,2})", title)
    return not dates or max("%s-%02d-%02d" % (y, int(m), int(d)) for y, m, d in dates) >= SINCE


def walk(reader, rows, children, leaf, nodes, path, depth=0):
    failed = 0
    for i, node in enumerate(nodes or []):
        title = str(node.get("title") or "")
        if not recent(title):
            continue
        found = leaf(node)
        if found:
            add(reader, rows, found, f"{path} {title}", day(title) or day(path))
            continue
        request = children(node)
        if not request or depth > 5:
            continue
        page = reader.get(*request, keep=f"tree{depth}" if i == 0 else "")
        below = as_json(page)
        if below is None:
            failed += 1
            continue
        failed += walk(reader, rows, children, leaf, below, f"{path} {title}", depth + 1)
    return failed


def tree_seocho(reader, rows):
    base = "/kr/minutes/pages/period_Ajax.do?type="

    def children(node):
        mode = node.get("mode")
        keys = {"cha": ("th", "sesn"), "committee": ("th", "mtgnm_id", "sesn"), "odr": ("th", "mtgnm_id", "sesn")}.get(mode)
        return keys and (base + mode + "&" + urlencode({k: node[k] for k in keys if k in node}),)

    def leaf(node):
        found = re.search(r"MINTS_SN=(\d+)", json.dumps(node))
        number = found.group(1) if found else node.get("mints_sn") or node.get("MINTS_SN")
        return number and f"/main/minutes/html/MinutesView.do?MINTS_SN={number}"

    top = as_json(reader.get(base + "th", keep="tree"))
    return f"TREE failed={walk(reader, rows, children, leaf, top, '')}"


def tree_junggu(reader, rows):
    entry = reader.get("/kr/minutes/table", keep="table")
    token = dict(re.findall(r"'(jy_tName)'\s*:\s*'([0-9a-f]+)'", entry.raw_html if entry else ""))

    def children(node):
        keys = {"session": ("cl_type", "th"), "committee": ("cl_type", "th", "session", "type"),
                "order": ("xml_file", "cl_type", "th", "session", "code")}.get(node.get("mode"))
        if not keys:
            return None
        data = {k: node[k] for k in keys if node.get(k) is not None}
        path = f"/kr/minutes/ajax_{node['mode']}_list"
        return path, {**data, **token}

    def leaf(node):
        found = re.search(r"uid['\"\\]*\s*[=:]\s*['\"\\]*(\d+)", json.dumps(node))
        return found and f"/record/main?uid={found.group(1)}"

    top = as_json(reader.get("/kr/minutes/ajax_th_list", form=token, keep="tree"))
    return f"TREE failed={walk(reader, rows, children, leaf, top, '')}"


def tree_seodaemun(reader, rows):
    base, failed = "/assem/search/simple/", 0
    for year in range(2026, int(SINCE[:4]) - 1, -1):
        listing = as_json(reader.get(f"{base}LoadingSession_Year.json?" + urlencode(
            {"searchLsnNo": "", "searchCdYear": year, "searchMtgClssGrp": ""}), keep=f"year{year}"))
        failed += listing is None
        for session in listing or []:
            docs = as_json(reader.get(f"{base}LoadingList.json?" + urlencode(
                {"searchSsnNo": session.get("ssnNo"), "searchMtgClssGrp": "", "searchCdYear": year}), keep=f"list{year}"))
            failed += docs is None
            for doc in docs or []:
                if not doc.get("minId"):
                    continue
                when = day(str(doc.get("mtgDate") or "")) or day(json.dumps(doc, ensure_ascii=False))
                label = " ".join(str(doc.get(k) or "") for k in ("lsnNo", "ssnNo", "ssnTpNm", "sessNo", "mtgCerClssNm", "mtgNm"))
                add(reader, rows, f"/assem/viewer.do?minId={doc['minId']}", label + (" [임시]" if doc.get("tmpMinYn") == "Y" else ""), when)
    return f"TREE failed={failed}"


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
    if REQ.get("only", {}).get(name):  # minutes that timed out earlier: [url, date, label]
        end = "ONLY"
        for url, when, label in REQ["only"][name]:
            rows[url] = {"url": url, "meeting_date": when, "label": label, "provisional": "임시" in label}
    elif name in PAGED:
        end = paged(reader, PAGED[name], rows)
    elif name in TERMS:
        end = " ".join(paged(reader, TERMS[name], rows, t=t) for t in (10, 9, 8))
    elif name in SESSIONS:
        end = sessions(reader, rows)
    elif name in TREES:
        end = globals()["tree_" + name](reader, rows)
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
                if len(missing) >= 40 and done == len(missing):
                    break  # nothing is readable here; do not keep asking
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
