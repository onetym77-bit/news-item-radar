#!/usr/bin/env python3
"""Read-only district council pilot. No editorial ledger transitions."""
from __future__ import annotations
import argparse
import gzip
import hashlib
import json
import re
import ssl
import time
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse, parse_qsl, urlencode, urlunparse
from urllib.request import Request, urlopen

BASE = Path(__file__).resolve().parent
KST = timezone(timedelta(hours=9))
SEOUL_CITY_SOURCE = {
    "id": "seoul_city",
    "name": "서울시의회",
    "portal_only": True,
    "clik_assembly_id": "002001",
    "list_url": "https://ms.smc.seoul.kr/kr/assembly/late.do",
    "hosts": ["ms.smc.seoul.kr"],
    "detail_pattern": r"/record/recordView\.do",
    "id_params": ["key"],
}
DATE = re.compile(r"(?<!\d)(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})")
DETAIL = re.compile(r"/(?:viewer/minutes\.do|record/recordView\.do|record/main)(?:\?|$)", re.I)
ERROR_BODY = re.compile(r"행을 찾을 수 없|존재하지 않는 회의록|등록된 회의록이 없")
TOPICS = {
    "주거": ("주택", "전세", "재개발", "재건축", "공가", "임대"),
    "돌봄": ("돌봄", "급식", "밥상", "요양", "어린이집", "장애", "보건"),
    "교통": ("교통", "버스", "주차", "보행", "통학"),
    "생활시설": ("도서관", "체육", "주민자치", "공간", "시설"),
    "안전환경": ("침수", "하수", "폭염", "쓰레기", "악취", "안전"),
    "노동경제": ("노동", "상권", "소상공인", "임금", "일자리"),
}
SIGNALS = ("격차", "부족", "불편", "증가", "감소", "배제", "미달", "지연",
           "이용률", "집행률", "불용", "대기", "부담", "편중")
NUMBER = re.compile(r"\d[\d,.]*\s*(?:%|명|건|원|억|만|곳|대|개)")
UA = "Mozilla/5.0 (compatible; NewsItemRadarPilot/1.0; +https://github.com/onetym77-bit/news-item-radar)"

def norm(text):
    return re.sub(r"\s+", " ", text).strip()

def clean_diagnostic(text):
    return re.sub(r";jsessionid=[A-Za-z0-9]+", ";jsessionid=[REDACTED]", text, flags=re.I)

def day(text):
    m = DATE.search(text)
    if not m:
        return ""
    try:
        return date(*map(int, m.groups())).isoformat()
    except ValueError:
        return ""

class Page(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.in_script = False
        self.script_sources = []
        self.script_text = []
        self.raw_html = html
        self.chunks = []
        self.rows = []
        self.row = None
        self.links = []
        self.anchors = []
        self.anchor = None
        self.speeches = []
        self.speech_chunks = None
        self.speech_depth = 0
        self.speech_has_name = False
        self.speech_has_body = False
        self.assem_depth = 0
        self.frames = []
        self.title = []
        self.in_title = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.in_script = True
            self.script_sources.extend(v for k,v in attrs if k == "src" and v)
        if tag in {"script", "style", "noscript"}:
            self.skip += 1
        if self.skip:
            return
        if tag == "div":
            attributes = dict(attrs)
            classes = attributes.get("class","").split()
            if self.assem_depth:
                self.assem_depth += 1
            elif attributes.get("id") == "assem-content":
                self.assem_depth = 1
            if self.speech_chunks is not None:
                self.speech_depth += 1
                self.speech_has_name |= "content_name" in classes
                self.speech_has_body |= "content_speech" in classes
            elif "speaker_area" in classes or (self.assem_depth and "view_content_item" in classes):
                self.speech_chunks = []
                self.speech_depth = 1
                self.speech_has_name = self.speech_has_body = "speaker_area" in classes
        if tag == "a":
            self.anchor = {"attrs":list(attrs), "chunks":[]}
        if tag == "title":
            self.in_title = True
        if tag == "tr":
            self.row = {"chunks": [], "attrs": []}
        for key, value in attrs:
            if value and key in {"href", "src", "onclick", "data-uid"}:
                if self.row is not None:
                    self.row["attrs"].append([key, value])
                if key in {"href", "src"}:
                    self.links.append(value)
                if key == "src" and tag in {"iframe", "frame"}:
                    self.frames.append(value)

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False
        if tag in {"script", "style", "noscript"}:
            self.skip = max(0, self.skip - 1)
        if self.skip:
            return
        if tag == "div":
            if self.speech_chunks is not None:
                self.speech_depth -= 1
                if self.speech_depth == 0:
                    if self.speech_has_name and self.speech_has_body:
                        self.speeches.append(norm(" ".join(self.speech_chunks)))
                    self.speech_chunks = None
            if self.assem_depth:
                self.assem_depth -= 1
        if tag == "a" and self.anchor is not None:
            self.anchors.append(self.anchor)
            self.anchor = None
        if tag == "title":
            self.in_title = False
        if tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None

    def handle_data(self, text):
        if self.in_script:
            self.script_text.append(text)
        if self.skip or not norm(text):
            return
        text = norm(text)
        self.chunks.append(text)
        if self.speech_chunks is not None:
            self.speech_chunks.append(text)
        if self.anchor is not None:
            self.anchor['chunks'].append(text)
        if self.row is not None:
            self.row["chunks"].append(text)
        if self.in_title:
            self.title.append(text)

def allowed(url, source):
    # portal_only: the site's robots.txt restricts crawling (CLIK_API_RUNBOOK.md).
    if source.get("portal_only"):
        return False
    u = urlparse(url)
    return u.scheme == "https" and u.hostname in source["hosts"]

def canonical(url, source=None):
    u = urlparse(url)
    keys = (source or {}).get("id_params", ["uid", "key"])
    ids = [(k, v) for k, v in parse_qsl(u.query) if k in keys]
    return urlunparse(u._replace(query=urlencode(ids), fragment=""))

def detail_from(attrs, base, source):
    for key, value in attrs:
        if source.get("popup_adapter") and key in {"onclick","href"}:
            match = re.search(r"fn_popup_page\(\s*'(\d+)'\s*,\s*'(\d+)'\s*,\s*'(\d+)'\s*,\s*'(\d+)'\s*,\s*'[^']*'\s*,\s*'[^']*'\s*,\s*'([01])'\s*,\s*1\s*\)",value)
            if match:
                params=dict(zip(("ntime","contype","subtype","num","istemp"),match.groups()))
                return urljoin(base,"/meeting/confer/popup.do")+"?"+urlencode(params)
        if key == "data-uid" and source.get("uid_path") and value.isdigit():
            url = urljoin(base, source["uid_path"]) + "?uid=" + value
            if allowed(url, source):
                return canonical(url, source)
        candidates = [value] if key in {"href", "src"} else re.findall(r"""['"]([^'"]+)['"]""", value)
        for candidate in candidates:
            url = urljoin(base, candidate)
            pattern = source.get("detail_pattern")
            is_detail = bool(re.search(pattern,url)) if pattern else bool(DETAIL.search(url))
            if allowed(url, source) and is_detail and (source.get("path_identity") or any(k in source.get("id_params",["key","uid"]) for k, _ in parse_qsl(urlparse(url).query))):
                return canonical(url, source)
    return ""

def select_rows(page, base, source, count=4):
    rows, seen = [], set()
    source_rows = page.anchors if source.get("anchor_rows") else page.rows
    for r in source_rows:
        label = norm(" ".join(r["chunks"]))
        when = day(label)
        if not re.search(r"\d+\s*(?:대|회)", label) or not re.search(r"본회의|위원회|행정사무감사|개원식|개회식", label):
            continue
        url = detail_from(r["attrs"], base, source)
        identity = url or label
        if identity in seen:
            continue
        seen.add(identity)
        rows.append({"list_rank": len(rows)+1, "meeting_date": when,
                     "label": label[:300], "url": url,
                     "provisional": bool(re.search(r"\[임시\]|임시회의록|임시본", label)),
                     "unresolved_attrs": r["attrs"][:10] if not url else []})
    # Official listing order is preserved. Failures are never replaced with easy pages.
    return rows[:count], len(rows)

def identity_conflict(label, title):
    for pattern in (r"제?\s*(\d+)\s*대", r"제?\s*(\d+)\s*회(?!의)"):
        left, right = re.search(pattern,label), re.search(pattern,title)
        if left and right and left.group(1) != right.group(1):
            return True
    return False

def session_identity_match(label, title):
    """Return true only when both assembly and session numbers agree."""
    pairs = []
    for pattern in (r"제?\s*(\d+)\s*대", r"제?\s*(\d+)\s*회(?!의)"):
        left, right = re.search(pattern, label), re.search(pattern, title)
        if not left or not right:
            return False
        pairs.append(left.group(1) == right.group(1))
    return all(pairs)

def valid_transcript_parts(parts, text):
    korean = len(re.findall(r"[가-힣]", " ".join(parts)))
    if len(parts) >= 2 and korean >= 200:
        return True
    ceremony = re.search(r"(?:개회식|폐회식|개식을?\s*(?:선포|시작)|폐식을?\s*(?:선포|시작))", text)
    return len(parts) == 1 and korean >= 80 and bool(ceremony)

def transcript(page):
    text = norm(" ".join(page.chunks))
    if ERROR_BODY.search(text):
        return "", []
    if valid_transcript_parts(page.speeches, text):
        return " ○ ".join(page.speeches), page.speeches
    speaker = re.compile(
        r"^(?:(?:위원장|부위원장|의장|부의장|위원|의원)\s*[가-힣]{2,5}"
        r"|[가-힣]{2,5}\s*(?:위원|의원)"
        r"|[가-힣·]{0,30}(?:과장|국장|팀장|소장|동장|이사장|대표이사|구청장|담당관|전문위원|담당)\s*[가-힣]{2,5})"
    )
    parts = []
    for chunk in re.split(r"[○◯]", text)[1:]:
        chunk = chunk.strip()
        if parts and re.match(r"(?:출석|결석|청가|서명|기록)", chunk):
            break
        chunk = re.split(r"COPYRIGHT|copyright", chunk, maxsplit=1)[0].strip()
        if speaker.match(chunk):
            parts.append(chunk)
        elif parts and chunk:
            parts[-1] += " ○ " + chunk
    body = " ○ ".join(parts)
    if not valid_transcript_parts(parts, text):
        return "", []
    return body, parts

def review_windows(parts):
    # Navigation terms and generic finance words alone cannot select a passage.
    # No numeric evidence is required: a concrete service phenomenon can start a question.
    ranked = []
    for i, part in enumerate(parts):
        if len(part) < 90:
            continue
        if re.match(r"(?:위원장|부위원장|의장|부의장)\s", part) and len(part) < 1200 and any(t in part for t in ("질의하실", "개의를 선포", "안건순서", "성원이 되었으므로")):
            continue
        topics = [k for k, terms in TOPICS.items() if any(t in part for t in terms)]
        signals = [s for s in SIGNALS if s in part]
        if not topics or not (signals or NUMBER.search(part)):
            continue
        score = min(len(signals), 4) + bool(NUMBER.search(part)) + min(len(topics), 2)
        ranked.append((score, i, topics, signals))
    chosen, used = [], set()
    for score, i, topics, signals in sorted(ranked, key=lambda r:(-r[0],r[1])):
        if i in used:
            continue
        # Only short review pointers are persisted. These are not generated article questions.
        part = parts[i]
        signal_positions = [m.start() for term in signals for m in re.finditer(re.escape(term),part)]
        topic_positions = [m.start() for topic in topics for term in TOPICS[topic] for m in re.finditer(re.escape(term),part)]
        anchors = signal_positions or [m.start() for m in NUMBER.finditer(part)] or topic_positions
        # A selected problem/change signal must survive in the stored context.
        anchor = max(anchors, key=lambda p:sum(abs(q-p)<=220 for q in signal_positions)*8 + sum(abs(q-p)<=220 for q in topic_positions)) if anchors else 0
        start = max(0, anchor-180)
        chosen.append({"turn_index": i, "topics": topics, "signals": signals,
                       "speaker_prefix": part[:65], "character_offset": start,
                       "passage": part[start:start+650],
                       "next_turn_context": parts[i+1][:350] if i+1 < len(parts) else "",
                       "attribution": "발언자·집행부 답변 구분은 원문 대조 필요",
                       "editor_status": "UNREVIEWED"})
        used.update({i-1, i, i+1})
        if len(chosen) == 3:
            break
    return chosen

class Client:
    def __init__(self, source):
        self.source = source
        self.logs = []
        self.stopped = False

    @staticmethod
    def _certificate_failure(exc):
        reason = getattr(exc, "reason", exc)
        return isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(exc)

    def get(self, url, form=None):
        if not allowed(url, self.source) or self.stopped or len(self.logs) >= 10:
            return None
        if self.logs:
            time.sleep(1)
        started = time.monotonic()
        result = {"url": url, "status": 0, "bytes": 0, "method":"POST" if form is not None else "GET"}
        try:
            headers = {"User-Agent":UA,"Accept-Language":"ko"}
            data = urlencode(form).encode("utf-8") if form is not None else None
            if form is not None:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                headers["X-Requested-With"] = "XMLHttpRequest"
            request = Request(url, data=data, headers=headers)
            try:
                response = urlopen(request, timeout=18)
            except (URLError, OSError) as exc:
                if self._certificate_failure(exc) and self.source.get("allow_unverified_tls_fallback") is True:
                    result["tls_mode"] = "HOST_PINNED_COMPATIBILITY"
                    response = urlopen(request, timeout=18, context=ssl._create_unverified_context())
                else:
                    raise
            with response as res:
                result["status"] = res.status
                result["final_url"] = clean_diagnostic(res.url)
                if not allowed(res.url, self.source):
                    raise ValueError("Redirect outside configured official hosts")
                raw = res.read(6_000_001)
                if len(raw) > 6_000_000:
                    raise ValueError("Page exceeds pilot byte limit")
                result["bytes"] = len(raw)
                result["sha256"] = hashlib.sha256(raw).hexdigest()
                for enc in [res.headers.get_content_charset(), "utf-8", "cp949"]:
                    if not enc:
                        continue
                    try:
                        html = raw.decode(enc)
                        break
                    except (UnicodeDecodeError, LookupError):
                        pass
                else:
                    raise ValueError("Unrecognized page encoding")
                return Page(html)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
            result["error"] = str(exc)[:220]
            if isinstance(exc, HTTPError):
                result["status"] = exc.code
                self.stopped = exc.code in {403,429}
            elif not self._certificate_failure(exc) and not isinstance(exc, ValueError):
                result["retryable"] = True
            return None
        finally:
            result["elapsed_ms"] = round((time.monotonic()-started)*1000)
            self.logs.append(result)

def fetch_page(client, url, form=None):
    """Retry one transient transport failure, never a block or parse failure."""
    page = client.get(url, form=form)
    if (
        page is None
        and not getattr(client, "stopped", False)
        and getattr(client, "logs", [])
        and client.logs[-1].get("retryable") is True
    ):
        return client.get(url, form=form)
    return page

def discover_list(page, base, source):
    label = source.get("discover_list_label", "최근회의록")
    for anchor in page.anchors:
        if label not in norm(" ".join(anchor["chunks"])):
            continue
        for key,value in anchor["attrs"]:
            candidates = [value] if key == "href" else re.findall(r"""['"]([^'"]+)['"]""", value or "") if key == "onclick" else []
            for value in candidates:
                url = urljoin(base,value)
                if value and not value.startswith(("#","javascript:")) and allowed(url,source):
                    return url
    return ""

def window_change(current, previous):
    if not current["listing_ok"] or not current["selected"]:
        return "UNKNOWN_COLLECTION"
    rows = current["selected"]
    if len(rows) < current["expected"] or any(not r.get("url") for r in rows):
        return "UNKNOWN_LIST_WINDOW"
    if previous is None:
        return "BASELINE"
    old = previous.get("selected", [])
    if not previous.get("listing_ok") or not old or any(not r.get("url") for r in old):
        return "BASELINE_AFTER_FAILURE"
    if previous.get("expected") != current["expected"]:
        return "BASELINE_WINDOW_CHANGED"
    if len(old) < previous["expected"]:
        return "BASELINE_AFTER_FAILURE"
    def identity(url):
        parsed = urlparse(url)
        return (parsed.path, tuple(sorted(parse_qsl(parsed.query))))
    old_urls = {identity(r["url"]) for r in old}
    return "NEW_IN_VISIBLE_WINDOW" if any(identity(r["url"]) not in old_urls for r in rows) else "NO_NEW_IN_VISIBLE_WINDOW"

def recent_api_rows(records, base, source):
    distinct = {}
    for record in records:
        identity = str(record.get("minId",""))
        when = day(str(record.get("mtgDate","")))
        if not identity.isdigit() or not when:
            raise ValueError("Recent API record lacks a valid identifier or meeting date")
        label = ("[임시회의록] " if record.get("tmpMinYn") == "Y" else "")
        label += f"제 {(record.get('lsnNo') or '')}대 {(record.get('ssnNo') or '')}회 {(record.get('ssnTpNm') or '')} "
        label += f"{(record.get('sessNo') or '')}차 {(record.get('mtgCerClssNm') or '')} {(record.get('mtgNm') or '')} {when}"
        url = urljoin(base,"/assem/viewer.do")+"?minId="+identity
        distinct.setdefault(identity,{"chunks":[label],"attrs":[["href",url]],"sort_date":when,"sort_id":int(identity)})
    return sorted(distinct.values(),key=lambda row:(row["sort_date"],row["sort_id"]),reverse=True)

def load_recent_tabs(client, source):
    records = []
    endpoint = urljoin(source["list_url"],"/assem/recent/LoadingList.json")
    # Exact read-only requests made by the official recent.js: temporary/main/standing/special tabs.
    for group in ("","B","S","T"):
        page = fetch_page(client,endpoint,form={"searchMtgClssGrp":group,
                         "searchTmpMinYn":"Y" if not group else "",
                         "pageIndex":"1","recordCountPerPage":"5"})
        if page is None:
            raise ValueError("Recent API tab fetch failed; partial tab results are not substituted")
        payload = json.loads(page.raw_html)
        if not isinstance(payload,dict) or not isinstance(payload.get("list"),list):
            raise ValueError("Recent API list schema not recognized")
        if any(not isinstance(row,dict) for row in payload["list"]):
            raise ValueError("Recent API row schema not recognized")
        records.extend(payload["list"])
    page = Page("")
    page.rows = recent_api_rows(records,source["list_url"],source)
    return page

def run(source, as_of, count=4, include_archive_body=False):
    client = Client(source)
    listing_url = source["list_url"]
    listing = fetch_page(client, listing_url)
    fallback = source.get("list_fallback_url", listing_url)
    # A separately configured official entry page is a safe retry for transient
    # TLS reset/time-out failures. Never retry a 403/429 block or another host.
    if listing is None and fallback != listing_url and not client.stopped:
        listing_url = fallback
        listing = fetch_page(client, listing_url)
    if listing is not None and source.get("discover_list_label"):
        discovered = discover_list(listing,listing_url,source)
        if discovered:
            listing_url = discovered
            listing = fetch_page(client, discovered)
    api_error = ""
    if listing is not None and source.get("recent_tabs_api"):
        try:
            listing = load_recent_tabs(client,source)
        except (ValueError,TypeError) as exc:
            listing = None
            api_error = str(exc)
    result = {"id":source["id"], "name":source["name"], "list_url":source["list_url"],
              "expected":count, "listing_ok":listing is not None, "effective_list_url":listing_url, "listed":0, "selected":[],
              "public_release_date":None, "selection":f"official_first_page_order_top{count}"}
    if source.get("recent_tabs_api"):
        result["selection"] = f"official_recent_4_tabs_deduplicated_meeting_date_top{count}"
    if api_error:
        result["api_error"] = api_error
    if listing is None:
        result["diagnosis"] = ("PORTAL_ONLY" if source.get("portal_only")
                               else "LIST_API_FAILED" if api_error else "LIST_FETCH_FAILED")
    else:
        selected, total = select_rows(listing, listing_url, source, count)
        result["listed"] = total
        if source.get("diagnostic_js") or not selected:
            result["diagnostic_scripts"] = listing.script_sources[:32]
            inline = "\n".join(listing.script_text)
            functions = re.findall(r"function\s+fn_popup_page[\s\S]{0,2200}",inline)
            result["diagnostic_popup"] = [clean_diagnostic(f) for f in functions[:1]]
            if not selected:
                result["diagnostic_inline_routes"] = [clean_diagnostic(v) for v in re.findall(r".{0,60}(?:location|ajax|url\s*:|\.do).{0,180}",inline)[:12]]
                at = inline.find("/main/getAssemList")
                result["diagnostic_list_function"] = clean_diagnostic(inline[max(0,at-500):at+2300]) if at >= 0 else ""
                result["diagnostic_detail_anchors"] = [a for a in listing.anchors if detail_from(a["attrs"],listing_url,source)][:4]
        if not selected:
            result["diagnosis"] = "LIST_PARSE_EMPTY"
            result["diagnostic_links"] = [u for u in listing.links if any(s in u for s in ("record","minute","confer","recent","viewer"))][:16]
            result["diagnostic_rows"] = listing.rows[:5]
            result["diagnostic_anchors"] = [a for a in listing.anchors if "회의록" in norm(" ".join(a["chunks"]))][:8]
            result["page_title"] = norm(" ".join(listing.title))
            result["diagnostic_frames"] = listing.frames
            at = listing.raw_html.find("최근 6개월")
            result["diagnostic_recent_markup"] = clean_diagnostic(listing.raw_html[max(0,at-300):at+2800]) if at >= 0 else ""
        for row in selected:
            row.update({"body_ok":False, "review_windows":[],
                        "age_days":(as_of-date.fromisoformat(row["meeting_date"])).days if row["meeting_date"] else None,
                        "publication_status":"PROVISIONAL" if row["provisional"] else "UNCONFIRMED"})
            if row["age_days"] is None:
                row["diagnosis"] = "DATE_UNRESOLVED"
            elif row["age_days"] < 0:
                row["diagnosis"] = "FUTURE_MEETING"
            elif not row["url"]:
                row["diagnosis"] = "DETAIL_LINK_UNRESOLVED"
            else:
                page = fetch_page(client, row["url"])
                if page:
                    body, parts = transcript(page)
                    # Some viewers host the transcript in a same-site frame.
                    if not body:
                        inner = detail_from([("src",u) for u in page.frames], row["url"], source)
                        if inner and inner != row["url"]:
                            framed = fetch_page(client, inner)
                            if framed:
                                body, parts = transcript(framed)
                                page = framed
                                row["body_url"] = inner
                    row["body_ok"] = bool(body)
                    if body and include_archive_body:
                        row["_archive_body"] = body
                    row["body_characters"] = len(body)
                    row["body_sha256"] = hashlib.sha256(body.encode("utf-8")).hexdigest() if body else ""
                    row["speech_turns"] = len(parts)
                    row["review_windows"] = review_windows(parts) if body else []
                    row["diagnosis"] = "BODY_OK" if body else "EMPTY_OR_UNPARSED_BODY"
                    if not body:
                        row["diagnostic_speaker_markup"] = [clean_diagnostic(page.raw_html[max(0,m.start()-220):m.end()+550]) for m in list(re.finditer(r"위원장|의사담당",page.raw_html))[:4]]
                        row["diagnostic_text_tail"] = norm(" ".join(page.chunks))[-600:]
                    row["title"] = norm(" ".join(page.title))
                    row["title_date"] = day(row["title"])
                    rawtext = norm(" ".join(page.chunks))
                    heading = re.search(r"일\s*시\s*[:：]?\s*(20\d{2}.{0,30})", rawtext)
                    row["header_date"] = day(heading.group(1)) if heading else ""
                    dates = [d for d in (row["title_date"],row["header_date"]) if d]
                    row["date_conflict"] = any(d != row["meeting_date"] for d in dates)
                    row["date_crosschecked"] = bool(dates) and not row["date_conflict"]
                    row["identity_conflict"] = identity_conflict(row["label"],row["title"])
                    row["identity_crosschecked"] = session_identity_match(row["label"], row["title"])
                    row["metadata_check"] = (
                        "CONFLICT"
                        if row["date_conflict"] or row["identity_conflict"]
                        else "MATCH"
                        if row["date_crosschecked"] or row["identity_crosschecked"]
                        else "UNVERIFIED"
                    )
                    if row["metadata_check"] == "CONFLICT":
                        row["diagnosis"] = "BODY_METADATA_CONFLICT"
                        row["review_windows"] = []
                else:
                    row["diagnosis"] = "DETAIL_FETCH_FAILED"
            result["selected"].append(row)
        if selected:
            complete = len(selected)==count and all(r["body_ok"] for r in selected)
            metadata_ok = all(r.get("metadata_check") == "MATCH" for r in selected)
            result["diagnosis"] = "SAMPLE_COMPLETE" if complete and metadata_ok else "SAMPLE_METADATA_REVIEW" if complete else "SAMPLE_INCOMPLETE"
    result["requests"] = client.logs
    result["tls_fallback_used"] = any(row.get("tls_mode") == "HOST_PINNED_COMPATIBILITY" for row in client.logs)
    result["bodies"] = sum(r["body_ok"] for r in result["selected"])
    result["documents_with_review_windows"] = sum(bool(r["review_windows"]) for r in result["selected"])
    result["metadata_matched"] = sum(r.get("metadata_check") == "MATCH" for r in result["selected"])
    result["editorial_precision"] = None
    return result

def official_archive_records(results, sources):
    """Convert verified official-page bodies into the shared archive schema.

    The full body is removed from the observation payload before it is logged or
    written. It is only retained in the private runtime gzip used by the
    semantic reader.
    """
    source_by_id = {source["id"]: source for source in sources}
    captured_at = datetime.now(KST).isoformat(timespec="seconds")
    records = []
    for result in results:
        source = source_by_id[result["id"]]
        for row in result.get("selected", []):
            body = row.pop("_archive_body", "")
            if (
                not body
                or not row.get("meeting_date")
                or not row.get("url")
                or row.get("metadata_check") == "CONFLICT"
            ):
                continue
            document_url = row.get("body_url") or row["url"]
            identity = canonical(document_url, source)
            digest = row.get("body_sha256") or hashlib.sha256(
                body.encode("utf-8")
            ).hexdigest()
            records.append({
                "schema": 1,
                "document_id": (
                    f"OFFICIAL:{source['id']}:"
                    + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
                ),
                "source_id": source["id"],
                "source_name": source["name"],
                "assembly_id": source.get("clik_assembly_id", ""),
                "meeting_date": row["meeting_date"],
                "title": row.get("label") or row.get("title") or "회의록",
                "document_url": document_url,
                "official_list_url": source["list_url"],
                "body_sha256": digest,
                "body": body,
                "captured_at_kst": captured_at,
                "transport": "OFFICIAL_COUNCIL_PAGE",
            })
    return records


def write_official_archive(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        for row in records:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def write(results, as_of, output=None):
    output = output or BASE / "output"
    output.mkdir(parents=True,exist_ok=True)
    payload = {"collected_at":datetime.now(KST).isoformat(timespec="seconds"),
               "as_of":str(as_of), "intended_documents":sum(r["expected"] for r in results), "sources":results,
               "editorial_precision":None, "core_source_status":"NOT_EVALUATED"}
    (output/"pilot_latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2),encoding="utf-8")
    lines = [f"# 자치구의회 {len(results)}곳 수집 연결 점검","",f"기준일: {as_of}",
             "공식 목록 앞부분을 고정 선정. 접근 실패는 대체하지 않음. 공개일은 미확인.",
             "자동 발언 단서는 편집 판정 전이며 질문 정밀도·핵심소스 승인으로 계산하지 않음.","",
             "| 구 | 목록행 | 선정 | 본문 | 검토문단 있는 문서 | 수집 판정 |",
             "|---|---:|---:|---:|---:|---|"]
    for r in results:
        lines.append(f"| {r['name']} | {r['listed']} | {len(r['selected'])}/{r['expected']} | {r['bodies']}/{r['expected']} | {r['documents_with_review_windows']} | {r['diagnosis']} |")
        print("METRIC "+json.dumps({k:r[k] for k in ("id","listed","bodies","documents_with_review_windows","metadata_matched","diagnosis","change_status")},ensure_ascii=False))
    for r in results:
        print("SOURCE "+json.dumps({k:v for k,v in r.items() if k not in {"selected","requests"}},ensure_ascii=False))
        lines += ["",f"## {r['name']}","",f"- 신규 여부: {r['change_status']} (이전 관측이 있어야 판정)"]
        for row in r["selected"]:
            lines += [f"- {row['meeting_date']} · {row['label']} · {row['diagnosis']}",
                      f"  - 원문: {row['url'] or '주소 추출 실패'}",
                      f"  - 임시본 표시: {row['provisional']} / 회의 후 경과: {row['age_days']}일"]
            print("DOCUMENT "+json.dumps(row,ensure_ascii=False))
        for request in r["requests"]:
            print("REQUEST "+json.dumps(request,ensure_ascii=False))
    (output/"pilot_latest.md").write_text("\n".join(lines)+"\n",encoding="utf-8")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--as-of",type=date.fromisoformat,default=datetime.now(KST).date())
    parser.add_argument("--sources",type=Path,default=BASE/"sources.json")
    parser.add_argument("--per-source",type=int,choices=range(1,5),default=4)
    parser.add_argument("--workers",type=int,choices=range(1,5),default=1)
    parser.add_argument("--output",type=Path,default=BASE/"output")
    parser.add_argument("--previous",type=Path)
    parser.add_argument("--archive-output",type=Path)
    parser.add_argument("--include-seoul-city",action="store_true")
    parser.add_argument("--source-id",nargs="+")
    args = parser.parse_args()
    sources = json.loads(args.sources.read_text(encoding="utf-8"))
    if args.include_seoul_city:
        sources = [SEOUL_CITY_SOURCE, *sources]
    if len({s["id"] for s in sources}) != len(sources):
        parser.error("Duplicate source identifiers")
    if args.source_id:
        if set(args.source_id) - {s["id"] for s in sources}:
            parser.error("Unknown source identifier")
        sources = [s for s in sources if s["id"] in args.source_id]
    old = {}
    if args.previous and args.previous.is_file():
        old = {r["id"]:r for r in json.loads(args.previous.read_text(encoding="utf-8"))["sources"]}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(
            lambda source: run(
                source, args.as_of, args.per_source,
                include_archive_body=bool(args.archive_output),
            ),
            sources,
        ))
    for result in results:
        result["change_status"] = window_change(result,old.get(result["id"]))
    if args.archive_output:
        write_official_archive(
            args.archive_output,
            official_archive_records(results, sources),
        )
    write(results,args.as_of,args.output)
    # Successful diagnostic execution is distinct from source availability.
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
