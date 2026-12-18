"""Offline tests for the council monitor: no network, no model calls."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import monitor  # noqa: E402

BODY = ("○ 위원장 홍길동 다음 안건입니다. ○ 주차관리과장 김철수 공영주차장 한 면을 만드는 데 "
        "7억 2천만 원이 들었습니다. 이용률은 30%에 그칩니다. ○ 위원 이영희 너무 비쌉니다.")


class FakeMessages:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        payload = self.payloads.pop(0)
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=json.dumps(payload, ensure_ascii=False))],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=200,
                                  cache_creation_input_tokens=0, cache_read_input_tokens=0),
        )


def item(quote, interest=4):
    return {"title": "주차장 한 면 7억", "what": "공영주차장 비용", "why_citizens_care": "세금",
            "quote": quote, "speaker_role": "주차관리과장", "verify": "구 주차장 조성비 자료",
            "interest": interest}


class MonitorTests(unittest.TestCase):
    def test_quote_must_appear_in_minute(self):
        self.assertTrue(monitor.quote_found("공영주차장 한 면을 만드는 데 7억 2천만 원이 들었습니다", BODY))
        self.assertTrue(monitor.quote_found("공영주차장한면을만드는데 7억", BODY))
        self.assertFalse(monitor.quote_found("주차장 한 면에 10억이 들었습니다", BODY))
        self.assertFalse(monitor.quote_found("7억", BODY))

    def test_pending_skips_seen_and_caps(self):
        watch = {"last_run": {"results": [
            {"id": "gangnam", "name": "강남구", "candidates": [
                {"key": "a" * 24, "url": "https://x/1", "meeting_date": "2026-12-01"},
                {"key": "b" * 24, "url": "https://x/2", "meeting_date": "2026-12-03"}]},
        ]}}
        rows = monitor.pending_documents(watch, {"keys": ["a" * 24]})
        self.assertEqual([r["key"] for r in rows], ["b" * 24])
        self.assertEqual(monitor.pending_documents(watch, {"keys": []}, limit=1)[0]["meeting_date"], "2026-12-03")

    def test_stage1_drops_ungrounded_and_counts_cost(self):
        spend = monitor.Spend({"months": {}}, "2026-12")
        client = SimpleNamespace(messages=FakeMessages([{"items": [
            item("공영주차장 한 면을 만드는 데 7억 2천만 원이 들었습니다"),
            item("이 문장은 회의록에 없는 지어낸 인용입니다", interest=5)]}]))
        row = {"key": "k" * 24, "source_name": "강남구", "meeting_date": "2026-12-01"}
        kept, dropped = monitor.stage1(client, spend, row, BODY)
        self.assertEqual(len(kept), 1)
        self.assertEqual(dropped, 1)
        call = client.messages.calls[0]
        self.assertEqual(call["model"], monitor.STAGE1_MODEL)
        self.assertEqual(call["output_config"]["format"]["type"], "json_schema")
        self.assertAlmostEqual(spend.used, 1000 / 1e6 * 0.10 + 200 / 1e6 * 0.50)

    def test_long_minutes_are_chunked_and_bounded(self):
        parts = monitor.chunks("가" * (monitor.CHUNK_CHARS * 6))
        self.assertEqual(len(parts), monitor.MAX_CHUNKS_PER_DOC)

    def test_no_key_makes_no_call_and_records_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            paths = {"HISTORY": tmp / "h.json", "SPEND": tmp / "s.json", "DIGEST": tmp / "d.md",
                     "TIPS": tmp / "t.json", "WATCH": tmp / "w.json"}
            paths["WATCH"].write_text(json.dumps({"last_run": {"results": []}}), encoding="utf-8")
            with mock.patch.multiple(monitor, **paths), mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(monitor.main([]), 0)
            tips = json.loads(paths["TIPS"].read_text(encoding="utf-8"))
            self.assertEqual(tips["tips"], [])
            self.assertIn("ANTHROPIC_API_KEY", tips["stats"]["stopped"])
            self.assertEqual(tips["article_gate"], "NOT_EVALUATED")

    def test_spend_cap_blocks(self):
        spend = monitor.Spend({"months": {"2026-12": {"usd": 15.2, "calls": 9}}}, "2026-12")
        self.assertFalse(spend.room(15))

    def test_render_keeps_only_pursue_and_verify(self):
        base = {**item("q"), "source_name": "강남구", "meeting_date": "2026-12-01", "url": "https://x/1",
                "hook": "주차장 한 면에 7억?", "reason": "생활 밀착"}
        tips = [{**base, "verdict": "PURSUE", "score": 5, "duplicate_of": ""},
                {**base, "title": "버릴 것", "verdict": "DROP", "score": 1, "duplicate_of": ""}]
        stats = {"documents": 1, "body_missing": 0, "stage1_items": 2, "ungrounded": 0,
                 "stage2_items": 2, "month_usd": 0.01, "stopped": None}
        text = monitor.render(tips, stats, monitor.now_kst())
        self.assertIn("취재 착수 검토 · 5점", text)
        self.assertNotIn("버릴 것", text)


if __name__ == "__main__":
    unittest.main()
