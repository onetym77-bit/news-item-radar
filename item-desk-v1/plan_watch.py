"""Seoul plan readings and decisions from the open-data list OA-20284 (no key, no model call).

Two signs, both read from the notice title and the stated reason:
* a word nobody used in the last three years that three or more offices start using within 45 days
  (backtest on 2025~2026: only '보정계수', the change behind the 모아타운 item, by 2026-03-09)
* a figure before and after written in the reason (임대 28세대 → 20세대)

The list carries no plan tables, so most before/after figures still need the original notice.
Offices register late (median 19 days, one in ten after 132). The staff-name column is never read.
"""
from __future__ import annotations

import csv
import io
import re
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

OA = "OA-20284"
URL = f"https://data.seoul.go.kr/dataList/{OA}/S/1/datasetView.do"
LOOKBACK, SPREAD, OFFICES, SHOW = 1095, 45, 3, 14
MAX_FIGURES = 12
PARTICLE = re.compile(r"(으로|에서|에게|까지|부터|에는|에도|하고|하여|하는|된|을|를|이|가|은|는|의|에|로|와|과|도|및)$")
UNIT = r"(?:세대|가구|호|%|층|m|면|명|년)"
FIGURE = re.compile(rf"[가-힣A-Za-z ]{{0,18}}\(?\d[\d,.]* ?{UNIT} ?(?:→|⇒|에서) ?\d[\d,.]* ?{UNIT}")


def squash(text):
    return re.sub(r"\s+", " ", text or "").strip()


def notices(rows):
    out = []
    for row in rows:
        code = row.get("프로젝트코드") or ""
        try:
            day = date(int(code[8:12]), int(code[12:14]), int(code[14:16]))
        except ValueError:
            continue
        title, reason = squash(row.get("안건명")), squash(row.get("안건사유"))
        out.append({"code": code, "office": code[:5], "name": squash(row.get("지자체코드")), "day": day,
                    "step": squash(row.get("업무절차")), "title": title, "reason": reason})
    return sorted(out, key=lambda n: (n["day"], n["code"]))


def new_words(found, today):
    """Words first used within the last three years' list only recently, and quickly by several offices."""
    seen = defaultdict(list)
    for n in found:
        if today - timedelta(LOOKBACK) <= n["day"] <= today:
            for word in {PARTICLE.sub("", w) for w in re.findall(r"[가-힣]{3,}", f"{n['title']} {n['reason']}")}:
                if len(word) >= 3:
                    seen[word].append(n)
    out = []
    for word, uses in seen.items():
        first, offices, reached = uses[0]["day"], set(), None
        for n in uses:
            if (n["day"] - first).days > SPREAD:
                break
            offices.add(n["office"])
            if len(offices) >= OFFICES:
                reached = n["day"]
                break
        if reached and (today - reached).days < SHOW:
            out.append((word, first, reached, uses))
    return out


def plan_items(rows, today):
    found, items = notices(rows), []
    if not found:
        raise ValueError(f"{OA}: no notices")
    for word, first, reached, uses in new_words(found, today):
        names = sorted({n["name"] for n in uses})
        items.append({"id": f"PLAN|WORD|{word}", "source": "PLAN", "date": reached.isoformat(), "url": URL,
                      "title": f"새 낱말 '{word}'가 {first.isoformat()}부터 {len(names)}개 기관 공람·고시에 등장",
                      "text": f"{', '.join(names)} · " + " / ".join(f"{n['name']} {n['title'][:70]}: {n['reason'][:200]}" for n in uses[:4])})
    recent = [n for n in found if 0 <= (today - n["day"]).days < SHOW]
    figures = [(n, [squash(m) for m in FIGURE.findall(n["reason"])]) for n in reversed(recent)]
    for n, changes in [f for f in figures if f[1]][:MAX_FIGURES]:
        items.append({"id": f"PLAN|{n['code']}", "source": "PLAN", "date": n["day"].isoformat(), "url": URL,
                      "title": f"{n['name']} {n['title'][:110]}", "text": f"{n['step']} · 사유에 적힌 변경: " + " / ".join(changes[:6])})
    return items, max(n["day"] for n in found if n["day"] <= today), len(recent)


def collect(today):  # pragma: no cover - network
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cross-check-v1"))
    from crosscheck import CSV_URL, http
    raw = http(CSV_URL, {"srvType": "S", "infId": OA, "ssUserId": "SAMPLE_VIEW"}, timeout=120)
    return plan_items(csv.DictReader(io.StringIO(raw.decode("cp949", "replace"))), today)
