#!/usr/bin/env python3
"""Two-stage council meeting monitor (Public Meeting Monitor pattern).

Stage 1 (claude-haiku-5-5) reads each newly observed district-council minute
in full and returns at most three items a citizen would find surprising or
interesting. Each item must quote the minute verbatim; items whose quote is not
found in the minute are dropped before stage 2.

Stage 2 (claude-sonnet-5-5) re-judges the best stage-1 items of the run against
the reporter's criteria and keeps a short list of tips.

Output is a tip list for a reporter. It is never an article candidate and is
never written to the ledgers or briefings. A monthly spend cap stops paid
calls before they start; without ANTHROPIC_API_KEY the run makes no call.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "district-council-pilot"))

BASE = Path(__file__).resolve().parent
OUT = BASE / "output"
WATCH = ROOT / "district-council-pilot" / "output" / "watch" / "state_latest.json"
SOURCES = ROOT / "district-council-pilot" / "sources_25.json"
HISTORY = OUT / "history.json"
SPEND = OUT / "spend.json"
DIGEST = OUT / "digest_latest.md"
TIPS = OUT / "tips_latest.json"
KST = ZoneInfo("Asia/Seoul")

STAGE1_MODEL = "claude-haiku-5-5"
STAGE2_MODEL = "claude-sonnet-5-5"
# USD per million tokens (input, output). Haiku 5.5 doubles past 100K prompt
# tokens, so chunks are kept well below that.
PRICES = {STAGE1_MODEL: (0.10, 0.50), STAGE2_MODEL: (2.00, 10.00)}
MONTHLY_CAP_USD = float(os.getenv("COUNCIL_MONITOR_MONTHLY_CAP_USD", "15"))
MAX_DOCS = 40
MAX_ITEMS_PER_DOC = 3
MAX_STAGE2_ITEMS = 30
CHUNK_CHARS = 60_000
MAX_CHUNKS_PER_DOC = 4
HISTORY_LIMIT = 3000

CRITERIA = """기자(서울 TV 취재기자)의 아이템 기준:
- 시민이 듣고 놀라거나 흥미를 가질 사안이면 된다. 숫자일 필요는 없지만 데이터로 증명되면 더 좋다.
- 심각하거나 갈등일 필요는 없다. 부동산·주거·결혼·교통·생활비 같은 생활 이슈를 환영한다.
- 갈등·비리·예산 낭비도 가능하다. 이미 보도된 사안이어도 다른 각도의 질문이면 된다.
- 피해야 할 것: 회의 절차, 인사말, 일반적인 우려 표명, 값 없는 구호, 단순 일정 소개, 의원 개인 홍보,
  '예산 심사를 했다'처럼 무엇이 문제인지 없는 지적. 구의회 지적 사항을 나열하는 것만으로는 매력이 없다는 평가를 받았다."""

STAGE1_SYSTEM = f"""너는 방송 기자를 돕는 회의록 1차 선별자다. 서울 자치구의회 회의록을 읽고, 시민이 놀라거나 흥미로워할
구체적인 사실·발언을 최대 {MAX_ITEMS_PER_DOC}건 고른다. 없으면 빈 목록을 낸다. 억지로 채우지 않는다.

{CRITERIA}

규칙:
- quote는 회의록 원문에서 한 글자도 바꾸지 않고 그대로 옮긴 연속 구간(20~200자)이어야 한다.
- 발언자는 직책으로만 적는다(예: '구청 ○○과장', '○○위원'). 실명은 쓰지 않는다.
- 발언은 사실이 아니라 주장이다. 확인되지 않은 수치·피해를 단정하지 않는다.
- verify는 기자가 사실을 확인하려면 무엇을 봐야 하는지(자료명, 기관, 비교 대상)를 적는다."""

STAGE2_SYSTEM = f"""너는 서울 TV 보도국 데스크다. 1차 선별된 회의록 단서를 기자 기준으로 다시 판정한다.

{CRITERIA}

각 단서에 대해:
- score: 1~5 (5 = 오늘 취재 착수할 만함, 3 = 추가 확인하면 가능성, 1 = 매력 없음)
- verdict: PURSUE(취재 착수 검토) / VERIFY_FIRST(자료 확인 후 판단) / DROP
- hook: 시민에게 던질 한 문장 질문(앵커 첫 문장처럼). 확인 안 된 사실을 단정하지 않는다.
- reason: 왜 그 점수인지 한두 문장. 서울 전체로 넓히거나 다른 자치구와 비교할 수 있으면 적는다.
같은 사안이 여러 구에서 나오면 duplicate_of에 먼저 나온 id를 적는다."""

STAGE1_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "what": {"type": "string"},
                    "why_citizens_care": {"type": "string"},
                    "quote": {"type": "string"},
                    "speaker_role": {"type": "string"},
                    "verify": {"type": "string"},
                    "interest": {"type": "integer"},
                },
                "required": ["title", "what", "why_citizens_care", "quote", "speaker_role", "verify", "interest"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}
STAGE2_SCHEMA = {
    "type": "object",
    "properties": {
        "judgments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "score": {"type": "integer"},
                    "verdict": {"type": "string", "enum": ["PURSUE", "VERIFY_FIRST", "DROP"]},
                    "hook": {"type": "string"},
                    "reason": {"type": "string"},
                    "duplicate_of": {"type": "string"},
                },
                "required": ["id", "score", "verdict", "hook", "reason", "duplicate_of"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["judgments"],
    "additionalProperties": False,
}


def now_kst():
    return datetime.now(KST).replace(microsecond=0)


def squash(text):
    return re.sub(r"\s+", "", text or "")


def quote_found(quote, body):
    """A quote counts only if it appears in the minute, ignoring whitespace."""
    q = squash(quote)
    return len(q) >= 10 and q in squash(body)


def chunks(body, size=CHUNK_CHARS):
    return [body[i:i + size] for i in range(0, len(body), size)][:MAX_CHUNKS_PER_DOC]


def read_json(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def pending_documents(watch_state, history, limit=MAX_DOCS):
    done = set(history.get("keys", []))
    rows = []
    for source in watch_state.get("last_run", {}).get("results", []):
        for cand in source.get("candidates", []):
            if cand.get("key") in done or not cand.get("url"):
                continue
            rows.append({"key": cand["key"], "url": cand["url"], "meeting_date": cand.get("meeting_date"),
                         "source_id": source["id"], "source_name": source["name"]})
    rows.sort(key=lambda r: (r.get("meeting_date") or ""), reverse=True)
    return rows[:limit]


def fetch_body(row, sources):  # pragma: no cover - network
    from collect_pilot import Client, detail_from, transcript
    source = sources[row["source_id"]]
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


class Spend:
    def __init__(self, ledger, month):
        self.ledger = ledger
        self.month = month
        self.ledger.setdefault("months", {}).setdefault(month, {"usd": 0.0, "calls": 0})

    @property
    def used(self):
        return self.ledger["months"][self.month]["usd"]

    def room(self, cap):
        return self.used < cap

    def add(self, model, usage):
        price_in, price_out = PRICES[model]
        tokens_in = (usage.input_tokens or 0) + (getattr(usage, "cache_creation_input_tokens", 0) or 0) \
            + (getattr(usage, "cache_read_input_tokens", 0) or 0)
        cost = tokens_in / 1e6 * price_in + (usage.output_tokens or 0) / 1e6 * price_out
        month = self.ledger["months"][self.month]
        month["usd"] = round(month["usd"] + cost, 6)
        month["calls"] += 1
        return cost


def ask(client, spend, model, system, user, schema, effort, max_tokens=8000):  # pragma: no cover - network
    response = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
    )
    spend.add(model, response.usage)
    if response.stop_reason != "end_turn":
        raise RuntimeError(f"{model} stopped with {response.stop_reason}")
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)


def stage1(client, spend, row, body):
    found = []
    parts = chunks(body)
    for index, part in enumerate(parts, 1):
        user = (f"회의록: {row['source_name']}의회, 회의일 {row.get('meeting_date') or '미상'}"
                f" (전체 {len(parts)}개 구간 중 {index}번째)\n\n<minutes>\n{part}\n</minutes>")
        result = ask(client, spend, STAGE1_MODEL, STAGE1_SYSTEM, user, STAGE1_SCHEMA, "low")
        found.extend(result.get("items", []))
    grounded = [item for item in found if quote_found(item.get("quote", ""), body)]
    grounded.sort(key=lambda item: item.get("interest", 0), reverse=True)
    return grounded[:MAX_ITEMS_PER_DOC], len(found) - len(grounded)


def stage2(client, spend, items):
    if not items:
        return {}
    lines = []
    for item in items:
        lines.append(json.dumps({
            "id": item["id"], "council": item["source_name"], "meeting_date": item.get("meeting_date"),
            "title": item["title"], "what": item["what"], "why_citizens_care": item["why_citizens_care"],
            "quote": item["quote"], "speaker_role": item["speaker_role"],
        }, ensure_ascii=False))
    user = "1차 선별 단서 목록(JSON 한 줄씩):\n" + "\n".join(lines)
    result = ask(client, spend, STAGE2_MODEL, STAGE2_SYSTEM, user, STAGE2_SCHEMA, "medium", 16000)
    return {j["id"]: j for j in result.get("judgments", [])}


def item_id(row, index):
    return hashlib.sha256(f"{row['key']}|{index}".encode()).hexdigest()[:10]


def render(tips, stats, observed_at):
    keep = [t for t in tips if t.get("verdict") in ("PURSUE", "VERIFY_FIRST") and not t.get("duplicate_of")]
    keep.sort(key=lambda t: (t.get("verdict") != "PURSUE", -t.get("score", 0)))
    out = [
        "# 구의회 회의 모니터 (최근 실행)",
        "",
        f"- 실행: {observed_at.isoformat()} · 새 회의록 {stats['documents']}건 읽음, 본문 실패 {stats['body_missing']}건",
        f"- 1차 단서 {stats['stage1_items']}건(원문 인용 불일치로 버린 것 {stats['ungrounded']}건) → 2차 판정 {stats['stage2_items']}건",
        f"- 이번 달 모델 비용 누계 약 ${stats['month_usd']:.2f} (상한 ${MONTHLY_CAP_USD:.0f})",
        "- 회의 발언은 주장입니다. 아래는 취재 단서이며 기사 후보 판정이 아닙니다.",
        "",
    ]
    if stats.get("stopped"):
        out += [f"> 중단 사유: {stats['stopped']}", ""]
    if not keep:
        out.append("이번 실행에서 남길 단서가 없습니다.")
    for tip in keep:
        label = "취재 착수 검토" if tip["verdict"] == "PURSUE" else "자료 확인 먼저"
        out += [
            f"## [{label} · {tip['score']}점] {tip['title']}",
            "",
            f"- {tip['source_name']}의회 · 회의일 {tip.get('meeting_date') or '미상'} · [회의록 원문]({tip['url']})",
            f"- 질문: {tip.get('hook', '')}",
            f"- 내용: {tip['what']}",
            f"- 원문 인용({tip['speaker_role']}): \"{tip['quote']}\"",
            f"- 확인할 것: {tip['verify']}",
            f"- 판단 근거: {tip.get('reason', '')}",
            "",
        ]
    return "\n".join(out) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-docs", type=int, default=MAX_DOCS)
    args = parser.parse_args(argv)
    observed_at = now_kst()
    history = read_json(HISTORY, {"schema": 1, "keys": []})
    ledger = read_json(SPEND, {"schema": 1, "months": {}})
    spend = Spend(ledger, observed_at.strftime("%Y-%m"))
    stats = {"documents": 0, "body_missing": 0, "stage1_items": 0, "ungrounded": 0, "stage2_items": 0,
             "month_usd": spend.used, "stopped": None}
    watch_state = read_json(WATCH, {})
    rows = pending_documents(watch_state, history, min(args.max_docs, MAX_DOCS))
    tips = []
    if not os.getenv("ANTHROPIC_API_KEY"):
        stats["stopped"] = "ANTHROPIC_API_KEY가 없어 모델을 호출하지 않았습니다."
    elif not spend.room(MONTHLY_CAP_USD):
        stats["stopped"] = "이번 달 비용 상한에 도달해 모델을 호출하지 않았습니다."
    else:
        import anthropic
        client = anthropic.Anthropic()
        sources = {s["id"]: s for s in json.loads(SOURCES.read_text(encoding="utf-8"))}
        candidates = []
        for row in rows:
            if not spend.room(MONTHLY_CAP_USD):
                stats["stopped"] = "실행 도중 이번 달 비용 상한에 도달했습니다."
                break
            body = fetch_body(row, sources)
            history["keys"].append(row["key"])
            if not body:
                stats["body_missing"] += 1
                continue
            stats["documents"] += 1
            try:
                items, dropped = stage1(client, spend, row, body)
            except (anthropic.APIError, RuntimeError, ValueError) as exc:
                print(f"stage1 failed for {row['url']}: {exc}", file=sys.stderr)
                history["keys"].pop()  # retry this minute next run
                continue
            stats["ungrounded"] += dropped
            for index, item in enumerate(items):
                candidates.append({**item, **row, "id": item_id(row, index)})
        stats["stage1_items"] = len(candidates)
        candidates.sort(key=lambda c: c.get("interest", 0), reverse=True)
        chosen = candidates[:MAX_STAGE2_ITEMS]
        stats["stage2_items"] = len(chosen)
        if chosen and spend.room(MONTHLY_CAP_USD * 1.1):
            judged = stage2(client, spend, chosen)
            tips = [{**c, **judged.get(c["id"], {"verdict": "DROP", "score": 0})} for c in chosen]
    stats["month_usd"] = spend.used
    history["keys"] = history["keys"][-HISTORY_LIMIT:]
    write_json(HISTORY, history)
    write_json(SPEND, ledger)
    write_json(TIPS, {"schema": 1, "observed_at": observed_at.isoformat(), "stats": stats,
                      "article_gate": "NOT_EVALUATED", "tips": tips})
    DIGEST.write_text(render(tips, stats, observed_at), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
