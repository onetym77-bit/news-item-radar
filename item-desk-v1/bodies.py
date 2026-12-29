"""Read the bodies behind a title: audit PDFs, local articles, sanction notices.

A title rarely says where, who and what went wrong. These helpers fetch the body,
keep only the few passages that do, and forget the rest. No body, passage or
personal name is written to the committed state.
"""
from __future__ import annotations

import html
import io
import json
import re
import time
import zipfile
from functools import lru_cache
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from build_desk import AFFECTED, sentences, squash, story_passages

AGENT = "NewsItemRadarReadOnlyPilot"
HEADERS = {"User-Agent": f"{AGENT}/1.0"}
# 고른 대목은 AI가 읽는다. AI 로봇을 이름으로 막은 곳도 막은 것으로 본다.
READERS = (AGENT, "ClaudeBot", "Claude-User", "Claude-Web", "anthropic-ai", "GPTBot")
CONTACT = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?<!\d)0\d{1,2}[-. )]{0,2}\d{3,4}[-. ]?\d{4}(?!\d)")
PDF_PAGES = 250
PASSAGE = 420
UNREADABLE = {}
# 기사 끝의 "무단전재 금지"가 무단점유 같은 낱말로 잘못 걸리지 않게 잘라 낸다.
TAIL = re.compile(r"저작권자|무단\s?전재|재배포\s?금지|다른\s?기사\s?보기|기사제보|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
# 정치인 동정과 수상 소감은 '계속', '주민'이 많아 점수가 높게 나온다.
POLITICS = re.compile(r"당협위원장|공천|의정활동|선거|달인|수상|표창|혐의없음|신년사")


# --- 읽어도 되는가 ----------------------------------------------------------

@lru_cache(maxsize=None)
def robots_text(root):  # pragma: no cover - network
    """robots.txt of one site; "" when it has none, None when it cannot be read."""
    for wait in (0, 3):
        time.sleep(wait)
        try:
            with urlopen(Request(root + "/robots.txt", headers=HEADERS), timeout=15) as resp:
                text = resp.read(200_000).decode("utf-8", errors="replace")
            break
        except HTTPError as exc:
            if exc.code in (404, 410):
                return ""
            UNREADABLE[root] = str(exc.code)
        except Exception as exc:
            UNREADABLE[root] = type(getattr(exc, "reason", exc)).__name__
    else:
        return None
    return "" if text.lstrip()[:1] == "<" else text  # 없는 주소에 안내 화면을 돌려주는 곳


def permitted(robots, url):
    if robots is None:  # 확인하지 못하면 읽지 않는다
        return False
    parts = urlparse(url)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    groups = robots_groups(robots)
    return all(path_allowed(groups, reader, path) for reader in READERS)


def robots_groups(robots):
    """RFC 9309: blank lines do not end a group. The standard library read them differently by version."""
    groups, names, open_group = {}, [], False
    for line in robots.lstrip("\ufeff").splitlines():
        field, _, value = line.split("#")[0].partition(":")
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            names = names + [value.lower()] if open_group else [value.lower()]
            open_group = True
            groups.setdefault(value.lower(), [])
        elif field in ("allow", "disallow"):
            open_group = False
            if value:
                for name in names:
                    groups[name].append((field == "allow", value))
    return groups


def path_allowed(groups, reader, path):
    """The longest matching rule wins; allow wins a tie."""
    own = [rules for name, rules in groups.items() if name != "*" and name and name in reader.lower()]
    rules = [r for group in own for r in group] if own else groups.get("*", [])
    hits = [(len(rule), allow) for allow, rule in rules
            if re.match(re.escape(rule).replace(r"\*", ".*").removesuffix(r"\$") + ("$" if rule.endswith("$") else ""), path)]
    return max(hits)[1] if hits else True


def why_not(url):
    """막혔다는 말과 확인하지 못했다는 말을 구별해 적는다."""
    code = UNREADABLE.get("https://" + urlparse(url).netloc)
    return f"robots 확인 실패 {code}" if code else "robots로 막힘"


def allowed(url):  # pragma: no cover - network
    parts = urlparse(url)
    return parts.scheme == "https" and permitted(robots_text(f"https://{parts.netloc}"), url)


def fetch(url, limit=3_000_000, timeout=15):  # pragma: no cover - network
    with urlopen(Request(url, headers=HEADERS), timeout=timeout) as resp:
        raw = resp.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("body too large")
        return raw, resp.headers.get_content_charset()


def decode(raw, charset=None):
    named = charset or next(iter(re.findall(rb"charset=[\"']?([\w-]+)", raw[:3000])), b"utf-8")
    named = named.decode() if isinstance(named, bytes) else named
    try:
        return raw.decode(named, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


# --- 개인 이름 --------------------------------------------------------------

SURNAME = "김이박최정강조윤장임한오서신권황안송류유전홍고문양손배백허남심노하곽성차주우구민진지엄채원천방공현함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어은편용"
NAME = rf"[{SURNAME}][가-힣]{{1,3}}"
HOLDER = r"(?:대\s*표\s*자?|성\s*명|이\s*름|소\s*유\s*자|점\s*유\s*자|체\s*납\s*자|수\s*취\s*인|대\s*상\s*자|당\s*사\s*자|건\s*축\s*주|위\s*반\s*자)"
# 끝 글자로 가르면 '길동'이나 '민지'가 새므로, 표에 흔한 낱말만 이름이 아닌 것으로 본다.
NOT_NAME = set("""위반 위반일 위반자 소재지 주소 주소지 주식회사 유한회사 과태료 과징금 이사 이사불명 소유자 대표 대표자 성명 이름 전화 전화번호 지번 지적 지목
용도 용도지역 구조 면적 건축주 건축물 건물 토지 도로 공고 공고일 공고문 고시 정지 정비 정지기간 부과 부과일 부재 기간 기한 기타 기준 주차장 주택 조합 조치 조항
고지서 반송 반송사유 변경 변상금 사유 사항 금액 문서 문서번호 연번 연락처 순번 송달 수취인 원인 현장 현장명 허가 신고 신청 심의 제목 구분 구역 차량 차량번호 도급 하도급
유통 유통업 건설 건설업 건축공사업 토목공사업 전문공사업 단독주택 공동주택 근린생활 강남 강동 강서 강북 노원 도봉 마포 서초 성동 성북 송파 양천 용산 은평 종로 중구 구로 금천 관악 광진 동작
강남구 강동구 강서구 강북구 노원구 도봉구 마포구 서초구 성동구 성북구 송파구 양천구 은평구 구로구 금천구 관악구 광진구 동작구 서울 경기 인천 전용면적""".split())


def _person(word):
    return bool(re.fullmatch(NAME, word)) and word not in NOT_NAME


def mask_names(text):
    """Blank personal names and contacts in notices. Prefers hiding too much to leaving a name."""
    text = CONTACT.sub("[연락처]", text)
    text = re.sub(rf"({HOLDER}\s*[:：)]?\s*[|]?\s*)({NAME})(?![가-힣])",
                  lambda m: m[0] if m[2] in NOT_NAME else m[1] + "[이름]", text)
    text = re.sub(rf"(?<![가-힣])({NAME})(?=\s*(?:씨|님|귀하|외\s*\d+\s*(?:명|인)|에\s*대한\s*(?:과태료|이행강제금|공시송달)))",
                  lambda m: m[0] if m[1] in NOT_NAME else "[이름]", text)
    text = re.sub(r"\(\s*([가-힣]{2,4})\s*\)", lambda m: "([이름])" if _person(m[1]) else m[0], text)
    # 표의 칸 하나, 또는 앞뒤가 비어 있는 세 글자 이름
    return re.sub(r"(?<=[|\n])\s*([가-힣](?:\s?[가-힣]){1,2})\s*(?=[|\n])",
                  lambda m: " [이름] " if _person(m[1].replace(" ", "")) else m[0], text)


# --- 문서에서 글자만 ---------------------------------------------------------

def page_text(page):
    """Visible text of HTML; table cells are kept apart with |."""
    page = re.sub(r"(?is)<(script|style|noscript|figure|iframe).*?</\1>|<!--.*?-->", " ", page)
    page = re.sub(r"(?i)</t[dh]>", " | ", page)
    page = re.sub(r"(?i)<br[^>]*>|</(?:p|tr|li|div|h\d)>", "\n", page)
    return re.sub(r"[ \t\xa0]+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page)))


ARTICLE = re.compile(r"(?is)<(article|div|section)\b[^>]*(?:id|class|itemprop)=[\"'][^\"']*"
                     r"(?:article-view-content-div|articleBody|article_body|article-body|news_body|view_con|entry-content)[^\"']*[\"'][^>]*>")


def article_text(page):
    """Body of a news page, or "" when it cannot be told from menus and lists."""
    for raw in re.findall(r"(?is)<script[^>]*application/ld\+json[^>]*>(.*?)</script>", page):
        try:
            data = json.loads(raw, strict=False)
        except ValueError:
            continue
        for row in data if isinstance(data, list) else [data]:
            if isinstance(row, dict) and len(str(row.get("articleBody") or "")) > 200:
                return squash(page_text(str(row["articleBody"])))
    start = ARTICLE.search(page)
    if not start:
        return ""
    depth, tag = 1, start[1].lower()
    for mark in re.finditer(rf"(?i)<(/?){tag}\b[^>]*>", page[start.end():]):
        depth += -1 if mark[1] else 1
        if depth == 0:
            return squash(page_text(page[start.end():start.end() + mark.start()]))
    return ""


def pdf_text(raw):
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(raw))
    parts, size = [], 0
    for page in reader.pages[:PDF_PAGES]:
        contents = page.get_contents()
        if contents is not None and len(contents.get_data()) > 5_000_000:
            continue
        parts.append(page.extract_text() or "")
        size += len(parts[-1])
        if size > 600_000:
            break
    return "\n".join(parts)


def hwpx_text(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = sorted(n for n in archive.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n))
        if sum(archive.getinfo(n).file_size for n in names) > 20_000_000:
            raise ValueError("document too large")
        xml = "\n".join(archive.read(n).decode("utf-8", errors="replace") for n in names)
    xml = re.sub(r"</hp:tc>", " | ", xml)
    xml = re.sub(r"</hp:p>|</hp:tr>", "\n", xml)
    return re.sub(r"[ \t]+", " ", html.unescape(re.sub(r"<[^>]+>", "", xml)))


# --- 감사 결과 전문 ----------------------------------------------------------

# 감사 문서는 띄어쓰기가 사라진 채 추출되는 일이 많아 낱말 사이 빈칸을 가리지 않는다.
WRONG = re.compile(r"무단|방치|미작동|작동하지|고장|파손|누수|균열|부식|훼손|침수|붕괴|추락|화재|유통기한|소비기한|외부인|비어\s?있|공실|미사용|"
                   r"미설치|설치하지|미실시|실시하지|점검하지|폐쇄|무허가|불법|허위|미반환|미납|체납|만료|중단|사용\s?금지|안전사고|퇴거|거부|초과\s?(?:수용|입소|거주)|학대")
FOUND = re.compile(r"확인되|확인하|확인한|나타났|드러났|하고\s?있|되고\s?있|있었|있어|그럼에도|불구하고|초래|아니하|않은|않고|못하")
PEOPLE = re.compile(AFFECTED.pattern + r"|외부인|입소자|입소|이용자|이용인|아동|청소년|시민|수급자|보행자|승객|간병인|입주자|임차인|수강생")
FORMAL = re.compile(r"제\s?\d+\s?조|위원회|수의\s?계약|낙찰|입찰|공가|출장|승진|시행세칙|취업규칙|이라 ?한다|말함|별표|예규|훈령|배점|평정|손해배상|특허")
COUNT = re.compile(r"\d[\d,.]*\s?(?:억|만|천|백)?\s?(?:원|명|건|%|곳|개소|세대|호|대|㎡|년|개월|일간)")


def audit_score(text):
    wrong, found, people, counts, formal = (len(set(p.findall(text))) for p in (WRONG, FOUND, PEOPLE, COUNT, FORMAL))
    if not (wrong and found and people and counts):
        return 0
    return 3 * min(wrong, 4) + 2 * min(people, 3) + min(found, 3) + min(counts, 3) - 2 * formal


def audit_passages(text, limit=4, floor=10):
    parts = sentences(text)
    scored = sorted(((audit_score(" ".join(parts[i:i + 3])), i) for i in range(len(parts))), key=lambda r: (-r[0], r[1]))
    taken = []
    for score, i in scored:
        if score < floor or len(taken) == limit:
            break
        if all(abs(i - j) > 4 for j in taken):
            taken.append(i)
    return [centre(" ".join(parts[i:i + 3]), WRONG) for i in taken]


def centre(text, pattern, size=PASSAGE):
    """Cut to size around the words that made the passage worth reading."""
    if len(text) <= size:
        return text
    spots = [m.start() for m in pattern.finditer(text)]
    best = max(spots, key=lambda s: sum(s - 60 <= other < s + size - 60 for other in spots), default=0)
    at = max(0, min(best - 60, len(text) - size))
    return ("…" if at else "") + text[at:at + size] + ("…" if at + size < len(text) else "")


# --- 기사 본문 ----------------------------------------------------------------

def press_passages(text, limit=1):
    """The same search the council minutes get."""
    tail = TAIL.search(text, min(len(text), 200))
    text = text[:tail.start()] if tail else text
    if len(POLITICS.findall(text)) >= 2:
        return []
    rows = story_passages([{"body": text, "key": "", "source_name": "", "meeting_date": ""}])
    return [(r["score"], r["text"][:PASSAGE]) for r in rows[:limit]]


def read_articles(items, per_host=15, pause=1.0):  # pragma: no cover - network
    """Attach passages to press items. One worker per paper, one request a second."""
    from concurrent.futures import ThreadPoolExecutor
    hosts, report = {}, {"read": 0, "blocked": set(), "failed": set(), "unparsed": set()}
    for item in items:
        hosts.setdefault(urlparse(item["url"]).netloc, []).append(item)

    def one(host, rows):
        for item in rows[:per_host]:
            url = re.sub(r"^http://", "https://", item["url"])
            if not allowed(url):
                report["blocked"].add(f"{item['channel']}({why_not(url)})")
                return
            try:
                body = article_text(decode(*fetch(url)))
            except Exception:
                report["failed"].add(item["channel"])
                continue
            finally:
                time.sleep(pause)
            if len(body) < 150:
                report["unparsed"].add(item["channel"])
                continue
            report["read"] += 1
            found = press_passages(body)
            if found:
                item["story_score"], item["passages"] = found[0][0], [text for _, text in found]

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda pair: one(*pair), hosts.items()))
    return report
