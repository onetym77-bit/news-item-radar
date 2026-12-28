"""Offline tests for minute collection and quote checks (no network)."""
import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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


class PortalTests(unittest.TestCase):
    SOURCE = {"id": "yeongdeungpo", "name": "영등포구", "portal_only": True}

    def test_portal_window_keeps_one_record_per_meeting(self):
        rows = [{"docid": "CLIKR2", "meeting_key": "m1", "url": "u2", "meeting_date": "2026-12-21"},
                {"docid": "CLIKC1", "meeting_key": "m1", "url": "u1", "meeting_date": "2026-12-21"},
                {"docid": "CLIKR3", "meeting_key": "m2", "url": "u3", "meeting_date": "2026-12-11"}]
        with patch("clik_api.list_minutes", return_value=(rows, 3)):
            records = collect.portal_window(self.SOURCE, "k", [])["records"]
        self.assertEqual([(r["key"], r["docid"]) for r in records], [("m1", "CLIKC1"), ("m2", "CLIKR3")])

    def test_portal_failure_is_reported(self):
        failed = []
        with patch("clik_api.list_minutes", side_effect=ValueError("down")):
            self.assertEqual(collect.portal_window(self.SOURCE, "k", failed), {"records": []})
        self.assertEqual(failed, ["yeongdeungpo"])

    def test_watch_candidates_of_portal_councils_are_left_to_the_portal_window(self):
        self.assertEqual(collect.pending_documents(WATCH, {"keys": []}, portal_only={"gangnam"}), [])

    def test_restricted_council_sites_cannot_be_requested(self):
        from collect_pilot import SEOUL_CITY_SOURCE, allowed
        sources = json.loads(collect.SOURCES.read_text(encoding="utf-8"))
        restricted = {s["id"] for s in sources if s.get("portal_only")}
        self.assertEqual(restricted, {"yongsan", "yeongdeungpo"})
        for source in [*sources, SEOUL_CITY_SOURCE]:
            self.assertEqual(allowed(source["list_url"], source), not source.get("portal_only"))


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
