"""Offline tests for minute collection and quote checks (no network)."""
import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collect  # noqa: E402
import verify_quotes  # noqa: E402

BODY = "○ 주차관리과장 김철수 공영주차장 한 면을 만드는 데 7억 2천만 원이 들었습니다. 이용률은 30%입니다."
WATCH = {"last_run": {"results": [{"id": "gangnam", "name": "강남구", "candidates": [
    {"key": "a" * 24, "url": "https://x/1", "meeting_date": "2026-12-01"},
    {"key": "b" * 24, "url": "https://x/2", "meeting_date": "2026-12-03"}]}]}}


class CollectTests(unittest.TestCase):
    def test_pending_skips_seen_and_sorts_newest_first(self):
        rows = collect.pending_documents(WATCH, {"keys": ["a" * 24]})
        self.assertEqual([r["key"] for r in rows], ["b" * 24])
        self.assertEqual(collect.pending_documents(WATCH, {"keys": []}, 1)[0]["meeting_date"], "2026-12-03")

    def test_missing_body_is_retried_next_run(self):
        history = {"keys": []}
        rows = collect.pending_documents(WATCH, history)
        bundle, missing = collect.collect(rows, history, lambda r: BODY if r["key"] == "b" * 24 else "")
        self.assertEqual([b["key"] for b in bundle], ["b" * 24])
        self.assertEqual(missing, ["a" * 24])
        self.assertEqual(history["keys"], ["b" * 24])


class WindowTests(unittest.TestCase):
    def test_window_adds_recent_unseen_and_skips_old_or_seen(self):
        from datetime import date
        sources = {"gangnam": {"id": "gangnam", "name": "강남구"}}
        records = [{"key": "c" * 24, "url": "https://x/3", "meeting_date": "2026-12-20"},
                   {"key": "d" * 24, "url": "https://x/4", "meeting_date": "2026-09-01"},
                   {"key": "a" * 24, "url": "https://x/1", "meeting_date": "2026-12-01"}]
        rows = collect.window_documents(sources, {"keys": ["a" * 24]}, date(2026, 12, 28),
                                        lambda s: {"records": records})
        self.assertEqual([r["key"] for r in rows], ["c" * 24])
        merged = collect.merge_rows(collect.pending_documents(WATCH, {"keys": []}), rows)
        self.assertEqual([r["meeting_date"] for r in merged], ["2026-12-20", "2026-12-03", "2026-12-01"])


class QuoteTests(unittest.TestCase):
    def test_quote_check_ignores_whitespace_and_rejects_inventions(self):
        self.assertTrue(verify_quotes.quote_found("공영주차장한면을 만드는 데 7억", BODY))
        self.assertFalse(verify_quotes.quote_found("주차장 한 면에 10억이 들었습니다", BODY))
        self.assertFalse(verify_quotes.quote_found("7억", BODY))

    def test_cli_flags_missing_quotes(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "m.jsonl.gz"
            with gzip.open(bundle, "wt", encoding="utf-8") as handle:
                handle.write(json.dumps({"key": "k", "body": BODY}, ensure_ascii=False) + "\n")
            tips = Path(tmp) / "t.json"
            tips.write_text(json.dumps([{"key": "k", "quote": "공영주차장 한 면을 만드는 데"},
                                        {"key": "k", "quote": "지어낸 인용 문장입니다 정말로"}],
                                       ensure_ascii=False), encoding="utf-8")
            self.assertEqual(verify_quotes.main(["x", str(bundle), str(tips)]), 1)
            tips.write_text(json.dumps([{"key": "k", "quote": "공영주차장 한 면을 만드는 데"}],
                                       ensure_ascii=False), encoding="utf-8")
            self.assertEqual(verify_quotes.main(["x", str(bundle), str(tips)]), 0)


if __name__ == "__main__":
    unittest.main()
