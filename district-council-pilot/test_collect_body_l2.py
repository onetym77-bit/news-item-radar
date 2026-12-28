import unittest
from datetime import date
from unittest.mock import patch

import collect_body_l2 as module


SOURCE = {"id": "sample", "name": "표본구의회", "clik_assembly_id": "002002"}
ROW = {
    "url": "https://example.org/meeting/1", "meeting_date": "2026-09-21",
    "body_ok": True, "body_characters": 2100, "speech_turns": 5,
    "body_sha256": "a" * 64, "metadata_check": "MATCH",
    "date_crosschecked": True, "identity_conflict": False,
    "provisional": False, "diagnosis": "BODY_OK",
    "review_windows": [{"passage": "저장하면 안 되는 원문 발언"}],
}
RESULT = {"listing_ok": True, "selected": [ROW], "requests": [{}, {}]}


class BodyL2Tests(unittest.TestCase):
    def test_matched_body_preserves_metadata_not_speech(self):
        row = module.summarize(SOURCE, RESULT)
        self.assertEqual(row["status"], "BODY_METADATA_MATCH")
        self.assertEqual(row["speech_turns"], 5)
        self.assertEqual(row["review_window_count"], 1)
        self.assertNotIn("passage", row)
        self.assertNotIn("저장하면 안 되는", str(row))
        self.assertIsNone(row["public_release_date"])

    def test_unverified_and_conflicting_metadata_do_not_pass(self):
        unverified = module.summarize(SOURCE, {**RESULT, "selected": [{**ROW, "metadata_check": "UNVERIFIED"}]})
        conflict = module.summarize(SOURCE, {**RESULT, "selected": [{**ROW, "metadata_check": "CONFLICT"}]})
        self.assertEqual(unverified["status"], "METADATA_UNVERIFIED")
        self.assertEqual(conflict["status"], "METADATA_CONFLICT")

    def test_provisional_body_is_separate(self):
        row = module.summarize(SOURCE, {**RESULT, "selected": [{**ROW, "provisional": True}]})
        self.assertEqual(row["status"], "PROVISIONAL_BODY")

    def test_collection_failure_is_not_zero_items(self):
        row = module.summarize(SOURCE, {"listing_ok": False, "selected": [], "diagnosis": "LIST_FETCH_FAILED"})
        self.assertEqual(row["status"], "UNKNOWN_COLLECTION")
        self.assertFalse(row["body_observed"])

    def test_future_meeting_is_not_ready(self):
        row = module.summarize(SOURCE, {**RESULT, "selected": [{**ROW, "diagnosis": "FUTURE_MEETING"}]})
        self.assertEqual(row["status"], "FUTURE_MEETING")

    def test_full_denominator_required(self):
        with self.assertRaisesRegex(ValueError, "25 distinct"):
            module.collect([SOURCE], date(2026, 9, 22))

    def test_api_is_primary_when_key_is_available(self):
        api_result = {**RESULT, "transport": "CLIK_OPEN_API"}
        older_official = {**RESULT, "selected": [{**ROW, "meeting_date": "2026-09-20"}]}
        with patch.object(module, "probe_source", return_value=api_result) as api_probe, \
                patch.object(module, "run", return_value=older_official):
            row = module.safe_probe(SOURCE, date(2026, 9, 22), "secret-value")
        api_probe.assert_called_once()
        self.assertEqual(row["transport"], "CLIK_OPEN_API")
        self.assertNotIn("secret-value", str(row))

    def test_newer_official_page_wins_over_stale_api(self):
        portal = {**RESULT, "selected": [{**ROW, "meeting_date": "2026-09-20"}],
                  "transport": "CLIK_OPEN_API"}
        official = {**RESULT, "selected": [{**ROW, "meeting_date": "2026-09-22"}]}
        with patch.object(module, "probe_source", return_value=portal), \
                patch.object(module, "run", return_value=official):
            row = module.safe_probe(SOURCE, date(2026, 9, 22), "secret-value")
        self.assertEqual(row["transport"], "COUNCIL_WEBSITE_FALLBACK")
        self.assertEqual(row["api_fallback_reason"], "API_STALE")
        self.assertEqual(row["meeting_date"], "2026-09-22")

    def test_portal_only_council_never_runs_the_site_probe(self):
        source = {**SOURCE, "portal_only": True}
        with patch.object(module, "probe_source", side_effect=module.ClikAPIError("down")), \
                patch.object(module, "run") as site:
            row = module.safe_probe(source, date(2026, 9, 22), "secret-value")
        site.assert_not_called()
        self.assertEqual(row["status"], "UNKNOWN_COLLECTION")
        self.assertEqual(row["api_fallback_reason"], "ClikAPIError")

    def test_api_failure_uses_website_fallback_without_error_message(self):
        with patch.object(module, "probe_source", side_effect=module.ClikAPIError("sensitive")), \
                patch.object(module, "run", return_value=RESULT):
            row = module.safe_probe(SOURCE, date(2026, 9, 22), "secret-value")
        self.assertEqual(row["transport"], "COUNCIL_WEBSITE_FALLBACK")
        self.assertEqual(row["api_fallback_reason"], "ClikAPIError")
        self.assertNotIn("sensitive", str(row))


if __name__ == "__main__":
    unittest.main()

