"""Sanction and public-service notices of Seoul, with what was violated (no model call).

The notice watch used to drop every 행정처분·공시송달 title as routine. The title says
nothing, but the attached notice names the firm or place, the violation and the penalty.
Recipient lists and forms are never opened, and personal names are masked.
"""
from __future__ import annotations

import re
from datetime import timedelta
from html import unescape
from pathlib import PurePath

from build_desk import squash

DAYS = 7        # 연휴에 올라온 것도 놓치지 않게 겹쳐 읽는다
LIMIT = 25
SANCTION = re.compile(r"행정처분|시정\s?명령|영업\s?정지|등록\s?말소|업무\s?정지|이행강제금|대집행|강제\s?집행|철거|퇴거|명도|변상금|무단\s?점유|"
                      r"과징금|부정\s?수급|환수|처분\s?(?:사전\s?)?통지|공시송달|과태료")
# 받는 사람만 많고 이야기가 없는 것
BULK = re.compile(r"전용차로|주정차|운행\s?제한|자동차|세입세출외|지방세|체납|환급|주민등록|수도요금|하이패스|통행료")
SKIP_FILE = re.compile(r"명단|대상자|서식|의견\s?제출|이의|신청서|양식|안내")
ATTACHMENT = re.compile(r'<a href="(https://seoulboard\.seoul\.go\.kr/comm/getFile\?[^"]+)"[^>]*>([^<]+)</a>')
DETAIL = re.compile(r"위반\s?(?:내용|사항|행위|사실)|처분\s?(?:내용|사항|종류|사유|원인)|소재지|현장|업\s?체\s?명|상\s?호|사업장")


def sanction_rows(state, today, days=DAYS):
    floor = (today - timedelta(days=days)).isoformat()
    rows = [r for r in state.get("records", {}).values()
            if r.get("source") == "SEOUL_NOTICE" and (r.get("posted") or "") >= floor and not r.get("gone")
            and SANCTION.search(r["title"]) and not BULK.search(r["title"])]
    return sorted(rows, key=lambda r: (r["posted"], r["key"]), reverse=True)[:LIMIT]


def attachments(page):
    found = {}
    for url, name in ATTACHMENT.findall(page):
        name = squash(unescape(name))
        if PurePath(name).suffix.lower() in (".pdf", ".hwpx") and not SKIP_FILE.search(name):
            found.setdefault(unescape(url), name)
    return list(found.items())[:2]


def notice_body(page):
    """Text between the attachment list and the licence footer of the city board."""
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", page)
    start = max((m.end() for m in ATTACHMENT.finditer(text)), default=text.find("공고마감일자"))
    end = text.find("공공누리", start)
    return text[start:end if end > 0 else None] if start >= 0 else ""


def essence(text, mask, size=520):
    """From the first field that says what happened; masked before it is cut."""
    text = mask(text)
    text = squash(re.sub(r"(?:\s*\|\s*)+", " | ", text))
    first = DETAIL.search(text)
    return text[max(0, first.start() - 40):][:size].strip(" |") if first else ""


def sanction_items(rows, texts):
    items = []
    for row in rows:
        text = texts.get(row["key"], "")
        items.append({"id": f"NOTICE|{row['key']}|SANCTION", "source": "SANCTION", "title": row["title"], "date": row["posted"],
                      "url": row["url"], "text": " · ".join(filter(None, [row.get("dept"), text or "위반 내용은 첨부 파일에 있어 자동으로 읽지 못함. 링크를 열어 확인"]))})
    return items


def collect_sanctions(state, today):  # pragma: no cover - network
    from bodies import allowed, decode, fetch, hwpx_text, mask_names, page_text, pdf_text, why_not
    rows, texts, blocked, failed = sanction_rows(state, today), {}, set(), 0
    for row in rows:
        try:
            if not allowed(row["url"]):
                blocked.add(f"www.seoul.go.kr({why_not(row['url'])})")
                continue
            page = decode(*fetch(row["url"]))
            text = essence(page_text(notice_body(page)), mask_names)
            for url, name in attachments(page):
                if text:
                    break
                if not allowed(url):
                    blocked.add(f"seoulboard.seoul.go.kr({why_not(url)})")
                    break
                raw = fetch(url, limit=10_000_000, timeout=25)[0]
                text = essence((pdf_text if name.lower().endswith(".pdf") else hwpx_text)(raw), mask_names)
            texts[row["key"]] = text
        except Exception:
            failed += 1
    note = f"최근 {DAYS}일, 본문 확인 {sum(map(bool, texts.values()))}건"
    if blocked:
        note += " · 안 읽음: " + ", ".join(sorted(blocked))
    return sanction_items(rows, texts), note + (f" · 실패 {failed}건" if failed else "")
