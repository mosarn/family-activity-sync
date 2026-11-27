import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from children_identity import (ActivityCandidate as C, CandidateKind, DecisionType as D,
                               ReasonCode as R, SourceRead, StructuredFact as F,
                               decide_candidates)


class IdentityDecisionTests(unittest.TestCase):
    def test_same_native_identity_is_strong(self):
        old = C("old", "google_calendar", "event-1", "calendar-1")
        new = C("new", "google_calendar", "event-1", "calendar-1")
        decision = decide_candidates([new], [old])[0]
        self.assertEqual(decision.decision_type, D.SAME_OCCURRENCE_STRONG)
        self.assertIn(R.SAME_NATIVE_SOURCE_ID, decision.reason_codes)

    def test_cross_source_ical_uid_is_strong(self):
        gmail = C("mail", "gmail_ical", ical_uid="uid-1", transport_message_id="message-1")
        calendar = C("calendar", "google_calendar", "event-1", "calendar-1", ical_uid="uid-1")
        decision = decide_candidates([gmail], [calendar])[0]
        self.assertEqual(decision.decision_type, D.SAME_OCCURRENCE_STRONG)
        self.assertIn(R.GMAIL_UID_MATCHES_CALENDAR_ICAL_UID, decision.reason_codes)

    def test_descriptive_similarity_is_only_possible(self):
        facts = (F("title", "synthetic-swim", True, True), F("start", "2030-01-01T10:00Z", True))
        decision = decide_candidates([C("new", "future_feed", facts=facts)],
                                     [C("old", "other_feed", facts=facts)])[0]
        self.assertEqual(decision.decision_type, D.POSSIBLE_MATCH)
        self.assertNotEqual(decision.decision_type, D.SAME_OCCURRENCE_STRONG)

    def test_no_supported_existing_identity_is_new(self):
        decision = decide_candidates([C("new", "google_calendar", "event-new", "calendar-1")])[0]
        self.assertEqual(decision.decision_type, D.NEW_CANDIDATE)

    def test_strong_identity_with_structured_conflict(self):
        old = C("old", "google_calendar", "event-1", "calendar-1",
                facts=(F("start", "2030-01-01T10:00Z", True),))
        new = C("new", "google_calendar", "event-1", "calendar-1",
                facts=(F("start", "2030-01-01T11:00Z", True),))
        decision = decide_candidates([new], [old])[0]
        self.assertEqual(decision.decision_type, D.SOURCE_CONFLICT)
        self.assertIn("CONFLICT:start", decision.evidence_codes)

    def test_absence_never_implies_deletion_and_incompleteness_is_explicit(self):
        existing = [C("old", "google_calendar", "event-1", "calendar-1")]
        decisions = decide_candidates([], existing, [
            SourceRead("gmail_ical", False, paginated=True, bounded=True),
            SourceRead("google_calendar", False, bounded=True),
        ])
        self.assertEqual([d.decision_type for d in decisions],
                         [D.INCOMPLETE_SOURCE, D.INCOMPLETE_SOURCE])
        self.assertTrue(all(d.candidate_key is None for d in decisions))

    def test_native_recurrence_is_preserved_without_inference(self):
        candidate = C("new", "gmail_ical", ical_uid="uid-1", recurrence_id="20300101",
                      recurrence_id_parameters="VALUE=DATE")
        decision = decide_candidates([candidate])[0]
        self.assertEqual(decision.decision_type, D.NEW_CANDIDATE)
        self.assertEqual(decision.evidence_codes, ("RECURRENCE_ID", "RECURRENCE_ID_PARAMETERS"))
        self.assertIn(R.NATIVE_RECURRENCE_EVIDENCE_PRESERVED, decision.reason_codes)

    def test_gmail_message_id_is_transport_only(self):
        decision = decide_candidates([C("mail", "gmail_ical", transport_message_id="message-1")])[0]
        self.assertEqual(decision.decision_type, D.IGNORE)
        self.assertIn(R.TRANSPORT_MESSAGE_ID_NOT_ACTIVITY_ID, decision.reason_codes)

    def test_sparse_cancelled_and_presence_only_do_not_invent_values(self):
        sparse = C("sparse", "google_calendar", facts=(F("status", None, False),))
        decision = decide_candidates([sparse])[0]
        self.assertEqual(decision.decision_type, D.IGNORE)
        self.assertIn(R.PRESENCE_ONLY_OR_INVALID_FACT, decision.reason_codes)
        old = C("old", "feed", facts=(F("start", "2030-01-01", True),))
        malformed = C("bad", "feed", facts=(F("start", "2030-01-01", False),))
        self.assertEqual(decide_candidates([malformed], [old])[0].decision_type, D.IGNORE)

    def test_unresolved_future_item_is_representable(self):
        item = C("unresolved", "sportadmin", kind=CandidateKind.UNRESOLVED_ACTIVITY_MESSAGE,
                 transport_message_id="synthetic-message")
        self.assertEqual(decide_candidates([item])[0].decision_type, D.NEW_CANDIDATE)

    def test_deterministic_input_output_and_order(self):
        incoming = [C("z", "google_calendar", "z", "calendar"),
                    C("a", "google_calendar", "a", "calendar")]
        reads = [SourceRead("google_calendar", False, bounded=True),
                 SourceRead("gmail_ical", False, paginated=True)]
        first = decide_candidates(incoming, source_reads=reads)
        second = decide_candidates(tuple(reversed(incoming)), source_reads=tuple(reversed(reads)))
        self.assertEqual(first, second)
        self.assertEqual([d.candidate_key for d in first], [None, None, "a", "z"])

    def test_repr_is_opaque(self):
        candidate = C("private-key", "google_calendar", "private-id", "private-calendar")
        self.assertNotIn("private", repr(candidate))


if __name__ == "__main__":
    unittest.main()
