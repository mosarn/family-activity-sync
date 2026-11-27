import sys
import unittest
from dataclasses import FrozenInstanceError, fields
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from children_identity import ActivityCandidate as C, SourceRead
from children_semantics import gmail_ical_semantics, google_calendar_semantics
from children_state import (OccurrenceState, StateDecisionType as D, occurrence_state,
                            compare_with_state)


def calendar(key="current", event_id="event-1", **overrides):
    candidate = C(key, "google_calendar", event_id, "calendar-1", ical_uid="uid-1")
    source = {
        "start": {"dateTime": "2030-01-01T10:00:00Z"},
        "end": {"dateTime": "2030-01-01T11:00:00Z"},
        "status": "confirmed",
    }
    source.update(overrides)
    return google_calendar_semantics(candidate, source)


class StateContractTests(unittest.TestCase):
    def test_state_has_exact_minimal_field_set(self):
        self.assertEqual(
            tuple(field.name for field in fields(OccurrenceState)),
            ("source_type", "native_source_id", "source_container_id", "ical_uid",
             "start", "end", "status", "recurrence_id"),
        )

    def test_state_is_immutable(self):
        state = occurrence_state(calendar("old"))
        with self.assertRaises(FrozenInstanceError):
            state.source_type = "changed"  # type: ignore[misc]

    def test_first_sighting(self):
        self.assertEqual(compare_with_state(calendar(), None).decision_type,
                         D.NEW_ACTIVITY_CANDIDATE)

    def test_bounded_read_with_present_new_identified_observation_is_new(self):
        decision = compare_with_state(
            calendar(), None, SourceRead("google_calendar", False, bounded=True))
        self.assertEqual(decision.decision_type, D.NEW_ACTIVITY_CANDIDATE)

    def test_identical_second_sighting(self):
        prior = occurrence_state(calendar("old"))
        self.assertEqual(compare_with_state(calendar(), prior).decision_type, D.NO_CHANGE)

    def test_bounded_read_with_present_matched_observation_is_no_change(self):
        prior = occurrence_state(calendar("old"))
        decision = compare_with_state(
            calendar(), prior, SourceRead("google_calendar", False, bounded=True))
        self.assertEqual(decision.decision_type, D.NO_CHANGE)

    def test_changed_start(self):
        prior = occurrence_state(calendar("old"))
        current = calendar(start={"dateTime": "2030-01-01T10:30:00Z"})
        self.assertEqual(compare_with_state(current, prior).decision_type, D.ACTIVITY_CHANGED)

    def test_bounded_read_with_present_matched_change_is_changed(self):
        prior = occurrence_state(calendar("old"))
        current = calendar(start={"dateTime": "2030-01-01T10:30:00Z"})
        decision = compare_with_state(
            current, prior, SourceRead("google_calendar", False, bounded=True))
        self.assertEqual(decision.decision_type, D.ACTIVITY_CHANGED)

    def test_changed_end(self):
        prior = occurrence_state(calendar("old"))
        current = calendar(end={"dateTime": "2030-01-01T12:00:00Z"})
        self.assertEqual(compare_with_state(current, prior).decision_type, D.ACTIVITY_CHANGED)

    def test_cancellation_status_change(self):
        prior = occurrence_state(calendar("old"))
        self.assertEqual(compare_with_state(calendar(status="cancelled"), prior).decision_type,
                         D.ACTIVITY_CHANGED)

    def test_version_metadata_only_changes(self):
        prior = occurrence_state(calendar("old", sequence=1,
                                          updated="2030-01-01T09:00:00Z"))
        current = calendar(sequence=2, updated="2030-01-01T09:30:00Z")
        self.assertEqual(compare_with_state(current, prior).decision_type, D.NO_CHANGE)

    def test_recurrence_identity_is_preserved(self):
        old = calendar("old", originalStartTime={"date": "2030-01-01"})
        prior = occurrence_state(old)
        self.assertEqual(prior.recurrence_id, old.recurrence_id)
        self.assertEqual(compare_with_state(
            calendar(originalStartTime={"date": "2030-01-01"}), prior).decision_type,
            D.NO_CHANGE)
        self.assertEqual(compare_with_state(
            calendar(originalStartTime={"date": "2030-01-02"}), prior).decision_type,
            D.SOURCE_CONFLICT)

    def test_conflicting_strong_identities(self):
        prior = occurrence_state(calendar("old", event_id="event-1"))
        current = google_calendar_semantics(
            C("new", "google_calendar", "event-2", "calendar-1", ical_uid="uid-2"),
            {"start": {"dateTime": "2030-01-01T10:00:00Z"},
             "end": {"dateTime": "2030-01-01T11:00:00Z"}, "status": "confirmed"})
        self.assertEqual(compare_with_state(current, prior).decision_type, D.SOURCE_CONFLICT)

    def test_unproven_identity_is_insufficient_not_conflict(self):
        prior = occurrence_state(calendar("old"))
        current = google_calendar_semantics(
            C("new", "google_calendar", None, "calendar-1"),
            {"start": {"dateTime": "2030-01-01T10:00:00Z"},
             "end": {"dateTime": "2030-01-01T11:00:00Z"}, "status": "confirmed"})
        self.assertEqual(compare_with_state(current, prior).decision_type,
                         D.INSUFFICIENT_IDENTITY)
        self.assertNotEqual(compare_with_state(current, prior).decision_type,
                            D.SOURCE_CONFLICT)

    def test_ambiguous_semantic_value_is_not_guessed(self):
        prior = occurrence_state(calendar("old"))
        current = gmail_ical_semantics(C("mail", "gmail_ical", ical_uid="uid-1"), {
            "DTSTART": ("20300101T100000", {"TZID": "Europe/Stockholm"}),
            "DTEND": ("20300101T110000Z", {}), "STATUS": "CONFIRMED"})
        self.assertEqual(compare_with_state(current, prior).decision_type, D.INCOMPLETE_SOURCE)

    def test_invalid_semantic_value_is_not_guessed(self):
        prior = occurrence_state(calendar("old"))
        current = calendar(start={"dateTime": "invalid"})
        self.assertEqual(compare_with_state(current, prior).decision_type,
                         D.INCOMPLETE_SOURCE)

    def test_explicitly_incomplete_source(self):
        prior = occurrence_state(calendar("old"))
        decision = compare_with_state(None, prior, SourceRead("google_calendar", False,
                                                              bounded=True))
        self.assertEqual(decision.decision_type, D.INCOMPLETE_SOURCE)

    def test_missing_occurrence_is_not_deletion(self):
        prior = occurrence_state(calendar("old"))
        self.assertIsNone(compare_with_state(None, prior,
                                             SourceRead("google_calendar", True)))

    def test_opaque_repr_and_errors(self):
        sentinels = ("private-event", "private-calendar", "private-uid", "2030-01-01")
        private = google_calendar_semantics(
            C("private-key", "google_calendar", sentinels[0], sentinels[1],
              ical_uid=sentinels[2]),
            {"start": {"dateTime": "2030-01-01T10:00:00Z"},
             "end": {"dateTime": "2030-01-01T11:00:00Z"}, "status": "confirmed"})
        state = occurrence_state(private)
        decision = compare_with_state(private, state)
        rendered = repr(state) + repr(decision)
        self.assertTrue(all(value not in rendered for value in sentinels))
        with self.assertRaises(TypeError) as caught:
            occurrence_state("private-event")  # type: ignore[arg-type]
        self.assertNotIn("private-event", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
